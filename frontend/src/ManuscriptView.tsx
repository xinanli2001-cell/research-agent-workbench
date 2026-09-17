import { useEffect, useMemo, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import { Check, CircleAlert, Download, FileArchive, FileText, LoaderCircle, X } from 'lucide-react'
import { api, ApiError } from './api'
import { ReviewLedger } from './ReviewLedger'
import type { Artifact, Snapshot } from './types'
import { statusLabels } from './types'

type ManuscriptViewProps = {
  snapshot: Snapshot
  onRefresh: () => void
  setNotice: (value: string) => void
  setError: (value: string) => void
}

type EditorMode = 'write' | 'preview' | 'diff'
type Draft = { title: string; content: string; parentId?: string }

const NEW_DRAFT_KEY = '__new_manuscript__'

function errorText(error: unknown) {
  return error instanceof ApiError || error instanceof Error ? error.message : '发生未知错误，请重试。'
}

function acceptanceLabel(value?: string) {
  if (!value || value === 'pending') return '待审阅'
  return statusLabels[value] || value
}

function manuscriptsOf(artifacts: Artifact[]) {
  return artifacts
    .filter(artifact => artifact.kind === 'manuscript')
    .slice()
    .sort((left, right) => right.version - left.version || String(right.created_at).localeCompare(String(left.created_at)))
}

function draftFromArtifact(artifact?: Artifact): Draft {
  return {
    title: artifact?.title || '研究稿件',
    content: artifact?.content || '',
    parentId: artifact?.id,
  }
}

function sameDraft(left: Draft, right: Draft) {
  return left.title === right.title && left.content === right.content && left.parentId === right.parentId
}

function artifactSignature(artifacts: Artifact[]) {
  return artifacts
    .filter(artifact => artifact.kind === 'manuscript')
    .map(artifact => `${artifact.id}:${artifact.version}:${artifact.title}:${artifact.content || ''}:${artifact.sha256 || ''}:${artifact.stale}:${artifact.acceptance_status}`)
    .sort()
    .join('|')
}

export function ManuscriptView({ snapshot, onRefresh, setNotice, setError }: ManuscriptViewProps) {
  const manuscriptArtifacts = useMemo(() => manuscriptsOf(snapshot.artifacts), [snapshot.artifacts])
  const latestManuscript = manuscriptArtifacts[0]
  const reviewArtifacts = useMemo(() => snapshot.artifacts.filter(artifact => artifact.kind === 'manuscript' || artifact.kind === 'document'), [snapshot.artifacts])
  const projectId = snapshot.project.id

  const [selectedArtifactId, setSelectedArtifactId] = useState(latestManuscript?.id || '')
  const [draft, setDraft] = useState<Draft>(() => draftFromArtifact(latestManuscript))
  const [draftCache, setDraftCache] = useState<Record<string, Draft>>({})
  const [mode, setMode] = useState<EditorMode>('write')
  const [busy, setBusy] = useState(false)
  const [decisionBusy, setDecisionBusy] = useState(false)
  const [decisionReason, setDecisionReason] = useState('')
  const [refreshNotice, setRefreshNotice] = useState('')
  const [pendingVersionId, setPendingVersionId] = useState('')
  const [optimisticArtifact, setOptimisticArtifact] = useState<Artifact | null>(null)
  const projectIdRef = useRef(projectId)
  const serverSignatureRef = useRef<string>()

  const selectedArtifact = manuscriptArtifacts.find(artifact => artifact.id === selectedArtifactId)
    || (optimisticArtifact?.id === selectedArtifactId ? optimisticArtifact : undefined)
  const baseline = draftFromArtifact(selectedArtifact)
  const dirty = !sameDraft(draft, baseline)
  const serverSignature = useMemo(() => `${projectId}:${artifactSignature(snapshot.artifacts)}`, [projectId, snapshot.artifacts])

  useEffect(() => {
    const previousProjectId = projectIdRef.current
    const previousSignature = serverSignatureRef.current
    const projectChanged = previousProjectId !== projectId
    projectIdRef.current = projectId
    serverSignatureRef.current = serverSignature

    if (projectChanged) {
      setSelectedArtifactId(latestManuscript?.id || '')
      setDraft(draftFromArtifact(latestManuscript))
      setDraftCache({})
      setOptimisticArtifact(null)
      setRefreshNotice('')
      setPendingVersionId('')
      setDecisionReason('')
      return
    }
    if (!previousSignature || previousSignature === serverSignature) return

    const serverSelected = manuscriptArtifacts.find(artifact => artifact.id === selectedArtifactId)
    if (!dirty) {
      if (serverSelected) setDraft(draftFromArtifact(serverSelected))
      else if (selectedArtifactId) {
        setSelectedArtifactId(latestManuscript?.id || '')
        setDraft(draftFromArtifact(latestManuscript))
      }
      if (optimisticArtifact && serverSelected?.id === optimisticArtifact.id) setOptimisticArtifact(null)
      setRefreshNotice('')
      setPendingVersionId('')
      return
    }

    const nextVersion = latestManuscript && latestManuscript.id !== selectedArtifactId ? latestManuscript.id : serverSelected?.id || ''
    setPendingVersionId(nextVersion)
    setRefreshNotice('后台发现新的稿件版本，当前未保存草稿仍保留。')
  }, [dirty, latestManuscript, manuscriptArtifacts, optimisticArtifact, projectId, selectedArtifactId, serverSignature])

  const rememberDraft = (key: string, value: Draft) => {
    setDraftCache(current => ({ ...current, [key]: value }))
  }

  const selectArtifact = (artifactId: string) => {
    if (busy || decisionBusy || artifactId === selectedArtifactId) return
    rememberDraft(selectedArtifactId || NEW_DRAFT_KEY, draft)
    const artifact = manuscriptArtifacts.find(item => item.id === artifactId)
    if (!artifact) return
    setSelectedArtifactId(artifactId)
    setDraft(draftCache[artifactId] || draftFromArtifact(artifact))
    setRefreshNotice('')
    setPendingVersionId('')
    setDecisionReason('')
  }

  const loadPendingVersion = () => {
    if (!pendingVersionId || busy || decisionBusy) return
    const artifact = manuscriptArtifacts.find(item => item.id === pendingVersionId)
    if (!artifact) return
    rememberDraft(selectedArtifactId || NEW_DRAFT_KEY, draft)
    setSelectedArtifactId(artifact.id)
    setDraft(draftFromArtifact(artifact))
    setPendingVersionId('')
    setRefreshNotice('')
  }

  const save = async () => {
    if (busy) return
    setBusy(true)
    try {
      const saved = await api.manuscript(projectId, {
        title: draft.title.trim() || '研究稿件',
        content: draft.content,
        parent_id: draft.parentId,
      })
      setOptimisticArtifact(saved)
      setSelectedArtifactId(saved.id)
      setDraft(draftFromArtifact(saved))
      setDraftCache(current => {
        const next = { ...current }
        delete next[selectedArtifactId || NEW_DRAFT_KEY]
        return next
      })
      setRefreshNotice('')
      setPendingVersionId('')
      setNotice('稿件新版本已保存。')
      onRefresh()
    } catch (error) {
      setError(errorText(error))
    } finally {
      setBusy(false)
    }
  }

  const decide = async (value: 'accepted' | 'rejected') => {
    if (!selectedArtifact || selectedArtifact.kind !== 'manuscript' || decisionBusy || busy || dirty) return
    setDecisionBusy(true)
    try {
      await api.artifactDecision(selectedArtifact.id, { value, reason: decisionReason.trim() || undefined })
      setDecisionReason('')
      setNotice(value === 'accepted' ? '已记录接受操作，证据状态保持独立。' : '已记录拒绝操作。')
      onRefresh()
    } catch (error) {
      setError(errorText(error))
    } finally {
      setDecisionBusy(false)
    }
  }

  return (
    <div className="content-stack manuscript-screen">
      <section className="workspace-heading">
        <div><h1>稿件与修改</h1><p>写作版本与证据支持、用户接受状态分别记录。</p></div>
        <div className="heading-actions"><small className="export-saved-note">导出最新已保存稿件</small>
          <a className="outline-btn" href={`/api/projects/${encodeURIComponent(projectId)}/export?format=md&accepted=false`} download><Download size={15} />下载 Markdown</a>
          <a className="outline-btn" href={`/api/projects/${encodeURIComponent(projectId)}/export?format=docx&accepted=false`} download><Download size={15} />下载 DOCX</a>
          <a className="outline-btn" href={`/api/projects/${encodeURIComponent(projectId)}/export?format=zip&accepted=false`} download><FileArchive size={15} />下载 ZIP</a>
        </div>
      </section>

      {refreshNotice && <div className="notice-banner"><CircleAlert size={15} /><span>{refreshNotice}</span>{pendingVersionId && <button type="button" onClick={loadPendingVersion}>加载新版本</button>}</div>}

      <div className="manuscript-toolbar">
        <label>标题<input className="title-input" value={draft.title} disabled={busy} onChange={event => setDraft(current => ({ ...current, title: event.target.value }))} /></label>
        <div className="segmented" role="tablist" aria-label="稿件视图">{(['write', 'preview', 'diff'] as const).map(item => <button type="button" role="tab" aria-selected={mode === item} key={item} className={mode === item ? 'active' : ''} onClick={() => setMode(item)}>{item === 'write' ? '编辑' : item === 'preview' ? '预览' : '差异'}</button>)}</div>
        <button type="button" className="primary-btn" onClick={() => void save()} disabled={busy || decisionBusy}>{busy ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />}{busy ? '保存中…' : '保存新版本'}</button>
      </div>

      <div className="manuscript-grid">
        <section className="editor-panel">
          {mode === 'write' && <textarea aria-label="稿件内容" value={draft.content} disabled={busy} onChange={event => setDraft(current => ({ ...current, content: event.target.value }))} placeholder="从研究问题、方法或已登记证据开始撰写…" />}
          {mode === 'preview' && <article className="markdown-preview"><ReactMarkdown>{draft.content || '暂无内容。'}</ReactMarkdown></article>}
          {mode === 'diff' && <DiffView current={draft.content} previous={selectedArtifact?.content || ''} />}
        </section>

        <aside className="manuscript-side">
          <div className="side-heading"><span>版本索引</span><span>{manuscriptArtifacts.length}</span></div>
          {manuscriptArtifacts.map(artifact => <ArtifactRow key={artifact.id} artifact={artifact} selected={artifact.id === selectedArtifactId} disabled={busy || decisionBusy} onClick={() => selectArtifact(artifact.id)} />)}
          {!manuscriptArtifacts.length && <div className="panel-empty"><FileText size={16} /><span>还没有稿件版本，当前是空编辑。</span></div>}
          <div className="acceptance-box">
            <strong>当前版本状态</strong>
            {selectedArtifact?.kind === 'manuscript' ? <>
              <p>{acceptanceLabel(selectedArtifact.acceptance_status || 'draft')} · {selectedArtifact.stale ? '来源或计划变化，待复核' : '可继续编辑'}{dirty ? ' · 有未保存修改' : ''}</p>
              <label>操作理由（可选）<input className="text-input" value={decisionReason} disabled={busy || decisionBusy} onChange={event => setDecisionReason(event.target.value)} placeholder="记录接受或拒绝的依据" /></label>
              <div className="acceptance-actions"><button type="button" className="outline-btn" disabled={busy || decisionBusy || dirty} onClick={() => void decide('accepted')}><Check size={14} />接受</button><button type="button" className="quiet-btn" disabled={busy || decisionBusy || dirty} onClick={() => void decide('rejected')}><X size={14} />拒绝</button></div>
            </> : <p>暂无可接受的稿件版本。分析、数据或其他产物不能替代稿件。</p>}
          </div>
        </aside>
      </div>

      {reviewArtifacts.length > 0 && <ReviewLedger projectId={projectId} artifacts={snapshot.artifacts} sources={snapshot.sources} planVersion={snapshot.project.plan_version} onError={setError} />}
    </div>
  )
}

function ArtifactRow({ artifact, selected, disabled, onClick }: { artifact: Artifact; selected: boolean; disabled: boolean; onClick: () => void }) {
  return <button type="button" className={`artifact-row ${selected ? 'selected' : ''}`} disabled={disabled} onClick={onClick}><span className="artifact-icon"><FileText size={15} /></span><span className="artifact-copy"><strong>{artifact.title}</strong><small>稿件 · v{artifact.version} · {artifact.created_at ? new Date(artifact.created_at).toLocaleString('zh-CN', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—'}</small></span><span className={`state-pill ${artifact.stale ? 'warn' : ''}`}>{artifact.stale ? '待复核' : acceptanceLabel(artifact.acceptance_status || 'draft')}</span></button>
}

function DiffView({ current, previous }: { current: string; previous: string }) {
  const before = previous.split('\n')
  const after = current.split('\n')
  const max = Math.max(before.length, after.length)
  return <div className="diff-view">{Array.from({ length: max || 1 }, (_, index) => <div key={index} className={before[index] !== after[index] ? 'diff-line changed' : 'diff-line'}><span>{String(index + 1).padStart(3, '0')}</span><del>{before[index] || ''}</del><ins>{after[index] || ''}</ins></div>)}</div>
}
