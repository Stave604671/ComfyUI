<script lang="ts">
  import { onMount, onDestroy } from 'svelte'
  import {
    api, type QuickRun, type QuickRunDetail, type QuickEntity, type QuickRelation,
    type QuickJobRow, type QuickProgress, type QuickRef, type QuickChapter, type QuickShot,
    type FilmConfig,
  } from '../lib/api'
  import { app, loadProjects, toast } from '../lib/store.svelte'

  const ASPECTS = ['16:9', '9:16', '1:1', '4:3', '3:4', '21:9']
  const REF_LABELS = [
    { key: 'face', label: '脸部' },
    { key: 'front', label: '正面全身' },
    { key: 'side', label: '侧面' },
    { key: 'back', label: '背面' },
    { key: 'other', label: '其他' },
  ] as const
  function refLabel(key?: string) {
    return REF_LABELS.find(l => l.key === key)?.label || '其他'
  }
  const KINDS = [
    { key: 'character', label: '人物' },
    { key: 'place', label: '地点' },
    { key: 'item', label: '道具' },
    { key: 'faction', label: '势力' },
  ] as const
  const CHAR_FIELDS: { key: keyof QuickEntity['card']; label: string; rows: number }[] = [
    { key: 'appearance', label: '外貌', rows: 2 },
    { key: 'personality', label: '性格', rows: 2 },
    { key: 'speech', label: '说话方式', rows: 1 },
    { key: 'goal', label: '目标', rows: 1 },
    { key: 'fear', label: '恐惧', rows: 1 },
    { key: 'secret', label: '秘密', rows: 1 },
    { key: 'bottom', label: '底线', rows: 1 },
  ]
  const JOB_STATUS_LABEL: Record<string, string> = {
    waiting: '等待', queued: '排队', running: '生成中', cancelling: '取消中',
    succeeded: '完成', failed: '失败', cancelled: '已取消', interrupted: '已中断',
  }

  let story = $state('')
  let titleInput = $state('')
  let shotCount = $state(3)
  let mode = $state<'quick' | 'film'>('quick')
  let filmTarget = $state(1800)
  let filmCfg = $state<FilmConfig | null>(null)
  let planBusy = $state(false)
  let planError = $state('')

  let runs = $state<QuickRun[]>([])
  let current = $state<QuickRunDetail | null>(null)
  let dirty = $state(false)
  let savingEdits = $state(false)
  let savingProject = $state(false)
  let videoBusy = $state(false)
  let refBusy = $state<string | null>(null)
  let uploadLabels = $state<Record<string, string>>({})
  let pollTimer: ReturnType<typeof setTimeout> | null = null
  let pollTarget: string | null = null

  onMount(() => { loadRuns(); loadFilmConfig() })
  onDestroy(() => { if (pollTimer) clearTimeout(pollTimer) })

  async function loadFilmConfig() {
    try {
      const cfg = await api.get<FilmConfig>('/quick/film/config')
      filmCfg = cfg
      filmTarget = cfg.default_seconds
    } catch { /* ignore */ }
  }

  const isFilm = $derived(current?.kind === 'film')
  const planningFilm = $derived(isFilm && (current?.status === 'planning' || (current?.running === true && current?.progress?.stage === 'planning')))
  const chapters = $derived.by(() => {
    if (!isFilm || !current) return [] as QuickChapter[]
    const chs = current.plan?.chapters || []
    return chs.length ? chs : [{ index: 1, title: '第1章', summary: '', shots_planned: true }]
  })
  const filmShotsByChapter = $derived.by(() => {
    const map: Record<number, QuickShot[]> = {}
    for (const s of current?.shots || []) {
      const ch = s.chapter || 1
      if (!map[ch]) map[ch] = []
      map[ch].push(s)
    }
    return map
  })
  const filmTotalSeconds = $derived((current?.shots || []).reduce((acc, s) => acc + (Number(s.seconds) || 0), 0))
  const filmDoneShots = $derived((current?.shots || []).filter(s => s.status === 'succeeded' && s.library_id).length)
  const filmUnplanned = $derived(chapters.filter(c => !c.shots_planned && !(filmShotsByChapter[c.index]?.length)).map(c => c.title || `第${c.index}章`))
  const filmCanStart = $derived(isFilm && !current?.running && !planningFilm && missingChars.length === 0 && !refRunning && filmUnplanned.length === 0 && (current?.shots.length || 0) > 0)
  const activeChapter = $derived.by(() => {
    const msg = current?.progress?.message || ''
    const m = msg.match(/第\s*(\d+)\s*章/)
    if (m) return Number(m[1])
    return null
  })

  function chapterOf(shot: QuickShot): QuickChapter | undefined {
    return chapters.find(c => c.index === (shot.chapter || 1))
  }

  const missingChars = $derived.by(() => {
    const list = current?.plan?.entities || []
    return list
      .filter(e => e.kind === 'character' && !(e.refs || []).some(r => r.confirmed))
      .map(e => e.name)
  })
  const refRunning = $derived.by(() =>
    (current?.plan?.entities || []).some(e => e.ref_status?.state === 'running'))
  function busyRef(ent: QuickEntity) { return refBusy === ent.name }
  function hasRunningRef(r: QuickRunDetail) {
    return (r.plan?.entities || []).some(e => e.ref_status?.state === 'running')
  }

  function stopPoll() {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null }
    pollTarget = null
  }

  async function loadRuns() {
    try {
      const r = await api.get<{ items: QuickRun[] }>('/quick')
      runs = r.items
    } catch { /* ignore */ }
  }

  async function plan() {
    if (planBusy) return
    if (!story.trim()) { toast('先写点故事'); return }
    planBusy = true
    planError = ''
    stopPoll()
    try {
      if (mode === 'film') {
        const r = await api.post<QuickRunDetail>('/quick/plan', {
          story: story.trim(), title: titleInput.trim(), target_seconds: filmTarget, mode: 'film',
        })
        current = r
        dirty = false
        await loadRuns()
        schedulePoll(r.id, 1500)
        toast(`长片大纲与分镜规划中（目标约 ${Math.round(filmTarget / 60)} 分钟，共 ${r.plan.chapters?.length || 0} 章）`)
      } else {
        const r = await api.post<QuickRunDetail>('/quick/plan', {
          story: story.trim(), title: titleInput.trim(), shots: shotCount,
        })
        current = r
        dirty = false
        await loadRuns()
        toast('图谱与分镜已生成')
      }
    } catch (e) {
      planError = (e as Error).message
      toast('生成失败：' + planError)
    } finally {
      planBusy = false
    }
  }

  async function continuePlan() {
    if (!current || planBusy) return
    planBusy = true
    try {
      if (dirty) await saveEdits(true)
      const r = await api.post<QuickRunDetail>(`/quick/${current.id}/plan/continue`, {})
      current = r
      dirty = false
      await loadRuns()
      schedulePoll(r.id, 1200)
      toast('继续规划未完成章节的分镜')
    } catch (e) {
      toast('继续规划失败：' + (e as Error).message)
    } finally {
      planBusy = false
    }
  }

  async function selectRun(id: string) {
    if (current?.id === id && !dirty) return
    if (dirty && !confirm('当前修改还没保存，切换会丢掉，继续？')) return
    stopPoll()
    try {
      const r = await api.get<QuickRunDetail>(`/quick/${id}`)
      current = r
      dirty = false
      story = r.story || story
      planError = ''
      if (r.status === 'generating' || r.status === 'planning' || hasRunningRef(r)) schedulePoll(r.id)
    } catch (e) {
      toast('加载失败：' + (e as Error).message)
    }
  }

  async function removeRun(r: QuickRun, ev: MouseEvent) {
    ev.stopPropagation()
    if (!confirm(`删除快速生成记录「${r.title || r.id}」？`)) return
    try {
      await api.del(`/quick/${r.id}`)
      if (current?.id === r.id) { stopPoll(); current = null; dirty = false }
      await loadRuns()
      toast('已删除')
    } catch (e) { toast('删除失败：' + (e as Error).message) }
  }

  // ---------- 编辑 ----------
  function addEntity() {
    if (!current || current.running) return
    current.plan.entities = [...current.plan.entities, {
      name: '新实体', kind: 'character',
      card: { appearance: '', personality: '', speech: '', goal: '', fear: '', secret: '', bottom: '' },
    }]
    dirty = true
  }

  function removeEntity(idx: number) {
    if (!current || current.running) return
    const ent = current.plan.entities[idx]
    current.plan.entities = current.plan.entities.filter((_, i) => i !== idx)
    current.plan.relations = current.plan.relations.filter(r => r.from !== ent.name && r.to !== ent.name)
    dirty = true
  }

  function renameEntity(ent: QuickEntity, oldName: string) {
    const name = ent.name.trim()
    if (!name || name === oldName) return
    for (const r of current?.plan.relations || []) {
      if (r.from === oldName) r.from = name
      if (r.to === oldName) r.to = name
    }
    dirty = true
  }

  function addRelation() {
    if (!current || current.running) return
    const a = current.plan.entities[0]?.name
    const b = current.plan.entities[1]?.name || a
    if (!a || !b) return
    current.plan.relations = [...current.plan.relations, { from: a, to: b === a ? a : b, kind: '关系', note: '' }]
    dirty = true
  }

  function removeRelation(idx: number) {
    if (!current || current.running) return
    current.plan.relations = current.plan.relations.filter((_, i) => i !== idx)
    dirty = true
  }

  function addShot() {
    if (!current || current.running) return
    if (isFilm) {
      const last = chapters[chapters.length - 1]
      const ch = last ? last.index : 1
      const list = filmShotsByChapter[ch] || []
      const lastShot: QuickShot | undefined = list[list.length - 1]
      const next = list.length ? list.reduce((m, s) => Math.max(m, s.index), 0) + 1 : current.shots.length + 1
      current.shots = [...current.shots, {
        index: next, title: `第${ch}章 镜头${list.length + 1}`, prompt: '',
        seconds: 12, aspect: lastShot?.aspect || current.shots[0]?.aspect || '16:9',
        cast: [], chapter: ch,
      }]
      dirty = true
      return
    }
    if (current.shots.length >= 6) { toast('最多 6 个镜头'); return }
    current.shots = [...current.shots, {
      index: current.shots.length + 1, title: `镜头${current.shots.length + 1}`,
      prompt: '', seconds: 3, aspect: current.shots[0]?.aspect || '16:9', cast: [],
    }]
    dirty = true
  }

  function toggleShotCast(shot: QuickRunDetail['shots'][number], name: string) {
    if (!current || current.running) return
    const list = shot.cast || []
    shot.cast = list.includes(name) ? list.filter(n => n !== name) : [...list, name]
    dirty = true
  }

  function removeShot(idx: number) {
    if (!current || current.running) return
    if (current.shots.length <= 1) { toast('至少保留一个镜头'); return }
    current.shots = current.shots.filter((_, i) => i !== idx).map((s, i) => ({ ...s, index: i + 1 }))
    dirty = true
  }

  function addChapter() {
    if (!current || current.running || !isFilm) return
    const list = current.plan.chapters || []
    const index = list.length + 1
    current.plan.chapters = [...list, {
      index, title: `第${index}章`, summary: '', target_seconds: 120, shots_planned: false, shot_count: 0,
    }]
    dirty = true
  }

  function removeChapter(ci: number) {
    if (!current || current.running || !isFilm) return
    const list = current.plan.chapters || []
    if (list.length <= 1) { toast('至少保留一章'); return }
    if ((filmShotsByChapter[ci] || []).length && !confirm(`第${ci}章还有镜头，删除章节会一起移除这些镜头，继续？`)) return
    current.plan.chapters = list.filter(c => c.index !== ci)
      .map((c, i) => ({ ...c, index: i + 1, title: c.title.replace(/^第\d+章/, `第${i + 1}章`) }))
    const mapping: Record<number, number> = {}
    ;[...list].sort((a, b) => a.index - b.index).forEach((c, i) => { mapping[c.index] = i + 1 })
    current.shots = current.shots
      .filter(s => (s.chapter || 1) !== ci)
      .map((s, i) => {
        const oldCh = s.chapter || 1
        return { ...s, index: i + 1, chapter: oldCh > ci ? oldCh - 1 : oldCh }
      })
    dirty = true
  }

  async function saveEdits(quiet = false) {
    if (!current || savingEdits) return
    savingEdits = true
    try {
      const updated = await api.put<QuickRunDetail>(`/quick/${current.id}`, {
        plan: current.plan, shots: current.shots,
      })
      current = { ...updated, running: current.running }
      dirty = false
      if (!quiet) toast('修改已保存')
    } catch (e) {
      if (!quiet) toast('保存失败：' + (e as Error).message)
      throw e
    } finally {
      savingEdits = false
    }
  }

  // ---------- 角色参考图 ----------
  async function ensureSaved() {
    if (!current) return
    if (dirty) await saveEdits(true)
  }

  async function uploadRef(ent: QuickEntity, ev: Event) {
    if (!current) return
    const input = ev.currentTarget as HTMLInputElement
    const file = input.files?.[0]
    input.value = ''
    if (!file) return
    if (refBusy) return
    refBusy = ent.name
    try {
      await ensureSaved()
      const form = new FormData()
      form.append('file', file)
      form.append('entity', ent.name)
      form.append('label', uploadLabels[ent.name] || 'face')
      const r = await api.upload<QuickRunDetail>(`/quick/${current.id}/refs`, form)
      current = r
      dirty = false
      toast(`已上传「${ent.name}」的参考图`)
    } catch (e) {
      toast('上传失败：' + (e as Error).message)
    } finally {
      refBusy = null
    }
  }

  async function generateRefs(ent: QuickEntity) {
    if (!current || refBusy) return
    if (!(ent.visual_prompt || ent.card?.appearance || ent.card?.personality || '').trim()) {
      toast(`先填「${ent.name}」的视觉描述（英文外观描述）`)
      return
    }
    refBusy = ent.name
    try {
      await ensureSaved()
      const r = await api.post<QuickRunDetail>(`/quick/${current.id}/refs/generate`, { entity: ent.name })
      current = r
      dirty = false
      schedulePoll(r.id, 1200)
      toast(`已开始生成「${ent.name}」参考图${ent.kind === 'character' ? '（未装图片模型时走 H3 回退，较慢）' : ''}`)
    } catch (e) {
      toast('生成参考图失败：' + (e as Error).message)
    } finally {
      refBusy = null
    }
  }

  async function cancelRefs(ent: QuickEntity) {
    if (!current) return
    try {
      const r = await api.post<QuickRunDetail>(`/quick/${current.id}/refs/cancel`, { entity: ent.name })
      if (!dirty) current = r
      toast('已请求取消参考图生成')
    } catch (e) {
      toast('取消失败：' + (e as Error).message)
    }
  }

  async function confirmRef(ent: QuickEntity, ref: QuickRef, confirmed: boolean) {
    if (!current || refBusy) return
    refBusy = ent.name
    try {
      await ensureSaved()
      const r = await api.post<QuickRunDetail>(`/quick/${current.id}/refs/confirm`, {
        entity: ent.name, ref_id: ref.id, confirmed,
      })
      current = r
      dirty = false
      toast(confirmed ? `已确认「${ref.name || '参考图'}」` : '已取消确认')
    } catch (e) {
      toast('操作失败：' + (e as Error).message)
    } finally {
      refBusy = null
    }
  }

  async function deleteRef(ent: QuickEntity, ref: QuickRef) {
    if (!current || refBusy) return
    if (!confirm(`删除「${ent.name}」的参考图「${ref.name || ref.id}」？`)) return
    refBusy = ent.name
    try {
      await ensureSaved()
      const q = `entity=${encodeURIComponent(ent.name)}&ref_id=${encodeURIComponent(ref.id)}`
      const r = await api.del<QuickRunDetail>(`/quick/${current.id}/refs?${q}`)
      current = r
      dirty = false
      toast('参考图已删除')
    } catch (e) {
      toast('删除失败：' + (e as Error).message)
    } finally {
      refBusy = null
    }
  }

  // ---------- 视频 ----------
  async function makeVideo() {
    if (!current || videoBusy) return
    if (current.running || current.status === 'generating' || current.status === 'planning') return
    if (missingChars.length) {
      toast('先给这些角色确认参考图：' + missingChars.join('、'))
      return
    }
    if (refRunning) {
      toast('参考图还在生成中，等它结束或先取消')
      return
    }
    if (isFilm && filmUnplanned.length) {
      toast('还有章节没写分镜：' + filmUnplanned.join('、') + '，先点「继续规划」')
      return
    }
    videoBusy = true
    stopPoll()
    try {
      if (dirty) await saveEdits(true)
      const r = await api.post<QuickRunDetail>(`/quick/${current.id}/video`, {})
      current = r
      await loadRuns()
      schedulePoll(r.id)
    } catch (e) {
      toast('提交失败：' + (e as Error).message)
    } finally {
      videoBusy = false
    }
  }

  function applyPolled(r: QuickRunDetail) {
    if (!current || current.id !== r.id) return
    if (!dirty) {
      current = { ...r, running: current.running }
      return
    }
    const serverEnts = r.plan?.entities || []
    for (const ent of current.plan.entities) {
      const s = serverEnts.find(e => e.name === ent.name)
      if (s) {
        ent.refs = s.refs
        ent.ref_status = s.ref_status
        ent.cast_id = s.cast_id
      }
    }
    current.status = r.status
    current.error = r.error
    current.video = r.video
    current.progress = r.progress
    current.log = r.log
    current.running = r.running
    if (r.kind === 'film') {
      const serverChapters = r.plan?.chapters || []
      for (const ch of current.plan.chapters || []) {
        const sc = serverChapters.find(c => c.index === ch.index)
        if (sc) {
          ch.library_id = sc.library_id
          ch.status = sc.status
          ch.shots_planned = sc.shots_planned
          ch.shot_count = sc.shot_count
          ch.error = sc.error
        }
      }
      const serverShots = new Map((r.shots || []).map(s => [s.index, s]))
      for (const s of current.shots) {
        const ss = serverShots.get(s.index)
        if (ss && (ss.job_id || ss.status || ss.library_id)) {
          s.status = ss.status
          s.library_id = ss.library_id
          s.job_id = ss.job_id
          s.error = ss.error
          s.phase = ss.phase
          s.fraction = ss.fraction
        }
      }
    }
  }

  function noteRefTransitions(prev: Map<string, string | undefined>, r: QuickRunDetail) {
    for (const ent of r.plan?.entities || []) {
      const st = ent.ref_status
      if (!st) continue
      const before = prev.get(ent.name)
      if (st.state === 'done' && before === 'running') {
        toast(`「${ent.name}」参考图已生成，请查看并确认`)
      } else if (st.state === 'error' && before === 'running') {
        toast(`「${ent.name}」参考图生成失败：${st.error || '未知错误'}`)
      }
    }
  }

  function schedulePoll(id: string, delay = 1500) {
    if (pollTarget !== id) {
      stopPoll()
      pollTarget = id
    }
    if (pollTimer) clearTimeout(pollTimer)
    pollTimer = setTimeout(async () => {
      pollTimer = null
      try {
        const r = await api.get<QuickRunDetail>(`/quick/${id}`)
        if (current?.id !== id) return
        const prev = new Map((current.plan?.entities || []).map(e => [e.name, e.ref_status?.state]))
        applyPolled(r)
        noteRefTransitions(prev, r)
        const videoGoing = r.status === 'generating'
        const planGoing = r.status === 'planning'
        const refGoing = hasRunningRef(r)
        if (videoGoing || planGoing || refGoing) {
          if (videoGoing || planGoing) loadRuns()
          schedulePoll(id, planGoing ? 2000 : (videoGoing ? 1500 : 2500))
        } else {
          await loadRuns()
          if (r.kind === 'film') {
            if (r.status === 'done') toast('长片已生成')
            else if (r.status === 'planned') toast(r.plan?.plan_error || '长片分镜规划完成，请确认角色参考图后生成视频')
            else if (r.status === 'error') toast('失败：' + (r.error || '未知错误'))
            else if (r.status === 'cancelled') toast('已取消')
          } else {
            if (r.status === 'done') toast('视频已生成')
            else if (r.status === 'error') toast('生成失败：' + (r.error || '未知错误'))
            else if (r.status === 'cancelled') toast('已取消')
          }
        }
      } catch {
        if (current?.id === id) schedulePoll(id, 2500)
      }
    }, delay)
  }

  async function saveProject() {
    if (!current || savingProject) return
    savingProject = true
    try {
      if (dirty) await saveEdits(true)
      const r = await api.post<{ project_id: number; quick: QuickRunDetail; created: boolean }>(`/quick/${current.id}/save`, {})
      current = r.quick
      await loadProjects()
      app.projectId = r.project_id
      await loadRuns()
      toast(r.created ? `已存为作品 #${r.project_id}` : `已关联作品 #${r.project_id}`)
    } catch (e) {
      toast('保存失败：' + (e as Error).message)
    } finally {
      savingProject = false
    }
  }

  function openNovel() {
    if (!current?.project_id) return
    app.projectId = current.project_id
    app.view = 'novel'
  }

  // ---------- 关系图布局 ----------
  const C = 260
  const R = 170
  function nodePos(i: number, n: number): [number, number] {
    const count = Math.max(n, 1)
    const a = (Math.PI * 2 * i) / count - Math.PI / 2
    return [C + R * Math.cos(a), C + R * Math.sin(a)]
  }
  function relPoints(rel: QuickRelation): [number, number, number, number] | null {
    const list = current?.plan.entities || []
    const i = list.findIndex(e => e.name === rel.from)
    const j = list.findIndex(e => e.name === rel.to)
    if (i < 0 || j < 0 || i === j) return null
    const a = nodePos(i, list.length)
    const b = nodePos(j, list.length)
    return [a[0], a[1], b[0], b[1]]
  }

  function kindLabel(kind: string) {
    return KINDS.find(k => k.key === kind)?.label || kind
  }
  function kindColor(kind: string) {
    if (kind === 'character') return 'var(--accent)'
    if (kind === 'place') return 'var(--ok)'
    if (kind === 'item') return 'var(--warn)'
    return 'var(--ink-2)'
  }
  function statusLabel(st: string) {
    return ({ planned: '图谱已生成', planning: '规划中', generating: '生成中', done: '已完成', error: '失败', cancelled: '已取消' } as Record<string, string>)[st] || st
  }
  function shotStateLabel(s: QuickShot) {
    if (s.status === 'succeeded' && s.library_id) return '已成片'
    if (s.status === 'failed') return '失败'
    if (s.status === 'running') return '生成中'
    if (s.status === 'cancelled' || s.status === 'interrupted') return '已中断'
    if (s.status === 'queued' || s.status === 'waiting') return '排队'
    return ''
  }
  function chapterStateLabel(c: QuickChapter) {
    if (c.library_id && typeof c.library_id === 'object' && c.library_id.library_id) return '已合成'
    if (activeChapter === c.index) return '生成中'
    if (c.error) return '失败'
    if (c.shots_planned) return `已规划${c.shot_count ? ' · ' + c.shot_count + ' 镜' : ''}`
    return '未规划'
  }
  function jobLabel(row: QuickJobRow) {
    if (row.kind === 'assemble') return '合成成片'
    return `镜头 ${row.index}${row.title ? ' · ' + row.title : ''}`
  }
  function jobsOf(p?: QuickProgress | null): QuickJobRow[] {
    return p?.jobs || []
  }
  function fmtTime(t?: string) {
    return (t || '').slice(0, 19).replace('T', ' ')
  }
  const logText = $derived(current?.log ? current.log.slice(-3000) : '')
</script>

<div class="main">
  <div class="view">
    <h2>快速生成</h2>
    <p class="muted" style="margin:-6px 0 14px">写一段故事 → 文本模型出实体设定卡、关系图谱与分镜 → 先给角色定参考图 → FreeVideo 出片 → 满意就存为作品继续演化。长片模式会拆章节逐章出片再合成，支持 30 分钟级成片。</p>

    <div class="quick-grid">
      <div class="quick-main">
        <div class="card">
          <div class="row" style="justify-content:space-between;margin-bottom:8px">
            <h3 style="margin:0">故事</h3>
            <div class="row" style="gap:6px">
              <button class:primary={mode === 'quick'} onclick={() => { mode = 'quick' }} disabled={planBusy}>短片</button>
              <button class:primary={mode === 'film'} onclick={() => { mode = 'film' }} disabled={planBusy}>长片（30 分钟级）</button>
            </div>
          </div>
          <textarea rows="6" bind:value={story} placeholder="写下这一场的故事：人物、场景、冲突或想看到的画面……"></textarea>
          <div class="row" style="margin-top:10px">
            <input bind:value={titleInput} placeholder="片名（可选，留空由模型起）" style="flex:1;min-width:180px" />
            {#if mode === 'film'}
              <label class="muted" style="display:inline-flex;align-items:center;gap:4px">目标时长
                <input type="number" min={filmCfg?.min_seconds ?? 60} max={filmCfg?.max_seconds ?? 1800} step="60"
                  bind:value={filmTarget} style="width:86px" disabled={planBusy} title="秒（默认 1800 = 30 分钟）" />
                秒（≈{Math.round((Number(filmTarget) || 0) / 60)} 分钟，上限 {Math.round((filmCfg?.max_seconds ?? 1800) / 60)} 分钟）
              </label>
            {:else}
              <select bind:value={shotCount} style="width:auto" title="分镜数量">
                {#each [1, 2, 3, 4, 5, 6] as n}
                  <option value={n}>{n} 个镜头</option>
                {/each}
              </select>
            {/if}
            <button class="primary" disabled={planBusy} onclick={plan}>
              {planBusy ? (mode === 'film' ? '提交长片规划…' : '文本模型思考中…') : (mode === 'film' ? '规划长片章节与分镜' : '生成图谱与分镜')}
            </button>
          </div>
          {#if planBusy}
            <p class="muted" style="margin:8px 0 0">文本模型没在跑会自动启动（首次约十几秒），请稍候…</p>
          {/if}
          {#if mode === 'film' && filmCfg}
            <p class="muted" style="margin:8px 0 0">长片会按约 {filmCfg.chapter_seconds} 秒/章 拆成 {Math.max(1, Math.round((Number(filmTarget) || 0) / filmCfg.chapter_seconds))} 章：先出实体与章节大纲，再逐章写分镜（后台进行，可断点续写）。规划完仍需给角色确认参考图才能出片。</p>
          {/if}
          {#if planError}
            <p class="muted" style="color:var(--warn);margin:8px 0 0">✗ {planError}</p>
          {/if}
        </div>

        {#if current}
          <div class="card" style="margin-top:14px">
            <div class="row" style="justify-content:space-between">
              <div>
                <h3 style="margin:0">
                  {current.plan?.title || current.title || '未命名短片'}
                  <span class="tag" style="margin-left:6px">{isFilm ? '长片' : '短片'}</span>
                </h3>
                {#if current.plan?.synopsis}<div class="muted">{current.plan.synopsis}</div>{/if}
                {#if isFilm}
                  <div class="muted">
                    {chapters.length} 章 · {current.shots.length} 镜 · 约 {Math.round(filmTotalSeconds / 60)} 分钟（{Math.round(filmTotalSeconds)} 秒）
                    {#if current.plan?.target_seconds} · 目标 {Math.round((current.plan.target_seconds || 0) / 60)} 分钟{/if}
                    {#if current.status === 'generating' || current.running} · 已成片 {filmDoneShots}/{current.shots.length} 镜{/if}
                  </div>
                {/if}
              </div>
              <span class="tag">{statusLabel(current.status)}</span>
            </div>
            {#if current.error}
              <p class="muted" style="color:var(--warn);margin:8px 0 0">✗ {current.error}</p>
            {/if}
            {#if isFilm && current.plan?.plan_error && !current.running}
              <p class="muted" style="color:var(--warn);margin:8px 0 0">⚠ {current.plan.plan_error}</p>
            {/if}
            {#if isFilm && (current.status === 'planning' || (current.running && current.progress?.stage === 'planning'))}
              <div style="margin-top:10px">
                <div class="row" style="justify-content:space-between">
                  <span class="muted">{current.progress?.message || '长片规划中'}</span>
                  <span class="muted">{Math.round((current.progress?.fraction ?? 0) * 100)}%</span>
                </div>
                <div class="progress" style="margin-top:6px"><div class="progress-fill" style="width:{Math.round((current.progress?.fraction ?? 0) * 100)}%"></div></div>
                <p class="muted" style="margin:6px 0 0">后台逐章写分镜，期间可继续浏览；离开后回来点开记录仍能看到进度。</p>
              </div>
            {:else if current.running}
              <p class="muted" style="margin:8px 0 0">{isFilm ? '长片生成中：文本模型已卸载，期间不能改分镜和参考图。' : '视频生成中：文本模型已卸载，期间不能改分镜。'}</p>
            {/if}
          </div>

          <!-- 关系图 + 设定卡 -->
          <div class="quick-two">
            <div class="card">
              <h3 style="margin-top:0">人物关系图</h3>
              <svg viewBox="0 0 520 520" style="width:100%;max-height:400px;background:var(--panel-2);border-radius:8px">
                {#each current.plan.relations as rel}
                  {@const p = relPoints(rel)}
                  {#if p}
                    <line x1={p[0]} y1={p[1]} x2={p[2]} y2={p[3]} stroke="var(--line)" stroke-width="1.5" />
                    <text x={(p[0] + p[2]) / 2} y={(p[1] + p[3]) / 2 - 4} text-anchor="middle" font-size="10" fill="var(--ink-2)">{rel.kind}</text>
                  {/if}
                {/each}
                {#each current.plan.entities as e, i}
                  {@const pt = nodePos(i, current.plan.entities.length)}
                  <circle cx={pt[0]} cy={pt[1]} r={e.kind === 'character' ? 16 : 11} fill={kindColor(e.kind)} opacity="0.85" />
                  <text x={pt[0]} y={pt[1] + 28} text-anchor="middle" font-size="12" fill="var(--ink)">{e.name}</text>
                {/each}
              </svg>
              <div class="row" style="margin-top:8px">
                <span class="muted">{current.plan.entities.length} 个实体 · {current.plan.relations.length} 条关系</span>
                {#if !current.running}<button onclick={addEntity}>＋ 实体</button>{/if}
              </div>
            </div>

            <div class="card">
              <div class="row" style="justify-content:space-between;margin-bottom:6px">
                <h3 style="margin:0">实体设定卡</h3>
                {#if !current.running}
                  <div class="row">
                    <button disabled={savingEdits || !dirty} onclick={() => saveEdits()}>{savingEdits ? '保存中…' : '保存修改'}</button>
                  </div>
                {/if}
              </div>
              <div class="entity-list">
                {#each current.plan.entities as ent, idx (idx)}
                  {@const entLocked = current.running || ent.ref_status?.state === 'running'}
                  <div class="entity-card">
                    <div class="row" style="margin-bottom:6px">
                      <input value={ent.name} oninput={(e) => {
                        const old = ent.name
                        ent.name = e.currentTarget.value
                        renameEntity(ent, old)
                      }} onblur={() => { dirty = true }} placeholder="名字" style="flex:1;min-width:100px" disabled={current.running || ent.ref_status?.state === 'running'} />
                      <select bind:value={ent.kind} style="width:auto" disabled={current.running || ent.ref_status?.state === 'running'} onchange={() => { dirty = true }}>
                        {#each KINDS as k}<option value={k.key}>{k.label}</option>{/each}
                      </select>
                      {#if !current.running && ent.ref_status?.state !== 'running'}<button class="ghost danger" onclick={() => removeEntity(idx)} title="删除实体">×</button>{/if}
                    </div>
                    {#if ent.kind === 'character'}
                      <div class="kv entity-kv">
                        {#each CHAR_FIELDS as f}
                          <label>{f.label}</label>
                          {#if f.rows > 1}
                            <textarea rows={f.rows} value={ent.card[f.key] ?? ''} oninput={(e) => { ent.card[f.key] = e.currentTarget.value; dirty = true }} disabled={current.running}></textarea>
                          {:else}
                            <input value={ent.card[f.key] ?? ''} oninput={(e) => { ent.card[f.key] = e.currentTarget.value; dirty = true }} disabled={current.running} />
                          {/if}
                        {/each}
                      </div>
                    {:else}
                      <div class="kv entity-kv">
                        <label>描述</label>
                        <textarea rows="3" value={ent.card.appearance ?? ent.card.personality ?? ''} oninput={(e) => { ent.card.appearance = e.currentTarget.value; dirty = true }} disabled={current.running} placeholder={`${kindLabel(ent.kind)}的外观 / 氛围描述`}></textarea>
                      </div>
                    {/if}

                    <!-- 角色参考图（方案 A：先定参考图，再出片） -->
                    <div style="margin-top:10px;padding-top:8px;border-top:1px dashed var(--line)">
                      <div class="muted" style="margin-bottom:3px">视觉描述（英文：脸、发型、体型、服装、配色；用于生成参考图和 FreeVideo 人物卡）</div>
                      <textarea rows="2" value={ent.visual_prompt ?? ''} oninput={(e) => { ent.visual_prompt = e.currentTarget.value; dirty = true }} disabled={entLocked} placeholder="English visual description of how this entity looks"></textarea>
                      <div class="row" style="margin-top:6px;gap:6px">
                        <select value={uploadLabels[ent.name] || (ent.kind === 'character' ? 'face' : 'other')}
                          onchange={(e) => { uploadLabels[ent.name] = e.currentTarget.value }} disabled={current.running} style="width:auto" title="上传时的参考图标签">
                          {#each REF_LABELS as l}<option value={l.key}>{l.label}</option>{/each}
                        </select>
                        <label class="muted" style="display:inline-flex;align-items:center;border:1px solid var(--line);border-radius:6px;padding:3px 9px;cursor:pointer;{entLocked ? 'opacity:0.5;pointer-events:none' : ''}">
                          上传参考图
                          <input type="file" accept="image/png,image/jpeg,image/webp" style="display:none"
                            onchange={(e) => uploadRef(ent, e)} disabled={entLocked || !!refBusy} />
                        </label>
                        {#if ent.ref_status?.state === 'running'}
                          <button class="ghost" onclick={() => cancelRefs(ent)}>取消生成</button>
                        {:else}
                          <button onclick={() => generateRefs(ent)} disabled={current.running || !!refBusy || (ent.refs?.length || 0) >= 8}
                            title="用 FreeVideo cast.generate 生成候选参考图；未安装图片模型时自动走 H3 回退（较慢）">
                            生成候选参考图
                          </button>
                        {/if}
                      </div>
                      {#if ent.ref_status?.state === 'running'}
                        <div class="muted" style="margin-top:5px">
                          {ent.ref_status.step || '准备中'}{#if ent.ref_status.fraction != null} · {Math.round(Number(ent.ref_status.fraction) * 100)}%{/if}
                          {#if ent.ref_status.source === 'video'} · 图片模型未安装，走 H3 视频回退（较慢）{/if}
                        </div>
                        <div class="progress" style="margin-top:4px">
                          <div class="progress-fill" style="width:{Math.round((ent.ref_status.fraction ?? 0) * 100)}%"></div>
                        </div>
                      {:else if ent.ref_status?.state === 'error'}
                        <div class="muted" style="color:var(--warn);margin-top:5px">✗ {ent.ref_status.error || '生成失败'}</div>
                      {:else if ent.ref_status?.state === 'done'}
                        <div class="muted" style="color:var(--ok);margin-top:5px">{ent.ref_status.step || '已生成候选参考图'}</div>
                      {/if}
                      {#if (ent.refs?.length || 0) > 0}
                        <div class="row" style="margin-top:8px;gap:8px;align-items:flex-start">
                          {#each ent.refs as ref (ref.id)}
                            <div style="width:96px;border:1px solid {ref.confirmed ? 'var(--ok)' : 'var(--line)'};border-radius:8px;padding:4px;background:var(--panel)">
                              <img src={ref.url || `/api/quick/${current.id}/refs/${ref.id}`} alt={ref.name}
                                style="width:100%;aspect-ratio:1;object-fit:cover;border-radius:5px;display:block" />
                              <div class="muted" style="margin-top:2px;font-size:11px">{refLabel(ref.label)}{ref.source === 'generated' ? ' · 生成' : ''}</div>
                              <div class="row" style="gap:4px;margin-top:3px">
                                <button class="ghost" style="padding:1px 6px;font-size:11px"
                                  onclick={() => confirmRef(ent, ref, !ref.confirmed)} disabled={entLocked || !!refBusy}>
                                  {ref.confirmed ? '已确认 ✓' : '确认'}
                                </button>
                                <button class="ghost danger" style="padding:1px 6px;font-size:11px"
                                  onclick={() => deleteRef(ent, ref)} disabled={entLocked || !!refBusy}>删</button>
                              </div>
                            </div>
                          {/each}
                        </div>
                      {:else}
                        <div class="muted" style="margin-top:5px">
                          {ent.kind === 'character' ? '还没有参考图：人物必须至少确认一张才能生成视频' : '还没有参考图（地点/道具/势力可选）'}
                        </div>
                      {/if}
                    </div>
                  </div>
                {/each}
              </div>

              <div class="row" style="margin-top:10px">
                <h4 style="margin:0;font-size:13px">关系</h4>
                {#if !current.running}<button onclick={addRelation}>＋ 关系</button>{/if}
              </div>
              {#each current.plan.relations as rel, idx (idx)}
                <div class="row rel-row">
                  <select bind:value={rel.from} style="flex:1;min-width:90px" disabled={current.running} onchange={() => { dirty = true }}>
                    {#each current.plan.entities as ent}<option value={ent.name}>{ent.name}</option>{/each}
                  </select>
                  <input bind:value={rel.kind} placeholder="关系" style="width:86px" disabled={current.running} oninput={() => { dirty = true }} />
                  <select bind:value={rel.to} style="flex:1;min-width:90px" disabled={current.running} onchange={() => { dirty = true }}>
                    {#each current.plan.entities as ent}<option value={ent.name}>{ent.name}</option>{/each}
                  </select>
                  {#if !current.running}<button class="ghost danger" onclick={() => removeRelation(idx)}>×</button>{/if}
                </div>
                <input value={rel.note ?? ''} placeholder="关系说明（可选）" oninput={(e) => { rel.note = e.currentTarget.value; dirty = true }} disabled={current.running} style="margin-bottom:6px" />
              {/each}
              {#if !current.plan.relations.length}<div class="muted">还没有关系</div>{/if}
            </div>
          </div>

          <!-- 长片章节 -->
          {#if isFilm}
            <div class="card" style="margin-top:14px">
              <div class="row" style="justify-content:space-between">
                <h3 style="margin:0">章节大纲（{chapters.length}）</h3>
                {#if !current.running && !planningFilm}
                  <div class="row">
                    <button onclick={addChapter}>＋ 章节</button>
                    {#if filmUnplanned.length || current.plan?.plan_error}
                      <button class="primary" disabled={planBusy || planningFilm} onclick={continuePlan}>
                        {planBusy ? '规划中…' : `继续规划未完成章节（${filmUnplanned.length || '补全'}）`}
                      </button>
                    {/if}
                  </div>
                {/if}
              </div>
              <p class="muted" style="margin:6px 0 10px">每章约 1–3 分钟，逐章出片后再合成全片；某章分镜失败或后端重启后，可点「继续规划」只补未完成章节。</p>
              <div class="shot-list">
                {#each chapters as ch (ch.index)}
                  {@const list = filmShotsByChapter[ch.index] || []}
                  <div class="shot-card">
                    <div class="row">
                      <span class="tag">第 {ch.index} 章</span>
                      <input bind:value={ch.title} placeholder="章节标题" style="flex:1;min-width:120px" disabled={current.running || planningFilm} oninput={() => { dirty = true }} />
                      <input type="number" min="60" max="180" step="10" bind:value={ch.target_seconds} style="width:82px" disabled={current.running || planningFilm} oninput={() => { dirty = true }} title="本章目标时长（秒）" />
                      <span class="muted">秒</span>
                      <span class="muted">{chapterStateLabel(ch)} · {list.length} 镜</span>
                      {#if !current.running && !planningFilm}<button class="ghost danger" onclick={() => removeChapter(ch.index)} title="删除章节">×</button>{/if}
                    </div>
                    <textarea rows="2" bind:value={ch.summary} placeholder="本章剧情要点（谁出场、发生什么、结尾落在哪）" style="margin-top:6px" disabled={current.running || planningFilm} oninput={() => { dirty = true }}></textarea>
                    {#if ch.error}<div class="muted" style="color:var(--warn);margin-top:4px">✗ {ch.error}</div>{/if}
                    {#if ch.library_id && typeof ch.library_id === 'object' && ch.library_id.library_id}
                      <div class="muted" style="margin-top:4px">已合成：{ch.library_id.library_id}</div>
                    {/if}
                  </div>
                {/each}
              </div>
            </div>
          {/if}

          <!-- 分镜 -->
          <div class="card" style="margin-top:14px">
            <div class="row" style="justify-content:space-between">
              <h3 style="margin:0">分镜（{current.shots.length}）{isFilm && filmTotalSeconds ? ` · 约 ${Math.round(filmTotalSeconds / 60)} 分钟` : ''}</h3>
              {#if !current.running && !planningFilm}
                <div class="row">
                  <button onclick={addShot} disabled={!isFilm && current.shots.length >= 6}>{isFilm ? '＋ 镜头（加到末章）' : '＋ 镜头'}</button>
                  <button disabled={savingEdits || !dirty} onclick={() => saveEdits()}>{savingEdits ? '保存中…' : '保存修改'}</button>
                </div>
              {/if}
            </div>
            <p class="muted" style="margin:6px 0 10px">
              {#if isFilm}
                每章镜头单独合成再合成全片；镜头可设 4–30 秒。prompt 用英文 H3 提示词（integrated_multimodal_description / overall_soundscape / non_diegetic_music），人物直接用实体名字，系统会替换成 &lt;Subject N&gt; 并绑定参考图。
                {#if current.shots.length}当前已成片 {filmDoneShots}/{current.shots.length} 镜。{/if}
              {:else}
                prompt 用英文写 H3 提示词格式（integrated_multimodal_description / overall_soundscape / non_diegetic_music）；中文也可以，FreeVideo 会理解。
              {/if}
            </p>
            {#if isFilm}
              <div class="shot-list">
                {#each chapters as ch (ch.index)}
                  {#if (filmShotsByChapter[ch.index] || []).length}
                    <div class="row" style="margin-top:4px;gap:6px">
                      <span class="tag">第 {ch.index} 章 · {ch.title}</span>
                      <span class="muted">{chapterStateLabel(ch)}</span>
                    </div>
                    {#each filmShotsByChapter[ch.index] as shot (shot.index)}
                      {@const shotIdx = current.shots.findIndex(x => x.index === shot.index)}
                      <div class="shot-card" style="border-color:{shot.library_id ? 'var(--ok)' : 'var(--line)'}">
                        <div class="row">
                          <span class="tag">镜头 {shot.index}</span>
                          <input bind:value={shot.title} placeholder="镜头标题" style="flex:1;min-width:120px" disabled={current.running} oninput={() => { dirty = true }} />
                          <select bind:value={shot.aspect} style="width:auto" disabled={current.running} onchange={() => { dirty = true }}>
                            {#each ASPECTS as a}<option value={a}>{a}</option>{/each}
                          </select>
                          <input type="number" min="1.625" max="30" step="0.5" bind:value={shot.seconds} style="width:82px" disabled={current.running} oninput={() => { dirty = true }} title="时长（秒）" />
                          <span class="muted">秒</span>
                          {#if shotStateLabel(shot)}<span class="tag" style={shot.status === 'failed' ? 'border-color:var(--warn);color:var(--warn)' : (shot.library_id ? 'border-color:var(--ok);color:var(--ok)' : '')}>{shotStateLabel(shot)}</span>{/if}
                          {#if !current.running}<button class="ghost danger" onclick={() => removeShot(shotIdx)} title="删除镜头">×</button>{/if}
                        </div>
                        {#if shot.error}<div class="muted" style="color:var(--warn);margin-top:4px">✗ {shot.error}</div>{/if}
                        {#if current.plan.entities.length}
                          <div class="row" style="margin-top:8px;gap:6px">
                            <span class="muted">参与实体：</span>
                            {#each current.plan.entities as ent (ent.name)}
                              {@const on = (shot.cast || []).includes(ent.name)}
                              <button class="ghost" title={on ? '点击取消' : '点击加入本镜（绑定其已确认参考图）'}
                                style="padding:1px 8px;font-size:12px;{on ? 'border-color:var(--accent);color:var(--accent)' : ''}"
                                onclick={() => toggleShotCast(shot, ent.name)} disabled={current.running}>
                                {kindLabel(ent.kind)} · {ent.name}{#if ent.kind === 'character' && !(ent.refs || []).some(r => r.confirmed)}（未定参考图）{/if}
                              </button>
                            {/each}
                          </div>
                        {/if}
                        <textarea rows="5" bind:value={shot.prompt} placeholder="英文视频提示词 / 画面描述" style="margin-top:8px" disabled={current.running} oninput={() => { dirty = true }}></textarea>
                      </div>
                    {/each}
                  {/if}
                {/each}
                {#each current.shots.filter(s => !(filmShotsByChapter[s.chapter || 1] || []).some(x => x.index === s.index)) as shot (shot.index)}
                  <div class="shot-card">
                    <div class="row">
                      <span class="tag">镜头 {shot.index}</span>
                      <input bind:value={shot.title} placeholder="镜头标题" style="flex:1;min-width:120px" disabled={current.running} oninput={() => { dirty = true }} />
                    </div>
                    <textarea rows="5" bind:value={shot.prompt} placeholder="英文视频提示词 / 画面描述" style="margin-top:8px" disabled={current.running} oninput={() => { dirty = true }}></textarea>
                  </div>
                {/each}
                {#if !current.shots.length}
                  <div class="muted">还没有分镜：{planningFilm ? '正在逐章规划…' : (filmUnplanned.length ? '有章节未规划，点上方「继续规划未完成章节」。' : '点上方「＋ 镜头」添加。')}</div>
                {/if}
              </div>
            {:else}
              <div class="shot-list">
                {#each current.shots as shot, idx (idx)}
                  <div class="shot-card">
                    <div class="row">
                      <span class="tag">镜头 {idx + 1}</span>
                      <input bind:value={shot.title} placeholder="镜头标题" style="flex:1;min-width:120px" disabled={current.running} oninput={() => { dirty = true }} />
                      <select bind:value={shot.aspect} style="width:auto" disabled={current.running} onchange={() => { dirty = true }}>
                        {#each ASPECTS as a}<option value={a}>{a}</option>{/each}
                      </select>
                      <input type="number" min="1.625" max="30" step="0.5" bind:value={shot.seconds} style="width:82px" disabled={current.running} oninput={() => { dirty = true }} title="时长（秒）" />
                      <span class="muted">秒</span>
                      {#if !current.running}<button class="ghost danger" onclick={() => removeShot(idx)} title="删除镜头">×</button>{/if}
                    </div>
                    {#if current.plan.entities.length}
                      <div class="row" style="margin-top:8px;gap:6px">
                        <span class="muted">参与实体：</span>
                        {#each current.plan.entities as ent (ent.name)}
                          {@const on = (shot.cast || []).includes(ent.name)}
                          <button class="ghost" title={on ? '点击取消' : '点击加入本镜（绑定其已确认参考图）'}
                            style="padding:1px 8px;font-size:12px;{on ? 'border-color:var(--accent);color:var(--accent)' : ''}"
                            onclick={() => toggleShotCast(shot, ent.name)} disabled={current.running}>
                            {kindLabel(ent.kind)} · {ent.name}{#if ent.kind === 'character' && !(ent.refs || []).some(r => r.confirmed)}（未定参考图）{/if}
                          </button>
                        {/each}
                      </div>
                    {/if}
                    <textarea rows="5" bind:value={shot.prompt} placeholder="英文视频提示词 / 画面描述（可直接用实体名字，系统会替换成 <Subject N> 并绑定参考图）" style="margin-top:8px" disabled={current.running} oninput={() => { dirty = true }}></textarea>
                  </div>
                {/each}
              </div>
            {/if}
          </div>

          <!-- 生成视频 / 进度 / 成片 -->
          <div class="card" style="margin-top:14px">
            {#if (current.status === 'generating' || current.running) && !planningFilm}
              {@const prog = current.progress || {}}
              <div class="row" style="justify-content:space-between">
                <h3 style="margin:0">{isFilm ? '正在生成长片' : '正在生成视频'}</h3>
                <span class="muted">{prog.message || prog.stage || '准备中'}</span>
              </div>
              <div class="progress-row" style="margin-top:10px">
                <div class="progress"><div class="progress-fill" style="width:{Math.round((prog.fraction ?? 0) * 100)}%"></div></div>
                <span class="muted">{Math.round((prog.fraction ?? 0) * 100)}%</span>
              </div>
              <div class="muted" style="margin-top:4px">
                {#if prog.elapsed_seconds != null}已用 {Math.round(Number(prog.elapsed_seconds))}s{/if}
                {#if prog.remaining_seconds != null} · 剩余约 {Math.round(Number(prog.remaining_seconds))}s{/if}
                {#if prog.phase} · {prog.phase}{/if}
              </div>
              {#if isFilm}
                <div class="job-list" style="margin-top:10px">
                  {#each chapters as ch (ch.index)}
                    {@const list = filmShotsByChapter[ch.index] || []}
                    {@const done = list.filter(s => s.status === 'succeeded' && s.library_id).length}
                    {@const failed = list.some(s => s.status === 'failed')}
                    {@const assembled = ch.library_id && typeof ch.library_id === 'object' && ch.library_id.library_id}
                    <div class="job-row">
                      <span class="dot"
                        class:bad={failed}
                        class:wait={!list.length}
                        class:run={activeChapter === ch.index && !assembled}></span>
                      <span>第 {ch.index} 章 · {ch.title}</span>
                      <span class="muted">{assembled ? '已合成' : (activeChapter === ch.index ? '生成中' : (list.length ? '等待' : '未规划'))} · {done}/{list.length} 镜</span>
                      <div class="progress" style="flex:1;min-width:60px">
                        <div class="progress-fill" style="width:{Math.round((assembled ? 1 : (list.length ? done / list.length : 0)) * 100)}%"></div>
                      </div>
                    </div>
                  {/each}
                </div>
              {:else}
                <div class="job-list" style="margin-top:10px">
                  {#each jobsOf(prog) as job, i (i)}
                    <div class="job-row">
                      <span class="dot" class:bad={job.status === 'failed' || job.status === 'interrupted' || job.status === 'cancelled'}
                        class:wait={job.status === 'waiting' || job.status === 'queued'}
                        class:run={job.status === 'running' || job.status === 'cancelling'}></span>
                      <span>{jobLabel(job)}</span>
                      <span class="muted">{JOB_STATUS_LABEL[job.status || ''] || job.status || '等待'}</span>
                      <div class="progress" style="flex:1;min-width:60px">
                        <div class="progress-fill" style="width:{Math.round((job.fraction ?? (job.status === 'succeeded' ? 1 : 0)) * 100)}%"></div>
                      </div>
                      {#if job.error}<span class="muted" style="color:var(--warn)">{job.error}</span>{/if}
                    </div>
                  {/each}
                </div>
              {/if}
              {#if logText}
                <pre class="log-box" style="margin-top:10px">{logText}</pre>
              {/if}
            {:else if current.video}
              {@const v = current.video}
              <div class="row" style="justify-content:space-between">
                <h3 style="margin:0">成片</h3>
                <div class="row">
                  {#if !current.project_id}
                    <button class="primary" disabled={savingProject} onclick={saveProject}>{savingProject ? '保存中…' : '保存为作品'}</button>
                  {:else}
                    <span class="tag" style="border-color:var(--ok);color:var(--ok)">已关联作品 #{current.project_id}</span>
                    <button onclick={openNovel}>去创作台</button>
                  {/if}
                  <button onclick={makeVideo} disabled={videoBusy || missingChars.length > 0 || refRunning}
                    title={missingChars.length ? `先确认参考图：${missingChars.join('、')}` : (refRunning ? '参考图生成中' : '')}>
                    {videoBusy ? '提交中…' : '重新生成视频'}
                  </button>
                </div>
              </div>
              {#if missingChars.length}
                <p class="muted" style="color:var(--warn);margin-top:6px">这些角色还没有确认的参考图：{missingChars.join('、')}</p>
              {:else if refRunning}
                <p class="muted" style="margin-top:6px">参考图还在生成中，完成并确认后才能重新生成视频。</p>
              {/if}
              <div class="video-box" style="margin-top:10px">
                <video controls playsinline preload="metadata" src={`/api/video/file/${v.day}/${v.run}`}></video>
              </div>
              <p class="muted" style="margin-top:6px">
                {v.width ?? '?'}×{v.height ?? '?'} · {v.seconds ?? '?'} 秒{#if v.frames} · {v.frames} 帧{/if}{#if v.has_audio !== undefined && v.has_audio !== null} · {v.has_audio ? '含音频' : '无声'}{/if} · 作品 {v.library_id}
              </p>
              {#if logText}
                <details style="margin-top:6px"><summary class="muted">生成日志</summary><pre class="log-box">{logText}</pre></details>
              {/if}
            {:else if planningFilm}
              <p class="muted" style="margin:0">长片正在后台规划章节与分镜，完成后这里会出现「生成长片」按钮。</p>
            {:else}
              <div class="row" style="justify-content:space-between">
                <div>
                  <h3 style="margin:0">{isFilm ? '生成长片' : '生成视频'}</h3>
                  {#if isFilm}
                    <p class="muted" style="margin:4px 0 0">
                      方案 A：每个角色先定参考图（上传或生成后确认）。长片共 {chapters.length} 章 {current.shots.length} 镜、约 {Math.round(filmTotalSeconds / 60)} 分钟：逐章出片并合成章节，再分层合成全片；支持断点续跑（只补失败镜头和未完成章节）。30 分钟长片按每镜约 4 分钟估算很耗时，建议先跑通一版再挂着跑。
                    </p>
                  {:else}
                    <p class="muted" style="margin:4px 0 0">方案 A：每个角色先定参考图（上传或生成后确认），出片时按参考图 + 视觉卡保持跨镜头一致。会先卸载文本模型让出显存，再加载 FreeVideo 和 {current.shots.length} 个镜头批量出片并合成，耗时可能几分钟。期间请勿关闭页面；如中途离开，回来点开记录仍能看到进度。</p>
                  {/if}
                </div>
                <div class="row">
                  {#if current.status === 'error' || current.status === 'cancelled'}
                    <button class="primary" disabled={videoBusy || dirty || savingEdits || !filmCanStart && isFilm || missingChars.length > 0 || refRunning || filmUnplanned.length > 0} onclick={makeVideo}
                      title={missingChars.length ? `先确认参考图：${missingChars.join('、')}` : (refRunning ? '参考图生成中' : (filmUnplanned.length ? '还有章节未规划分镜' : ''))}>
                      {videoBusy ? '提交中…' : (isFilm ? (filmDoneShots > 0 ? '继续生成 / 重新生成' : '生成长片') : '重新生成视频')}
                    </button>
                  {:else}
                    <button class="primary" disabled={videoBusy || missingChars.length > 0 || refRunning || filmUnplanned.length > 0 || (isFilm && current.shots.length === 0)} onclick={makeVideo}
                      title={missingChars.length ? `先确认参考图：${missingChars.join('、')}` : (refRunning ? '参考图生成中' : (filmUnplanned.length ? '还有章节未规划分镜' : ''))}>
                      {videoBusy ? '提交中…' : (isFilm ? '生成长片' : '生成视频')}
                    </button>
                  {/if}
                  {#if !current.project_id}
                    <button disabled={savingProject || dirty} onclick={saveProject} title={dirty ? '先保存修改' : '存为作品（也可不出视频直接存）'}>{savingProject ? '保存中…' : '存为作品'}</button>
                  {/if}
                </div>
              </div>
              {#if missingChars.length}
                <p class="muted" style="color:var(--warn);margin:8px 0 0">先给这些角色确定参考图（上传或生成后点「确认」）才能生成视频：{missingChars.join('、')}</p>
              {:else if refRunning}
                <p class="muted" style="margin:8px 0 0">参考图还在生成中，等它结束或先取消，再生成。</p>
              {/if}
              {#if isFilm && !current.running && filmUnplanned.length}
                <p class="muted" style="color:var(--warn);margin:8px 0 0">还有章节没写分镜：{filmUnplanned.join('、')}，先点上方「继续规划未完成章节」。</p>
              {/if}
              {#if isFilm && !current.running && filmDoneShots > 0 && filmDoneShots < current.shots.length}
                <p class="muted" style="margin:8px 0 0">已有 {filmDoneShots}/{current.shots.length} 镜成片，点「继续生成 / 重新生成」会从断点续跑，不重复生成已完成的镜头。</p>
              {/if}
              {#if current.status === 'error' && current.error}
                <p class="muted" style="color:var(--warn);margin:8px 0 0">✗ {current.error}</p>
              {/if}
              {#if logText}
                <pre class="log-box" style="margin-top:10px">{logText}</pre>
              {/if}
            {/if}
            {#if current.status === 'generating' && !current.running}
              <p class="muted" style="margin:8px 0 0">这个记录上次生成没有跑完（可能后端重启过）。可以点「{isFilm ? '继续生成 / 重新生成' : '重新生成视频'}」{isFilm ? '断点续跑' : ''}。</p>
            {/if}
          </div>
        {/if}
      </div>

      <!-- 历史记录 -->
      <aside class="quick-side">
        <div class="card">
          <div class="row" style="justify-content:space-between;margin-bottom:8px">
            <h3 style="margin:0">历史记录</h3>
            <button onclick={() => loadRuns()}>刷新</button>
          </div>
          {#if !runs.length}
            <div class="empty" style="padding:16px">还没有记录</div>
          {:else}
            {#each runs as r (r.id)}
              <div class="item quick-hist" class:active={current?.id === r.id} onclick={() => selectRun(r.id)}>
                <div style="min-width:0">
                  <div class="title"><b>{r.title || '未命名短片'}{#if r.kind === 'film'}<span class="tag" style="margin-left:5px">长片</span>{/if}</b></div>
                  <div class="muted">{fmtTime(r.created_at)} · {statusLabel(r.status)}{r.entity_count ? ` · ${r.entity_count} 实体` : ''}{r.shot_count ? ` · ${r.shot_count} 镜头` : ''}</div>
                  {#if r.status === 'generating' || r.status === 'planning'}<div class="progress" style="margin-top:4px"><div class="progress-fill" style="width:{Math.round((r.fraction ?? 0) * 100)}%"></div></div>{/if}
                </div>
                <button class="ghost danger" onclick={(ev) => removeRun(r, ev)} title="删除记录">×</button>
              </div>
            {/each}
          {/if}
        </div>
      </aside>
    </div>
  </div>
</div>
