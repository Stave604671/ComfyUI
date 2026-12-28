<script lang="ts">
  import { onMount, onDestroy } from 'svelte'
  import { api, type Settings, type BackupItem, type ModelStatus, type GpuInfo } from '../lib/api'
  import { toast } from '../lib/store.svelte'

  let settings = $state<Settings | null>(null)
  let backups = $state<BackupItem[]>([])
  let backupDir = $state('')
  let busy = $state(false)
  let importing = $state(false)
  let fileInput = $state<HTMLInputElement | null>(null)

  let status = $state<ModelStatus | null>(null)
  let gpu = $state<GpuInfo | null>(null)
  let starting = $state(false)
  let stopping = $state(false)
  let ctxDraft = $state<Record<string, number>>({})
  let pollTimer: ReturnType<typeof setInterval> | null = null
  let gpuHist = $state<{ mem: number; util: number }[]>([])

  onMount(() => { load(); poll(); pollTimer = setInterval(poll, 2000) })
  onDestroy(() => { if (pollTimer) clearInterval(pollTimer) })

  async function poll() {
    try {
      const st = await api.get<ModelStatus>('/model/status')
      status = st
      if (st.gpu && st.gpu.available) {
        gpu = st.gpu
        const next = [...gpuHist, { mem: st.gpu.mem_used_pct ?? 0, util: st.gpu.util_pct ?? 0 }]
        gpuHist = next.length > 48 ? next.slice(next.length - 48) : next
      }
    } catch { /* ignore */ }
  }

  async function load() {
    const [s, b] = await Promise.all([
      api.get<Settings>('/settings'),
      api.get<{ items: BackupItem[]; dir: string }>('/backup/list'),
    ])
    settings = s
    backups = b.items
    backupDir = b.dir
    const draft: Record<string, number> = {}
    for (const [k, p] of Object.entries(s.models.profiles)) draft[k] = p.context ?? 8192
    ctxDraft = draft
    await poll()
  }

  function onCtxChange(key: string) {
    if (!settings) return
    const p = settings.models.profiles[key]
    let v = Number(ctxDraft[key]) || p.context || 8192
    if (p.context_options?.length) {
      v = p.context_options.reduce((a, b) => Math.abs(b - v) < Math.abs(a - v) ? b : a)
      ctxDraft[key] = v
    } else {
      const lo = p.context_min ?? 4096, hi = p.context_max ?? 131072
      v = Math.max(lo, Math.min(hi, v))
      ctxDraft[key] = v
    }
    settings.models.profiles[key].context = v
    api.put('/settings/model-options', { profile: key, context: v }).catch(() => {})
  }

  async function setTools(v: boolean) {
    if (!settings) return
    settings.models.tools_enabled = v
    await api.put('/settings/model-options', { tools_enabled: v })
    toast(v ? '工具模式已开启（重启模型后生效）' : '工具模式已关闭（重启模型后生效）')
  }

  async function setAutoUnload(field: 'enabled' | 'free_mb_threshold' | 'sustain_seconds', value: boolean | number) {
    if (!settings) return
    ;(settings.models.auto_unload as any)[field] = value
    await api.put('/settings/model-options', { auto_unload: { ...settings.models.auto_unload } })
  }

  async function startModel(key: string) {
    if (!settings) return
    const p = settings.models.profiles[key]
    if (p.disabled) return
    starting = true
    try {
      const r = await api.post<{ ok: boolean; error?: string; log_tail?: string }>('/model/start', { profile: key, context: ctxDraft[key] ?? p.context })
      if (r.ok) { toast(`已启动：${p.label}`); await load() }
      else { toast('启动失败：' + (r.error || '未知错误')); console.error(r.log_tail) }
    } catch (e) { toast('启动失败：' + (e as Error).message) } finally { starting = false; await poll() }
  }

  async function stopModel() {
    stopping = true
    try { await api.post('/model/stop', { reason: 'user' }); toast('已卸载模型'); await poll() }
    catch (e) { toast('卸载失败：' + (e as Error).message) } finally { stopping = false }
  }

  const runningKey = $derived(status?.running?.model ?? null)
  const gpuPct = $derived(gpu?.mem_used_pct ?? 0)

  function sparkPath(values: number[]) {
    if (values.length < 2) return ''
    return values.map((v, i) => `${(i / (values.length - 1)) * 200},${40 - (Math.max(0, Math.min(100, v)) / 100) * 38}`).join(' ')
  }
  const memChart = $derived(sparkPath(gpuHist.map(p => p.mem)))
  const utilChart = $derived(sparkPath(gpuHist.map(p => p.util)))

  async function pickModel(name: string) {
    if (!settings) return
    settings.models = await api.put('/settings/model-profiles/active', { name })
    toast('已切换默认模型：' + settings.models.profiles[name].label)
  }

  async function runBackup() {
    busy = true
    try {
      const r = await api.post<{ name: string }>('/backup/run')
      toast('备份完成：' + r.name)
      await load()
    } catch (e) { toast('备份失败：' + (e as Error).message) } finally { busy = false }
  }

  async function restore(name: string) {
    if (!confirm(`用备份 ${name} 覆盖当前数据？会先自动备份当前状态。`)) return
    await api.post('/backup/restore', { name })
    toast('已恢复：' + name)
    await load()
  }

  async function saveBackupSettings() {
    if (!settings) return
    settings = await api.put<Settings>('/settings', settings)
    toast('设置已保存')
    await load()
  }

  async function downloadSql(name = '') {
    try {
      const r = await api.post<{ url: string; name: string }>(name ? `/backup/${encodeURIComponent(name)}/sql-zip` : '/backup/export-sql', {})
      window.open(r.url, '_blank')
      toast('SQL 包已生成：' + r.name)
    } catch (e) { toast('导出失败：' + (e as Error).message) }
  }

  async function onPickSql(e: Event) {
    const input = e.currentTarget as HTMLInputElement
    const f = input.files?.[0]
    if (!f) return
    if (!confirm(`用 ${f.name} 里的 SQL 覆盖当前全部数据？导入前会自动备份当前库。`)) { input.value = ''; return }
    importing = true
    try {
      const fd = new FormData()
      fd.append('file', f)
      const res = await fetch('/api/backup/import-sql', { method: 'POST', body: fd })
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText)
      toast('SQL 导入完成')
      await load()
    } catch (err) { toast('导入失败：' + (err as Error).message) } finally { importing = false; input.value = '' }
  }

  function fmtBytes(n: number) {
    if (n < 1024) return n + ' B'
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB'
    return (n / 1024 / 1024).toFixed(2) + ' MB'
  }
</script>

<div class="main">
  <div class="view">
    <h2>设置</h2>

    {#if !settings}
      <div class="empty">加载中…</div>
    {:else}
      <div class="card">
        <div class="row" style="justify-content:space-between">
          <h3 style="margin:0">文本模型</h3>
          <div class="row">
            {#if status?.running}
              <span class="tag" style="border-color:var(--ok);color:var(--ok)">● 运行中：{status.running.model}（{status.running.ctx.toLocaleString()} ctx）</span>
              <button class="danger" disabled={stopping} onclick={stopModel}>{stopping ? '卸载中…' : '卸载模型'}</button>
            {:else}
              <span class="tag">○ 未运行</span>
              <button onclick={() => startModel(settings.models.active)} disabled={starting} class="primary">{starting ? '启动中…' : '启动模型'}</button>
            {/if}
          </div>
        </div>

        {#if status && !status.uplink}
          <p class="muted" style="color:var(--warn)">宿主代理未连接（{status.error || '未启动'}）。请在宿主机运行 <code>scripts\start-agent.ps1</code>。</p>
        {/if}

        <!-- GPU 实时 -->
        <div class="gpu-box">
          {#if gpu && gpu.available}
            <div class="row" style="justify-content:space-between">
              <b>{gpu.name}</b>
              <span class="muted">{gpu.temp_c}°C · {gpu.util_pct}% · {gpu.power_w}/{gpu.power_limit_w} W</span>
            </div>
            <div class="meter"><div class="meter-fill" style="width:{gpuPct}%;background:{gpuPct > 85 ? 'var(--warn)' : 'var(--accent)'}"></div></div>
            <div class="row" style="justify-content:space-between">
              <span class="muted">显存 {Math.round((gpu.mem_used_mb ?? 0) / 102.4) / 10} / {Math.round((gpu.mem_total_mb ?? 0) / 1024)} GB（{gpuPct}%）</span>
              <span class="muted">空闲 {(gpu.mem_free_mb ?? 0).toFixed(0)} MB · GPU {gpu.util_pct}%</span>
            </div>
            <div class="spark-wrap">
              <svg viewBox="0 0 200 40" preserveAspectRatio="none" class="spark">
                <polyline points={memChart} fill="none" stroke="var(--accent)" stroke-width="1.6" />
                <polyline points={utilChart} fill="none" stroke="var(--ok)" stroke-width="1.2" stroke-dasharray="3 2" />
              </svg>
              <span class="muted">实时监控（每 2 秒）· 实线 显存 · 虚线 GPU 利用率</span>
            </div>
          {:else if gpu && gpu.error}
            <span class="muted">GPU 状态不可用：{gpu.error}</span>
          {:else}
            <span class="muted">GPU 状态加载中…</span>
          {/if}
        </div>
        {#if status?.last_stop}
          <p class="muted">上次卸载：{status.last_stop.at} · {status.last_stop.model} · {status.last_stop.reason}</p>
        {/if}

        <div class="options-row">
          <label class="row">
            <input type="checkbox" style="width:auto" checked={settings.models.tools_enabled} onchange={(e) => setTools(e.currentTarget.checked)} />
            工具模式（harness 式自动压缩上下文，默认开启）
          </label>
          <label class="row">
            <input type="checkbox" style="width:auto" checked={settings.models.auto_unload.enabled} onchange={(e) => setAutoUnload('enabled', e.currentTarget.checked)} />
            显存紧张自动卸载
          </label>
          <span class="muted">阈值</span>
          <input type="number" style="width:90px" value={settings.models.auto_unload.free_mb_threshold}
            onchange={(e) => setAutoUnload('free_mb_threshold', Number(e.currentTarget.value) || 700)} /> <span class="muted">MB 空闲，持续</span>
          <input type="number" style="width:70px" value={settings.models.auto_unload.sustain_seconds}
            onchange={(e) => setAutoUnload('sustain_seconds', Number(e.currentTarget.value) || 15)} /> <span class="muted">秒</span>
        </div>

        <div class="grid">
          {#each Object.entries(settings.models.profiles) as [key, p]}
            <div class="card model-card" class:disabled={p.disabled} style="border-color:{runningKey === key ? 'var(--ok)' : (settings.models.active === key ? 'var(--accent)' : 'var(--line)')}">
              <div class="row" style="justify-content:space-between">
                <b>{p.label}</b>
                <span class="row" style="gap:6px">
                  {#if runningKey === key}<span class="tag" style="border-color:var(--ok);color:var(--ok)">运行中</span>{/if}
                  {#if settings.models.active === key}<span class="tag" style="border-color:var(--accent);color:var(--accent)">默认</span>{/if}
                  {#if p.disabled}<span class="tag">未下载</span>{/if}
                </span>
              </div>
              <div class="muted" style="margin:8px 0;line-height:1.7">
                引擎：{p.engine_label || p.engine}<br />
                位置：{p.path}<br />
                {#if p.note}{p.note}{/if}
              </div>

              {#if !p.disabled}
                <div class="row" style="margin-bottom:8px">
                  <span class="muted">上下文</span>
                  {#if p.context_options?.length}
                    <select value={ctxDraft[key] ?? p.context} onchange={(e) => { ctxDraft[key] = Number(e.currentTarget.value); onCtxChange(key) }} style="width:auto;flex:1">
                      {#each p.context_options as opt}
                        <option value={opt}>{opt >= 1048576 ? (opt / 1048576) + 'M' : (opt / 1024) + 'K'} tokens</option>
                      {/each}
                    </select>
                  {:else}
                    <input type="number" style="width:100px" min={p.context_min ?? 4096} max={p.context_max ?? 131072} step={p.context_step ?? 4096}
                      bind:value={ctxDraft[key]} onchange={() => onCtxChange(key)} />
                    <span class="muted">tokens（{p.context_min}–{p.context_max}）</span>
                  {/if}
                </div>
                <div class="row">
                  {#if settings.models.active !== key}
                    <button onclick={() => pickModel(key)}>设为默认</button>
                  {/if}
                  {#if runningKey === key}
                    <button class="danger" disabled={stopping} onclick={stopModel}>卸载</button>
                  {:else}
                    <button class="primary" disabled={starting || (!!runningKey && runningKey !== key)} onclick={() => startModel(key)}>
                      {runningKey && runningKey !== key ? '先卸载当前模型' : (starting ? '启动中…' : '启动')}
                    </button>
                  {/if}
                </div>
              {:else}
                <button disabled>暂未下载权重</button>
              {/if}
            </div>
          {/each}
        </div>
      </div>

      <div class="card" style="margin-top:16px">
        <div class="row" style="justify-content:space-between">
          <h3 style="margin:0">自动本地备份</h3>
          <div class="row">
            <button disabled={busy} onclick={runBackup}>{busy ? '备份中…' : '立即备份'}</button>
            <button onclick={() => downloadSql('')} title="导出当前库为 schema.sql + tables/*.sql 的 zip">导出 SQL 包</button>
            <button disabled={importing} onclick={() => fileInput?.click()}>{importing ? '导入中…' : '导入 SQL 包'}</button>
            <input type="file" accept=".zip" bind:this={fileInput} onchange={onPickSql} style="display:none" />
          </div>
        </div>
        <p class="muted">「导出 SQL 包」可把整库导成 SQL 文件（schema.sql + tables/*.sql + all.sql）；在新环境「导入 SQL 包」，或首次启动容器时用环境变量 <code>ZHUJUAN_IMPORT_SQL</code> 自动读入。</p>
        <p class="muted">备份目录：{backupDir}</p>
        <div class="row" style="margin:10px 0">
          <label class="row"><input type="checkbox" bind:checked={settings.backup.enabled} style="width:auto" /> 启用自动备份</label>
          <span class="muted">保存后延迟</span>
          <input type="number" style="width:80px" bind:value={settings.backup.on_save_delay_seconds} /> <span class="muted">秒</span>
          <span class="muted">保留 最近</span><input type="number" style="width:64px" bind:value={settings.backup.keep_recent} />
          <span class="muted">日</span><input type="number" style="width:64px" bind:value={settings.backup.keep_daily} />
          <span class="muted">周</span><input type="number" style="width:64px" bind:value={settings.backup.keep_weekly} />
        </div>
        <div class="row" style="margin-bottom:10px">
          <input placeholder="自定义备份目录（留空用默认 data/backups，可填另一块盘）" bind:value={settings.backup.dir} style="flex:1" />
          <button onclick={saveBackupSettings}>保存设置</button>
        </div>

        <h3>已有备份</h3>
        {#if !backups.length}
          <div class="empty">还没有备份</div>
        {:else}
          {#each backups as b}
            <div class="item" style="cursor:default">
              <div>
                <b>{b.name}</b>
                <div class="muted">{b.created_at.slice(0, 19).replace('T', ' ')} · {b.reason} · {fmtBytes(b.bytes)}</div>
              </div>
              <div class="row">
                <button onclick={() => downloadSql(b.name)}>下载 SQL</button>
                <button onclick={() => restore(b.name)}>恢复</button>
              </div>
            </div>
          {/each}
        {/if}
      </div>
    {/if}
  </div>
</div>
