import { useEffect, useMemo, useRef, useState } from 'react'
import {
  AlertCircle,
  Check,
  ChevronDown,
  ChevronRight,
  Clock3,
  FileText,
  FolderUp,
  LoaderCircle,
  MessageSquarePlus,
  Play,
  RefreshCw,
  Search,
  Send,
  Settings2,
  Sparkles,
} from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import { api, ApiError } from './api'
import { TimeLog } from './TimeLog'
import { ResearchInsights } from './ResearchInsights'
import type { Artifact, InboxItem, Project, Snapshot, Stage } from './types'
import { domainLabels, stageDescriptions, stageNames, statusLabels, type DomainId } from './types'
import './agent-workspace.css'

export interface AgentWorkspaceProps {
  snapshot: Snapshot
  activeStage: string
  setActiveStage: (id: string) => void
  onModal: (value: 'new' | 'text' | 'evidence' | 'search' | 'restore' | null) => void
  onRefresh: () => void
  setNotice: (value: string) => void
  setError: (value: string) => void
  onArtifact: (artifact: Artifact) => void
  onNavigate: (view: 'workspace' | 'sources' | 'runs' | 'manuscript' | 'settings' | 'skills') => void
}

const requirementDrafts = new Map<string, string>()

const supportedUploadExtensions = new Set(['pdf', 'docx', 'md', 'markdown', 'txt', 'bib', 'csv', 'tsv', 'xlsx', 'py', 'json'])
const activeRunStatuses = new Set(['queued', 'running', 'waiting_user', 'waiting_resource', 'stopping', 'stop_unconfirmed', 'paused', 'reconciliation'])
const shortStageLabels: Record<string, string> = { S1: '问题', S2: '文献', S3: '设计', S4: '执行', S5: '分析', S6: '写作', S7: '审查' }
const kindLabels: Record<string, string> = {
  manuscript: '稿件', document: '文档', literature: '文献', article: '文章', pdf: 'PDF', docx: 'DOCX',
  text: '文本', dataset: '数据集', code: '代码', analysis: '分析', chart: '图表', plan: '计划', execution_record: '执行记录',
  demo_stage: '演示阶段', demo_review_report: '演示审查报告',
  research_plan: '研究计划', review_report: '审查报告', review_synthesis: '审查汇总',
  analysis_contract: '执行契约', execution_attempt: '代码尝试', evaluation_report: '自动评估', stage_output: '阶段产物', experiment_audit: '实验审计', claim_verdicts: '主张判定',
  novelty_check: '文献查新', manuscript_audit: '稿件冷读审计', kill_argument: '致命反驳检查',
  method_confirmation: '设计确认', code_approval: '代码批准', human_execution: '人工任务',
}
const reasonLabels: Record<string, string> = {
  model_unavailable: '模型服务不可用', no_api_key: '尚未配置 API 密钥', budget_not_configured: '尚未配置预算',
  paid_calls_disabled: '付费调用未开启', timeout: '请求超时', rate_limited: '服务限流', unauthorized: '未授权',
}
const eventTypeLabels: Record<string, string> = {
  'project.created': '研究任务已创建', 'project.updated': '研究要求已更新', project_created: '研究任务已创建', project_create: '研究任务已创建',
  'run.created': '运行已登记', run_created: '运行已登记', run_started: '运行已开始', 'run.started': '运行已开始',
  stage_started: '阶段已开始', 'stage.started': '阶段已开始', stage_completed: '阶段已完成', 'stage.completed': '阶段已完成',
  waiting_user: '等待你的输入', 'run.waiting_user': '等待你的输入', waiting_resource: '等待资源', 'run.waiting_resource': '等待资源',
  run_failed: '运行失败', 'run.failed': '运行失败', artifact_created: '产物已生成', 'artifact.created': '产物已生成',
  source_added: '来源已登记', 'source.added': '来源已登记', inbox_created: '需要你的判断', 'inbox.created': '需要你的判断',
  'memory.updated': '研究记忆已更新', 'memory.missing': '研究记忆未更新', 'evidence.extracted': '证据已提取', 'evidence.added': '证据已登记',
  'search.completed': '文献检索完成', 'execution.attempt': '分析代码已运行', 'execution.fallback': '改用固定统计', 'execution.drift': '执行未覆盖设计',
  'assurance.experiment_audit': '实验完整性审计', 'assurance.claim_verdicts': '结果-主张判定', 'assurance.novelty_check': '文献查新检查',
  'assurance.manuscript_audit': '零上下文稿件审计', 'assurance.kill_argument': '致命反驳检查', 'assurance.manuscript_revised': '稿件自动返修',
  'assurance.review_converged': '复审收敛结束', 'assurance.review_cap_reached': '已达返修轮数上限', 'assurance.memory_clamped': '记忆按判定收紧',
  'source.oa_upgraded': '已拉取开放获取全文', 'artifact.stale_propagated': '按依赖图标记待复核', 'operation.reconciled': '未知调用已人工核对',
  'claim.extracted': '候选主张已提取入账', 'issue.extracted': '审查问题已导入', 'claim.semantic_prechecked': '主张语义预核验完成',
  'tool.read': '已读取资料', 'run.completed': '运行已结束', 'run.command': '运行操作', 'run.recovered': '运行已恢复', 'artifact.decision': '产物决定已记录',
}

function formatDate(value?: string) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

function humanStatus(value?: string) { return value ? (statusLabels[value] || value) : '状态未知' }
function humanKind(value?: string) { return value ? (kindLabels[value.toLowerCase()] || value) : '未分类' }
function humanReason(value?: string) { return value ? (reasonLabels[value] || value) : '服务端未提供原因' }
function humanEventType(value?: string) {
  const key = value?.trim().toLowerCase() || ''
  return eventTypeLabels[key] || value || '服务端事件'
}
function errorText(error: unknown) { return error instanceof ApiError ? error.message : error instanceof Error ? error.message : '发生未知错误，请重试。' }
function isActiveRun(status?: string) { return Boolean(status && activeRunStatuses.has(status)) }
function commandId() { return globalThis.crypto?.randomUUID?.() || `command-${Date.now()}-${Math.random().toString(16).slice(2)}` }
function stageFallback(): Stage[] { return Object.keys(stageNames).map(id => ({ id, title: stageNames[id], description: stageDescriptions[id], status: 'pending' })) }

function uploadProblem(files: File[]) {
  return files.filter(file => !supportedUploadExtensions.has(file.name.toLowerCase().split('.').pop() || ''))
}

function appendSupplement(goal: string, supplement: string) {
  return `${goal.trim()}\n\n补充要求：${supplement.trim()}`
}

function artifactHasContent(artifact: Artifact) {
  const files = artifact.metadata?.files
  return Boolean(artifact.content?.trim()) || (Array.isArray(files) && files.length > 0)
}

export function AgentWorkspace({ snapshot, activeStage, setActiveStage, onModal, onRefresh, setNotice, setError, onArtifact, onNavigate }: AgentWorkspaceProps) {
  const [supplement, setSupplement] = useState(() => requirementDrafts.get(snapshot.project.id) || '')
  const [savingRequirement, setSavingRequirement] = useState(false)
  const [runBusy, setRunBusy] = useState(false)
  const [uploadBusy, setUploadBusy] = useState(false)
  const [planExpanded, setPlanExpanded] = useState(false)
  const [feedExpanded, setFeedExpanded] = useState(false)
  const [showAllArtifacts, setShowAllArtifacts] = useState(false)
  const [startStage, setStartStage] = useState('S1')
  const fileInputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    setPlanExpanded(false)
    setFeedExpanded(false)
    setShowAllArtifacts(false)
  }, [snapshot.project.id])

  useEffect(() => { requirementDrafts.set(snapshot.project.id, supplement) }, [snapshot.project.id, supplement])

  const fallbackStages = stageFallback()
  const stages = fallbackStages.map(fallback => snapshot.stages.find(item => item.id === fallback.id) || fallback)
  const viewedStage = stages.find(item => item.id === activeStage) || stages[0]
  const latestRun = snapshot.runs[0]
  const activeRun = snapshot.runs.find(run => isActiveRun(run.status))
  const displayedRun = activeRun || latestRun
  const waiting = snapshot.inbox.filter(item => !['answered', 'resolved'].includes(item.status))
  const events = useMemo(() => [...snapshot.events].sort((a, b) => b.id - a.id), [snapshot.events])
  const artifacts = snapshot.artifacts.filter(artifactHasContent)
  const visibleArtifacts = showAllArtifacts ? artifacts : artifacts.slice(0, 3)
  const modelUnavailable = snapshot.project.mode === 'live' && snapshot.capabilities.model?.available === false
  const mutationBusy = savingRequirement || uploadBusy || runBusy

  function mutationBlockedNotice(action: string) {
    if (!activeRun) return false
    setNotice(`当前运行处于“${humanStatus(activeRun.status)}”，暂不能${action}。请前往运行记录继续或取消运行。`)
    onNavigate('runs')
    return true
  }

  async function saveRequirement() {
    const value = supplement.trim()
    if (!value || savingRequirement || uploadBusy || runBusy || mutationBlockedNotice('修改研究目标')) return
    setSavingRequirement(true)
    try {
      await api.updateProject(snapshot.project.id, {
        goal: appendSupplement(snapshot.project.goal, value),
        plan_version: snapshot.project.plan_version,
      })
      setSupplement('')
      setNotice('补充要求已保存；研究目标变化会触发计划与下游产物重新核对。')
      onRefresh()
    } catch (error) {
      setError(errorText(error))
    } finally {
      setSavingRequirement(false)
    }
  }

  async function runResearch() {
    if (runBusy || savingRequirement || uploadBusy || activeRun || modelUnavailable) return
    setRunBusy(true)
    try {
      const run = await api.run(snapshot.project.id, {
        command_id: commandId(),
        plan_version: snapshot.project.plan_version,
        max_steps: 7,
        start_stage: startStage,
      })
      setNotice(run.status === 'waiting_resource' ? '运行已登记，但当前等待所需资源。' : '运行已提交，状态以服务端记录为准。')
      onRefresh()
    } catch (error) {
      setError(errorText(error))
    } finally {
      setRunBusy(false)
    }
  }

  function handleComposerKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return
    if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') {
      event.preventDefault()
      void saveRequirement()
    }
  }

  async function chooseUpload(event: React.ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files || [])
    event.target.value = ''
    if (!files.length || uploadBusy || savingRequirement || runBusy || mutationBlockedNotice('上传资料')) return
    const rejected = uploadProblem(files)
    if (rejected.length) {
      setError(`暂不支持解析：${rejected.map(file => file.name).join('、')}。可上传 PDF、DOCX、Markdown、TXT、BibTeX、CSV、TSV、XLSX、Python 或 JSON。`)
      return
    }
    setUploadBusy(true)
    try {
      await api.uploadSources(snapshot.project.id, files)
      setNotice(`已登记 ${files.length} 个资料文件。`)
      onRefresh()
    } catch (error) {
      setError(errorText(error))
    } finally {
      setUploadBusy(false)
    }
  }

  return <div className="wb-workspace">
    <div className="wb-scroll-region">
    <section className="wb-intro" aria-labelledby="wb-project-title">
      <div className="wb-intro-copy">
        <span className="wb-context-line"><span className={`wb-mode-dot wb-mode-${snapshot.project.mode}`} />{snapshot.project.mode === 'demo' ? '演示工作区' : '真实工作区'} · {domainLabels[(snapshot.project.domain || 'general') as DomainId]}</span>
        <h1 id="wb-project-title">{snapshot.project.title}</h1>
        <p>{snapshot.project.goal || '请在下方补充研究目标，工作台会据此检查计划。'}</p>
      </div>
      <div className="wb-intro-meta">
        <span>计划版本 <b>v{snapshot.project.plan_version}</b></span>
        <button className="wb-refresh-button" onClick={onRefresh} aria-label="刷新项目数据" title="刷新项目数据"><RefreshCw size={16} /></button>
      </div>
    </section>

    {modelUnavailable && <section className="wb-config-alert" role="status">
      <AlertCircle size={18} aria-hidden="true" />
      <div><strong>模型服务暂不可用</strong><span>{humanReason(snapshot.capabilities.model?.reason)}。需要配置完成后才能推进研究。</span></div>
      <button onClick={() => onNavigate('settings')}><Settings2 size={15} />前往设置</button>
    </section>}

    <section className="wb-main-flow">
      <section className="wb-panel wb-plan-panel" aria-labelledby="wb-plan-title">
        <div className="wb-panel-heading">
          <h2 id="wb-plan-title">研究阶段</h2>
          <button className="wb-ghost-button" onClick={() => setPlanExpanded(value => !value)} aria-expanded={planExpanded}>{planExpanded ? '收起计划' : '展开全部阶段'}<ChevronDown size={15} className={planExpanded ? 'wb-rotated' : ''} /></button>
        </div>
        <div className="wb-stage-stepper" role="list" aria-label="七阶段进度概览">
          {stages.map(item => (
            <button
              key={item.id}
              type="button"
              className={`wb-stepper-pill status-${item.status || 'pending'} ${item.id === activeStage ? 'is-active' : ''}`}
              onClick={() => setActiveStage(item.id)}
              title={`${item.id} ${item.title || stageNames[item.id]} · ${humanStatus(item.status)}`}
            >
              <span className="wb-stepper-dot" />
              <span className="wb-stepper-code">{item.id}</span>
              <span className="wb-stepper-name">{shortStageLabels[item.id] || item.title || stageNames[item.id] || item.id}</span>
            </button>
          ))}
        </div>
        <button className="wb-current-stage" onClick={() => setPlanExpanded(value => !value)} aria-expanded={planExpanded} aria-label={`查看阶段：${viewedStage?.title || activeStage}`}>
          <span className={`wb-stage-mark wb-stage-${viewedStage?.status || 'pending'}`}><span>{viewedStage ? String(stages.indexOf(viewedStage) + 1).padStart(2, '0') : '—'}</span></span>
          <span className="wb-current-stage-copy"><strong>{viewedStage?.title || stageNames[activeStage] || '阶段'}</strong><small>{viewedStage?.description || stageDescriptions[activeStage] || '服务端尚未返回阶段描述。'}</small></span>
          <span className={`wb-status wb-status-${viewedStage?.status || 'pending'}`}>{humanStatus(viewedStage?.status)}</span>
          <ChevronDown size={17} className={planExpanded ? 'wb-rotated' : ''} />
        </button>
        {planExpanded && <div className="wb-stage-list">{stages.map((item, index) => <button key={item.id} className={`wb-stage-row ${item.id === activeStage ? 'is-current' : ''}`} onClick={() => setActiveStage(item.id)}>
          <span className={`wb-stage-index wb-stage-${item.status}`}>{String(index + 1).padStart(2, '0')}</span>
          <span className="wb-stage-row-copy"><strong>{item.title || stageNames[item.id] || item.id}</strong><small>{item.description || stageDescriptions[item.id]}</small></span>
          <span className={`wb-status wb-status-${item.status}`}>{humanStatus(item.status)}</span><ChevronRight size={15} />
        </button>)}</div>}
      </section>

      <section className="wb-panel wb-feed-panel" aria-labelledby="wb-feed-title">
        <div className="wb-panel-heading">
          <h2 id="wb-feed-title">工作记录</h2>
          <span className="wb-feed-count">{events.length} 条</span>
        </div>
        {events.length ? <div className="wb-feed-list">{events.slice(0, feedExpanded ? events.length : 4).map(event => <article className="wb-feed-item" key={event.id}>
          <span className="wb-feed-dot" /><div><div className="wb-feed-meta"><span>{humanEventType(event.type)}</span><time>{formatDate(event.created_at)}</time></div><p>{({ 'Project created': '研究任务已创建。', 'Project updated': '研究目标与计划版本已更新。', 'Source added': '已登记资料来源，可继续阅读与摘录。', 'Artifact created': '新产物已保存，可在右侧预览。', 'Run created': '运行记录已创建并加入队列。', 'Run completed': '本轮运行已完成。' } as Record<string, string>)[event.message] || event.message}</p></div>
        </article>)}{events.length > 4 && <button className="wb-inline-action" onClick={() => setFeedExpanded(value => !value)}>{feedExpanded ? '收起工作记录' : `查看全部 ${events.length} 条记录`}<ChevronDown size={14} className={feedExpanded ? 'wb-rotated' : ''} /></button>}</div> : <div className="wb-empty"><Clock3 size={17} /><span>服务端尚未记录工作事件</span><small>推进研究后，真实事件会出现在这里。</small></div>}
        {displayedRun && <div className="wb-run-line"><span className={`wb-run-dot wb-run-${displayedRun.status}`} /><span>{activeRun ? '当前运行：' : '最近运行：'}{humanStatus(displayedRun.status)}</span><span className="wb-run-version">计划 v{displayedRun.plan_version} · {formatDate(displayedRun.started_at)}</span>{activeRun && <button className="wb-run-action" onClick={() => onNavigate('runs')}>前往运行记录</button>}</div>}
      </section>

      {waiting.length > 0 && <section className="wb-panel wb-inbox-panel" aria-labelledby="wb-inbox-title">
        <div className="wb-panel-heading"><h2 id="wb-inbox-title">待处理输入</h2><span className="wb-inbox-number">{waiting.length}</span></div>
        <div className="wb-inbox-list">{waiting.map(item => <InboxCard key={item.id} item={item} project={snapshot.project} onAnswered={onRefresh} onError={setError} />)}</div>
      </section>}

      {snapshot.project.mode === 'live' && <ResearchInsights snapshot={snapshot} onArtifact={onArtifact} onError={setError} />}

      {artifacts.length > 0 && <section className="wb-artifacts-light" aria-labelledby="wb-artifact-title">
        <div className="wb-light-heading"><h2 id="wb-artifact-title">最新产物</h2>{artifacts.length > 3 && <button className="wb-inline-action" onClick={() => setShowAllArtifacts(value => !value)}>{showAllArtifacts ? '只看最近三项' : `查看全部 ${artifacts.length} 项`}<ChevronDown size={14} className={showAllArtifacts ? 'wb-rotated' : ''} /></button>}</div>
        <div className="wb-artifact-list">{visibleArtifacts.map(artifact => <button key={artifact.id} className="wb-artifact-row" onClick={() => onArtifact(artifact)}><span className="wb-artifact-icon"><FileText size={15} /></span><span className="wb-artifact-copy"><strong>{artifact.title}</strong><small>{humanKind(artifact.kind)} · v{artifact.version} · {formatDate(artifact.created_at)}</small></span><span className={`wb-artifact-state ${artifact.stale ? 'is-stale' : ''}`}>{artifact.stale ? '待复核' : artifact.acceptance_status === 'pending' ? '待审阅' : humanStatus(artifact.acceptance_status || 'draft')}</span><ChevronRight size={15} /></button>)}</div>
      </section>}
    </section>

    <section className="wb-quick-actions" aria-label="快捷操作">
      <span className="wb-quick-label">开始下一步</span>
      <button disabled={mutationBusy || Boolean(activeRun)} onClick={() => onModal('search')}><Search size={15} />搜索来源</button>
      <button disabled={mutationBusy || Boolean(activeRun)} onClick={() => onModal('text')}><MessageSquarePlus size={15} />登记文本</button>
      <button onClick={() => fileInputRef.current?.click()} disabled={mutationBusy || Boolean(activeRun)}><FolderUp size={15} />{uploadBusy ? '上传中…' : '上传资料'}</button>
      <button onClick={() => onNavigate('manuscript')}><FileText size={15} />打开稿件</button>
      <input ref={fileInputRef} className="wb-visually-hidden" type="file" multiple accept=".pdf,.docx,.md,.markdown,.txt,.bib,.csv,.tsv,.xlsx,.py,.json" onChange={chooseUpload} />
    </section>

    </div>
    <section className="wb-composer" aria-labelledby="wb-composer-title">
      <div className="wb-composer-top"><h2 id="wb-composer-title">告诉研究 Agent 下一步要求</h2><Sparkles size={19} /></div>
      <textarea disabled={mutationBusy} value={supplement} onChange={event => setSupplement(event.target.value)} onKeyDown={handleComposerKeyDown} placeholder="例如：补充说明样本排除标准，并在下一轮检查中保留原始证据定位。" aria-label="补充研究要求" />
      {activeRun && <div className="wb-run-guard"><span>当前运行处于“{humanStatus(activeRun.status)}”，目标修改与资料上传已暂停。</span><button onClick={() => onNavigate('runs')}>前往运行记录以继续或取消</button></div>}
      <div className="wb-composer-foot"><span>⌘ / Ctrl + Enter 保存要求 · 研究目标变化会触发计划重新核对</span><div><button className="wb-save-button" disabled={!supplement.trim() || mutationBusy || Boolean(activeRun)} onClick={() => void saveRequirement()}>{savingRequirement ? <LoaderCircle size={15} className="wb-spin" /> : <Check size={15} />}保存要求</button>{!activeRun && <label className="wb-start-stage"><span>从</span><select value={startStage} disabled={mutationBusy} onChange={event => setStartStage(event.target.value)} aria-label="选择开始阶段">{stages.map(item => <option key={item.id} value={item.id}>{item.id} {stageNames[item.id]}</option>)}</select></label>}{activeRun ? <button className="wb-run-button" onClick={() => onNavigate('runs')}>{humanStatus(activeRun.status)} · 查看运行</button> : <button className="wb-run-button" disabled={mutationBusy || modelUnavailable} onClick={() => void runResearch()}>{runBusy ? <LoaderCircle size={15} className="wb-spin" /> : <Play size={15} />}{runBusy ? '提交中…' : '推进研究'}</button>}</div></div>
    </section>

    <details className="wb-time-details">
      <summary><span><Clock3 size={17} />人工用时</span><small>记录准备、检查和返工</small></summary>
      <div className="wb-timelog"><TimeLog projectId={snapshot.project.id} onError={setError} /></div>
    </details>
  </div>
}

function InboxCard({ item, project, onAnswered, onError }: { item: InboxItem; project: Project; onAnswered: () => void; onError: (message: string) => void }) {
  const [value, setValue] = useState(item.answer || item.options[0]?.value || '')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const needsReason = value === 'change'
  const richQuestion = item.kind === 'code_approval' || item.kind === 'method_confirmation'
  const submit = async () => {
    if (!value.trim() || busy || (needsReason && !reason.trim())) return
    setBusy(true)
    try {
      await api.answerInbox(item.id, { value, reason: needsReason ? reason.trim() : undefined, plan_version: project.plan_version, command_id: commandId() })
      onAnswered()
    } catch (error) {
      onError(errorText(error))
    } finally {
      setBusy(false)
    }
  }
  return <article className="wb-inbox-card">
    <div className="wb-inbox-card-meta"><span>{humanKind(item.kind) || '需要选择'}</span><time>{formatDate(item.created_at)}</time></div>
    <h3>{item.title}</h3>{richQuestion ? <div className="wb-inbox-rich markdown-preview"><ReactMarkdown>{item.question}</ReactMarkdown></div> : <p>{item.question}</p>}
    {item.options.length ? <div className="wb-option-list">{item.options.map(option => <label key={option.value} className={value === option.value ? 'is-selected' : ''}><input type="radio" name={`wb-inbox-${item.id}`} value={option.value} checked={value === option.value} onChange={event => setValue(event.target.value)} />{option.label}</label>)}</div> : <input className="wb-text-input" value={value} onChange={event => setValue(event.target.value)} onKeyDown={event => { if (event.nativeEvent.isComposing || event.keyCode === 229) return; if (event.key === 'Enter') { event.preventDefault(); void submit() } }} placeholder="填写回答" />}
    {needsReason && <textarea className="wb-reason-input" value={reason} onChange={event => setReason(event.target.value)} placeholder="写明需要修改的设计内容，例如：改用配对 t 检验；排除缺失 outcome 的样本。" aria-label="修改理由" />}
    <button className="wb-submit-answer" disabled={!value.trim() || busy || (needsReason && !reason.trim())} onClick={() => void submit()}>{busy ? <LoaderCircle size={14} className="wb-spin" /> : <Send size={14} />}提交选择</button>
  </article>
}

export default AgentWorkspace
