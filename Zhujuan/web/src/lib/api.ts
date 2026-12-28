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
  label: string; engine: string; engine_label?: string; path: string; context?: number;
  context_min?: number; context_max?: number; context_step?: number; context_options?: number[];
  gpu_layers?: number; temperature?: number; thinking?: boolean; note?: string;
  tools?: boolean; disabled?: boolean
}
export interface Settings {
  site_name: string; port: number;
  backup: { enabled: boolean; on_save_delay_seconds: number; daily: boolean; keep_recent: number; keep_daily: number; keep_weekly: number; dir: string };
  models: {
    active: string; tools_enabled: boolean;
    auto_unload: { enabled: boolean; free_mb_threshold: number; sustain_seconds: number };
    profiles: Record<string, ModelProfile>;
  }
}
export interface GpuInfo {
  available: boolean; name?: string; mem_total_mb?: number; mem_used_mb?: number; mem_free_mb?: number;
  mem_used_pct?: number; util_pct?: number; temp_c?: number; power_w?: number; power_limit_w?: number; error?: string
}
export interface ModelStatus {
  ok: boolean; uplink: boolean; error?: string;
  running: null | { engine: string; model: string; pid: number; port: number; ctx: number; started_at: string; profile?: string };
  last_stop: null | { at: string; reason: string; model?: string };
  gpu: GpuInfo; active?: string; tools_enabled?: boolean;
  profiles?: Record<string, ModelProfile>;
  auto_unload?: { enabled: boolean; free_mb_threshold: number; sustain_seconds: number };
}
