import { useMemo, useRef, useState } from 'react'
import {
  ArrowRight,
  Blocks,
  Check,
  CircleAlert,
  FileText,
  LoaderCircle,
  Orbit,
  Plus,
  Search,
  Settings2,
  Sparkles,
  Upload,
  Workflow,
  X,
} from 'lucide-react'
import { api, ApiError } from './api'
import { domainLabels, statusLabels } from './types'
import type { Capabilities, DomainId, Project } from './types'
import './agent-home.css'

type AgentHomeProps = {
  onCreated: (project: Project, warning?: string) => void
  onError: (message: string) => void
  onSettings: () => void
  onSkills: () => void
  projects: Project[]
  onSelectProject: (id: string) => void
  capabilities?: Capabilities
}

const supportedUploadExtensions = new Set(['pdf', 'docx', 'md', 'markdown', 'txt', 'bib', 'csv', 'tsv', 'xlsx', 'py', 'json'])

const templates = [
  { label: '文献综述', title: '一项有依据的文献综述', goal: '梳理一个研究主题的核心文献、主要争议与仍待回答的问题。' },
  { label: '实验设计', title: '一项可复核的实验设计', goal: '设计一个可复核的研究实验，明确变量、样本、分析方法与风险边界。' },
  { label: '论文审查', title: '一篇论文的证据审查', goal: '审查一篇论文的研究问题、方法、证据链、统计报告与结论边界。' },
  { label: '数据分析', title: '一组研究数据的分析计划', goal: '制定一份数据分析计划，检查数据质量、指标定义、统计方法与可解释性。' },
]

const skillNames: Record<string, string> = {
  'academic-research-suite': '学术研究套件',
  'nature-academic-search': '多源学术检索',
  'nature-citation': 'Nature 引用',
  'nature-data': '数据可用性',
  'nature-downloader': '学术全文获取',
  'nature-experiment-log': '实验日志',
  'nature-figure': '科研图表',
  'nature-literature-pipeline': '文献流水线',
  'nature-paper-card': '论文精读卡',
  'nature-paper-to-patent': '论文转专利',
  'nature-paper2ppt': '论文转演示',
  'nature-polishing': '学术润色',
  'nature-reader': '双语论文阅读',
  'nature-ref-verifier': '参考文献核验',
  'nature-response': '审稿回复',
  'nature-reviewer': '模拟审稿',
  'nature-shared': '共享科研资源',
  'nature-statistics': '统计审查',
  'nature-writing': '学术写作',
  researchwrite: '研究计划写作',
}

function getExtension(file: File) {
  return file.name.toLowerCase().split('.').pop() || ''
}

function messageFromError(error: unknown) {
  if (error instanceof ApiError || error instanceof Error) return error.message
  return '发生未知错误，请重试。'
}

function fileKey(file: File) {
  return `${file.name}:${file.size}:${file.lastModified}`
}

function capabilityAvailable(capability?: { available: boolean; reason?: string }) {
  return capability?.available === true
}

function projectStatusLabel(project: Project) {
  const status = project.status?.toLowerCase()
  const label = status === 'idle' ? '待开始' : (status ? statusLabels[status] : '') || project.status || '待开始'
  return project.mode === 'demo' ? `演示任务 · ${label}` : label
}

export function AgentHome({ onCreated, onError, onSettings, onSkills, projects, onSelectProject, capabilities }: AgentHomeProps) {
  const [goal, setGoal] = useState('')
  const [title, setTitle] = useState('')
  const [titleOpen, setTitleOpen] = useState(false)
  const [files, setFiles] = useState<File[]>([])
  const [domain, setDomain] = useState<DomainId>('general')
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState('')
  const submitLock = useRef(false)
  const fileInputRef = useRef<HTMLInputElement>(null)

  const modelReady = capabilityAvailable(capabilities?.model)
  const recentProjects = projects.slice(0, 2)

  const reportError = (message: string) => {
    setFeedback(message)
    onError(message)
  }

  const applyTemplate = (template: typeof templates[number]) => {
    if (busy) return
    setTitle(template.title)
    setGoal(template.goal)
    setTitleOpen(true)
    setFeedback('')
  }

  const addFiles = (incoming: File[]) => {
    if (busy || !incoming.length) return
    const rejected = incoming.filter(file => !supportedUploadExtensions.has(getExtension(file)))
    if (rejected.length) {
      reportError(`暂不支持解析：${rejected.map(file => file.name).join('、')}。可上传 PDF、DOCX、Markdown、TXT、BibTeX、CSV、TSV、XLSX、Python 或 JSON。`)
      return
    }
    setFiles(current => {
      const known = new Set(current.map(fileKey))
      return [...current, ...incoming.filter(file => !known.has(fileKey(file)))]
    })
    setFeedback('')
  }

  const submit = async () => {
    if (submitLock.current) return
    const trimmedGoal = goal.trim()
    if (!trimmedGoal) {
      reportError('请先写下研究目标。')
      return
    }
    submitLock.current = true
    setBusy(true)
    setFeedback('')
    try {
      const project = await api.createProject({
        title: title.trim() || trimmedGoal.slice(0, 48),
        goal: trimmedGoal,
        mode: 'live',
        budget_usd: 0,
        domain,
      })
      let warning: string | undefined
      if (files.length) {
        try {
          await api.uploadSources(project.id, files)
        } catch (error) {
          warning = `项目已创建，但资料上传失败：${messageFromError(error)}`
          setFeedback(warning)
        }
      }
      onCreated(project, warning)
      setGoal('')
      setTitle('')
      setTitleOpen(false)
      setFiles([])
    } catch (error) {
      reportError(messageFromError(error))
    } finally {
      submitLock.current = false
      setBusy(false)
    }
  }

  const onComposerKeyDown = (event: React.KeyboardEvent<HTMLTextAreaElement | HTMLInputElement>) => {
    if ((event.metaKey || event.ctrlKey) && event.key === 'Enter' && !event.nativeEvent.isComposing) {
      event.preventDefault()
      if (!busy) void submit()
    }
  }

  return (
    <section className="ah-home" aria-labelledby="ah-home-title">
      <div className="ah-home-inner">
        <div className="ah-intro">
          <div className="ah-logo" aria-hidden="true"><Orbit size={31} strokeWidth={1.35} /></div>
          <h1 id="ah-home-title">把研究想法，变成下一步。</h1>
          <p>从文献、实验到写作，让每一步都有依据。</p>
        </div>

        <form className="ah-composer" onSubmit={event => { event.preventDefault(); if (!busy) void submit() }}>
          <textarea
            aria-label="研究目标"
            autoFocus
            disabled={busy}
            value={goal}
            onChange={event => setGoal(event.target.value)}
            onKeyDown={onComposerKeyDown}
            placeholder="你想研究什么？写下问题、目标或需要解决的难题…"
            rows={4}
          />
          {titleOpen && (
            <div className="ah-title-field">
              <label htmlFor="ah-task-title">任务标题（可选）</label>
              <input id="ah-task-title" disabled={busy} value={title} onChange={event => setTitle(event.target.value)} onKeyDown={onComposerKeyDown} placeholder="例如：自动评分研究的文献综述" maxLength={120} />
              <button type="button" disabled={busy} className="ah-inline-close" onClick={() => { setTitleOpen(false); setTitle('') }} aria-label="收起任务标题"><X size={14} /></button>
            </div>
          )}
          {files.length > 0 && (
            <div className="ah-file-list" aria-label="待上传资料">
              {files.map(file => <span className="ah-file-chip" key={fileKey(file)}><FileText size={13} /><span title={file.name}>{file.name}</span><button type="button" disabled={busy} onClick={() => setFiles(current => current.filter(item => fileKey(item) !== fileKey(file)))} aria-label={`移除 ${file.name}`}><X size={12} /></button></span>)}
            </div>
          )}
          {feedback && <div className="ah-feedback" role="alert"><CircleAlert size={14} />{feedback}</div>}
          <div className="ah-composer-footer">
            <div className="ah-tools">
              <span className="ah-tool-label"><Workflow size={14} />全流程研究</span>
              <label className="ah-domain-select" title="决定文献数据库、报告规范与领域检查要点"><span className="ah-visually-hidden">研究领域</span><select disabled={busy} value={domain} onChange={event => setDomain(event.target.value as DomainId)} aria-label="研究领域">{(Object.keys(domainLabels) as DomainId[]).map(key => <option key={key} value={key}>{domainLabels[key]}</option>)}</select></label>
              <button type="button" disabled={busy} className="ah-tool-button" onClick={onSkills}><Blocks size={14} />科研技能</button>
              <button type="button" disabled={busy} className={`ah-model-button ${modelReady ? 'ready' : ''}`} onClick={onSettings} title={capabilities?.model?.reason || (modelReady ? '模型已配置' : '需要配置模型')}><span className="ah-status-dot" />{modelReady ? '模型已配置' : '模型未配置'}<Settings2 size={13} /></button>
              <input ref={fileInputRef} disabled={busy} className="ah-hidden-file-input" type="file" multiple accept=".pdf,.docx,.md,.markdown,.txt,.bib,.csv,.tsv,.xlsx,.py,.json" onChange={event => { addFiles(Array.from(event.target.files || [])); event.currentTarget.value = '' }} />
              <button type="button" disabled={busy} className="ah-upload-button" onClick={() => fileInputRef.current?.click()} title="添加本地资料"><Upload size={14} /><span>添加资料</span></button>
            </div>
            <div className="ah-submit-group">
              {!titleOpen && <button type="button" disabled={busy} className="ah-title-toggle" onClick={() => setTitleOpen(true)}><Plus size={13} />添加标题</button>}
              <button className="ah-submit" type="submit" disabled={busy || !goal.trim()}>{busy ? <LoaderCircle size={15} className="ah-spin" /> : <ArrowRight size={15} />}{busy ? '创建中…' : '创建研究任务'}</button>
            </div>
          </div>
        </form>

        <div className="ah-template-row" aria-label="研究模板"><span>从模板开始</span>{templates.map(template => <button key={template.label} type="button" disabled={busy} onClick={() => applyTemplate(template)}>{template.label}</button>)}</div>

        {recentProjects.length > 0 && <section className="ah-recent" aria-labelledby="ah-recent-title"><div className="ah-section-kicker"><span id="ah-recent-title">最近的研究任务</span><span>本地项目</span></div>{recentProjects.map(project => <button key={project.id} type="button" disabled={busy} className="ah-recent-row" onClick={() => onSelectProject(project.id)}><span className="ah-recent-icon"><Sparkles size={14} /></span><span className="ah-recent-copy"><strong title={project.title}>{project.title}</strong><small title={project.goal}>{project.goal || '尚未填写研究目标'}</small></span><span className="ah-recent-status">{projectStatusLabel(project)}</span><ArrowRight size={14} /></button>)}</section>}
      </div>
    </section>
  )
}

type SkillAvailability = 'available' | 'unavailable' | 'unknown'
type SkillItem = { id: string; label: string; availability: SkillAvailability; reason?: string }

function normalizeSkill(skill: string | { name: string; available?: boolean; reason?: string }): SkillItem {
  const id = typeof skill === 'string' ? skill : skill.name
  const availability = typeof skill === 'string' ? 'unknown' : skill.available === true ? 'available' : skill.available === false ? 'unavailable' : 'unknown'
  return { id, label: skillNames[id] || id, availability, reason: typeof skill === 'string' ? undefined : skill.reason }
}

export function SkillsView({ capabilities }: { capabilities?: Capabilities }) {
  const [query, setQuery] = useState('')
  const skills = useMemo(() => (capabilities?.skills || []).map(normalizeSkill), [capabilities?.skills])
  const filtered = useMemo(() => {
    const needle = query.trim().toLowerCase()
    if (!needle) return skills
    return skills.filter(skill => `${skill.id} ${skill.label} ${skill.reason || ''}`.toLowerCase().includes(needle))
  }, [query, skills])

  return (
    <section className="ah-skills" aria-labelledby="ah-skills-title">
      <div className="ah-skills-head"><div><div className="ah-page-mark"><Blocks size={19} /></div><h1 id="ah-skills-title">科研技能</h1><p>这里只展示本地服务已返回的技能能力；可用不代表本次任务已经执行。</p></div><div className="ah-skill-count">{skills.length ? `${skills.filter(skill => skill.availability === 'available').length} 个可用` : '未返回清单'}</div></div>
      <label className="ah-skill-search"><Search size={16} /><input value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索技能名称或来源…" aria-label="搜索科研技能" /></label>
      {filtered.length ? <div className="ah-skill-grid">{filtered.map(skill => { const available = skill.availability === 'available'; const unavailable = skill.availability === 'unavailable'; const stateLabel = available ? '已安装' : unavailable ? '不可用' : '状态未知'; const description = available ? '本地服务明确报告此技能可用。' : unavailable ? (skill.reason || '本地服务报告此技能不可用。') : '本地服务未声明此技能的可用状态。'; return <article key={skill.id} className={`ah-skill-card ${unavailable ? 'unavailable' : ''} ${skill.availability === 'unknown' ? 'unknown' : ''}`}><div className="ah-skill-card-top"><span className="ah-skill-icon">{available ? <Check size={15} /> : <CircleAlert size={15} />}</span><span className={`ah-skill-state ${skill.availability}`}>{stateLabel}</span></div><h2>{skill.label}</h2><p>{description}</p><code>{skill.id}</code></article>})}</div> : <div className="ah-skills-empty"><Search size={18} /><strong>{skills.length ? '没有匹配的技能' : '暂无可展示的技能'}</strong><span>{skills.length ? '试试技能中文名或来源 ID。' : '后端返回能力清单后会显示在这里。'}</span></div>}
      <p className="ah-skill-note"><CircleAlert size={14} />技能是否可用来自本地服务返回值；“已安装”只表示出现在可用清单中，不表示它已经在任务中执行。</p>
    </section>
  )
}
