import { apiDelete, apiGet, apiPost } from './client'
import type { FlowFile } from '../types'

export interface AiSettings {
  base_url: string
  model: string
  tools: boolean
  has_key: boolean
  mcp_enabled: boolean
  mcp_url: string
}
export type ModelInput = Pick<AiSettings, 'base_url' | 'model' | 'tools'> & {api_key?: string}
export interface AiContext {
  name?: string
  nodes?: string[]
  template_ids?: string[]
  recording?: {name: string; speed: number; repeat: number; events: any[]}
}
export interface AiDraft {
  id: string
  created: number
  source: 'app' | 'mcp'
  status: 'generating' | 'ready' | 'cancelled' | 'failed'
  revision: number
  name: string
  error: string
  has_flow: boolean
  flow?: FlowFile
  warnings?: {node_id:string;message:string}[]
  changed?: string[]
  changed_edges?: string[]
}

export const aiApi = {
  settings: () => apiGet<AiSettings>('/ai/settings'),
  saveModel: (form: ModelInput) => apiPost<AiSettings>('/ai/settings/model', form),
  testModel: (form: ModelInput) => apiPost<{ok:boolean}>('/ai/settings/test', form),
  configureMcp: (enabled: boolean, rotate=false) => apiPost<AiSettings>('/ai/settings/mcp', {enabled,rotate}),
  mcpToken: () => apiPost<{token:string}>('/ai/settings/mcp/token', {}),
  generate: (prompt: string, context: AiContext) => apiPost<AiDraft>('/ai/generate', {prompt,context}),
  list: () => apiGet<{drafts:AiDraft[];shared:boolean}>('/ai/drafts'),
  draft: (id: string, after=-1) => apiGet<AiDraft>(`/ai/drafts/${encodeURIComponent(id)}?after=${after}`),
  stop: (id: string) => apiPost<AiDraft>(`/ai/drafts/${encodeURIComponent(id)}/cancel`, {}),
  remove: (id: string) => apiDelete<{ok:boolean}>(`/ai/drafts/${encodeURIComponent(id)}`),
  share: (context: AiContext | null) => apiPost<{shared:boolean}>('/ai/share', {context}),
}
