<script lang="ts">
  import { onMount } from 'svelte'
  import { app, loadProjects } from './lib/store.svelte'
  import NovelView from './views/NovelView.svelte'
  import QuickView from './views/QuickView.svelte'
  import GraphView from './views/GraphView.svelte'
  import EvolveView from './views/EvolveView.svelte'
  import StudioView from './views/StudioView.svelte'
  import SettingsView from './views/SettingsView.svelte'

  const views = [
    { key: 'novel', label: '创作台' },
    { key: 'quick', label: '快速生成' },
    { key: 'graph', label: '图谱台' },
    { key: 'evolve', label: '演化台' },
    { key: 'studio', label: '片场' },
    { key: 'settings', label: '设置' },
  ] as const

  onMount(() => { loadProjects() })
</script>

<div class="topbar">
  {#if app.view === 'novel' || app.view === 'graph'}
    <button class="menu-btn" title="目录" onclick={() => (app.sidebarOpen = !app.sidebarOpen)}>☰</button>
  {/if}
  <div class="brand">烛卷<small>ZHUJUAN</small></div>
  <div class="nav">
    {#each views as v}
      <button class:active={app.view === v.key} onclick={() => { app.view = v.key; app.sidebarOpen = false }}>{v.label}</button>
    {/each}
  </div>
  <div class="spacer"></div>
  {#if app.projects.length > 0}
    <select class="project-picker" bind:value={app.projectId} onchange={() => (app.chapterId = null)}>
      {#each app.projects as p}
        <option value={p.id}>{p.title}</option>
      {/each}
    </select>
  {/if}
</div>

{#if app.sidebarOpen}
  <div class="backdrop" onclick={() => (app.sidebarOpen = false)}></div>
{/if}

<div class="body">
  {#if app.view === 'novel'}
    <NovelView />
  {:else if app.view === 'quick'}
    <QuickView />
  {:else if app.view === 'graph'}
    <GraphView />
  {:else if app.view === 'evolve'}
    <EvolveView />
  {:else if app.view === 'studio'}
    <StudioView />
  {:else}
    <SettingsView />
  {/if}
</div>

{#if app.toast}
  <div class="toast">{app.toast}</div>
{/if}
