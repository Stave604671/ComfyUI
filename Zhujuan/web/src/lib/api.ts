// 极简 API 客户端：所有请求走同源 /api（开发由 Vite 代理，生产由 nginx 代理）
const BASE = '/api'

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(BASE + path, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  if (!res.ok) {
    let detail = res.statusText
    try {
      const data = await res.json()
      detail = data.detail || detail
    } catch { /* ignore */ }
    throw new ApiError(res.status, detail)
  }
  return res.json() as Promise<T>
}

export const api = {
  get: <T>(p: string) => req<T>('GET', p),
  post: <T>(p: string, b: unknown = {}) => req<T>('POST', p, b),
  put: <T>(p: string, b: unknown = {}) => req<T>('PUT', p, b),
  del: <T>(p: string) => req<T>('DELETE', p),
}

export interface Project {
  id: number; title: string; synopsis: string; status: string;
  updated_at: string; chapter_count?: number; char_count?: number
}
export interface Volume { id: number; project_id: number; title: string; order: number }
export interface Chapter {
  id: number; project_id: number; volume_id: number | null; title: string;
  content: string; order: number; summary: string; status: string;
  deleted_at: string | null; updated_at: string
}
export interface OutlineNode {
  id: number; project_id: number; parent_id: number | null; kind: string;
  title: string; content: string; order: number; chapter_id: number | null
}
export interface Entity {
  id: number; project_id: number; kind: string; name: string;
  card: Record<string, string>
}
export interface Relation {
  id: number; project_id: number; from_id: number; to_id: number;
  kind: string; strength: number; note: string
}
export interface EventItem {
  id: number; project_id: number; day: number | null; title: string; content: string;
  participants: string; chapter_id: number | null; created_at: string
}
export interface BackupItem {
  name: string; dir: string; created_at: string; reason: string; bytes: number;
  tables: Record<string, number>
}
export interface ModelProfile {
  label: string; engine: string; path: string; context?: number;
  gpu_layers?: number; temperature?: number; thinking?: boolean; note?: string
}
export interface Settings {
  site_name: string; port: number;
  backup: { enabled: boolean; on_save_delay_seconds: number; daily: boolean; keep_recent: number; keep_daily: number; keep_weekly: number; dir: string };
  models: { active: string; profiles: Record<string, ModelProfile> }
}
