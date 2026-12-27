<script lang="ts">
  import { onMount } from 'svelte'
  import { api, type Settings, type BackupItem } from '../lib/api'
  import { toast } from '../lib/store.svelte'

  let settings = $state<Settings | null>(null)
  let backups = $state<BackupItem[]>([])
  let backupDir = $state('')
  let busy = $state(false)

  onMount(load)

  async function load() {
    const [s, b] = await Promise.all([
      api.get<Settings>('/settings'),
      api.get<{ items: BackupItem[]; dir: string }>('/backup/list'),
    ])
    settings = s
    backups = b.items
    backupDir = b.dir
  }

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
        <h3 style="margin-top:0">文本模型（本地 / 云端接口，P2 接入）</h3>
        <p class="muted">现在只是选好“默认档位”，模型调用在第二阶段接入。可随时切换。</p>
        <div class="grid">
          {#each Object.entries(settings.models.profiles) as [key, p]}
            <div class="card" style="box-shadow:none;border-color:{settings.models.active === key ? 'var(--accent)' : 'var(--line)'}">
              <div class="row" style="justify-content:space-between">
                <b>{p.label}</b>
                {#if settings.models.active === key}<span class="tag" style="border-color:var(--accent);color:var(--accent)">当前</span>{/if}
              </div>
              <div class="muted" style="margin:8px 0;line-height:1.7">
                引擎：{p.engine}<br />
                位置：{p.path}<br />
                {#if p.context}上下文：{p.context.toLocaleString()} tokens<br />{/if}
                {#if p.note}{p.note}{/if}
              </div>
              {#if settings.models.active !== key}
                <button onclick={() => pickModel(key)}>设为默认</button>
              {/if}
            </div>
          {/each}
        </div>
      </div>

      <div class="card" style="margin-top:16px">
        <div class="row" style="justify-content:space-between">
          <h3 style="margin:0">自动本地备份</h3>
          <button class="primary" disabled={busy} onclick={runBackup}>{busy ? '备份中…' : '立即备份'}</button>
        </div>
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
              <button onclick={() => restore(b.name)}>恢复</button>
            </div>
          {/each}
        {/if}
      </div>
    {/if}
  </div>
</div>
