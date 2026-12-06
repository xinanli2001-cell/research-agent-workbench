import { useEffect, useState } from 'react'
import { Brain, CircleAlert, FileText, Gauge, LoaderCircle, RefreshCw } from 'lucide-react'
import { api, ApiError } from './api'
import type { Artifact, EvaluationReport, Snapshot } from './types'

const hypothesisStatus: Record<string, string> = { proposed: '待检验', tested: '已检验', supported: '支持', partially_supported: '部分支持', not_supported: '不支持', dropped: '已放弃' }
const signalLabels: Record<string, string> = {
  citation_unresolved: '引用无法解析', citation_limited_scope: '依据仅摘要/元数据', number_not_in_results: '数字不在执行结果中',
  weak_support: '与所引来源重合度低', uncited_literature_assertion: '文献性断言未引用', causal_language_without_design: '因果措辞缺少设计支持',
  significance_without_test: '“显著”缺少检验', claim_exceeds_verdict: '措辞强于主张判定', novelty_exceeds_check: '新颖性宣称超出查新结论',
}
const verdictLabels: Record<string, string> = { yes: '支持', partial: '部分支持', no: '不支持', unreviewed: '未判定' }
const auditLabels: Record<string, string> = { PASS: '通过', WARN: '警告', FAIL: '未通过', BLOCKED: '缺少结论', NOT_APPLICABLE: '不适用' }
const noveltyLabels: Record<string, string> = { novel_angle: '新视角', incremental: '渐进改进', overlapping: '与已有工作重合', insufficient_literature: '文献不足以判新', unreviewed: '未判定' }
const killLabels: Record<string, string> = { fatal_unresolvable_without_new_data: '致命硬伤（需新实验）', major_resolvable_by_revision: '严重问题（可改写收窄）', minor_or_none: '无致命反驳', blocked: '缺少结论' }
const independenceLabels: Record<string, string> = { cross_family: '跨模型家族审查', same_family: '同家族审查', unverified_family: '审查家族未核实', same_model_fallback: '执行模型自审' }
const failureLabels: Record<string, string> = {
  implementation_drift: '执行偏离设计', overexcitement: '过度宣称', memory_degradation: '长程记忆退化',
  citation_fabrication: '引用问题', weak_evidence: '证据薄弱', training_data_bias: '依赖模型记忆',
}

function percent(value: unknown) { return typeof value === 'number' ? `${Math.round(value * 100)}%` : '—' }
function count(value: unknown) { return Array.isArray(value) ? value.length : typeof value === 'number' ? value : '—' }

export function ResearchInsights({ snapshot, onArtifact, onError }: { snapshot: Snapshot; onArtifact: (artifact: Artifact) => void; onError: (message: string) => void }) {
  const [tab, setTab] = useState<'memory' | 'evaluation'>('memory')
  const [report, setReport] = useState<EvaluationReport | null>(null)
  const [loading, setLoading] = useState(false)
  const memory = snapshot.memory
  const manuscriptCount = snapshot.artifacts.filter(item => item.kind === 'manuscript').length
  const evaluationArtifact = snapshot.artifacts.find(item => item.kind === 'evaluation_report')

  const load = async () => {
    setLoading(true)
    try { setReport(await api.evaluation(snapshot.project.id)) }
    catch (error) { onError(error instanceof ApiError ? error.message : '自动评估读取失败。') }
    finally { setLoading(false) }
  }
  useEffect(() => { if (tab === 'evaluation') void load() }, [tab, snapshot.project.id, manuscriptCount, snapshot.artifacts.length])

  if (!memory?.version && !manuscriptCount) return null
  const data = memory?.data || {}
  const metrics = report?.metrics || {}
  const flaggedModes = Object.entries(report?.failure_mode_signals || {}).filter(([, value]) => value.flagged)
  const flaggedClaims = (report?.claims || []).filter(claim => claim.signals.length).slice(0, 8)

  return <section className="wb-panel wb-insights" aria-labelledby="wb-insights-title">
    <div className="wb-panel-heading">
      <h2 id="wb-insights-title">研究状态</h2>
      <div className="wb-insight-tabs" role="tablist" aria-label="研究状态视图">
        <button role="tab" aria-selected={tab === 'memory'} onClick={() => setTab('memory')}><Brain size={14} />研究记忆{memory?.version ? ` v${memory.version}` : ''}</button>
        <button role="tab" aria-selected={tab === 'evaluation'} onClick={() => setTab('evaluation')}><Gauge size={14} />自动评估</button>
      </div>
    </div>

    {tab === 'memory' ? <div className="wb-insight-body" role="tabpanel">
      {!memory?.version ? <p className="wb-insight-empty">推进研究后，各阶段确认的问题、假设、决策和发现会汇总在这里，并注入后续阶段，避免长流程中前后不一致。</p> : <>
        {data.research_question && <div className="wb-memory-question"><span>研究问题</span><strong>{data.research_question}</strong></div>}
        {!!data.hypotheses?.length && <div className="wb-memory-block"><h3>假设</h3><ul className="wb-hypotheses">{data.hypotheses.map((item, index) => <li key={item.id || index}><b>{item.id || `#${index + 1}`}</b><span>{item.statement || '—'}</span><em className={`wb-hyp-${item.status || 'proposed'}`}>{hypothesisStatus[item.status || 'proposed'] || item.status}</em></li>)}</ul></div>}
        <div className="wb-memory-columns">
          {!!data.key_decisions?.length && <div className="wb-memory-block"><h3>关键决策</h3><ul>{data.key_decisions.slice(-6).map((item, index) => <li key={index}>{String(item)}</li>)}</ul></div>}
          {!!data.open_questions?.length && <div className="wb-memory-block"><h3>未决问题</h3><ul>{data.open_questions.slice(-6).map((item, index) => <li key={index}>{String(item)}</li>)}</ul></div>}
          {!!data.key_findings?.length && <div className="wb-memory-block"><h3>主要发现</h3><ul>{data.key_findings.slice(-6).map((item, index) => <li key={index}>{item.text}{item.stage && <small> · {item.stage}</small>}</li>)}</ul></div>}
        </div>
        <p className="wb-insight-foot">最近更新：{memory.stage} · 版本 {memory.version}。记忆只汇总模型在阶段输出中声明的内容，不代表已核验。</p>
      </>}
    </div> : <div className="wb-insight-body" role="tabpanel">
      <div className="wb-insight-toolbar"><span>基于最新稿件、执行结果与执行契约的可计算一致性信号</span><button className="wb-ghost-button" onClick={() => void load()} disabled={loading}>{loading ? <LoaderCircle size={14} className="wb-spin" /> : <RefreshCw size={14} />}重新计算</button></div>
      {!report ? <p className="wb-insight-empty">{loading ? '正在计算…' : '尚未读取评估。'}</p> : report.status !== 'evaluated' ? <p className="wb-insight-empty">{report.message || '尚无稿件，无法评估。'}</p> : <>
        <div className="wb-metric-grid">
          <Metric label="稿件主张" value={count(metrics.claim_count)} hint={`已引用 ${percent(metrics.cited_claim_share)}`} />
          <Metric label="引用支持率" value={percent(metrics.citation_support_rate)} hint={`${count(metrics.quote_backed_claims)} 条有定位引文`} />
          <Metric label="数值一致率" value={percent(metrics.numeric_consistency_rate)} hint={`${count(metrics.numbers_matched)}/${count(metrics.numbers_reported)} 个数字对应执行结果`} />
          <Metric label="契约假设已检验" value={percent(metrics.contract_tested_rate)} hint={`稿件报告 ${percent(metrics.contract_reported_rate)}`} />
          <Metric label="不可解析引用" value={count(metrics.unresolved_citations)} warn={count(metrics.unresolved_citations) !== 0} hint={`仅摘要依据 ${count(metrics.limited_scope_citations)}`} />
          <Metric label="措辞提示" value={Number(metrics.causal_language_flags || 0) + Number(metrics.significance_flags || 0) + Number(metrics.novelty_overclaim_flags || 0)} warn={Number(metrics.causal_language_flags || 0) + Number(metrics.significance_flags || 0) + Number(metrics.novelty_overclaim_flags || 0) > 0} hint="因果 / 显著性 / 新颖性" />
        </div>
        {report.assurance && (report.assurance.experiment_audit || report.assurance.novelty_check || report.assurance.manuscript_audit || report.assurance.kill_argument || Object.keys(report.assurance.claim_verdicts || {}).length > 0) && <div className="wb-memory-block wb-assurance">
          <h3>跨模型审查{report.assurance.reviewer_independence && <em className={`wb-independence wb-ind-${report.assurance.reviewer_independence.mode}`}>{independenceLabels[report.assurance.reviewer_independence.mode] || report.assurance.reviewer_independence.mode}</em>}{report.process?.review_rounds ? <small> · 已审稿 {report.process.review_rounds} 轮 / 稿件 v{report.manuscript?.version || 1}</small> : null}</h3>
          {report.assurance.novelty_check && <div className="wb-audit"><span className={`wb-audit-overall wb-audit-${report.assurance.novelty_check.status === 'overlapping' ? 'WARN' : 'PASS'}`}>文献查新：{noveltyLabels[report.assurance.novelty_check.status] || report.assurance.novelty_check.status}</span>{(report.assurance.novelty_check.marginal_contribution || report.assurance.novelty_check.enforcement.length > 0) && <ul>{report.assurance.novelty_check.marginal_contribution && <li><span>边际贡献：{report.assurance.novelty_check.marginal_contribution}</span></li>}{report.assurance.novelty_check.enforcement.map((note, idx) => <li key={idx}><span>{note}</span></li>)}</ul>}</div>}
          {report.assurance.experiment_audit && <div className="wb-audit"><span className={`wb-audit-overall wb-audit-${report.assurance.experiment_audit.overall}`}>实验完整性审计：{auditLabels[report.assurance.experiment_audit.overall] || report.assurance.experiment_audit.overall}</span><ul>{Object.entries(report.assurance.experiment_audit.dimensions).filter(([, value]) => value.status !== 'PASS' && value.status !== 'NOT_APPLICABLE').map(([key, value]) => <li key={key}><b className={`wb-audit-${value.status}`}>{auditLabels[value.status] || value.status}</b><span>{value.description}{value.findings[0] ? `：${value.findings[0]}` : ''}</span></li>)}</ul></div>}
          {Object.keys(report.assurance.claim_verdicts || {}).length > 0 && <ul className="wb-hypotheses">{Object.entries(report.assurance.claim_verdicts || {}).map(([id, value]) => <li key={id}><b>{id}</b><span>{value.what_results_support || value.missing_evidence || '—'}{value.enforcement.length ? <small className="wb-enforcement"> · {value.enforcement.join('；')}</small> : null}</span><em className={`wb-verdict-${value.final}`}>{verdictLabels[value.final] || value.final} · 置信度 {value.confidence}</em></li>)}</ul>}
          {report.assurance.manuscript_audit && <div className="wb-audit"><span className={`wb-audit-overall wb-audit-${report.assurance.manuscript_audit.overall}`}>零上下文稿件审计：{auditLabels[report.assurance.manuscript_audit.overall] || report.assurance.manuscript_audit.overall}</span><ul>{Object.entries(report.assurance.manuscript_audit.dimensions).filter(([, value]) => value.status !== 'PASS' && value.status !== 'NOT_APPLICABLE').map(([key, value]) => <li key={key}><b className={`wb-audit-${value.status}`}>{auditLabels[value.status] || value.status}</b><span>{value.description}{value.findings[0] ? `：${value.findings[0]}` : ''}</span></li>)}</ul></div>}
          {report.assurance.kill_argument && <div className="wb-audit"><span className={`wb-audit-overall wb-audit-${report.assurance.kill_argument.severity === 'minor_or_none' ? 'PASS' : report.assurance.kill_argument.severity === 'major_resolvable_by_revision' ? 'WARN' : 'FAIL'}`}>致命反驳检查：{killLabels[report.assurance.kill_argument.severity] || report.assurance.kill_argument.severity}{report.assurance.kill_argument.claim_downgrade_required ? '（需收窄核心主张）' : ''}</span><ul>{report.assurance.kill_argument.kill_arguments.map((item, idx) => <li key={idx}><b className={item.survives_defense ? 'wb-audit-FAIL' : 'wb-audit-PASS'}>{item.title}</b><span>{item.attack}{item.existing_defense ? `（现有缓解：${item.existing_defense}）` : ''}</span></li>)}</ul></div>}
        </div>}
        {flaggedModes.length > 0 && <div className="wb-memory-block"><h3>失败模式信号</h3><ul className="wb-failure-list">{flaggedModes.map(([key, value]) => <li key={key}><CircleAlert size={14} /><span><b>{failureLabels[key] || key}</b>{value.description}</span><em>{value.items.length}</em></li>)}</ul></div>}
        {flaggedClaims.length > 0 && <div className="wb-memory-block"><h3>需要检查的句子</h3><ul className="wb-claim-list">{flaggedClaims.map(claim => <li key={claim.id}><p>{claim.text}</p><span>{claim.signals.map(signal => <i key={signal}>{signalLabels[signal] || signal}</i>)}</span></li>)}</ul></div>}
        {!!report.contract_coverage?.length && <div className="wb-memory-block"><h3>执行契约覆盖</h3><ul className="wb-hypotheses">{report.contract_coverage.map(item => <li key={item.id}><b>{item.id}</b><span>{item.statement}</span><em className={item.tested_in_execution ? 'wb-hyp-tested' : 'wb-hyp-dropped'}>{item.tested_in_execution ? '已检验' : '未检验'}{item.reported_in_manuscript ? ' · 已写入稿件' : ' · 稿件未提及'}</em></li>)}</ul></div>}
        {!!report.reviewer_rubric?.length && <div className="wb-memory-block"><h3>隔离审查评分</h3><ul className="wb-rubric">{report.reviewer_rubric.map(item => <li key={item.title}><b>{item.title}</b><span>{Object.entries(item.scores).map(([key, value]) => `${key} ${value}`).join(' · ')}</span>{item.decision && <em>{item.decision}</em>}</li>)}</ul></div>}
        <p className="wb-insight-foot">{report.boundary}</p>
        {evaluationArtifact && <button className="wb-inline-action" onClick={() => onArtifact(evaluationArtifact)}><FileText size={14} />打开 S7 冻结的评估报告（v{evaluationArtifact.version}）</button>}
      </>}
    </div>}
  </section>
}

function Metric({ label, value, hint, warn = false }: { label: string; value: string | number; hint?: string; warn?: boolean }) {
  return <div className={`wb-metric ${warn ? 'is-warn' : ''}`}><span>{label}</span><strong>{value}</strong>{hint && <small>{hint}</small>}</div>
}
