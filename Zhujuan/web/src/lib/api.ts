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
  upload: async <T>(p: string, form: FormData): Promise<T> => {
    const res = await fetch(BASE + p, { method: 'POST', body: form })
    if (!res.ok) {
      let detail = res.statusText
      try {
        const data = await res.json()
        detail = data.detail || detail
      } catch { /* ignore */ }
      throw new ApiError(res.status, detail)
    }
    return res.json() as Promise<T>
  },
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
  };
  video?: {
    root: string; port: number; quality: string; aspect: string;
    shot_seconds: number; quick_shots: number; demo_prompt: string;
    demo_width: number; demo_height: number; demo_seconds: number; release_after: boolean;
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
export interface ModelHealthResult {
  ok: boolean; model?: string; label?: string; started?: boolean; latency_ms?: number;
  reply?: string; gpu?: GpuInfo; error?: string; log_tail?: string
}
export interface VideoStatus {
  ok: boolean; agent_unreachable?: boolean; error?: string;
  installed: boolean; running: boolean; ready?: boolean; problem?: string | null;
  pid?: number | null; port?: number; root?: string; url?: string;
  last_start?: string | null; last_stop?: { at: string; reason: string; pid?: number } | null;
  last_error?: string | null; released_at?: string | null;
  queue?: { running?: number; pending?: number } & Record<string, unknown>;
  limits?: Record<string, unknown>; quality?: unknown; version?: string;
  device?: Record<string, unknown> | string; token_ready?: boolean;
  gpu?: GpuInfo; text?: { running?: unknown; active?: string; uplink?: boolean }
}
export interface VideoDemoRun {
  run_id: string; status: 'running' | 'done' | 'error' | string; stage?: string; message?: string;
  phase?: string | null; fraction?: number; elapsed_seconds?: number; remaining_seconds?: number | null;
  error?: string; prompt?: string; width?: number; height?: number; aspect?: string;
  seconds?: number; quality?: string; job_id?: string | null;
  library_id?: string; day?: string; run?: string; video?: { file?: string; url?: string } | null;
  video_seconds?: number | null; video_width?: number | null; video_height?: number | null;
  frames?: number | null; release_after?: boolean; started_at?: string; updated_at?: string
}
export interface QuickCard {
  appearance?: string; personality?: string; speech?: string; goal?: string; fear?: string; secret?: string; bottom?: string
}
export interface QuickRef {
  id: string; file: string; name: string; label: string;
  source: 'upload' | 'generated' | string; confirmed: boolean; created_at?: string;
  fv_src?: string; fv_file?: string; url?: string
}
export interface QuickRefStatus {
  state?: 'running' | 'done' | 'error' | 'cancelled' | string; step?: string; error?: string;
  phase?: string | null; fraction?: number | null; elapsed_seconds?: number | null;
  remaining_seconds?: number | null; source?: string; face?: boolean; started_at?: string;
  finished_at?: string; imported?: number
}
export interface QuickEntity {
  name: string; kind: 'character' | 'place' | 'item' | 'faction' | string; card: QuickCard;
  visual_prompt?: string; refs?: QuickRef[]; cast_id?: string; ref_status?: QuickRefStatus
}
export interface QuickChapter {
  index: number; title: string; summary?: string; target_seconds?: number;
  shots_planned?: boolean; shot_count?: number; error?: string; status?: string;
  library_id?: { library_id?: string; day?: string; run?: string } | null
}
export interface QuickRelation { from: string; to: string; kind: string; note?: string }
export interface QuickPlan {
  title: string; synopsis?: string; entities: QuickEntity[]; relations: QuickRelation[];
  chapters?: QuickChapter[]; target_seconds?: number; chapter_seconds?: number;
  outline_done?: boolean; plan_error?: string
}
export interface QuickShot {
  index: number; title: string; prompt: string; seconds: number; aspect: string; cast?: string[];
  chapter?: number; status?: string; library_id?: string | null; error?: string | null;
  job_id?: string | null
}
export interface QuickJobRow {
  index: number; kind: string; id?: string | null; title?: string; seconds?: number | null;
  status?: string; phase?: string | null; fraction?: number | null;
  remaining_seconds?: number | null; elapsed_seconds?: number | null; error?: string | null
}
export interface QuickProgress {
  stage?: string; message?: string; fraction?: number; elapsed_seconds?: number;
  remaining_seconds?: number | null; started_at?: string; phase?: string | null;
  jobs?: QuickJobRow[]; final_id?: string; job_ids?: string[]; active_ids?: string[]
}
export interface FilmConfig {
  ok: boolean; default_seconds: number; max_seconds: number; chapter_seconds: number;
  chapter_min_seconds: number; chapter_max_seconds: number; min_target_seconds: number
}
export interface QuickVideo {
  library_id: string; day: string; run: string; video?: { file?: string; url?: string };
  seconds?: number | null; width?: number | null; height?: number | null; frames?: number | null; has_audio?: boolean
}
export interface QuickRun {
  id: string; title: string; status: string; kind?: string; project_id?: number | null; error?: string;
  created_at: string; updated_at: string; story_preview?: string; shot_count?: number;
  entity_count?: number; video?: QuickVideo | null; stage?: string; fraction?: number; running?: boolean
}
export interface QuickRunDetail {
  id: string; title: string; story: string; status: string; kind?: string; project_id?: number | null; error?: string;
  created_at: string; updated_at: string; plan: QuickPlan; shots: QuickShot[];
  video?: QuickVideo | null; progress?: QuickProgress; log?: string; running?: boolean
}
