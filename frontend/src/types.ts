export type Mode = 'demo' | 'live'
export type StageStatus = 'pending' | 'queued' | 'running' | 'waiting_user' | 'waiting_resource' | 'stopping' | 'stop_unconfirmed' | 'paused' | 'reconciliation' | 'failed' | 'cancelled' | 'completed'

export interface Project {
  id: string
  title: string
  goal: string
  mode: Mode
  language: 'zh' | 'en'
  status: string
  stage: string
  plan_version: number
  budget_usd: number
  domain?: DomainId
  created_at: string
  updated_at: string
}

export type DomainId = 'general' | 'cs_ml' | 'biomedicine' | 'social_science' | 'natural_science'
export const domainLabels: Record<DomainId, string> = {
  general: '通用 / 跨学科', cs_ml: '计算机 / 机器学习', biomedicine: '生物医学 / 公共卫生', social_science: '社会科学 / 心理 / 经济', natural_science: '物理 / 化学 / 材料 / 地学',
}

export interface MemoryHypothesis { id?: string; statement?: string; status?: string }
export interface ResearchMemory {
  version: number
  stage: string | null
  created_at: string | null
  data: {
    research_question?: string
    hypotheses?: MemoryHypothesis[]
    key_decisions?: string[]
    constraints?: string[]
    open_questions?: string[]
    key_findings?: Array<{ text?: string; basis?: string; stage?: string }>
    search_queries?: string[]
    [key: string]: unknown
  }
}

export interface EvaluationClaim { id: string; text: string; citations: string[]; signals: string[]; support: Array<{ id: string; level: string; type: string }>; numbers?: { reported: number[]; matched_execution: number[]; unmatched: number[] } }
export interface EvaluationReport {
  status: 'evaluated' | 'no_manuscript' | string
  message?: string
  manuscript?: { id: string; version: number }
  metrics?: Record<string, number | null | string[] | Record<string, number>>
  claims?: EvaluationClaim[]
  contract_coverage?: Array<{ id: string; statement?: string; tested_in_execution: boolean; reported_in_manuscript: boolean }>
  reviewer_rubric?: Array<{ title: string; scores: Record<string, number>; decision?: string }>
  failure_mode_signals?: Record<string, { description: string; items: string[]; flagged: boolean }>
  assurance?: {
    reviewer_independence?: { mode: string; note?: string; executor_model?: string; reviewer_model?: string } | null
    experiment_audit?: { overall: string; evaluation_type?: string; dimensions: Record<string, { description: string; status: string; findings: string[] }> } | null
    claim_verdicts?: Record<string, { final: string; confidence: string; precheck: string; what_results_support?: string; missing_evidence?: string; enforcement: string[] }>
    novelty_check?: { status: string; marginal_contribution?: string | null; closest_works: Array<{ source_id: string; relation: string; summary: string }>; overclaim_risks: string[]; design_recommendations: string[]; enforcement: string[] } | null
    manuscript_audit?: { overall: string; dimensions: Record<string, { description: string; status: string; findings: string[] }>; blocking_issues: string[] } | null
    kill_argument?: { severity: string; claim_downgrade_required: boolean; kill_arguments: Array<{ title: string; attack: string; existing_defense?: string | null; survives_defense: boolean; remedy: string }>; required_revisions: string[]; enforcement: string[] } | null
  }
  process?: Record<string, number | null>
  boundary?: string
}

export interface Stage {
  id: string
  title: string
  status: StageStatus | string
  description: string
}

export interface Source {
  id: string
  project_id: string
  title: string
  filename?: string
  kind: string
  doi?: string
  url?: string
  content?: string
  read_scope: 'full' | 'abstract' | 'excerpt' | 'metadata' | string
  sha256?: string
  version?: number
  created_at: string
  metadata?: Record<string, unknown>
}

export interface Artifact {
  id: string
  project_id: string
  stage: string
  kind: string
  title: string
  content?: string
  version: number
  sha256?: string
  evidence_status: string
  acceptance_status: string
  stale: boolean
  dependencies: string[]
  created_at: string
  metadata?: Record<string, unknown>
}

export interface RunStep { id: string; stage: string; status: string; artifact_ids: string[]; error?: string }
export interface Run {
  id: string
  project_id: string
  mode: Mode
  status: StageStatus | string
  current_stage: string
  plan_version: number
  started_at: string
  finished_at?: string
  error?: string
  cost_usd: number
  steps: RunStep[]
}

export interface InboxOption { value: string; label: string }
export interface InboxItem {
  id: string
  project_id: string
  run_id?: string
  plan_version: number
  title: string
  question: string
  kind: string
  status: string
  options: InboxOption[]
  created_at: string
  answer?: string
}
export interface Decision { id: string; project_id: string; plan_version: number; source: string; question: string; answer: string; reason?: string; created_at: string }
export interface Evidence { id: string; project_id: string; source_id: string; claim: string; quote: string; locator: string; status: string; created_at: string }
export interface Event { id: number; project_id: string; type: string; message: string; created_at: string; data: Record<string, unknown> }

export interface Capabilities {
  model?: { available: boolean; reason?: string }
  executor?: { available: boolean; reason?: string }
  skills?: Array<{ name: string; available?: boolean; reason?: string } | string>
  search?: { available: boolean; reason?: string }
  documents?: { available: boolean; reason?: string }
  sandbox?: { available: boolean; reason?: string; image?: string; packages?: string[] }
  reviewer?: { available: boolean; required?: boolean; mode?: string; note?: string; executor_family?: string; reviewer_family?: string }
  domains?: Array<{ id: DomainId; label: string; providers: string[]; reporting: string }>
  [key: string]: unknown
}
export interface Settings {
  api_base: string
  model: string
  has_api_key: boolean
  input_price_per_million: number
  output_price_per_million: number
  max_output_tokens: number
  budget_limit_usd: number
  paid_calls_enabled: boolean
  provider_id?: string
  api_protocol?: 'auto' | 'responses' | 'chat_completions' | 'anthropic' | 'gemini' | string
  reasoning_effort?: 'default' | 'none' | 'low' | 'medium' | 'high' | 'max' | string
  timeout_seconds?: number
  max_tokens_parameter?: 'auto' | 'max_tokens' | 'max_completion_tokens' | string
  budget_mode?: 'monitor' | 'enforced' | string
  cached_input_price_per_million?: number | null
  cache_creation_price_per_million?: number | null
  [key: string]: unknown
}

export interface ProviderOption {
  id: string
  name: string
  api_base?: string
  api_protocol?: string
  model_placeholder?: string
  docs_url?: string
  notes?: string
  [key: string]: unknown
}

export interface ProvidersResponse { providers: ProviderOption[] }

export interface UsageSummary {
  total_calls: number
  known_calls: number
  failed_calls: number
  uncertain_calls: number
  input_tokens: number
  output_tokens: number
  cached_input_tokens: number
  reasoning_tokens: number
  usage_missing_calls: number
  estimated_cost_usd: number | null
  unpriced_calls: number
  reserved_usd: number
}

export interface UsageDailyRow {
  date: string
  calls: number
  input_tokens: number
  output_tokens: number
  estimated_cost_usd: number | null
}

export interface UsageModelRow {
  provider_id?: string
  model?: string
  api_protocol?: string
  calls: number
  input_tokens: number
  output_tokens: number
  estimated_cost_usd: number | null
}

export interface UsageRecentRow {
  id: string
  project_id?: string
  project_title?: string
  run_id?: string | null
  error?: string | null
  reconcilable?: boolean
  provider_id?: string
  model?: string
  api_protocol?: string
  status: string
  input_tokens: number | null
  output_tokens: number | null
  estimated_cost_usd: number | null
  created_at: string
}

export interface ProjectDAG {
  project_id: string
  nodes: Array<{ id: string; node_type: 'source' | 'artifact'; stage?: string; kind: string; title: string; version: number; stale: boolean; read_scope?: string }>
  edges: Array<{ from: string; to: string; relation: string }>
  stale_artifact_count: number
  preview_change?: string | null
  impacted_artifact_ids: string[]
  unaffected_artifact_ids: string[]
}

export interface UsageBudget {
  mode: 'monitor' | 'enforced' | string
  limit_usd: number | null
  project_limit_usd: number | null
  remaining_usd: number | null
}

export interface UsageResponse {
  scope: 'global' | 'project' | string
  project_id?: string | null
  summary: UsageSummary
  daily: UsageDailyRow[]
  by_model: UsageModelRow[]
  recent: UsageRecentRow[]
  budget: UsageBudget
  currency: string
}
export interface Snapshot {
  project: Project
  stages: Stage[]
  sources: Source[]
  artifacts: Artifact[]
  runs: Run[]
  inbox: InboxItem[]
  decisions: Decision[]
  evidence: Evidence[]
  events: Event[]
  metrics: { source_count: number; artifact_count: number; pending_count: number; cost_usd: number }
  capabilities: Capabilities
  memory?: ResearchMemory
}

export const stageNames: Record<string, string> = {
  S1: '问题', S2: '文献', S3: '设计', S4: '执行', S5: '分析', S6: '写作', S7: '审查',
}
export const stageDescriptions: Record<string, string> = {
  S1: '明确研究问题与可检验目标', S2: '检索、登记并精读来源', S3: '冻结设计与分析契约',
  S4: '按约束执行计算或人工任务', S5: '检查结果、图表与解释', S6: '组织证据边界内的稿件', S7: '审查、返修并关闭问题',
}
export const statusLabels: Record<string, string> = {
  pending: '待开始', queued: '已排队', running: '运行中', waiting_user: '等待输入', waiting_resource: '等待资源',
  stopping: '停止请求中', stop_unconfirmed: '停止待核对', paused: '已暂停', reconciliation: '结果待核对', failed: '失败', cancelled: '已取消', completed: '已完成',
  draft: '待审阅', accepted: '已接受', rejected: '已拒绝', partial: '部分接受', stale: '待复核',
}
export const modeLabels: Record<Mode, string> = { demo: '演示', live: '真实' }
