import { ReviewerSettings } from './ReviewerSettings'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Check, ChevronDown, CircleAlert, ExternalLink, Gauge, KeyRound, LoaderCircle, RefreshCw, Settings2, ShieldCheck, SlidersHorizontal, WalletCards, X } from 'lucide-react'
import { api, ApiError } from './api'
import type { Capabilities, Project, ProviderOption, Settings, Snapshot, UsageResponse } from './types'
import './settings-view.css'

type SettingsViewProps = {
  snapshot?: Snapshot
  initialCapabilities?: Capabilities
  onRefresh?: () => void
  setNotice: (value: string) => void
  setError: (value: string) => void
}

type SettingsDraft = {
  provider_id: string
  model: string
  api_base: string
  api_protocol: string
  reasoning_effort: string
  timeout_seconds: number
  max_tokens_parameter: string
  input_price_per_million: number | null
  output_price_per_million: number | null
  cached_input_price_per_million: number | null
  cache_creation_price_per_million: number | null
  max_output_tokens: number
  budget_limit_usd: number | null
  budget_mode: string
  paid_calls_enabled: boolean
}

type ProjectDraft = { title: string; goal: string; language: 'zh' | 'en' }

const apiProtocols = [
  ['auto', '自动识别'],
  ['responses', 'Responses API'],
  ['chat_completions', 'Chat Completions'],
  ['anthropic', 'Anthropic Messages'],
  ['gemini', 'Gemini'],
] as const
const reasoningEfforts = [['default', '默认'], ['none', '关闭'], ['low', '低'], ['medium', '中'], ['high', '高'], ['max', '最大']] as const
const tokenParameters = [['auto', '自动'], ['max_tokens', 'max_tokens'], ['max_completion_tokens', 'max_completion_tokens']] as const

function messageOf(error: unknown) {
  return error instanceof ApiError || error instanceof Error ? error.message : '无法读取本地服务返回，请重试。'
}

function numberOrNull(value: unknown, fallback: number | null = null) {
  if (value === null || value === undefined || value === '') return fallback
  const number = Number(value)
  return Number.isFinite(number) ? number : fallback
}

function draftFromSettings(settings: Settings, providerId = settings.provider_id || ''): SettingsDraft {
  return {
    provider_id: providerId,
    model: settings.model || '',
    api_base: settings.api_base || '',
    api_protocol: settings.api_protocol || 'auto',
    reasoning_effort: settings.reasoning_effort || 'default',
    timeout_seconds: numberOrNull(settings.timeout_seconds, 180) || 180,
    max_tokens_parameter: settings.max_tokens_parameter || 'auto',
    input_price_per_million: numberOrNull(settings.input_price_per_million),
    output_price_per_million: numberOrNull(settings.output_price_per_million),
    cached_input_price_per_million: numberOrNull(settings.cached_input_price_per_million),
    cache_creation_price_per_million: numberOrNull(settings.cache_creation_price_per_million),
    max_output_tokens: numberOrNull(settings.max_output_tokens, 4096) || 4096,
    budget_limit_usd: numberOrNull(settings.budget_limit_usd),
    budget_mode: settings.budget_mode || 'monitor',
    paid_calls_enabled: Boolean(settings.paid_calls_enabled),
  }
}

function normalizedEndpoint(value?: string) {
  const input = (value || '').trim().replace(/\/+$/, '')
  if (!input) return ''
  try {
    const url = new URL(input)
    return `${url.protocol}//${url.host}`.toLowerCase()
  } catch {
    return input.toLowerCase()
  }
}

function formatInteger(value: number | null | undefined) {
  return value == null || !Number.isFinite(value) ? '—' : new Intl.NumberFormat('zh-CN').format(value)
}

function formatCost(value: number | null | undefined, currency = 'USD') {
  if (value == null || !Number.isFinite(value)) return '未估算'
  return `${currency === 'USD' ? '$' : `${currency} `}${value.toFixed(4)}`
}

function formatSummaryCost(summary: UsageResponse['summary'] | undefined, currency: string) {
  if (!summary || summary.total_calls === 0) return '未估算'
  if (summary.estimated_cost_usd == null && (summary.uncertain_calls > 0 || summary.usage_missing_calls > 0)) return '待核对'
  return formatCost(summary.estimated_cost_usd, currency)
}

function summaryCostNote(summary: UsageResponse['summary'] | undefined) {
  if (!summary || summary.total_calls === 0) return '尚无模型调用'
  const notes: string[] = []
  if (summary.uncertain_calls > 0) notes.push(`${summary.uncertain_calls} 次状态不确定`)
  if (summary.usage_missing_calls > 0) notes.push('估算不完整')
  if (summary.unpriced_calls > 0) notes.push(`${summary.unpriced_calls} 次未定价`)
  return notes.length ? notes.join(' · ') : '基于已配置价格'
}

function callStatusLabel(status: string) {
  const labels: Record<string, string> = { known: '已返回', failed: '请求失败', unknown: '待核对', sending: '调用中' }
  return labels[status] || status
}

function formatDate(value?: string) {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

function capabilityText(item?: { available: boolean; reason?: string }) {
  if (!item) return '服务端未返回'
  return item.available ? '可用' : item.reason || '不可用'
}

export function SettingsView({ snapshot, initialCapabilities, onRefresh, setNotice, setError }: SettingsViewProps) {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [draft, setDraft] = useState<SettingsDraft | null>(null)
  const [projectDraft, setProjectDraft] = useState<ProjectDraft | null>(null)
  const [projectBudget, setProjectBudget] = useState<number | null>(snapshot?.project.budget_usd ?? null)
  const [apiKey, setApiKey] = useState('')
  const [providers, setProviders] = useState<ProviderOption[]>([])
  const [capabilities, setCapabilities] = useState<Capabilities>(snapshot?.capabilities || initialCapabilities || {})
  const [usage, setUsage] = useState<UsageResponse | null>(null)
  const [scope, setScope] = useState<'global' | 'project'>('global')
  const [loading, setLoading] = useState(true)
  const [usageLoading, setUsageLoading] = useState(false)
  const [busy, setBusy] = useState('')
  const [pageError, setPageError] = useState('')
  const [usageError, setUsageError] = useState('')
  const usageRequestRef = useRef(0)

  const project = snapshot?.project
  const currentProvider = useMemo(() => providers.find(provider => provider.id === draft?.provider_id), [draft?.provider_id, providers])
  const providerOptions = useMemo(() => {
    if (!draft?.provider_id || providers.some(provider => provider.id === draft.provider_id)) return providers
    return [{ id: draft.provider_id, name: `${draft.provider_id}（当前）` }, ...providers]
  }, [draft?.provider_id, providers])
  const hostChanged = Boolean(settings && draft && normalizedEndpoint(settings.api_base) !== normalizedEndpoint(draft.api_base))
  const needsNewKey = Boolean(settings?.has_api_key && hostChanged && !apiKey.trim())
  const missingApiKey = Boolean(settings && !settings.has_api_key && !apiKey.trim())
  const enforcedWithoutLimit = draft?.budget_mode === 'enforced' && (!draft.budget_limit_usd || draft.budget_limit_usd <= 0)

  useEffect(() => {
    let alive = true
    setLoading(true)
    setPageError('')
    Promise.allSettled([api.settings(), api.providers(), api.capabilities()]).then(results => {
      if (!alive) return
      const settingsResult = results[0]
      if (settingsResult.status === 'fulfilled') {
        const settingsValue = settingsResult.value
        const providerCatalog = results[1].status === 'fulfilled' ? results[1].value.providers || [] : []
        const exactMatch = providerCatalog.find(provider => provider.id !== 'custom' && normalizedEndpoint(provider.api_base) === normalizedEndpoint(settingsValue.api_base))
        const inferred = settingsValue.provider_id && settingsValue.provider_id !== 'custom' ? settingsValue.provider_id : exactMatch?.id || settingsValue.provider_id || 'custom'
        setSettings(settingsValue)
        setDraft(draftFromSettings(settingsValue, inferred))
      } else setPageError(messageOf(settingsResult.reason))
      if (results[1].status === 'fulfilled') setProviders(results[1].value.providers || [])
      if (results[2].status === 'fulfilled') setCapabilities(results[2].value)
      setLoading(false)
    })
    return () => { alive = false }
  }, [])

  useEffect(() => {
    const nextCapabilities = snapshot?.capabilities || initialCapabilities
    if (nextCapabilities) setCapabilities(nextCapabilities)
  }, [initialCapabilities, snapshot?.capabilities])

  useEffect(() => {
    if (!project) {
      setProjectDraft(null)
      setProjectBudget(null)
      setScope('global')
      return
    }
    setProjectDraft({ title: project.title, goal: project.goal, language: project.language || 'zh' })
    setProjectBudget(project.budget_usd ?? null)
  }, [project?.id])

  const loadUsage = async (nextScope = scope) => {
    const requestId = ++usageRequestRef.current
    setUsageLoading(true)
    setUsageError('')
    try {
      const result = await api.usage(nextScope === 'project' ? project?.id : undefined)
      if (requestId === usageRequestRef.current) setUsage(result)
    } catch (error) {
      if (requestId === usageRequestRef.current) setUsageError(messageOf(error))
    } finally {
      if (requestId === usageRequestRef.current) setUsageLoading(false)
    }
  }

  useEffect(() => { void loadUsage(scope) }, [scope, project?.id])

  const updateDraft = <K extends keyof SettingsDraft>(key: K, value: SettingsDraft[K]) => setDraft(current => current ? { ...current, [key]: value } : current)

  const saveModel = async () => {
    if (!draft || !settings || needsNewKey || missingApiKey) return
    setBusy('model')
    try {
      const saved = await api.updateSettings({ provider_id: draft.provider_id || undefined, model: draft.model.trim(), api_base: draft.api_base.trim(), api_protocol: draft.api_protocol, ...(apiKey.trim() ? { api_key: apiKey.trim() } : {}), ...(!settings.paid_calls_enabled ? { paid_calls_enabled: true } : {}) })
      setSettings(saved)
      setDraft(current => current ? { ...current, provider_id: saved.provider_id || current.provider_id, model: saved.model || current.model, api_base: saved.api_base || current.api_base, api_protocol: saved.api_protocol || current.api_protocol, paid_calls_enabled: Boolean(saved.paid_calls_enabled) } : current)
      setApiKey('')
      setPageError('')
      setNotice(settings.paid_calls_enabled ? '模型设置已保存。' : '模型设置已保存并启用；后续主动运行会使用已配置的 API 额度。')
      setCapabilities(await api.capabilities())
      onRefresh?.()
    } catch (error) { setError(messageOf(error)) }
    finally { setBusy('') }
  }

  const clearKey = async () => {
    if (!settings) return
    setBusy('key')
    try {
      const saved = await api.updateSettings({ clear_api_key: true })
      setSettings(saved)
      setApiKey('')
      setDraft(current => current ? { ...current, paid_calls_enabled: Boolean(saved.paid_calls_enabled) } : current)
      setPageError('')
      setNotice('API 密钥已清除。')
      setCapabilities(await api.capabilities())
      onRefresh?.()
    } catch (error) { setError(messageOf(error)) }
    finally { setBusy('') }
  }

  const saveAdvanced = async () => {
    if (!draft) return
    if (enforcedWithoutLimit) {
      setPageError('强制预算模式需要填写大于 0 的全局预算上限。')
      return
    }
    setBusy('advanced')
    try {
      const maxOutputTokens = Math.min(1000000, Math.max(1, Number(draft.max_output_tokens) || 1))
      const timeoutSeconds = Math.min(600, Math.max(10, Number(draft.timeout_seconds) || 10))
      const saved = await api.updateSettings({ input_price_per_million: draft.input_price_per_million, output_price_per_million: draft.output_price_per_million, cached_input_price_per_million: draft.cached_input_price_per_million, cache_creation_price_per_million: draft.cache_creation_price_per_million, budget_limit_usd: draft.budget_limit_usd, budget_mode: draft.budget_mode, paid_calls_enabled: draft.paid_calls_enabled, max_output_tokens: maxOutputTokens, reasoning_effort: draft.reasoning_effort, timeout_seconds: timeoutSeconds, max_tokens_parameter: draft.max_tokens_parameter })
      setSettings(saved)
      setDraft(current => current ? { ...current, max_output_tokens: maxOutputTokens, timeout_seconds: timeoutSeconds } : current)
      setPageError('')
      await loadUsage()
      setNotice(draft.budget_mode === 'enforced' ? '预算与调用设置已保存；强制预算仍会在服务端派发前检查。' : '预算与调用设置已保存；当前为监控模式。')
      onRefresh?.()
    } catch (error) { setError(messageOf(error)) }
    finally { setBusy('') }
  }

  const saveProject = async () => {
    if (!project || !projectDraft || busy === 'project') return
    setBusy('project')
    try {
      const nextProjectDraft = { title: projectDraft.title.trim(), goal: projectDraft.goal.trim(), language: projectDraft.language }
      await api.updateProject(project.id, { ...nextProjectDraft, plan_version: project.plan_version })
      setProjectDraft(nextProjectDraft)
      setPageError('')
      setNotice('项目基本信息已保存。')
      onRefresh?.()
    } catch (error) { setError(messageOf(error)) }
    finally { setBusy('') }
  }

  const saveProjectBudget = async () => {
    if (!project || busy === 'project-budget') return
    setBusy('project-budget')
    try {
      await api.updateProject(project.id, { budget_usd: projectBudget, plan_version: project.plan_version })
      setPageError('')
      await loadUsage()
      setNotice('当前项目预算已单独保存。')
      onRefresh?.()
    } catch (error) { setError(messageOf(error)) }
    finally { setBusy('') }
  }

  const selectProvider = (id: string) => {
    const provider = providers.find(item => item.id === id)
    setDraft(current => current ? { ...current, provider_id: id, model: id === current.provider_id ? current.model : '', api_base: provider ? provider.api_base || '' : current.api_base, api_protocol: provider?.api_protocol || current.api_protocol } : current)
  }

  if (loading) return <div className="sv-page"><div className="sv-loading"><LoaderCircle size={18} className="spin" />正在读取模型与用量设置…</div></div>
  if (!settings || !draft) return <div className="sv-page"><div className="sv-state sv-error"><CircleAlert size={18} /><div><strong>设置暂时不可用</strong><p>{pageError || '本地服务没有返回设置。'}</p><button className="outline-btn" onClick={() => window.location.reload()}>重新读取</button></div></div></div>

  return <div className="sv-page">
    <section className="sv-header"><div><h1>模型与设置</h1><p>先看实际用量，再按需调整模型、预算和当前项目。</p></div><button className="sv-refresh" type="button" onClick={() => { void loadUsage(); onRefresh?.() }} disabled={usageLoading}><RefreshCw size={15} className={usageLoading ? 'sv-spin' : ''} />刷新用量</button></section>
    {pageError && <div className="sv-inline-error"><CircleAlert size={15} />{pageError}<button type="button" onClick={() => setPageError('')} aria-label="关闭错误"><X size={14} /></button></div>}
    <UsageOverview usage={usage} loading={usageLoading} error={usageError} scope={scope} hasProject={Boolean(project)} onScope={next => setScope(next)} onRetry={() => void loadUsage()} onReconciled={async message => { setNotice(message); await loadUsage(); onRefresh?.() }} onError={setError} />

    <section className="sv-section sv-model-section"><div className="sv-section-head"><div><h2>模型服务</h2><p>保存只更新模型配置，不会自动连接测试或发送模型请求。</p></div><span className={`sv-status ${settings.paid_calls_enabled ? 'on' : 'off'}`}><span />{settings.paid_calls_enabled ? '已启用' : '未启用'}</span></div>
      <div className="sv-model-grid">
        <label className="sv-field"><span>服务商</span><select value={draft.provider_id} onChange={event => selectProvider(event.target.value)}><option value="">选择服务商</option>{providerOptions.map(provider => <option key={provider.id} value={provider.id}>{provider.name}</option>)}</select>{currentProvider?.notes && <small>{currentProvider.notes}</small>}</label>
        <label className="sv-field"><span>模型名称</span><input value={draft.model} onChange={event => updateDraft('model', event.target.value)} placeholder={currentProvider?.model_placeholder || '例如 deepseek-chat'} /></label>
        <label className="sv-field sv-field-wide"><span>API 基址</span><input value={draft.api_base} onChange={event => updateDraft('api_base', event.target.value)} placeholder="由服务商提供的 API 地址" /></label>
        <label className="sv-field"><span>API 密钥</span><input type="password" value={apiKey} onChange={event => setApiKey(event.target.value)} placeholder={settings.has_api_key ? '已保存；留空保持当前密钥' : '尚未配置'} autoComplete="new-password" /></label>
        <div className="sv-key-state"><KeyRound size={15} /><span>{settings.has_api_key ? '已有本地密钥' : '尚未保存密钥'}<small>密钥只写不读</small></span></div>
      </div>
      {currentProvider?.docs_url && <a className="sv-doc-link" href={currentProvider.docs_url} target="_blank" rel="noreferrer">查看服务商文档 <ExternalLink size={13} /></a>}
      {needsNewKey && <div className="sv-warning"><CircleAlert size={15} />已保存密钥对应的服务商或 API 基址发生变化，请输入新密钥后再保存。</div>}
      <div className="sv-model-actions"><button className="primary-btn" type="button" disabled={busy !== '' || needsNewKey || missingApiKey || !draft.model.trim() || !draft.api_base.trim()} onClick={() => void saveModel()}>{busy === 'model' ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />}{settings.paid_calls_enabled ? '保存模型设置' : '保存并启用模型'}</button><button className="danger-btn" type="button" disabled={busy !== '' || !settings.has_api_key} onClick={() => void clearKey()}>{busy === 'key' ? <LoaderCircle size={14} className="spin" /> : <X size={14} />}清除密钥</button></div>
      <p className="sv-action-note"><ShieldCheck size={14} />保存模型后，后续主动运行可能使用 API 额度；本页不会自动执行连接测试。</p>
    </section>

    <details className="sv-disclosure"><summary><span><SlidersHorizontal size={16} /><strong>进阶设置：预算与调用</strong><small>价格、上限与请求参数</small></span><ChevronDown size={17} /></summary><div className="sv-disclosure-body">
      <div className="sv-budget-state"><div><span>预算模式</span><strong>{draft.budget_mode === 'enforced' ? '强制预算' : '监控模式'}</strong></div><p>{draft.budget_mode === 'enforced' ? '超过已登记上限时，服务端会在派发前阻止新计费调用。' : '监控模式只记录实际与估算用量，不要求预算上限。'}</p></div>
      <div className="sv-advanced-grid">
        <label className="sv-field"><span>预算模式</span><select value={draft.budget_mode} onChange={event => updateDraft('budget_mode', event.target.value)}><option value="monitor">监控模式</option><option value="enforced">强制预算</option></select></label>
        <label className="sv-field"><span>全局预算上限（USD）</span><input type="number" min="0" step="0.01" value={draft.budget_limit_usd ?? ''} onChange={event => updateDraft('budget_limit_usd', numberOrNull(event.target.value))} placeholder={draft.budget_mode === 'monitor' ? '监控模式可留空' : '强制预算必填'} /></label>
        <label className="sv-field"><span>输入价格（USD / 百万 token）</span><input type="number" min="0" step="0.0001" value={draft.input_price_per_million ?? ''} onChange={event => updateDraft('input_price_per_million', numberOrNull(event.target.value))} placeholder="未配置" /></label>
        <label className="sv-field"><span>输出价格（USD / 百万 token）</span><input type="number" min="0" step="0.0001" value={draft.output_price_per_million ?? ''} onChange={event => updateDraft('output_price_per_million', numberOrNull(event.target.value))} placeholder="未配置" /></label>
        <label className="sv-field"><span>缓存输入价格（USD / 百万 token）</span><input type="number" min="0" step="0.0001" value={draft.cached_input_price_per_million ?? ''} onChange={event => updateDraft('cached_input_price_per_million', numberOrNull(event.target.value))} placeholder="未配置" /></label>
        <label className="sv-field"><span>缓存创建价格（USD / 百万 token）</span><input type="number" min="0" step="0.0001" value={draft.cache_creation_price_per_million ?? ''} onChange={event => updateDraft('cache_creation_price_per_million', numberOrNull(event.target.value))} placeholder="未配置" /></label>
        <label className="sv-field"><span>输出 token 上限</span><input type="number" min="1" max="1000000" step="1" value={draft.max_output_tokens} onChange={event => updateDraft('max_output_tokens', Number(event.target.value) || 0)} /></label>
        <label className="sv-field"><span>超时（秒）</span><input type="number" min="10" max="600" step="1" value={draft.timeout_seconds} onChange={event => updateDraft('timeout_seconds', Number(event.target.value) || 0)} onBlur={() => updateDraft('timeout_seconds', Math.min(600, Math.max(10, Number(draft.timeout_seconds) || 10)))} /></label>
        <label className="sv-field"><span>推理强度</span><select value={draft.reasoning_effort} onChange={event => updateDraft('reasoning_effort', event.target.value)}>{reasoningEfforts.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
        <label className="sv-field"><span>token 参数名</span><select value={draft.max_tokens_parameter} onChange={event => updateDraft('max_tokens_parameter', event.target.value)}>{tokenParameters.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
        <label className="sv-field"><span>协议 <small>随模型设置保存</small></span><select value={draft.api_protocol} onChange={event => updateDraft('api_protocol', event.target.value)}>{apiProtocols.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
        <label className="sv-toggle"><input type="checkbox" checked={draft.paid_calls_enabled} onChange={event => updateDraft('paid_calls_enabled', event.target.checked)} /><span><strong>允许付费调用</strong><small>只有主动运行才会触发调用。</small></span></label>
      </div>
      {enforcedWithoutLimit && <div className="sv-warning"><CircleAlert size={15} />强制预算模式需要大于 0 的全局预算上限。</div>}
      <div className="sv-disclosure-actions"><button className="primary-btn" type="button" disabled={busy !== '' || enforcedWithoutLimit} onClick={() => void saveAdvanced()}>{busy === 'advanced' ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />}保存预算与调用</button></div>
      {project ? <div className="sv-project-budget"><div><span>当前项目预算上限（USD）</span><small>两项上限同时生效；仅强制预算模式限制调用。</small></div><div className="sv-project-budget-form"><input aria-label="当前项目预算上限（USD）" type="number" min="0" step="0.01" value={projectBudget ?? ''} onChange={event => setProjectBudget(numberOrNull(event.target.value))} placeholder="未登记" /><button className="outline-btn" type="button" disabled={busy !== ''} onClick={() => void saveProjectBudget()}>{busy === 'project-budget' ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />}保存项目预算</button></div></div> : <div className="sv-project-empty"><WalletCards size={15} />未选择项目，不能编辑项目限额。</div>}
    </div></details>

    <ReviewerSettings settings={settings} providers={providers} capabilities={capabilities} onSaved={async saved => { setSettings(saved); try { setCapabilities(await api.capabilities()) } catch { /* capability refresh is best-effort */ } onRefresh?.() }} setNotice={setNotice} setError={setError} />

    {projectDraft && project && <details className="sv-disclosure sv-project-details"><summary><span><Settings2 size={16} /><strong>当前项目基本信息</strong><small>名称、研究目标与稿件语言</small></span><ChevronDown size={17} /></summary><div className="sv-disclosure-body"><div className="sv-project-grid"><label className="sv-field"><span>项目名称</span><input value={projectDraft.title} onChange={event => setProjectDraft({ ...projectDraft, title: event.target.value })} /></label><label className="sv-field"><span>稿件语言</span><select value={projectDraft.language} onChange={event => setProjectDraft({ ...projectDraft, language: event.target.value as 'zh' | 'en' })}><option value="zh">简体中文</option><option value="en">English</option></select></label><label className="sv-field sv-field-wide"><span>研究目标</span><textarea value={projectDraft.goal} onChange={event => setProjectDraft({ ...projectDraft, goal: event.target.value })} /></label></div><button className="primary-btn" type="button" disabled={busy !== '' || !projectDraft.title.trim() || !projectDraft.goal.trim()} onClick={() => void saveProject()}>{busy === 'project' ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />}保存项目基本信息</button></div></details>}

    <details className="sv-disclosure sv-capabilities"><summary><span><Gauge size={16} /><strong>能力状态</strong><small>本地服务返回的可用性</small></span><ChevronDown size={17} /></summary><div className="sv-disclosure-body"><CapabilityRow label="模型" item={capabilities.model} /><CapabilityRow label="执行器" item={capabilities.executor} /><CapabilityRow label="科学计算沙箱" item={capabilities.sandbox} /><CapabilityRow label="独立审查模型" item={capabilities.reviewer as { available: boolean; reason?: string } | undefined} /><CapabilityRow label="真实检索" item={capabilities.search} /><CapabilityRow label="文档处理" item={capabilities.documents} /></div></details>
  </div>
}

function UsageOverview({ usage, loading, error, scope, hasProject, onScope, onRetry, onReconciled, onError }: { usage: UsageResponse | null; loading: boolean; error: string; scope: 'global' | 'project'; hasProject: boolean; onScope: (scope: 'global' | 'project') => void; onRetry: () => void; onReconciled: (message: string) => Promise<void>; onError: (message: string) => void }) {
  const summary = usage?.summary
  const daily = usage?.daily || []
  const activeDays = daily.filter(item => item.calls > 0)
  const maxCalls = Math.max(...daily.map(item => item.calls), 1)
  const enforced = usage?.budget.mode === 'enforced'
  const reconcilableRows = (usage?.recent || []).filter(row => row.reconcilable)
  return <section className="sv-usage">
    <div className="sv-usage-head"><div><h2>用量监控</h2><p>实际调用与估算费用；缺少价格或用量时保留未知。</p></div><div className="sv-scope" role="tablist" aria-label="用量范围"><button type="button" role="tab" aria-selected={scope === 'global'} className={scope === 'global' ? 'active' : ''} onClick={() => onScope('global')}>全部项目</button>{hasProject && <button type="button" role="tab" aria-selected={scope === 'project'} className={scope === 'project' ? 'active' : ''} onClick={() => onScope('project')}>当前项目</button>}</div></div>
    {loading && <div className="sv-usage-state"><LoaderCircle size={16} className="sv-spin" />正在读取真实用量…</div>}
    {!loading && error && <div className="sv-usage-state sv-error"><CircleAlert size={16} /><span>{error}</span><button className="outline-btn" type="button" onClick={onRetry}>重试</button></div>}
    {!loading && !error && usage && <>
      <div className="sv-metrics"><Metric label="调用次数" value={formatInteger(summary?.total_calls)} note={summary && summary.uncertain_calls ? `${summary.uncertain_calls} 次状态不确定` : '服务端记录'} /><Metric label="输入 token" value={formatInteger(summary?.input_tokens)} note={summary && summary.usage_missing_calls ? `${summary.usage_missing_calls} 次缺少用量` : '已返回用量'} /><Metric label="输出 token" value={formatInteger(summary?.output_tokens)} note={summary ? `${formatInteger(summary.reasoning_tokens)} 推理 token` : '—'} /><Metric label="估算费用" value={formatSummaryCost(summary, usage.currency)} note={summaryCostNote(summary)} /></div>
      {reconcilableRows.length > 0 && <ReconciliationBox rows={reconcilableRows} onReconciled={onReconciled} onError={onError} />}
      <div className={`sv-usage-lower${enforced ? '' : ' sv-usage-lower-only'}`}>
        <div className="sv-daily"><div className="sv-subhead"><strong>近 30 天</strong><span>{activeDays.length ? `${activeDays.length} 天有记录` : '暂无记录'}</span></div>{activeDays.length ? <div className="sv-bars">{daily.map((item, index) => <div className="sv-bar-item" key={item.date} title={`${item.date} · ${item.calls} 次调用`}><div className="sv-bar-track"><span style={{ height: item.calls ? `${Math.max((item.calls / maxCalls) * 100, 8)}%` : '0%' }} /></div><small>{index % 5 === 0 ? item.date.slice(5) : ''}</small></div>)}</div> : <div className="sv-empty">暂无近 30 天调用记录。</div>}</div>
        {enforced && <div className="sv-budget-summary"><div className="sv-subhead"><strong>预算状态</strong><span>强制预算</span></div><strong className="sv-budget-value">{usage.budget.remaining_usd == null ? '无法计算剩余' : formatCost(usage.budget.remaining_usd, usage.currency)}</strong><p>{usage.budget.limit_usd == null ? '未登记全局上限' : `全局上限 ${formatCost(usage.budget.limit_usd, usage.currency)}`}{usage.budget.project_limit_usd == null ? '' : ` · 项目上限 ${formatCost(usage.budget.project_limit_usd, usage.currency)}`}</p></div>}
      </div>
      <div className="sv-recent"><div className="sv-subhead"><strong>近期调用</strong><span>{usage.recent.length} 条</span></div>{usage.recent.length ? <div className="sv-table-wrap"><table><thead><tr><th>时间</th><th>模型</th><th>状态</th><th>输入 / 输出</th><th>费用</th></tr></thead><tbody>{usage.recent.map(row => <tr key={row.id}><td>{formatDate(row.created_at)}</td><td><strong>{row.model || '未返回模型'}</strong><small>{row.provider_id || row.api_protocol || '—'}</small></td><td><span className={`sv-call-status ${row.status}`}>{callStatusLabel(row.status)}</span></td><td>{row.input_tokens == null || row.output_tokens == null ? '用量不完整' : `${formatInteger(row.input_tokens)} / ${formatInteger(row.output_tokens)}`}</td><td>{formatCost(row.estimated_cost_usd, usage.currency)}</td></tr>)}</tbody></table></div> : <div className="sv-empty">暂无近期调用记录。</div>}</div>
    </>}
  </section>
}

function ReconciliationBox({ rows, onReconciled, onError }: { rows: UsageResponse['recent']; onReconciled: (message: string) => Promise<void>; onError: (message: string) => void }) {
  const [selectedId, setSelectedId] = useState(rows[0]?.id || '')
  const [resolution, setResolution] = useState<'not_billed' | 'billed'>('not_billed')
  const [costUsd, setCostUsd] = useState('0')
  const [inTokens, setInTokens] = useState('0')
  const [outTokens, setOutTokens] = useState('0')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const active = rows.find(item => item.id === selectedId) || rows[0]

  const submit = async () => {
    if (!active || !note.trim() || busy) return
    setBusy(true)
    try {
      const res = await api.reconcileOperation(active.id, {
        resolution,
        note: note.trim(),
        cost_usd: resolution === 'billed' ? Math.max(0, Number(costUsd) || 0) : 0,
        input_tokens: resolution === 'billed' ? Math.max(0, Math.round(Number(inTokens) || 0)) : 0,
        output_tokens: resolution === 'billed' ? Math.max(0, Math.round(Number(outTokens) || 0)) : 0,
      })
      setNote('')
      await onReconciled(res.run_unlocked ? '已登记账单核对结论，关联运行已解锁为暂停状态，可前往运行详情恢复或取消。' : '已登记账单核对结论。')
    } catch (err) {
      onError(messageOf(err))
    } finally {
      setBusy(false)
    }
  }

  return <div className="sv-reconcile-box" role="region" aria-label="待核对调用核销">
    <div className="sv-reconcile-head"><span>待核对外部调用（{rows.length} 条）</span><strong>请先核对服务商账单或请求日志后再解锁</strong></div>
    <div className="sv-advanced-grid" style={{ marginTop: 4 }}>
      <label className="sv-field sv-field-wide"><span>选择待核对记录</span><select value={active?.id || ''} onChange={e => setSelectedId(e.target.value)}>{rows.map(r => <option key={r.id} value={r.id}>{formatDate(r.created_at)} · {r.model || r.provider_id || '未知模型'} · {r.project_title || r.project_id || ''}{r.error ? `（${r.error.slice(0, 45)}）` : ''}</option>)}</select></label>
      <label className="sv-field"><span>核对结果</span><select value={resolution} onChange={e => setResolution(e.target.value as 'not_billed' | 'billed')}><option value="not_billed">服务商未扣费（记 $0 失败）</option><option value="billed">服务商已扣费（登记实际账单）</option></select></label>
      {resolution === 'billed' && <>
        <label className="sv-field"><span>账单金额（USD）</span><input type="number" min="0" step="0.000001" value={costUsd} onChange={e => setCostUsd(e.target.value)} /></label>
        <label className="sv-field"><span>输入 token</span><input type="number" min="0" step="1" value={inTokens} onChange={e => setInTokens(e.target.value)} /></label>
        <label className="sv-field"><span>输出 token</span><input type="number" min="0" step="1" value={outTokens} onChange={e => setOutTokens(e.target.value)} /></label>
      </>}
      <label className="sv-field sv-field-wide"><span>核对依据说明（必填）</span><input value={note} onChange={e => setNote(e.target.value)} placeholder="例如：核对 DeepSeek 控制台请求列表，超时未生成账单" /></label>
    </div>
    <div className="sv-disclosure-actions"><button className="primary-btn" type="button" disabled={busy || !active || !note.trim()} onClick={() => void submit()}>{busy ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />}确认核对并解锁</button></div>
  </div>
}

function Metric({ label, value, note }: { label: string; value: string; note: string }) { return <div className="sv-metric"><span>{label}</span><strong>{value}</strong><small>{note}</small></div> }
function CapabilityRow({ label, item }: { label: string; item?: { available: boolean; reason?: string } }) { return <div className="sv-cap-row"><span className={`sv-cap-dot ${item?.available ? 'available' : 'unavailable'}`} /><strong>{label}</strong><small>{capabilityText(item)}</small></div> }
