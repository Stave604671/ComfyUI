<script lang="ts">
  import { onMount, onDestroy, tick } from 'svelte'
  import { api, type Chapter, type Volume, type OutlineNode, type Project } from '../lib/api'
  import { app, toast, loadProjects } from '../lib/store.svelte'

  let volumes = $state<Volume[]>([])
  let chapters = $state<Chapter[]>([])
  let outline = $state<OutlineNode[]>([])
  let current = $state<Chapter | null>(null)
  let draftTitle = $state('')
  let draftContent = $state('')
  let dirty = $state(false)
  let saving = $state(false)
  let lastSaved = $state('')
  let searchQ = $state('')
  let searchHits = $state<{ id: number; title: string; snippet: string }[]>([])
  let sidebarTab = $state<'chapters' | 'outline'>('chapters')
  let showVersions = $state(false)
  let versions = $state<{ id: number; title: string; word_count: number; created_at: string }[]>([])
  let newProjectTitle = $state('')
  let showProjects = $state(false)

  let saveTimer: ReturnType<typeof setTimeout> | null = null
  let searchTimer: ReturnType<typeof setTimeout> | null = null

  const wc = $derived(draftContent.replace(/\s/g, '').length)
  const pid = $derived(app.projectId)

  onMount(async () => {
    await refresh()
    window.addEventListener('keydown', onKey)
  })
  onDestroy(() => {
    window.removeEventListener('keydown', onKey)
    if (saveTimer) clearTimeout(saveTimer)
    if (dirty) saveNow()
  })

  function onKey(e: KeyboardEvent) {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 's') {
      e.preventDefault()
      saveNow()
    }
  }

  $effect(() => {
    // 切换项目时重新加载
    const p = app.projectId
    if (p !== null) refresh()
  })

  async function refresh() {
    if (!app.projectId) { volumes = []; chapters = []; outline = []; current = null; return }
    const p = app.projectId
    const [v, c, o] = await Promise.all([
      api.get<Volume[]>(`/projects/${p}/volumes`),
      api.get<Chapter[]>(`/projects/${p}/chapters`),
      api.get<OutlineNode[]>(`/projects/${p}/outline`),
    ])
    if (app.projectId !== p) return
    volumes = v; chapters = c; outline = o
    if (current && !c.some(x => x.id === current!.id)) current = null
    if (current) {
      const fresh = c.find(x => x.id === current!.id)
      if (fresh && !dirty) current = fresh
    } else if (c.length > 0 && app.chapterId) {
      const target = c.find(x => x.id === app.chapterId)
      if (target) openChapter(target)
    }
  }

  function openChapter(ch: Chapter) {
    if (dirty) saveNow()
    current = ch
    app.chapterId = ch.id
    app.sidebarOpen = false
    draftTitle = ch.title
    draftContent = ch.content
    dirty = false
    lastSaved = ch.updated_at
    showVersions = false
    searchHits = []
  }

  function onEdit() {
    if (!current) return
    dirty = true
    if (saveTimer) clearTimeout(saveTimer)
    saveTimer = setTimeout(saveNow, 4000)
  }

  async function saveNow() {
    if (!current || !dirty) return
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null }
    saving = true
    try {
      const updated = await api.put<Chapter>(`/chapters/${current.id}`, { title: draftTitle.trim() || '未命名章节', content: draftContent })
      current = updated
      const idx = chapters.findIndex(c => c.id === updated.id)
      if (idx >= 0) chapters[idx] = updated
      dirty = false
      lastSaved = updated.updated_at
    } catch (e) {
      toast('保存失败：' + (e as Error).message)
    } finally {
      saving = false
    }
  }

  async function createChapter(volumeId: number | null = null) {
    if (!app.projectId) return
    const ch = await api.post<Chapter>(`/projects/${app.projectId}/chapters`, { title: '新章', volume_id: volumeId })
    chapters = [...chapters, ch]
    openChapter(ch)
    await tick()
  }

  async function removeChapter(ch: Chapter) {
    if (!confirm(`把《${ch.title}》移到回收站？`)) return
    await api.del(`/chapters/${ch.id}`)
    chapters = chapters.filter(c => c.id !== ch.id)
    if (current?.id === ch.id) { current = null; draftTitle = ''; draftContent = ''; dirty = false }
    toast('已移到回收站（备份里仍保留历史）')
  }

  async function createVolume() {
    if (!app.projectId) return
    const v = await api.post<Volume>(`/projects/${app.projectId}/volumes`, { title: '新卷' })
    volumes = [...volumes, v]
  }

  async function renameVolume(v: Volume) {
    const title = prompt('卷名', v.title)
    if (title === null) return
    const u = await api.put<Volume>(`/volumes/${v.id}`, { title })
    volumes = volumes.map(x => x.id === u.id ? u : x)
  }

  async function removeVolume(v: Volume) {
    if (!confirm(`删除卷「${v.title}」？卷内章节会保留。`)) return
    await api.del(`/volumes/${v.id}`)
    volumes = volumes.filter(x => x.id !== v.id)
    chapters = chapters.map(c => c.volume_id === v.id ? { ...c, volume_id: null } : c)
  }

  function doSearch() {
    if (searchTimer) clearTimeout(searchTimer)
    searchTimer = setTimeout(async () => {
      if (!searchQ.trim() || !app.projectId) { searchHits = []; return }
      try {
        searchHits = await api.get(`/projects/${app.projectId}/search?q=${encodeURIComponent(searchQ.trim())}`)
      } catch { searchHits = [] }
    }, 300)
  }

  async function openVersions() {
    if (!current) return
    if (dirty) await saveNow()
    versions = await api.get(`/chapters/${current.id}/versions`)
    showVersions = true
  }

  async function rollback(vid: number) {
    if (!current) return
    if (!confirm('用这个历史版本覆盖当前正文？当前内容会先存入历史。')) return
    const updated = await api.post<Chapter>(`/chapters/${current.id}/rollback/${vid}`)
    current = updated
    draftTitle = updated.title
    draftContent = updated.content
    dirty = false
    await openVersions()
    toast('已回滚')
  }

  async function createProject() {
    const title = newProjectTitle.trim()
    if (!title) return
    const p = await api.post<Project>('/projects', { title })
    newProjectTitle = ''
    await loadProjects()
    app.projectId = p.id
    showProjects = false
  }

  async function deleteProject(p: Project) {
    if (!confirm(`删除作品《${p.title}》及全部章节？`)) return
    await api.del(`/projects/${p.id}`)
    app.projectId = null
    await loadProjects()
    await refresh()
  }

  async function addOutlineNode(parentId: number | null = null) {
    if (!app.projectId) return
    const node = await api.post<OutlineNode>(`/projects/${app.projectId}/outline`, { title: '新节点', parent_id: parentId })
    outline = [...outline, node]
  }

  async function saveOutlineNode(node: OutlineNode, patch: Partial<OutlineNode>) {
    const updated = await api.put<OutlineNode>(`/outline/${node.id}`, patch)
    outline = outline.map(n => n.id === updated.id ? updated : n)
  }

  async function removeOutlineNode(node: OutlineNode) {
    if (!confirm('删除这个大纲节点？')) return
    await api.del(`/outline/${node.id}`)
    outline = outline.filter(n => n.id !== node.id)
  }

  let outlineNodes = $derived([...outline].sort((a, b) => a.order - b.order))
</script>

{#if !app.projects.length}
  <div class="view">
    <div class="card" style="max-width:520px;margin:60px auto">
      <h2>开始一部新作品</h2>
      <p class="muted">文字只保存在本机 data 目录，系统会自动做本地备份。</p>
      <div class="row" style="margin-top:14px">
        <input placeholder="书名，例如：烛龙纪" bind:value={newProjectTitle} onkeydown={(e) => e.key === 'Enter' && createProject()} />
        <button class="primary" onclick={createProject}>创建</button>
      </div>
    </div>
  </div>
{:else}
  <aside class="sidebar" class:open={app.sidebarOpen}>
    <div class="head">
      <button class="ghost" class:active={sidebarTab === 'chapters'} onclick={() => (sidebarTab = 'chapters')}>章节</button>
      <button class="ghost" class:active={sidebarTab === 'outline'} onclick={() => (sidebarTab = 'outline')}>大纲</button>
      <div style="flex:1"></div>
      <button class="ghost" title="作品管理" onclick={() => (showProjects = !showProjects)}>作品</button>
    </div>

    {#if showProjects}
      <div class="list">
        <div class="row" style="margin-bottom:6px">
          <input placeholder="新书名" bind:value={newProjectTitle} onkeydown={(e) => e.key === 'Enter' && createProject()} />
          <button onclick={createProject}>新建</button>
        </div>
        {#each app.projects as p}
          <div class="item" class:active={p.id === app.projectId} onclick={() => { app.projectId = p.id; app.chapterId = null; current = null; showProjects = false }}>
            <span class="title">{p.title}</span>
            <span class="meta">{p.chapter_count ?? 0} 章</span>
            <button class="ghost danger" title="删除" onclick={(e) => { e.stopPropagation(); deleteProject(p) }}>×</button>
          </div>
        {/each}
      </div>
    {:else if sidebarTab === 'chapters'}
      <div style="padding:8px 12px 0">
        <input placeholder="搜索正文 / 标题…" bind:value={searchQ} oninput={doSearch} />
      </div>
      {#if searchHits.length}
        <div class="list" style="flex:none;max-height:180px;border-bottom:1px solid var(--line)">
          {#each searchHits as hit}
            <div class="item" onclick={() => { const c = chapters.find(x => x.id === hit.id); if (c) openChapter(c); searchQ = ''; searchHits = [] }}>
              <div>
                <div class="title">{hit.title}</div>
                <div class="muted">{hit.snippet}</div>
              </div>
            </div>
          {/each}
        </div>
      {/if}
      <div class="list">
        {#each volumes as v}
          <div class="muted" style="display:flex;justify-content:space-between;align-items:center;padding:6px 4px 2px">
            <span style="font-weight:600">卷 · {v.title}</span>
            <span>
              <button class="ghost" title="改名" onclick={() => renameVolume(v)}>✎</button>
              <button class="ghost" title="新建章节" onclick={() => createChapter(v.id)}>＋</button>
              <button class="ghost danger" title="删卷" onclick={() => removeVolume(v)}>×</button>
            </span>
          </div>
          {#each chapters.filter(c => c.volume_id === v.id) as ch}
            <div class="item" class:active={current?.id === ch.id} onclick={() => openChapter(ch)}>
              <span class="title">{ch.title}</span>
              <span class="meta">
                {ch.content.replace(/\s/g, '').length} 字
                <button class="ghost danger" title="移入回收站" onclick={(e) => { e.stopPropagation(); removeChapter(ch) }}>×</button>
              </span>
            </div>
          {/each}
        {/each}
        {#if chapters.some(c => c.volume_id === null)}
          <div class="muted" style="padding:6px 4px 2px;font-weight:600">未分卷</div>
          {#each chapters.filter(c => c.volume_id === null) as ch}
            <div class="item" class:active={current?.id === ch.id} onclick={() => openChapter(ch)}>
              <span class="title">{ch.title}</span>
              <span class="meta">
                {ch.content.replace(/\s/g, '').length} 字
                <button class="ghost danger" title="移入回收站" onclick={(e) => { e.stopPropagation(); removeChapter(ch) }}>×</button>
              </span>
            </div>
          {/each}
        {/if}
      </div>
      <div class="foot">
        <button onclick={createVolume}>＋ 新卷</button>
        <button class="primary" style="flex:1" onclick={() => createChapter(null)}>＋ 新章节</button>
      </div>
    {:else}
      <div class="list">
        {#each outlineNodes as node}
          <div class="card" style="padding:10px;box-shadow:none">
            <input value={node.title} placeholder="节点标题"
              onblur={(e) => { const v = e.currentTarget.value.trim(); if (v && v !== node.title) saveOutlineNode(node, { title: v }) }} />
            <textarea rows="2" style="margin-top:6px" placeholder="大纲说明" value={node.content}
              onblur={(e) => { if (e.currentTarget.value !== node.content) saveOutlineNode(node, { content: e.currentTarget.value }) }}></textarea>
            <div class="row" style="margin-top:6px;justify-content:space-between">
              <span class="tag">{node.kind}</span>
              <button class="ghost danger" onclick={() => removeOutlineNode(node)}>删除</button>
            </div>
          </div>
        {/each}
        {#if !outlineNodes.length}
          <div class="empty">还没有大纲节点</div>
        {/if}
      </div>
      <div class="foot">
        <button class="primary" style="flex:1" onclick={() => addOutlineNode(null)}>＋ 新增大纲节点</button>
      </div>
    {/if}
  </aside>

  <main class="main">
    {#if !current}
      <div class="placeholder">
        {#if chapters.length === 0}
          <div>这部作品还没有章节</div>
          <div style="margin-top:8px"><button class="primary" onclick={() => createChapter(null)}>写第一章</button></div>
        {:else}
          <div>从左侧选一章开始写，或新建章节</div>
        {/if}
      </div>
    {:else}
      <div class="editor-wrap">
        <div class="editor-title">
          <input bind:value={draftTitle} oninput={onEdit} placeholder="章节标题" />
          <button onclick={openVersions}>历史版本</button>
          <button class="primary" disabled={!dirty || saving} onclick={saveNow}>{saving ? '保存中…' : '保存'}</button>
        </div>
        <textarea class="editor-area" bind:value={draftContent} oninput={onEdit}
          placeholder="在这里写正文……&#10;&#10;Markdown 语法可以直接写，会自动保存。"></textarea>
        <div class="statusbar">
          <span><span class="dot" class:saving={dirty || saving}></span>{dirty ? '有未保存修改' : '已保存'}</span>
          <span>{wc} 字</span>
          {#if lastSaved}<span>最近保存：{lastSaved.slice(0, 19).replace('T', ' ')}</span>{/if}
          <span style="margin-left:auto">Ctrl+S 立即保存</span>
        </div>
      </div>

      {#if showVersions}
        <div class="view" style="padding-top:0">
          <div class="card">
            <div class="row" style="justify-content:space-between">
              <h3 style="margin:0">历史版本（最近 50 条）</h3>
              <button onclick={() => (showVersions = false)}>关闭</button>
            </div>
            {#if !versions.length}
              <div class="empty">暂无历史版本，修改正文后会自动留存</div>
            {:else}
              {#each versions as v}
                <div class="item" style="cursor:default">
                  <div>
                    <div>{v.title} <span class="tag">{v.word_count} 字</span></div>
                    <div class="muted">{v.created_at.slice(0, 19).replace('T', ' ')}</div>
                  </div>
                  <button onclick={() => rollback(v.id)}>回滚到此版</button>
                </div>
              {/each}
            {/if}
          </div>
        </div>
      {/if}
    {/if}
  </main>
{/if}
