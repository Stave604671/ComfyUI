<script lang="ts">
  import { api, type Entity, type Relation, type EventItem } from '../lib/api'
  import { app, toast } from '../lib/store.svelte'

  let entities = $state<Entity[]>([])
  let relations = $state<Relation[]>([])
  let events = $state<EventItem[]>([])
  let activeKind = $state<'character' | 'place' | 'item' | 'faction'>('character')
  let editing = $state<Entity | null>(null)
  let form = $state({ name: '', kind: 'character', appearance: '', personality: '', speech: '', goal: '', fear: '', secret: '', bottom: '' })
  let relFrom = $state(0)
  let relTo = $state(0)
  let relKind = $state('关系')
  let evTitle = $state('')
  let evDay = $state<number | null>(null)
  let evContent = $state('')

  const kinds = [
    { key: 'character', label: '人物' },
    { key: 'place', label: '地点' },
    { key: 'item', label: '道具' },
    { key: 'faction', label: '势力' },
  ] as const

  $effect(() => {
    if (app.projectId !== null) load()
  })

  async function load() {
    const p = app.projectId!
    const [e, r, ev] = await Promise.all([
      api.get<Entity[]>(`/projects/${p}/entities`),
      api.get<Relation[]>(`/projects/${p}/relations`),
      api.get<EventItem[]>(`/projects/${p}/events`),
    ])
    entities = e; relations = r; events = ev
    if (!relFrom && e.length) relFrom = e[0].id
    if (!relTo && e.length > 1) relTo = e[1].id
  }

  function nameOf(id: number) { return entities.find(e => e.id === id)?.name ?? `#${id}` }

  function startNew() {
    editing = null
    form = { name: '', kind: activeKind, appearance: '', personality: '', speech: '', goal: '', fear: '', secret: '', bottom: '' }
  }

  function edit(e: Entity) {
    editing = e
    const c = e.card || {}
    form = {
      name: e.name, kind: e.kind,
      appearance: c.appearance ?? '', personality: c.personality ?? '', speech: c.speech ?? '',
      goal: c.goal ?? '', fear: c.fear ?? '', secret: c.secret ?? '', bottom: c.bottom ?? '',
    }
  }

  async function save() {
    if (!form.name.trim() || !app.projectId) { toast('先填名字'); return }
    const card = {
      appearance: form.appearance, personality: form.personality, speech: form.speech,
      goal: form.goal, fear: form.fear, secret: form.secret, bottom: form.bottom,
    }
    if (editing) {
      const u = await api.put<Entity>(`/entities/${editing.id}`, { name: form.name.trim(), kind: form.kind, card })
      entities = entities.map(x => x.id === u.id ? u : x)
    } else {
      const c = await api.post<Entity>(`/projects/${app.projectId}/entities`, { name: form.name.trim(), kind: form.kind, card })
      entities = [...entities, c]
    }
    editing = null
    form = { ...form, name: '' }
    toast('已保存')
  }

  async function remove(e: Entity) {
    if (!confirm(`删除「${e.name}」及它的关系？`)) return
    await api.del(`/entities/${e.id}`)
    entities = entities.filter(x => x.id !== e.id)
    relations = relations.filter(r => r.from_id !== e.id && r.to_id !== e.id)
  }

  async function addRel() {
    if (!app.projectId || !relFrom || !relTo || relFrom === relTo) { toast('选两个不同角色'); return }
    const r = await api.post<Relation>(`/projects/${app.projectId}/relations`, { from_id: relFrom, to_id: relTo, kind: relKind, strength: 0 })
    relations = [...relations, r]
  }

  async function removeRel(r: Relation) {
    await api.del(`/relations/${r.id}`)
    relations = relations.filter(x => x.id !== r.id)
  }

  async function addEvent() {
    if (!app.projectId || !evTitle.trim()) return
    const e = await api.post<EventItem>(`/projects/${app.projectId}/events`, { title: evTitle.trim(), day: evDay, content: evContent })
    events = [...events, e]
    evTitle = ''; evDay = null; evContent = ''
  }

  async function removeEvent(e: EventItem) {
    await api.del(`/events/${e.id}`)
    events = events.filter(x => x.id !== e.id)
  }

  function relEndpoint(r: Relation): [number, number] {
    // 简单圆布局
    const list = entities
    const i = list.findIndex(e => e.id === r.from_id)
    const j = list.findIndex(e => e.id === r.to_id)
    if (i < 0 || j < 0) return [0, 0]
    const c = 260, R = 170
    const a = (Math.PI * 2 * i) / list.length - Math.PI / 2
    const b = (Math.PI * 2 * j) / list.length - Math.PI / 2
    return [c + R * Math.cos(a), c + R * Math.sin(a), c + R * Math.cos(b), c + R * Math.sin(b)] as unknown as [number, number]
  }
  function nodePos(i: number) {
    const n = Math.max(entities.length, 1)
    const a = (Math.PI * 2 * i) / n - Math.PI / 2
    return [260 + 170 * Math.cos(a), 260 + 170 * Math.sin(a)]
  }
</script>

<div class="sidebar">
  <div class="head">设定卡</div>
  <div class="list">
    <div class="tabs" style="margin-bottom:6px">
      {#each kinds as k}
        <button class:active={activeKind === k.key} onclick={() => { activeKind = k.key; startNew() }}>{k.label}</button>
      {/each}
    </div>
    {#each entities.filter(e => e.kind === activeKind) as e}
      <div class="item" class:active={editing?.id === e.id} onclick={() => edit(e)}>
        <span class="title">{e.name}</span>
        <button class="ghost danger" onclick={(ev) => { ev.stopPropagation(); remove(e) }}>×</button>
      </div>
    {/each}
    {#if !entities.filter(e => e.kind === activeKind).length}
      <div class="empty">还没有{kinds.find(k => k.key === activeKind)?.label}</div>
    {/if}
  </div>
  <div class="foot">
    <button class="primary" style="flex:1" onclick={startNew}>＋ 新{kinds.find(k => k.key === activeKind)?.label}</button>
  </div>
</div>

<main class="main">
  <div class="view">
    <div class="grid" style="grid-template-columns: minmax(300px, 420px) 1fr; align-items:start">
      <div class="card">
        <h3 style="margin-top:0">{editing ? `编辑：${editing.name}` : `新建${kinds.find(k => k.key === activeKind)?.label}`}</h3>
        <div class="kv">
          <label>名字</label><input bind:value={form.name} placeholder="姓名 / 名称" />
          {#if form.kind === 'character'}
            <label>外貌</label><textarea rows="2" bind:value={form.appearance}></textarea>
            <label>性格</label><textarea rows="2" bind:value={form.personality}></textarea>
            <label>说话方式</label><textarea rows="2" bind:value={form.speech}></textarea>
            <label>目标</label><input bind:value={form.goal} />
            <label>恐惧</label><input bind:value={form.fear} />
            <label>秘密</label><input bind:value={form.secret} />
            <label>底线</label><input bind:value={form.bottom} />
          {:else}
            <label>描述</label><textarea rows="5" bind:value={form.personality}></textarea>
          {/if}
        </div>
        <div class="row" style="margin-top:12px">
          <button class="primary" onclick={save}>保存</button>
          {#if editing}<button onclick={() => (editing = null)}>取消</button>{/if}
        </div>
      </div>

      <div class="card">
        <h3 style="margin-top:0">人物关系图</h3>
        <svg viewBox="0 0 520 520" style="width:100%;max-height:420px;background:var(--panel-2);border-radius:8px">
          {#each relations as r}
            {@const p = relEndpoint(r)}
            <line x1={p[0]} y1={p[1]} x2={p[2]} y2={p[3]} stroke="var(--line)" stroke-width="1.5" />
            <text x={(p[0] + p[2]) / 2} y={(p[1] + p[3]) / 2 - 4} text-anchor="middle" font-size="10" fill="var(--ink-2)">{r.kind}</text>
          {/each}
          {#each entities as e, i}
            {@const pt = nodePos(i)}
            <circle cx={pt[0]} cy={pt[1]} r={e.kind === 'character' ? 16 : 11} fill={e.kind === 'character' ? 'var(--accent)' : 'var(--ink-2)'} opacity="0.85" />
            <text x={pt[0]} y={pt[1] + 28} text-anchor="middle" font-size="12" fill="var(--ink)">{e.name}</text>
          {/each}
        </svg>
        <div class="row" style="margin-top:10px">
          <select bind:value={relFrom} style="flex:1">
            {#each entities as e}<option value={e.id}>{e.name}</option>{/each}
          </select>
          <input bind:value={relKind} style="width:90px" placeholder="关系" />
          <select bind:value={relTo} style="flex:1">
            {#each entities as e}<option value={e.id}>{e.name}</option>{/each}
          </select>
          <button onclick={addRel}>加关系</button>
        </div>
        <div style="margin-top:8px">
          {#each relations as r}
            <div class="item" style="cursor:default;padding:4px 8px">
              <span>{nameOf(r.from_id)} → <b>{r.kind}</b> → {nameOf(r.to_id)}</span>
              <button class="ghost danger" onclick={() => removeRel(r)}>×</button>
            </div>
          {/each}
        </div>
      </div>
    </div>

    <div class="card" style="margin-top:16px">
      <h3 style="margin-top:0">事件时间线</h3>
      <div class="row" style="margin-bottom:10px">
        <input placeholder="事件标题" bind:value={evTitle} style="flex:1" />
        <input type="number" placeholder="第几天" bind:value={evDay} style="width:100px" />
        <input placeholder="事件内容（可选）" bind:value={evContent} style="flex:1" />
        <button onclick={addEvent}>添加</button>
      </div>
      {#each events as e}
        <div class="item" style="cursor:default">
          <div>
            <span class="tag" style="margin-right:6px">{e.day !== null ? `第 ${e.day} 天` : '未定时间'}</span>
            <b>{e.title}</b> <span class="muted">{e.content}</span>
          </div>
          <button class="ghost danger" onclick={() => removeEvent(e)}>×</button>
        </div>
      {/each}
      {#if !events.length}<div class="empty">还没有事件</div>{/if}
    </div>
  </div>
</main>
