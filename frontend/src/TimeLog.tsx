import { useEffect, useRef, useState } from 'react'
import { Clock3, Plus } from 'lucide-react'
import { request } from './api'

interface Effort {
  id: string; task_label: string; stage: string; method: string;
  activity: string; seconds: number; revision: number; created_at: string;
}
interface EffortSummary { entries: Effort[]; total_seconds: number }
const activities: Record<string, string> = { prepare: '准备材料', work: '研究操作', review: '检查结果', correct: '纠错返工', maintenance: '设置与维护' }

export function TimeLog({ projectId, onError }: { projectId: string; onError: (value: string) => void }) {
  const [data, setData] = useState<EffortSummary>({ entries: [], total_seconds: 0 })
  const [task, setTask] = useState('')
  const [minutes, setMinutes] = useState('')
  const [activity, setActivity] = useState('work')
  const [stage, setStage] = useState('S1')
  const [method, setMethod] = useState('platform')
  const [busy, setBusy] = useState(false)
  const [expanded, setExpanded] = useState(false)
  const [showAll, setShowAll] = useState(false)
  const [editing, setEditing] = useState<Effort | null>(null)
  const [editMinutes, setEditMinutes] = useState('')
  const [reason, setReason] = useState('')
  const generation = useRef(0)
  useEffect(() => {
    let active = true
    generation.current += 1
    setData({ entries: [], total_seconds: 0 }); setExpanded(false)
    setEditing(null); setBusy(false); setShowAll(false)
    request<EffortSummary>(`/api/projects/${encodeURIComponent(projectId)}/time-entries`)
      .then(value => { if (active) setData(value) })
      .catch(error => { if (active) onError(error instanceof Error ? error.message : '无法读取用时记录') })
    return () => { active = false; generation.current += 1 }
  }, [projectId, onError])
  async function save() {
    const seconds = Math.round(Number(minutes) * 60)
    if (!task.trim() || !Number.isFinite(seconds) || seconds < 1 || seconds > 86400) return
    const currentGeneration = generation.current
    setBusy(true)
    try {
      const entry = await request<Effort>(`/api/projects/${encodeURIComponent(projectId)}/time-entries`, {
        method: 'POST', body: JSON.stringify({ task_label: task.trim(), seconds, activity, stage, method }),
      })
      if (currentGeneration !== generation.current) return
      setData(previous => ({ entries: [entry, ...previous.entries], total_seconds: previous.total_seconds + entry.seconds }))
      setTask(''); setMinutes(''); setExpanded(false)
    } catch (error) { if (currentGeneration === generation.current) onError(error instanceof Error ? error.message : '无法保存用时记录') }
    finally { if (currentGeneration === generation.current) setBusy(false) }
  }
  async function revise() {
    const seconds = Math.round(Number(editMinutes) * 60)
    if (!editing || !reason.trim() || !Number.isFinite(seconds) || seconds < 1 || seconds > 86400) return
    const currentGeneration = generation.current
    setBusy(true)
    try {
      const entry = await request<Effort>(`/api/time-entries/${encodeURIComponent(editing.id)}`, {
        method: 'PATCH', body: JSON.stringify({ seconds, reason: reason.trim(), expected_revision: editing.revision }),
      })
      if (currentGeneration !== generation.current) return
      setData(previous => ({ entries: previous.entries.map(item => item.id === entry.id ? entry : item), total_seconds: previous.total_seconds - editing.seconds + entry.seconds }))
      setEditing(null); setReason('')
    } catch (error) { if (currentGeneration === generation.current) onError(error instanceof Error ? error.message : '无法修订用时记录') }
    finally { if (currentGeneration === generation.current) setBusy(false) }
  }
  return <section className="settings-block" aria-label="人工用时记录">
    <div className="section-heading"><div><h2><Clock3 size={16} /> 人工用时</h2><p>记录准备、检查和返工；机器等待时间不计入。</p></div>
      <button className="text-action" onClick={() => setExpanded(value => !value)} aria-expanded={expanded}><Plus size={14} />登记用时</button></div>
    <p>本项目已登记 <strong>{Math.round(data.total_seconds / 60 * 10) / 10} 分钟</strong> · {data.entries.length} 条记录</p>
    {expanded && <form className="timelog-form" onSubmit={event => { event.preventDefault(); void save() }}>
      <label className="timelog-form-wide">任务名称<input className="text-input" value={task} onChange={event => setTask(event.target.value)} required maxLength={300} /></label>
      <label>人工用时（分钟）<input className="text-input" type="number" min="0.1" max="1440" step="0.1" value={minutes} onChange={event => setMinutes(event.target.value)} required /></label>
      <label>活动<select className="text-input" value={activity} onChange={event => setActivity(event.target.value)}>{Object.entries(activities).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
      <label>阶段<select className="text-input" value={stage} onChange={event => setStage(event.target.value)}>{['问题', '文献', '设计', '执行', '分析', '写作', '审查返修'].map((label, index) => <option key={label} value={`S${index + 1}`}>{label}</option>)}</select></label>
      <label>工作方式<select className="text-input" value={method} onChange={event => setMethod(event.target.value)}><option value="platform">使用本平台</option><option value="current">原有工作方式</option></select></label>
      <div className="timelog-form-wide"><button className="primary-btn" disabled={busy || !task.trim() || Number(minutes) <= 0}>{busy ? '保存中…' : '保存记录'}</button></div>
    </form>}
    {(showAll ? data.entries : data.entries.slice(0, 5)).map(entry => <div className="capability-row" key={entry.id}><span><strong>{entry.task_label}</strong><small>{activities[entry.activity] || entry.activity} · {(entry.seconds / 60).toFixed(1)} 分钟 · {entry.method === 'platform' ? '本平台' : '原有方式'} · 修订 {entry.revision}</small></span><button className="text-action" disabled={busy} onClick={() => { setEditing(entry); setEditMinutes(String(entry.seconds / 60)); setReason('') }}>修订</button></div>)}
    {data.entries.length > 5 && <button className="text-action" onClick={() => setShowAll(value => !value)}>{showAll ? '收起记录' : `查看全部 ${data.entries.length} 条`}</button>}
    {editing && <form className="timelog-form" onSubmit={event => { event.preventDefault(); void revise() }}>
      <p className="timelog-form-wide" style={{ margin: 0 }}>修订「{editing.task_label}」；原值和修改原因会保留。</p>
      <label>人工用时（分钟）<input className="text-input" type="number" min="0.1" max="1440" step="any" value={editMinutes} onChange={event => setEditMinutes(event.target.value)} required /></label>
      <label>修订原因<input className="text-input" value={reason} onChange={event => setReason(event.target.value)} required maxLength={1000} /></label>
      <div className="modal-actions timelog-form-wide"><button type="button" className="outline-btn" disabled={busy} onClick={() => setEditing(null)}>取消</button><button className="primary-btn" disabled={busy || !reason.trim()}>{busy ? '保存中…' : '保存修订'}</button></div>
    </form>}
    <p className="subtle">以上是人工登记；尚未形成可比试用或效率改善结论。</p>
  </section>
}
