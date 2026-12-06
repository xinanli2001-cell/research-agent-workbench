import type { Artifact, Capabilities, DomainId, EvaluationReport, Evidence, InboxItem, Project, ProjectDAG, ProvidersResponse, ResearchMemory, Run, Settings, Snapshot, Source, UsageResponse } from './types'

export type SearchError = string | { provider?: string; code?: string; message?: string; uncertain?: boolean }

let csrfToken = ''

export class ApiError extends Error {
  status: number
  code?: string
  constructor(message: string, status = 500, code?: string) { super(message); this.status = status; this.code = code }
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (init.body && !(init.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  if (init.method && init.method !== 'GET' && csrfToken) headers.set('X-CSRF-Token', csrfToken)
  let response: Response
  try { response = await fetch(path, { ...init, headers }) } catch { throw new ApiError('无法连接本地服务，请确认后端运行在 127.0.0.1:8765。', 0) }
  if (!response.ok) {
    let body: { detail?: string; code?: string } = {}
    try { body = await response.json() } catch { /* non-json errors keep status */ }
    throw new ApiError(body.detail || `请求失败（${response.status}）`, response.status, body.code)
  }
  if (response.status === 204) return undefined as T
  const contentType = response.headers.get('content-type') || ''
  return contentType.includes('application/json') ? response.json() : response as unknown as T
}

export const api = {
  async bootstrap() {
    const data = await request<{ csrf_token: string; capabilities: Capabilities; settings: Settings }>('/api/bootstrap')
    csrfToken = data.csrf_token
    return data
  },
  projects: () => request<Project[]>('/api/projects'),
  project: (id: string) => request<Snapshot>(`/api/projects/${encodeURIComponent(id)}`),
  createProject: (body: { title: string; goal: string; mode: 'demo' | 'live'; language?: string; budget_usd?: number; domain?: DomainId }) => request<Project>('/api/projects', { method: 'POST', body: JSON.stringify(body) }),
  demo: () => request<Project>('/api/demo', { method: 'POST' }),
  updateProject: (id: string, body: Record<string, unknown>) => request<Project>(`/api/projects/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(body) }),
  uploadSources: (id: string, files: File[]) => { const body = new FormData(); files.forEach(file => body.append('files', file)); return request<Source[]>(`/api/projects/${encodeURIComponent(id)}/sources`, { method: 'POST', body }) },
  addTextSource: (id: string, body: { title: string; content: string; kind?: string; read_scope?: string }) => request<Source>(`/api/projects/${encodeURIComponent(id)}/sources/text`, { method: 'POST', body: JSON.stringify(body) }),
  search: (id: string, query: string, limit = 5) => request<{ sources: Source[]; errors: SearchError[]; query: string }>(`/api/projects/${encodeURIComponent(id)}/search`, { method: 'POST', body: JSON.stringify({ query, limit }) }),
  fetchSourceOA: (projectId: string, sourceId: string) => request<{ status: string; source: Source; message: string; impacted_artifact_ids?: string[] }>(`/api/projects/${encodeURIComponent(projectId)}/sources/${encodeURIComponent(sourceId)}/fetch-oa`, { method: 'POST' }),
  fetchProjectOA: (projectId: string, limit = 5) => request<{ upgraded: Source[]; skipped: Array<{ source_id: string; title: string; reason: string }>; errors: Array<{ source_id: string; title: string; reason: string }> }>(`/api/projects/${encodeURIComponent(projectId)}/sources/fetch-oa`, { method: 'POST', body: JSON.stringify({ limit }) }),
  projectDag: (projectId: string, previewChange?: string) => request<ProjectDAG>(`/api/projects/${encodeURIComponent(projectId)}/dag${previewChange ? `?preview_change=${encodeURIComponent(previewChange)}` : ''}`),
  reconcileOperation: (operationId: string, body: { resolution: 'not_billed' | 'billed'; note: string; cost_usd?: number; input_tokens?: number; output_tokens?: number }) => request<{ operation_id: string; resolution: string; run_unlocked: boolean }>(`/api/operations/${encodeURIComponent(operationId)}/reconcile`, { method: 'POST', body: JSON.stringify(body) }),
  evidence: (id: string, body: { source_id: string; claim: string; quote: string; locator: string }) => request<Evidence>(`/api/projects/${encodeURIComponent(id)}/evidence`, { method: 'POST', body: JSON.stringify(body) }),
  run: (id: string, body: { command_id: string; plan_version: number; max_steps?: number; start_stage?: string }) => request<Run>(`/api/projects/${encodeURIComponent(id)}/runs`, { method: 'POST', body: JSON.stringify(body) }),
  command: (id: string, body: { action: 'pause' | 'resume' | 'cancel'; command_id: string }) => request<Run>(`/api/runs/${encodeURIComponent(id)}/command`, { method: 'POST', body: JSON.stringify(body) }),
  answerInbox: (id: string, body: { value: string; reason?: string; plan_version: number; command_id: string }) => request<InboxItem>(`/api/inbox/${encodeURIComponent(id)}/answer`, { method: 'POST', body: JSON.stringify(body) }),
  manuscript: (id: string, body: { content: string; title?: string; parent_id?: string }) => request<Artifact>(`/api/projects/${encodeURIComponent(id)}/manuscript`, { method: 'POST', body: JSON.stringify(body) }),
  artifactDecision: (id: string, body: { value: 'accepted' | 'rejected'; reason?: string }) => request<Artifact>(`/api/artifacts/${encodeURIComponent(id)}/decision`, { method: 'POST', body: JSON.stringify(body) }),
  restore: (file: File) => { const body = new FormData(); body.append('file', file); return request<Project>('/api/projects/restore', { method: 'POST', body }) },
  settings: () => request<Settings>('/api/settings'),
  updateSettings: (body: Record<string, unknown>) => request<Settings>('/api/settings', { method: 'PATCH', body: JSON.stringify(body) }),
  capabilities: () => request<Capabilities>('/api/capabilities'),
  providers: () => request<ProvidersResponse>('/api/providers'),
  evaluation: (projectId: string) => request<EvaluationReport>(`/api/projects/${encodeURIComponent(projectId)}/evaluation`),
  memory: (projectId: string) => request<{ current: ResearchMemory; history: Array<{ version: number; stage: string; created_at: string }> }>(`/api/projects/${encodeURIComponent(projectId)}/memory`),
  usage: (projectId?: string) => request<UsageResponse>(`/api/usage${projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''}`),
}
