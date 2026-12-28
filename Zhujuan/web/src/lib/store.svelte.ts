// 全局状态（Svelte 5 runes）
import { api, type Project } from './api'

export const app = $state({
  projects: [] as Project[],
  projectId: null as number | null,
  chapterId: null as number | null,
  view: 'novel' as 'novel' | 'quick' | 'graph' | 'evolve' | 'studio' | 'settings',
  toast: '' as string,
  sidebarOpen: false,
})

export function toast(msg: string) {
  app.toast = msg
  setTimeout(() => { if (app.toast === msg) app.toast = '' }, 2600)
}

export async function loadProjects() {
  app.projects = await api.get<Project[]>('/projects')
  if (app.projectId === null && app.projects.length > 0) {
    app.projectId = app.projects[0].id
  }
  if (app.projectId !== null && !app.projects.some(p => p.id === app.projectId)) {
    app.projectId = app.projects.length ? app.projects[0].id : null
  }
}
