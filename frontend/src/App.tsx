import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import {
  Archive, ArrowDownToLine, ArrowLeft, ArrowRight, BookOpen, Check, ChevronDown, ChevronRight, CircleAlert, CirclePause,
  CirclePlay, ClipboardCheck, Database, Download, FileArchive, FileText, FlaskConical, FolderOpen, Gauge, HelpCircle,
  Inbox, LayoutPanelLeft, ListChecks, LoaderCircle, Menu, Moon, PanelRight, Pause, Pencil, Play, Plus, RefreshCw, Search,
  Send, Settings as SettingsIcon, ShieldCheck, Square, Sun, Upload, X, Zap, Orbit, MessageSquare, Blocks, PanelLeftClose,
} from 'lucide-react'
import { api, ApiError, type SearchError } from './api'
import type { Artifact, Capabilities, InboxItem, Mode, Project, Settings, Snapshot, Source, Stage, Run } from './types'
import { domainLabels, modeLabels, stageDescriptions, stageNames, statusLabels, type DomainId } from './types'
import { ManuscriptView } from './ManuscriptView'
import { SettingsView as SettingsViewPage } from './SettingsView'
import { AgentWorkspace } from './AgentWorkspace'
import { AgentHome, SkillsView } from './AgentHome'
import { SidebarShell } from './vendor/eigent/SidebarShell'

type View = 'home' | 'workspace' | 'sources' | 'runs' | 'manuscript' | 'settings' | 'skills'

const iconByView: Record<View, typeof LayoutPanelLeft> = { home: Plus, workspace: MessageSquare, sources: BookOpen, runs: Gauge, manuscript: FileText, settings: SettingsIcon, skills: Blocks }
const viewLabels: Record<View, string> = { home: '新建研究任务', workspace: '任务工作区', sources: '资料与证据', runs: '运行记录', manuscript: '稿件与修改', settings: '模型与设置', skills: '科研技能' }

function formatDate(value?: string) {
  if (!value) return '—'
  const d = new Date(value)
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString('zh-CN', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}
function money(value?: number | null) { return value == null ? '—' : `$${Number(value).toFixed(4)}` }
function errorText(error: unknown) { return error instanceof ApiError ? error.message : '发生未知错误，请重试。' }
function isTerminal(status?: string) { return ['completed', 'failed', 'cancelled'].includes(status || '') }
const kindLabels: Record<string, string> = { manuscript: '稿件', document: '文档', literature: '文献', article: '文章', pdf: 'PDF', docx: 'DOCX', text: '文本', dataset: '数据集', code: '代码', analysis: '分析', chart: '图表', plan: '计划', demo_stage: '演示阶段', demo_review_report: '演示审查报告', review_report: '审查报告', review_synthesis: '审查汇总', execution_record: '执行记录', research_plan: '研究计划', analysis_contract: '执行契约', execution_attempt: '代码尝试', evaluation_report: '自动评估', stage_output: '阶段产物', experiment_audit: '实验审计', claim_verdicts: '主张判定' }
const reasonLabels: Record<string, string> = { model_unavailable: '模型服务不可用', executor_unavailable: '执行器不可用', search_unavailable: '检索服务不可用', documents_unavailable: '文档处理不可用', no_api_key: '尚未配置 API 密钥', budget_not_configured: '尚未配置预算', paid_calls_disabled: '付费调用未开启', unauthorized: '未授权', timeout: '请求超时', rate_limited: '服务限流', parse_error: '解析失败' }
function humanStatus(value?: string) { return value ? (statusLabels[value] || value) : '状态未知' }
function humanAcceptanceStatus(value?: string) { return value === 'pending' ? '待审阅' : humanStatus(value) }
function humanKind(value?: string) { return value ? (kindLabels[value.toLowerCase()] || value) : '未分类' }
function humanReason(value?: string) { return value ? (reasonLabels[value] || value) : '服务端未提供原因' }
function searchErrorText(error: SearchError) {
  if (typeof error === 'string') return error
  const provider = error.provider ? `${error.provider}：` : ''
  const message = error.message || humanReason(error.code)
  return `${provider}${message}${error.uncertain ? '（状态不确定，需核对）' : ''}`
}
const supportedUploadExtensions = new Set(['pdf', 'docx', 'md', 'markdown', 'txt', 'bib', 'csv', 'tsv', 'xlsx', 'py', 'json'])
function unsupportedFiles(files: File[]) { return files.filter(file => { const extension = file.name.toLowerCase().split('.').pop() || ''; return !supportedUploadExtensions.has(extension) }) }

function App() {
  const [boot, setBoot] = useState<{ capabilities: Capabilities; settings: Settings } | null>(null)
  const [projects, setProjects] = useState<Project[]>([])
  const [selectedId, setSelectedId] = useState<string>('')
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [view, setView] = useState<View>('home')
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const [projectQuery, setProjectQuery] = useState('')
  const [activeStage, setActiveStage] = useState('S1')
  const [rightOpen, setRightOpen] = useState(() => window.innerWidth > 1180)
  const [loading, setLoading] = useState(true)
  const [snapshotLoading, setSnapshotLoading] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [modal, setModal] = useState<'new' | 'text' | 'evidence' | 'search' | 'restore' | null>(null)
  const [refreshKey, setRefreshKey] = useState(0)
  const [evidenceSourceId, setEvidenceSourceId] = useState('')
  const [artifactPreview, setArtifactPreview] = useState<Artifact | null>(null)
  const [theme, setTheme] = useState<'light' | 'dark'>(() => {
    try { return localStorage.getItem('research-agent-theme') === 'dark' ? 'dark' : 'light' } catch { return 'light' }
  })
  const snapshotRequest = useRef(0)
  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try { localStorage.setItem('research-agent-theme', theme) } catch { /* ignore storage errors */ }
  }, [theme])
  useEffect(() => {
    const before = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const getNodes = () => Array.from(document.querySelectorAll<HTMLElement>('.left-rail button:not(:disabled), .left-rail input')).filter(node => node.getClientRects().length)
    if (sidebarOpen) getNodes()[0]?.focus()
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { setSidebarOpen(false); setRightOpen(false) }
      if (event.key !== 'Tab' || !sidebarOpen) return
      const nodes = getNodes(); const first = nodes[0]; const last = nodes[nodes.length - 1]
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last?.focus() }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first?.focus() }
    }
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('keydown', onKey); if (sidebarOpen) before?.focus() }
  }, [sidebarOpen])
  useEffect(() => {
    const narrow = window.matchMedia('(max-width: 1180px)')
    const collapse = () => { if (narrow.matches) setRightOpen(false) }
    collapse(); narrow.addEventListener('change', collapse)
    return () => narrow.removeEventListener('change', collapse)
  }, [])

  const loadProjects = useCallback(async () => {
    try {
      const rows = await api.projects()
      setProjects(rows)
      setSelectedId(current => rows.some(project => project.id === current) ? current : (rows[0]?.id || ''))
    } catch (e) { setError(errorText(e)) }
  }, [])

  useEffect(() => {
    let alive = true
    ;(async () => {
      try {
        const data = await api.bootstrap()
        if (!alive) return
        setBoot({ capabilities: data.capabilities, settings: data.settings })
        await loadProjects()
      } catch (e) { if (alive) setError(errorText(e)) }
      finally { if (alive) setLoading(false) }
    })()
    return () => { alive = false }
  }, [loadProjects])

  const loadSnapshot = useCallback(async () => {
    if (!selectedId) { setSnapshot(null); return }
    const requestId = ++snapshotRequest.current
    const projectId = selectedId
    setSnapshotLoading(true)
    try {
      const next = await api.project(projectId)
      if (requestId !== snapshotRequest.current || projectId !== selectedId) return
      setSnapshot(next); setError('')
    }
    catch (e) { if (requestId === snapshotRequest.current && projectId === selectedId) { setError(errorText(e)); setSnapshot(null) } }
    finally { setSnapshotLoading(false) }
  }, [selectedId])
  useEffect(() => { void loadSnapshot() }, [loadSnapshot, refreshKey])

  const latestRun = snapshot?.runs?.[0]
  useEffect(() => {
    if (!selectedId || !latestRun || !['queued', 'running', 'stopping'].includes(latestRun.status)) return
    const timer = window.setInterval(() => void loadSnapshot(), 4500)
    return () => window.clearInterval(timer)
  }, [selectedId, latestRun?.id, latestRun?.status, loadSnapshot])

  const selectProject = (id: string) => { snapshotRequest.current += 1; if (id !== selectedId) setSnapshot(null); setSelectedId(id); setActiveStage('S1'); setView('workspace'); setSidebarOpen(false); setError(''); setNotice(''); setArtifactPreview(null) }
  const refresh = () => { setRefreshKey(key => key + 1); void loadProjects(); void api.capabilities().then(capabilities => setBoot(current => current ? { ...current, capabilities } : current)).catch(() => {}) }
  const handleCreated = (project: Project, warning?: string) => { snapshotRequest.current += 1; setSnapshot(null); setView('workspace'); setArtifactPreview(null); setActiveStage('S1'); setSidebarOpen(false); setProjects(rows => [project, ...rows.filter(p => p.id !== project.id)]); setSelectedId(project.id); setModal(null); setNotice(warning || '研究任务已创建，可添加资料并继续工作。') }

  const navigate = (next: View) => { setView(next); setSidebarOpen(false); setNotice('') }
  const hasProjectView = !!snapshot && !['home', 'skills', 'settings'].includes(view)
  const visibleProjects = projects.filter(project => `${project.title} ${project.goal}`.toLowerCase().includes(projectQuery.toLowerCase()))
  if (loading) return <LoadingScreen label="正在连接本地研究服务" />
  return (
    <div className={`app-shell workbuddy-shell ${sidebarOpen ? 'sidebar-open' : ''}`}>
      {sidebarOpen && <button className="sidebar-scrim" aria-label="关闭任务导航" onClick={() => setSidebarOpen(false)} />}
      <SidebarShell className="left-rail" ariaLabel="研究任务导航">
        <div className="rail-brand"><button className="brand-lockup" onClick={() => navigate('home')} aria-label="科研搭子首页"><span className="rail-brand-mark"><Orbit size={18} strokeWidth={1.9} /></span><span>科研搭子<small>Research Workspace</small></span></button><button className="icon-btn mobile-sidebar-close" onClick={() => setSidebarOpen(false)} aria-label="收起任务导航"><PanelLeftClose size={18} /></button></div>
        <button className={`new-task-button ${view === 'home' ? 'selected' : ''}`} onClick={() => navigate('home')}><Plus size={18} />新建研究任务</button>
        <nav className="primary-navigation" aria-label="工作区导航">
          {(['workspace', 'sources', 'manuscript', 'runs', 'skills'] as View[]).map(key => { const Icon = iconByView[key]; return <button key={key} aria-current={view === key ? 'page' : undefined} className={`rail-link ${view === key ? 'selected' : ''}`} disabled={key !== 'skills' && !selectedId} onClick={() => navigate(key)}><Icon size={17} /><span>{viewLabels[key]}</span>{key === 'skills' && <small>{(snapshot?.capabilities || boot?.capabilities)?.skills?.length || 0}</small>}</button> })}
        </nav>
        <div className="rail-divider" />
        <div className="rail-heading"><span>研究任务</span><button className="small-icon" aria-label="自定义新建项目" title="自定义新建项目" onClick={() => { setSidebarOpen(false); setModal('new') }}><Plus size={15} /></button></div>
        <label className="task-search"><Search size={14} /><input aria-label="搜索研究任务" placeholder="搜索任务" value={projectQuery} onChange={event => setProjectQuery(event.target.value)} />{projectQuery && <button aria-label="清空任务搜索" onClick={() => setProjectQuery('')}><X size={13} /></button>}</label>
        <div className="rail-projects">{(!projectQuery || visibleProjects.length > 0) && <ProjectPicker projects={visibleProjects} selectedId={view === 'home' ? '' : selectedId} onSelect={selectProject} onNew={() => navigate('home')} />}{projectQuery && !visibleProjects.length && <p className="search-empty">没有匹配的任务，试试其他关键词。</p>}</div>
        <div className="rail-spacer" />
        <div className="rail-bottom"><button className="rail-link" onClick={() => { setSidebarOpen(false); setModal('restore') }}><Archive size={17} />恢复项目备份</button><button className={`rail-link ${view === 'settings' ? 'selected' : ''}`} onClick={() => navigate('settings')}><SettingsIcon size={17} />模型与设置</button><div className="local-profile"><span className="avatar">李</span><span><strong>个人科研工作区</strong><small>本地保存</small></span><span className="local-indicator" title="本地服务已连接" /></div></div>
      </SidebarShell>
      <div className="wb-main-frame">
        <header className="topbar">
          <div className="workspace-breadcrumb"><button className="icon-btn mobile-sidebar-toggle" onClick={() => setSidebarOpen(true)} aria-label="打开任务导航"><Menu size={19} /></button><span>{['home','skills','settings'].includes(view) ? viewLabels[view] : snapshot?.project.title || '研究任务'}</span>{hasProjectView && view !== 'workspace' && <><ChevronRight size={14} /><small>{viewLabels[view]}</small></>}</div>
          <div className="top-actions">{hasProjectView && snapshot && <span className={`mode-chip mode-${snapshot.project.mode}`}><span />{modeLabels[snapshot.project.mode]}任务</span>}<button className="icon-btn" aria-label={theme === 'dark' ? '切换为浅色模式' : '切换为深色模式'} title={theme === 'dark' ? '切换为浅色模式' : '切换为深色模式'} onClick={() => setTheme(current => current === 'dark' ? 'light' : 'dark')}>{theme === 'dark' ? <Sun size={16} /> : <Moon size={16} />}</button><button className="icon-btn" aria-label="刷新数据" onClick={refresh} title="刷新数据"><RefreshCw size={16} /></button>{hasProjectView && <button className={`icon-btn ${rightOpen ? 'is-active' : ''}`} aria-label={rightOpen ? '收起结果面板' : '打开结果面板'} aria-expanded={rightOpen} onClick={() => setRightOpen(value => !value)} title="文件与结果"><PanelRight size={18} /></button>}<span className="local-tag"><span className="live-dot" />本地</span></div>
        </header>
        <div className={`body-shell ${hasProjectView && rightOpen ? 'has-inspector' : ''}`}>
          <main className={`main-canvas view-${view}`}>
            {error && <ErrorBanner message={error} onClose={() => setError('')} onRetry={refresh} />}
            {notice && <div className="notice-banner" role="status"><Check size={15} /><span>{notice}</span><button onClick={() => setNotice('')} aria-label="关闭提示"><X size={14} /></button></div>}
            <div hidden={view !== 'home'} className="home-host"><AgentHome onCreated={handleCreated} onError={setError} onSettings={() => navigate('settings')} onSkills={() => navigate('skills')} projects={projects} onSelectProject={selectProject} capabilities={snapshot?.capabilities || boot?.capabilities} /></div>
            {view === 'home' ? null              : view === 'skills' ? <SkillsView capabilities={snapshot?.capabilities || boot?.capabilities} />
              : view === 'settings' ? <SettingsViewPage key={selectedId} snapshot={snapshot || undefined} initialCapabilities={boot?.capabilities} onRefresh={refresh} setNotice={setNotice} setError={setError} />
              : !selectedId ? <EmptyProject onNew={() => navigate('home')} onDemo={async () => { try { handleCreated(await api.demo()) } catch (e) { setError(errorText(e)) } }} />
              : snapshot ? <>{snapshotLoading && <div className="loading-line"><LoaderCircle size={14} className="spin" />正在同步…</div>}{view === 'workspace' ? <AgentWorkspace key={snapshot.project.id} snapshot={snapshot} activeStage={activeStage} setActiveStage={setActiveStage} onModal={setModal} onRefresh={refresh} setNotice={setNotice} setError={setError} onArtifact={setArtifactPreview} onNavigate={navigate} /> : <ViewContent key={`${snapshot.project.id}-${view}`} view={view} onEvidence={id => { setEvidenceSourceId(id); setModal('evidence') }} snapshot={snapshot} activeStage={activeStage} setActiveStage={setActiveStage} onRefresh={refresh} onModal={setModal} setNotice={setNotice} setError={setError} onArtifact={setArtifactPreview} onNavigate={navigate} />}</>
              : <LoadingScreen label="正在载入研究任务" compact />}
          </main>
          {hasProjectView && rightOpen && snapshot && <ResultPanel key={snapshot.project.id} snapshot={snapshot} onClose={() => setRightOpen(false)} onSelectSource={() => navigate('sources')} onArtifact={setArtifactPreview} onManuscript={() => navigate('manuscript')} />}
        </div>
      </div>
      {modal === 'new' && <NewProjectModal onClose={() => setModal(null)} onCreated={handleCreated} onError={setError} />}
      {modal === 'text' && snapshot && <TextSourceModal projectId={snapshot.project.id} onClose={() => setModal(null)} onSaved={() => { setModal(null); setNotice('文本资料已登记。'); refresh() }} onError={setError} />}
      {modal === 'search' && snapshot && <SearchModal projectId={snapshot.project.id} onClose={() => setModal(null)} onSaved={() => { setModal(null); setNotice('检索结果已登记为来源。'); refresh() }} onError={setError} />}
      {modal === 'evidence' && snapshot && <EvidenceModal initialSourceId={evidenceSourceId} projectId={snapshot.project.id} sources={snapshot.sources} onClose={() => setModal(null)} onSaved={() => { setModal(null); setNotice('证据摘录已保存。'); refresh() }} onError={setError} />}
      {modal === 'restore' && <RestoreModal onClose={() => setModal(null)} onRestored={handleCreated} onError={setError} />}
      {artifactPreview && <ArtifactDetailModal artifact={artifactPreview} onClose={() => setArtifactPreview(null)} />}
    </div>
  )
}

function LoadingScreen({ label, compact = false }: { label: string; compact?: boolean }) { return <div className={compact ? 'loading-screen compact' : 'loading-screen'}><LoaderCircle size={22} className="spin" /><span>{label}</span></div> }
function ErrorBanner({ message, onClose, onRetry }: { message: string; onClose: () => void; onRetry?: () => void }) { return <div className="error-banner"><CircleAlert size={16} /><span>{message}</span>{onRetry && <button className="error-retry" onClick={onRetry}>重试</button>}<button onClick={onClose} aria-label="关闭错误"><X size={14} /></button></div> }

function ProjectPicker({ projects, selectedId, onSelect, onNew }: { projects: Project[]; selectedId: string; onSelect: (id: string) => void; onNew: () => void }) {
  return <div className="project-list">{projects.length ? projects.map(project => <button key={project.id} className={`project-row ${project.id === selectedId ? 'selected' : ''}`} onClick={() => onSelect(project.id)}><span className={`project-glyph ${project.mode}`} /> <span className="project-row-copy"><strong>{project.title}</strong><small>{project.goal || '尚未填写研究目标'}</small></span><ChevronRight size={14} className="row-chevron" /></button>) : <div className="rail-empty">还没有项目<br /><button onClick={onNew}>创建第一个项目</button></div>}</div>
}

function EmptyProject({ onNew, onDemo }: { onNew: () => void; onDemo: () => void }) {
  return <div className="empty-project"><div className="specimen-glyph" aria-hidden="true"><span>R</span><i /><b /></div><h1>从一个研究问题开始</h1><p>建立项目后，目标、资料、执行状态与稿件版本会在同一张工作台上持续留痕。</p><div className="empty-actions"><button className="primary-btn" onClick={onNew}><Plus size={16} /> 新建项目</button><button className="quiet-btn" onClick={onDemo}><Zap size={16} /> 查看演示项目</button></div><div className="empty-note"><ShieldCheck size={15} />演示项目必须由本地服务创建，界面不会预填研究成果。</div></div>
}

function ViewContent({ view, onEvidence, snapshot, activeStage, setActiveStage, onRefresh, onModal, setNotice, setError, onArtifact, onNavigate }: { view: View; onEvidence: (id: string) => void; snapshot: Snapshot; activeStage: string; setActiveStage: (id: string) => void; onRefresh: () => void; onModal: (value: 'new' | 'text' | 'evidence' | 'search' | 'restore' | null) => void; setNotice: (value: string) => void; setError: (value: string) => void; onArtifact: (artifact: Artifact) => void; onNavigate: (view: View) => void }) {
  if (view === 'sources') return <SourcesView snapshot={snapshot} onEvidence={onEvidence} onModal={onModal} setNotice={setNotice} setError={setError} onRefresh={onRefresh} />
  if (view === 'runs') return <RunsView snapshot={snapshot} onRefresh={onRefresh} setNotice={setNotice} setError={setError} onSettings={() => onNavigate('settings')} />
  if (view === 'manuscript') return <ManuscriptView snapshot={snapshot} onRefresh={onRefresh} setNotice={setNotice} setError={setError} />
  if (view === 'settings') return <SettingsViewPage snapshot={snapshot} onRefresh={onRefresh} setNotice={setNotice} setError={setError} />
  return null
}

function ArtifactRow({ artifact, onClick }: { artifact: Artifact; onClick: () => void }) { return <button className="artifact-row" onClick={onClick}><span className="artifact-icon"><FileText size={15} /></span><span className="artifact-copy"><strong>{artifact.title}</strong><small>{humanKind(artifact.kind)} · v{artifact.version} · {formatDate(artifact.created_at)}</small></span><span className={`state-pill ${artifact.stale ? 'warn' : ''}`}>{artifact.stale ? '待复核' : humanAcceptanceStatus(artifact.acceptance_status || 'draft')}</span><ChevronRight size={15} /></button> }

type ArtifactFile = { name: string; label?: string; mime?: string; size?: number }
function artifactFiles(metadata?: Record<string, unknown>): ArtifactFile[] {
  const raw = metadata?.files
  if (!Array.isArray(raw)) return []
  return raw.flatMap(item => {
    if (typeof item === 'string') return [{ name: item }]
    if (!item || typeof item !== 'object') return []
    const value = item as Record<string, unknown>
    const name = typeof value.name === 'string' ? value.name : typeof value.filename === 'string' ? value.filename : ''
    if (!name) return []
    return [{ name, label: typeof value.label === 'string' ? value.label : undefined, mime: typeof value.mime === 'string' ? value.mime : undefined, size: typeof value.bytes === 'number' ? value.bytes : typeof value.size === 'number' ? value.size : undefined }]
  })
}

function ArtifactDetailModal({ artifact, onClose }: { artifact: Artifact; onClose: () => void }) {
  const files = artifactFiles(artifact.metadata)
  return <Modal title="产物详情" onClose={onClose}><div className="artifact-detail-head"><span className="detail-label">{humanKind(artifact.kind)} · {artifact.stage || '未分配阶段'}</span><strong>{artifact.title}</strong><small>版本 {artifact.version} · {formatDate(artifact.created_at)}</small></div><div className="artifact-detail-status"><span><b>依据状态</b>{humanStatus(artifact.evidence_status || 'unknown')}</span><span><b>用户选择</b>{humanAcceptanceStatus(artifact.acceptance_status || 'draft')}</span><span><b>失效</b>{artifact.stale ? '待复核' : '当前版本'}</span></div><label>内容预览<div className="artifact-content-preview">{artifact.content || '服务端未返回可读内容。'}</div></label>{files.length > 0 && <label>可下载文件<div className="artifact-files">{files.map(file => <a key={file.name} className="artifact-file" href={`/api/projects/${encodeURIComponent(artifact.project_id)}/artifact-files/${encodeURIComponent(artifact.id)}/${encodeURIComponent(file.name)}`} download><Download size={14} /><span><strong>{file.label || file.name}</strong><small>{file.mime || '服务端文件'}{file.size != null ? ` · ${file.size.toLocaleString()} bytes` : ''}</small></span></a>)}</div></label>}<label>依赖与元数据<div className="artifact-meta-box"><strong>依赖</strong><span>{artifact.dependencies?.length ? artifact.dependencies.join('、') : '暂无登记依赖'}</span><strong>指纹</strong><span className="mono">{artifact.sha256 || '未返回'}</span><strong>元数据</strong><pre>{artifact.metadata && Object.keys(artifact.metadata).length ? JSON.stringify(artifact.metadata, null, 2) : '暂无附加元数据'}</pre></div></label><div className="modal-actions"><button className="primary-btn" onClick={onClose}><Check size={14} />关闭详情</button></div></Modal>
}

function ResultPanel({ snapshot, onClose, onSelectSource, onArtifact, onManuscript }: { snapshot: Snapshot; onClose: () => void; onSelectSource: () => void; onArtifact: (artifact: Artifact) => void; onManuscript: () => void }) {
  const [tab, setTab] = useState<'files' | 'evidence'>('files')
  const [inspectedId, setInspectedId] = useState<string>('')
  const inspected = snapshot.artifacts.find(artifact => artifact.id === inspectedId)
  return <aside className="result-panel" aria-label="文件与结果">
    <div className="result-panel-header"><h2>文件与结果</h2><button className="icon-btn" aria-label="关闭结果面板" onClick={onClose}><X size={17} /></button></div>
    <div className="result-panel-tabs" role="tablist" aria-label="结果面板视图"><button role="tab" aria-selected={tab === 'files'} onClick={() => setTab('files')}><FolderOpen size={14} />产物 {snapshot.artifacts.length}</button><button role="tab" aria-selected={tab === 'evidence'} onClick={() => setTab('evidence')}><BookOpen size={14} />依据与决策</button></div>
    {tab === 'evidence' ? <EvidencePanel snapshot={snapshot} onClose={onClose} onSelectSource={onSelectSource} /> : <div className="result-panel-body" role="tabpanel">
      {inspected ? <><button className="result-back" onClick={() => setInspectedId('')}><ArrowLeft size={14} />全部产物</button><div className="result-document-heading"><FileText size={22} /><h3>{inspected.title}</h3><p>版本 {inspected.version} · {humanKind(inspected.kind)}</p><span className="state-pill">{inspected.stale ? '待复核' : humanAcceptanceStatus(inspected.acceptance_status)}</span></div><div className="markdown-preview result-markdown"><ReactMarkdown>{inspected.content || '当前记录没有可预览的文本。'}</ReactMarkdown></div><button className="outline-btn" onClick={() => onArtifact(inspected)}><ArrowRight size={14} />完整预览与附件</button></> : snapshot.artifacts.length ? <><p className="result-help">点击产物预览，原始版本持续保留。</p><div className="result-files">{snapshot.artifacts.map(artifact => <button className="result-file" key={artifact.id} onClick={() => setInspectedId(artifact.id)}><span className="result-file-icon"><FileText size={19} /></span><span><strong>{artifact.title}</strong><small>{humanKind(artifact.kind)} · v{artifact.version}</small><small>{artifact.stale ? '待复核' : humanAcceptanceStatus(artifact.acceptance_status)}</small></span><ChevronRight size={14} /></button>)}</div></> : <div className="result-empty"><span><FolderOpen size={30} strokeWidth={1.4} /></span><h3>成果会出现在这里</h3><p>研究计划、分析结果和稿件生成后，可在这里查看与下载。</p><button className="outline-btn" onClick={onManuscript}>开始整理稿件<ArrowRight size={14} /></button></div>}
      <div className="result-source-link"><button onClick={onSelectSource}><Database size={15} /><span>项目资料</span><small>{snapshot.sources.length} 个来源</small><ChevronRight size={14} /></button></div>
    </div>}
    <div className="result-panel-footer"><ShieldCheck size={14} /><span>{snapshot.project.mode === 'demo' ? '演示产物，仅供体验工作流程' : '生成结果仍需核对来源与研究有效性'}</span></div>
  </aside>
}

function EvidencePanel({ snapshot, onClose, onSelectSource }: { snapshot: Snapshot; onClose: () => void; onSelectSource: () => void }) { const evidence = snapshot.evidence[0]; const source = evidence ? snapshot.sources.find(item => item.id === evidence.source_id) : snapshot.sources[0]; return <aside className="evidence-panel"><div className="panel-heading"><div><span className="panel-label">按需展开</span><h2>依据与决策</h2></div><button className="icon-btn" onClick={onClose} aria-label="关闭依据栏"><ArrowRight size={16} /></button></div><div className="panel-section"><div className="panel-section-heading"><span>来源索引</span><span>{snapshot.sources.length}</span></div>{source ? <button className="source-preview" onClick={onSelectSource}><span className="source-pin" /><span><strong>{source.title}</strong><small>{humanKind(source.kind)} · {source.read_scope === 'full' ? '全文' : source.read_scope === 'abstract' ? '摘要' : source.read_scope === 'excerpt' ? '节选' : source.read_scope === 'metadata' ? '元数据' : source.read_scope} · v{source.version || 1}</small></span><ChevronRight size={14} /></button> : <div className="panel-empty"><BookOpen size={16} /><span>还没有登记来源</span></div>}</div><div className="panel-section"><div className="panel-section-heading"><span>最近证据摘录</span><span>{snapshot.evidence.length}</span></div>{evidence ? <div className="quote-block"><div className="quote-mark">“</div><p>{evidence.quote}</p><small>{evidence.locator || '定位未提供'} · {humanStatus(evidence.status || 'unverified')}</small></div> : <div className="panel-empty"><ClipboardCheck size={16} /><span>尚无证据摘录</span></div>}</div><div className="panel-section"><div className="panel-section-heading"><span>决策记录</span><span>{snapshot.decisions.length}</span></div>{snapshot.decisions.length ? snapshot.decisions.slice(0, 3).map(decision => <div key={decision.id} className="decision-line"><strong>{decision.question}</strong><span>{decision.answer}</span></div>) : <div className="panel-empty"><ListChecks size={16} /><span>尚无用户决策</span></div>}</div><div className="panel-foot"><ShieldCheck size={15} /><span>来源完整性与研究有效性是两项不同检查。</span></div></aside> }

function SourcesView({ snapshot, onEvidence, onModal, setNotice, setError, onRefresh }: { snapshot: Snapshot; onEvidence: (id: string) => void; onModal: (v: 'text' | 'evidence' | 'search') => void; setNotice: (v: string) => void; setError: (v: string) => void; onRefresh: () => void }) {
  const [selectedSource, setSelected] = useState<Source | null>(snapshot.sources[0] || null)
  const selected = snapshot.sources.find(source => source.id === selectedSource?.id) || snapshot.sources[0] || null
  const [uploadBusy, setUploadBusy] = useState(false)
  const [oaBusy, setOaBusy] = useState('')
  const [impactedCount, setImpactedCount] = useState<number | null>(null)
  useEffect(() => {
    let alive = true
    if (!selected) { setImpactedCount(null); return }
    api.projectDag(snapshot.project.id, selected.id).then(dag => { if (alive) setImpactedCount(dag.impacted_artifact_ids.length) }).catch(() => { if (alive) setImpactedCount(null) })
    return () => { alive = false }
  }, [snapshot.project.id, selected?.id, snapshot.artifacts.length])
  const canTryOA = Boolean(selected && selected.read_scope !== 'full' && (selected.metadata?.open_access_url || selected.doi || selected.url?.includes('arxiv.org/abs/')))
  return <div className="content-stack"><section className="workspace-heading"><div><h1>资料与证据</h1><p>来源版本、可读范围、OA 全文升级与依赖影响集中在这里。</p></div><div className="heading-actions"><button className="outline-btn" disabled={oaBusy !== ''} onClick={async () => { setOaBusy('batch'); try { const res = await api.fetchProjectOA(snapshot.project.id, 5); setNotice(`OA 全文拉取完成：升级 ${res.upgraded.length} 篇，跳过 ${res.skipped.length} 篇${res.errors.length ? `，不可用 ${res.errors.length} 篇` : ''}。`); onRefresh() } catch (err) { setError(errorText(err)) } finally { setOaBusy('') } }}>{oaBusy === 'batch' ? <LoaderCircle size={15} className="spin" /> : <Download size={15} />}批量拉取 OA 全文</button><button className="outline-btn" onClick={() => onModal('search')}><Search size={15} />真实检索</button><button className="outline-btn" onClick={() => onModal('text')}><Plus size={15} />添加文本</button><label className="primary-btn file-button"><Upload size={15} />上传资料<input type="file" disabled={uploadBusy} multiple accept=".pdf,.docx,.md,.markdown,.txt,.bib,.csv,.tsv,.xlsx,.py,.json" onChange={async e => { if (!e.target.files?.length || uploadBusy) return; const input = e.currentTarget; setUploadBusy(true); const files = Array.from(e.target.files); const rejected = unsupportedFiles(files); if (rejected.length) { setError(`暂不支持解析：${rejected.map(file => file.name).join('、')}。可上传 PDF、DOCX、Markdown、TXT、BibTeX、CSV、TSV、XLSX、Python 或 JSON。`) } else { try { await api.uploadSources(snapshot.project.id, files); onRefresh() } catch (err) { setError(errorText(err)) } } input.value = ''; setUploadBusy(false) }} /></label></div></section><div className="sources-layout"><section className="source-list-area"><div className="list-toolbar"><span>{snapshot.sources.length} 个来源</span><span className="toolbar-note">内容指纹与读取范围由服务端登记</span></div>{snapshot.sources.length ? snapshot.sources.map(source => <button key={source.id} className={`source-list-row ${selected?.id === source.id ? 'selected' : ''}`} onClick={() => setSelected(source)}><span className="file-kind">{(source.kind || 'DOC').slice(0, 3).toUpperCase()}</span><span className="source-list-copy"><strong>{source.title}</strong><small>{source.filename || source.url || '文本资料'} · {source.read_scope === 'full' ? '全文' : source.read_scope === 'abstract' ? '摘要' : source.read_scope === 'excerpt' ? '节选' : source.read_scope === 'metadata' ? '元数据' : source.read_scope}</small></span><span className="source-date">{formatDate(source.created_at)}</span><ChevronRight size={15} /></button>) : <div className="empty-large"><BookOpen size={22} /><h3>这里还没有来源</h3><p>可以上传文件、登记文本，或使用真实检索；失败与部分结果会保留。</p></div>}</section><section className="source-detail">{selected ? <><div className="detail-label">来源 / {humanKind(selected.kind)}</div><h2>{selected.title}</h2><div className="detail-tags"><span>{selected.read_scope === 'full' ? '全文' : selected.read_scope === 'abstract' ? '摘要' : selected.read_scope === 'excerpt' ? '节选' : selected.read_scope === 'metadata' ? '元数据' : selected.read_scope}</span>{selected.version && <span>版本 {selected.version}</span>}{impactedCount !== null && <span>下游依赖产物 {impactedCount} 个</span>}{selected.sha256 && <span className="mono">{selected.sha256.slice(0, 12)}…</span>}</div><div className="detail-rule" /><h3>登记内容</h3><div className="source-content">{selected.content ? selected.content.slice(0, 3200) : <span className="muted">服务端未返回可读内容；当前记录只支持元数据或外部定位。</span>}</div><div className="detail-actions"><button className="primary-btn" onClick={() => onEvidence(selected.id)}><ClipboardCheck size={15} />摘录为证据</button>{canTryOA && <button className="outline-btn" disabled={oaBusy !== ''} onClick={async () => { setOaBusy(selected.id); try { const res = await api.fetchSourceOA(snapshot.project.id, selected.id); setNotice(res.message); onRefresh() } catch (err) { setError(errorText(err)) } finally { setOaBusy('') } }}>{oaBusy === selected.id ? <LoaderCircle size={14} className="spin" /> : <Download size={14} />}拉取 OA 全文</button>}{selected.url && <a className="outline-btn" href={selected.url} target="_blank" rel="noreferrer">打开来源 <ArrowRight size={14} /></a>}</div></> : <div className="empty-large"><FileText size={22} /><h3>选择一个来源</h3><p>右侧将显示服务端登记的可读范围与内容。</p></div>}</section></div></div>
}

function RunsView({ snapshot, onRefresh, setNotice, setError, onSettings }: { snapshot: Snapshot; onRefresh: () => void; setNotice: (v: string) => void; setError: (v: string) => void; onSettings: () => void }) { const [busy, setBusy] = useState(''); const [newRunBusy, setNewRunBusy] = useState(false); const activeRun = snapshot.runs.find(run => ['queued', 'running', 'waiting_user', 'waiting_resource', 'stopping', 'stop_unconfirmed', 'paused', 'reconciliation'].includes(run.status)); const modelBlocked = snapshot.project.mode === 'live' && snapshot.capabilities.model?.available === false; return <div className="content-stack"><section className="workspace-heading"><div><h1>运行详情</h1><p>每一步的状态、输出与费用来自真实执行记录。</p></div><button className="primary-btn" disabled={newRunBusy || Boolean(activeRun) || modelBlocked} onClick={async () => { setNewRunBusy(true); try { const run = await api.run(snapshot.project.id, { command_id: crypto.randomUUID(), plan_version: snapshot.project.plan_version, max_steps: 7 }); setNotice(run.status === 'waiting_resource' ? '运行已登记，正在等待资源。' : '已提交运行，状态来自服务端。'); onRefresh() } catch (e) { setError(errorText(e)) } finally { setNewRunBusy(false) } }}>{newRunBusy ? <LoaderCircle size={15} className="spin" /> : <Play size={15} />} {activeRun ? humanStatus(activeRun.status) : modelBlocked ? '需要配置模型' : newRunBusy ? '提交中…' : '新建运行'}</button></section><section className="run-summary"><div><span>总运行</span><strong>{snapshot.runs.length}</strong></div><div><span>当前费用</span><strong>{money(snapshot.metrics.cost_usd)}</strong></div><div><span>最新状态</span><strong>{snapshot.runs[0] ? humanStatus(snapshot.runs[0].status) : '—'}</strong></div><div><span>计划版本</span><strong>v{snapshot.project.plan_version}</strong></div></section><div className="run-list">{snapshot.runs.length ? snapshot.runs.map(run => <RunRow key={run.id} run={run} busy={busy} setBusy={setBusy} onRefresh={onRefresh} onError={setError} onSettings={onSettings} />) : <div className="empty-large"><Gauge size={22} /><h3>尚未有运行记录</h3><p>提交运行后，队列、等待资源、失败和完成都会按实际状态显示。</p></div>}</div></div> }
function RunRow({ run, busy, setBusy, onRefresh, onError, onSettings }: { run: Run; busy: string; setBusy: (v: string) => void; onRefresh: () => void; onError: (v: string) => void; onSettings: () => void }) { return <article className="run-row"><div className="run-row-top"><div className="run-id"><span className={`run-status status-${run.status}`} /> <strong>{humanStatus(run.status)}</strong><small>{run.id.slice(0, 10)}… · {formatDate(run.started_at)}</small></div><span className={`mode-chip mode-${run.mode}`}><span />{modeLabels[run.mode]}</span></div><div className="run-progress-line"><span>当前阶段</span><strong>{stageNames[run.current_stage] || run.current_stage || '—'}</strong><span>计划 v{run.plan_version}</span><span>费用 {money(run.cost_usd)}</span></div>{run.error && <div className="run-error"><CircleAlert size={14} />{run.error}</div>}<div className="run-steps">{run.steps?.length ? run.steps.map(step => <div key={step.id} className="run-step"><span className={`stage-dot status-${step.status}`} /><span>{stageNames[step.stage] || step.stage}</span><small>{humanStatus(step.status)}</small></div>) : <div className="muted">服务端尚未返回步骤。</div>}</div>{!isTerminal(run.status) && <div className="run-actions">{run.status === 'reconciliation' ? <button className="primary-btn" onClick={onSettings}><SettingsIcon size={14} />前往核对账单并解锁</button> : <button className="outline-btn" disabled={busy === run.id} onClick={async () => { setBusy(run.id); try { await api.command(run.id, { action: run.status === 'paused' ? 'resume' : 'pause', command_id: crypto.randomUUID() }); onRefresh() } catch (e) { onError(errorText(e)) } finally { setBusy('') } }}>{busy === run.id ? <LoaderCircle size={14} className="spin" /> : run.status === 'paused' ? <Play size={14} /> : <Pause size={14} />}{run.status === 'paused' ? '恢复' : '暂停'}</button>}<button className="danger-btn" disabled={busy === run.id} onClick={async () => { setBusy(run.id); try { await api.command(run.id, { action: 'cancel', command_id: crypto.randomUUID() }); onRefresh() } catch (e) { onError(errorText(e)) } finally { setBusy('') } }}><Square size={13} />取消</button></div>}</article> }

function NewProjectModal({ onClose, onCreated, onError }: { onClose: () => void; onCreated: (p: Project) => void; onError: (s: string) => void }) { const [title, setTitle] = useState(''); const [goal, setGoal] = useState(''); const [mode, setMode] = useState<Mode>('live'); const [domain, setDomain] = useState<DomainId>('general'); const [busy, setBusy] = useState(false); return <Modal title="新建项目" onClose={onClose}><p className="modal-intro">先登记研究目标与工作模式；预算需要时可在设置的进阶选项中填写。</p><label>项目名称<input autoFocus className="text-input" value={title} onChange={e => setTitle(e.target.value)} placeholder="例如：自动评分研究" /></label><label>研究目标<textarea className="text-area" value={goal} onChange={e => setGoal(e.target.value)} placeholder="你希望回答什么问题？" /></label><label>研究领域<select className="text-input" value={domain} onChange={e => setDomain(e.target.value as DomainId)}>{(Object.keys(domainLabels) as DomainId[]).map(key => <option key={key} value={key}>{domainLabels[key]}</option>)}</select><small className="field-hint">决定文献数据库、报告规范与各阶段的领域检查要点。</small></label><fieldset><legend>工作模式</legend><label className={`mode-option ${mode === 'live' ? 'selected' : ''}`}><input type="radio" checked={mode === 'live'} onChange={() => setMode('live')} />真实模式<small>只使用已配置的真实服务，不自动计费</small></label><label className={`mode-option ${mode === 'demo' ? 'selected' : ''}`}><input type="radio" checked={mode === 'demo'} onChange={() => setMode('demo')} />演示模式<small>演示材料由服务端创建，所有产物持续标记演示</small></label></fieldset><div className="modal-actions"><button className="quiet-btn" onClick={onClose}>取消</button><button className="primary-btn" disabled={!title.trim() || busy} onClick={async () => { setBusy(true); try { onCreated(await api.createProject({ title: title.trim(), goal: goal.trim(), mode, budget_usd: 0, domain })) } catch (e) { onError(errorText(e)) } finally { setBusy(false) } }}>{busy ? <LoaderCircle size={14} className="spin" /> : <Plus size={14} />}创建项目</button></div></Modal> }
function TextSourceModal({ projectId, onClose, onSaved, onError }: { projectId: string; onClose: () => void; onSaved: () => void; onError: (s: string) => void }) { const [title, setTitle] = useState(''); const [content, setContent] = useState(''); const [busy, setBusy] = useState(false); return <Modal title="登记文本资料" onClose={onClose}><p className="modal-intro">文本将作为一个有版本的来源保存，阅读范围不会自动扩大。</p><label>标题<input autoFocus className="text-input" value={title} onChange={e => setTitle(e.target.value)} /></label><label>内容<textarea className="text-area tall" value={content} onChange={e => setContent(e.target.value)} placeholder="粘贴可登记的文本内容…" /></label><div className="modal-actions"><button className="quiet-btn" onClick={onClose}>取消</button><button className="primary-btn" disabled={!title.trim() || !content.trim() || busy} onClick={async () => { setBusy(true); try { await api.addTextSource(projectId, { title: title.trim(), content }); onSaved() } catch (e) { onError(errorText(e)) } finally { setBusy(false) } }}>{busy ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />}保存来源</button></div></Modal> }
function SearchModal({ projectId, onClose, onSaved, onError }: { projectId: string; onClose: () => void; onSaved: () => void; onError: (s: string) => void }) { const [query, setQuery] = useState(''); const [limit, setLimit] = useState(5); const [result, setResult] = useState<{ sources: Source[]; errors: SearchError[] } | null>(null); const [busy, setBusy] = useState(false); return <Modal title="真实学术检索" onClose={onClose}><p className="modal-intro">查询按项目领域发送给 Crossref、arXiv、OpenAlex、Semantic Scholar 或 PubMed；按 DOI 与标题去重，部分失败会保留。</p><label>检索式<input autoFocus className="text-input" value={query} onChange={e => setQuery(e.target.value)} placeholder="例如：automated scoring agreement" /></label><label>结果上限<input type="number" min="1" max="20" className="text-input" value={limit} onChange={e => setLimit(Number(e.target.value))} /></label>{result && <div className="search-result"><strong>已返回 {result.sources.length} 条来源{result.errors.length ? `，${result.errors.length} 个提供方未完成` : ''}</strong>{result.errors.map((error, i) => <span key={i} className="search-error"><CircleAlert size={13} />{searchErrorText(error)}</span>)}{result.errors.length > 0 && <small className="partial-note">已得到的来源已登记；未完成的提供方需要稍后核对。</small>}</div>}<div className="modal-actions"><button className="quiet-btn" onClick={onClose}>取消</button>{result?.errors.length ? <button className="outline-btn" onClick={onSaved}>关闭并刷新</button> : null}<button className="primary-btn" disabled={!query.trim() || busy} onClick={async () => { setBusy(true); try { const data = await api.search(projectId, query.trim(), limit); setResult(data); if (!data.errors.length) onSaved() } catch (e) { onError(errorText(e)) } finally { setBusy(false) } }}>{busy ? <LoaderCircle size={14} className="spin" /> : <Search size={14} />}开始检索</button></div></Modal> }
function EvidenceModal({ initialSourceId, projectId, sources, onClose, onSaved, onError }: { initialSourceId?: string; projectId: string; sources: Source[]; onClose: () => void; onSaved: () => void; onError: (s: string) => void }) { const [sourceId, setSourceId] = useState(sources.some(source => source.id === initialSourceId) ? initialSourceId! : sources[0]?.id || ''); const [claim, setClaim] = useState(''); const [quote, setQuote] = useState(''); const [locator, setLocator] = useState(''); const [busy, setBusy] = useState(false); return <Modal title="摘录为证据" onClose={onClose}><p className="modal-intro">证据只记录原文、定位与支持范围；系统不会因为摘录而自动接受稿件主张。</p><label>来源<select className="text-input" value={sourceId} onChange={e => setSourceId(e.target.value)}>{sources.map(source => <option key={source.id} value={source.id}>{source.title}</option>)}</select></label><label>关联主张<input autoFocus className="text-input" value={claim} onChange={e => setClaim(e.target.value)} /></label><label>原文摘录<textarea className="text-area" value={quote} onChange={e => setQuote(e.target.value)} /></label><label>定位（页码、章节或 URL 片段）<input className="text-input" value={locator} onChange={e => setLocator(e.target.value)} /></label><div className="modal-actions"><button className="quiet-btn" onClick={onClose}>取消</button><button className="primary-btn" disabled={!sourceId || !claim.trim() || !quote.trim() || busy} onClick={async () => { setBusy(true); try { await api.evidence(projectId, { source_id: sourceId, claim, quote, locator }); onSaved() } catch (e) { onError(errorText(e)) } finally { setBusy(false) } }}>{busy ? <LoaderCircle size={14} className="spin" /> : <ClipboardCheck size={14} />}保存证据</button></div></Modal> }
function RestoreModal({ onClose, onRestored, onError }: { onClose: () => void; onRestored: (p: Project) => void; onError: (s: string) => void }) { const [file, setFile] = useState<File | null>(null); const [busy, setBusy] = useState(false); return <Modal title="恢复备份" onClose={onClose}><p className="modal-intro">恢复会创建新项目，不覆盖原项目。凭证不会写入备份。</p><label className="drop-zone"><Archive size={22} /><strong>{file ? file.name : '选择项目 ZIP 备份'}</strong><small>服务端会先校验路径、版本与哈希</small><input type="file" accept=".zip,application/zip" onChange={e => setFile(e.target.files?.[0] || null)} /></label><div className="modal-actions"><button className="quiet-btn" onClick={onClose}>取消</button><button className="primary-btn" disabled={!file || busy} onClick={async () => { if (!file) return; setBusy(true); try { onRestored(await api.restore(file)) } catch (e) { onError(errorText(e)) } finally { setBusy(false) } }}>{busy ? <LoaderCircle size={14} className="spin" /> : <Archive size={14} />}开始恢复</button></div></Modal> }
function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: React.ReactNode }) {
  const modalRef = useRef<HTMLDivElement>(null)
  const restoreFocus = useRef<HTMLElement | null>(null)
  const onCloseRef = useRef(onClose)
  useEffect(() => { onCloseRef.current = onClose }, [onClose])
  useEffect(() => {
    restoreFocus.current = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const focusables = () => Array.from(modalRef.current?.querySelectorAll<HTMLElement>('button, input, textarea, select, a[href], [tabindex]:not([tabindex="-1"])') || []).filter(node => !node.hasAttribute('disabled'))
    focusables()[0]?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') { event.preventDefault(); onCloseRef.current(); return }
      if (event.key !== 'Tab') return
      const nodes = focusables()
      if (!nodes.length) return
      const first = nodes[0]; const last = nodes[nodes.length - 1]
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', onKeyDown)
    return () => { document.removeEventListener('keydown', onKeyDown); window.setTimeout(() => restoreFocus.current?.focus(), 0) }
  }, [])
  return <div className="modal-backdrop" role="presentation" onMouseDown={e => { if (e.currentTarget === e.target) onClose() }}><div ref={modalRef} className="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title"><div className="modal-head"><h2 id="modal-title">{title}</h2><button className="icon-btn" onClick={onClose} aria-label="关闭"><X size={17} /></button></div>{children}</div></div>
}

export default App
