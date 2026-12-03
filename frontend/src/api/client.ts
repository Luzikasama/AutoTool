import type { WindowInfo } from '../types'
import type { InputTraceSnapshot } from '../lib/inputTimeline'

/** 一条全局快捷键绑定（标签由引擎给出，前端只负责显示与改键） */
export interface HotkeyBinding {
  id: string
  label: string
  keys: string[]
  enabled: boolean
}

export interface DiagnosticSettings {
  close_action: 'tray' | 'exit'
  capture_failure_frames: boolean
}

export interface MatchDetails {
  source: 'window' | 'screen'
  frame: [number, number]
  dpi: number | null
  threshold: number
  scale: number
}

export interface RunSummary {
  run_id: string
  name: string
  started_at: number
  status: string
  errors: number
  version: string
  has_frames: boolean
}

const ENGINE_PORT = '8765'
// 打包后前端由引擎同源提供（端口=8765）时用相对路径；开发时（vite 1420）指向引擎端口
const BASE = window.location.port === ENGINE_PORT ? '' : `http://127.0.0.1:${ENGINE_PORT}`

// 访问令牌：引擎自动打开浏览器时通过 ?token= 传入；存入 sessionStorage 后从地址栏抹除，
// 防止令牌随书签/截图泄露。开发模式（AUTOTOOL_DEV=1）下引擎不校验，可为空。
// `agt_token` 是 0.1.2 及更早（工具名 AutoGameTool）用的旧键，读取时兼容一次。
function initToken(): string {
  const url = new URL(window.location.href)
  const fromUrl = url.searchParams.get('token')
  if (fromUrl) {
    sessionStorage.setItem('at_token', fromUrl)
    url.searchParams.delete('token')
    window.history.replaceState(null, '', url.pathname + url.search + url.hash)
    return fromUrl
  }
  return sessionStorage.getItem('at_token') || sessionStorage.getItem('agt_token') || ''
}
const TOKEN = initToken()

function authHeaders(extra?: Record<string, string>): Record<string, string> {
  return { ...(TOKEN ? { Authorization: `Bearer ${TOKEN}` } : {}), ...(extra || {}) }
}

// 把 FastAPI 的 {"detail": "..."} 错误体解析成可读消息，不再向用户展示原始 JSON
export async function toError(r: Response): Promise<Error> {
  const text = await r.text()
  try {
    const j = JSON.parse(text)
    if (j && j.detail) {
      return new Error(typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail))
    }
  } catch {
    /* 非 JSON */
  }
  return new Error(text || `HTTP ${r.status}`)
}

export async function apiGet<T = any>(path: string): Promise<T> {
  const r = await fetch(BASE + path, { headers: authHeaders() })
  if (!r.ok) throw await toError(r)
  return r.json()
}

export async function apiPost<T = any>(path: string, body?: unknown): Promise<T> {
  const r = await fetch(BASE + path, {
    method: 'POST',
    headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (!r.ok) throw await toError(r)
  return r.json()
}

export async function apiDelete<T = any>(path: string): Promise<T> {
  const r = await fetch(BASE + path, { method:'DELETE', headers:authHeaders() })
  if (!r.ok) throw await toError(r)
  return r.json()
}

export function engineWsUrl(): string {
  const suffix = TOKEN ? `?token=${encodeURIComponent(TOKEN)}` : ''
  if (BASE) return BASE.replace('http', 'ws') + '/ws' + suffix
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${proto}//${window.location.host}/ws${suffix}`
}

/**
 * 页面主动告别（关闭标签页 / 跳转离开）。
 *
 * 为什么需要：引擎**不再因为「页面不见了」就退出**（否则浏览器把后台标签页挂起、
 * 或标签页被系统丢弃时，挂机被中断、悬浮框一起消失——本机实测踩过）。
 * 但「用户确实关了页面」仍然应该把后端一起关掉，所以由页面在 pagehide 时明确报一声。
 * 用 sendBeacon：页面卸载过程中它仍能发出，且不会随页面销毁被取消。
 */
export function goodbyeBeacon(): void {
  try {
    const url = `${BASE}/goodbye${TOKEN ? `?token=${encodeURIComponent(TOKEN)}` : ''}`
    if (navigator.sendBeacon) {
      navigator.sendBeacon(url, '')
      return
    }
    fetch(url, { method: 'POST', keepalive: true }).catch(() => {})
  } catch {
    /* 告别失败不影响页面卸载 */
  }
}

export const engine = {
  health: () => apiGet('/health'),
  /**
   * 用系统默认浏览器打开外链（顶栏「关于 → GitHub 发布页」）。
   * 交给引擎做而不是 `window.open`：桌面壳里的 `window.open` 会开出一个没有地址栏、
   * 没有前进/后退的 Tauri 子窗口，GitHub 页面在里面很难用；引擎天然能调系统浏览器。
   */
  openExternal: (url: string) => apiPost<{ ok: boolean }>('/open_external', { url }),
  listWindows: () => apiGet<{ windows: WindowInfo[] }>('/windows/list'),
  screenshot: (win?: number | null) =>
    apiGet<{ image: string; width: number; height: number; dpi?: number | null }>(
      `/screen/screenshot${win ? `?window=${win}` : ''}`,
    ),
  listTemplates: () => apiGet<{ templates: { id: string; file: string }[] }>('/vision/templates'),
  templateImage: (id: string) => apiGet<{ image: string }>(`/vision/template/${encodeURIComponent(id)}/image`),
  renameTemplate: (id: string, newName: string) =>
    apiPost<{ id: string }>('/vision/template/rename', { id, new_name: newName }),
  deleteTemplate: (id: string) => apiPost('/vision/template/delete', { id }),
  captureTemplate: (image: string, name?: string, meta?: Record<string, unknown>) =>
    apiPost<{ id: string }>('/vision/capture_template', { image, name, meta }),
  match: (template: string, threshold: number, win?: number | null, scope?: 'auto' | 'window' | 'screen') =>
    apiPost<{ found: boolean; x: number; y: number; score: number; scale?: number; annotated?: string; details?: MatchDetails }>(
      '/vision/match',
      { template, threshold, window: win, scope },
    ),
  click: (x: number, y: number, button = 'left', clicks = 1, _mode = 'real', win?: number | null) =>
    apiPost('/input/click', { x, y, button, clicks, window: win }),
  key: (key: string, _mode = 'real', win?: number | null) =>
    apiPost('/input/key', { key, window: win }),
  text: (text: string, _mode = 'real', win?: number | null) =>
    apiPost('/input/text', { text, window: win }),
  run: (flow: unknown, requestId?: string) => apiPost<{ ok: boolean }>('/run', { flow, request_id: requestId }),
  declineRun: (requestId: string, reason: string) => apiPost('/run/decline', { request_id: requestId, reason }),
  loadFlow: (flow: unknown) => apiPost('/flow/load', { flow }),
  stop: () => apiPost<{ ok: boolean; running: boolean; paused: boolean }>('/run/stop'),
  pause: () => apiPost<{ ok: boolean; running: boolean; paused: boolean }>('/run/pause'),
  resume: () => apiPost<{ ok: boolean; running: boolean; paused: boolean }>('/run/resume'),
  runState: () => apiGet<{ running: boolean; paused: boolean; repeat_state?:{doc_id:string;value:number;revision:number} }>('/run/state'),
  inputSettings: () => apiGet<{background_click:boolean}>('/config/input'),
  setInputSettings: (background_click:boolean) => apiPost<{background_click:boolean}>('/config/input', {background_click}),
  diagnosticSettings: () => apiGet<DiagnosticSettings>('/config/diagnostics'),
  setDiagnosticSettings: (settings: Partial<DiagnosticSettings>) =>
    apiPost<DiagnosticSettings>('/config/diagnostics', settings),
  runHistory: () => apiGet<{ runs: RunSummary[] }>('/run/history'),
  async exportRun(runId: string, includeFrames: boolean) {
    const path = `/run/history/${encodeURIComponent(runId)}/export?include_frames=${includeFrames}`
    const response = await fetch(BASE + path, { headers: authHeaders() })
    if (!response.ok) throw await toError(response)
    return response.blob()
  },
  timeline: (runId = '', afterSeq = 0) => apiGet<InputTraceSnapshot>(`/run/timeline?run_id=${encodeURIComponent(runId)}&after_seq=${afterSeq}`),
  overlayState: () =>
    apiGet<{
      enabled: boolean
      available: boolean
      visible: boolean
      loop: number
      total: number
      running: boolean
      paused: boolean
      recording: boolean
      repeat: number
      step: string
      error: string
    }>('/overlay/state'),
  setOverlay: (enabled: boolean) =>
    apiPost<{ enabled: boolean; available: boolean; error: string }>('/overlay/enable', { enabled }),
  getHotkey: () => apiGet<{ hotkey: string[] }>('/config/hotkey'),
  setHotkey: (hotkey: string[]) => apiPost('/config/hotkey', { hotkey }),
  getHotkeys: () =>
    apiGet<{ bindings: HotkeyBinding[]; defaults: HotkeyBinding[] }>('/config/hotkeys'),
  setHotkeys: (bindings: HotkeyBinding[]) =>
    apiPost<{ bindings: HotkeyBinding[] }>('/config/hotkeys', { bindings }),
  startPick: () => apiPost('/pick/start'),
  cancelPick: () => apiPost('/pick/cancel'),
  recordStart: () => apiPost<{ ok: boolean; recording: boolean }>('/record/start'),
  recordStop: () => apiPost('/record/stop'),
}
