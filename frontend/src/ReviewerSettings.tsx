import { useEffect, useState } from 'react'
import { Check, ChevronDown, CircleAlert, KeyRound, LoaderCircle, Scale, X } from 'lucide-react'
import { api, ApiError } from './api'
import type { Capabilities, ProviderOption, Settings } from './types'

type Draft = {
  reviewer_enabled: boolean
  reviewer_required: boolean
  reviewer_provider_id: string
  reviewer_api_base: string
  reviewer_api_protocol: string
  reviewer_model: string
  reviewer_reasoning_effort: string
  reviewer_input_price_per_million: number | null
  reviewer_output_price_per_million: number | null
  experiment_audit_enabled: boolean
  result_claim_gate_enabled: boolean
}

const modeLabels: Record<string, string> = { cross_family: '跨模型家族', same_family: '同一模型家族', unverified_family: '家族未核实', same_model_fallback: '未配置，退回执行模型' }

function toDraft(settings: Settings): Draft {
  const value = settings as Record<string, unknown>
  const text = (key: string, fallback = '') => typeof value[key] === 'string' ? value[key] as string : fallback
  const num = (key: string) => typeof value[key] === 'number' ? value[key] as number : null
  return {
    reviewer_enabled: Boolean(value.reviewer_enabled), reviewer_required: Boolean(value.reviewer_required),
    reviewer_provider_id: text('reviewer_provider_id', 'custom'), reviewer_api_base: text('reviewer_api_base'), reviewer_api_protocol: text('reviewer_api_protocol', 'auto'),
    reviewer_model: text('reviewer_model'), reviewer_reasoning_effort: text('reviewer_reasoning_effort', 'high'),
    reviewer_input_price_per_million: num('reviewer_input_price_per_million'), reviewer_output_price_per_million: num('reviewer_output_price_per_million'),
    experiment_audit_enabled: value.experiment_audit_enabled !== false, result_claim_gate_enabled: value.result_claim_gate_enabled !== false,
  }
}

export function ReviewerSettings({ settings, providers, capabilities, onSaved, setNotice, setError }: { settings: Settings; providers: ProviderOption[]; capabilities: Capabilities; onSaved: (settings: Settings) => void; setNotice: (value: string) => void; setError: (value: string) => void }) {
  const [draft, setDraft] = useState<Draft>(() => toDraft(settings))
  const [apiKey, setApiKey] = useState('')
  const [busy, setBusy] = useState('')
  useEffect(() => { setDraft(toDraft(settings)) }, [settings])
  const hasKey = Boolean((settings as Record<string, unknown>).has_reviewer_api_key)
  const reviewer = capabilities.reviewer as { available?: boolean; mode?: string; note?: string; executor_family?: string; reviewer_family?: string } | undefined
  const update = <K extends keyof Draft>(key: K, value: Draft[K]) => setDraft(current => ({ ...current, [key]: value }))
  const selectProvider = (id: string) => {
    const provider = providers.find(item => item.id === id)
    setDraft(current => ({ ...current, reviewer_provider_id: id, reviewer_api_base: provider?.api_base || current.reviewer_api_base, reviewer_api_protocol: provider?.api_protocol || current.reviewer_api_protocol, reviewer_model: id === current.reviewer_provider_id ? current.reviewer_model : '' }))
  }
  const save = async () => {
    setBusy('save')
    try {
      const saved = await api.updateSettings({ ...draft, reviewer_model: draft.reviewer_model.trim(), reviewer_api_base: draft.reviewer_api_base.trim() || undefined, ...(apiKey.trim() ? { reviewer_api_key: apiKey.trim() } : {}) })
      setApiKey('')
      onSaved(saved)
      setNotice(draft.reviewer_enabled ? '审查模型设置已保存；审计、主张判定和 S7 审查将使用它。' : '审查设置已保存；未启用独立审查模型时由执行模型完成审查。')
    } catch (error) { setError(error instanceof ApiError ? error.message : '保存失败') }
    finally { setBusy('') }
  }
  const clearKey = async () => {
    setBusy('clear')
    try { onSaved(await api.updateSettings({ clear_reviewer_api_key: true })); setNotice('审查模型密钥已清除。') }
    catch (error) { setError(error instanceof ApiError ? error.message : '清除失败') }
    finally { setBusy('') }
  }
  const canSave = !draft.reviewer_enabled || (draft.reviewer_model.trim() && draft.reviewer_api_base.trim() && (hasKey || apiKey.trim()))

  return <details className="sv-disclosure sv-reviewer"><summary><span><Scale size={16} /><strong>独立审查模型</strong><small>跨模型审计、结果-主张判定与 S7 审查</small></span><ChevronDown size={17} /></summary><div className="sv-disclosure-body">
    <div className="sv-budget-state"><div><span>当前审查独立性</span><strong>{modeLabels[reviewer?.mode || 'same_model_fallback'] || reviewer?.mode}</strong></div><p>{reviewer?.note || '执行模型写代码和稿件，另一家族的模型负责审计与判定，用来发现同一模型自我检查时会漏掉的错误。'}{reviewer?.executor_family ? ` 执行：${reviewer.executor_family}；审查：${reviewer.reviewer_family}。` : ''}</p></div>
    <div className="sv-advanced-grid">
      <label className="sv-toggle"><input type="checkbox" checked={draft.reviewer_enabled} onChange={event => update('reviewer_enabled', event.target.checked)} /><span><strong>启用独立审查模型</strong><small>建议选择与执行模型不同的服务商。</small></span></label>
      <label className="sv-toggle"><input type="checkbox" checked={draft.reviewer_required} onChange={event => update('reviewer_required', event.target.checked)} /><span><strong>必须使用独立审查</strong><small>审查模型不可用时暂停，而不是退回执行模型。</small></span></label>
      <label className="sv-field"><span>服务商</span><select value={draft.reviewer_provider_id} onChange={event => selectProvider(event.target.value)}><option value="custom">自定义</option>{providers.filter(item => item.id !== 'custom').map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <label className="sv-field"><span>模型名称</span><input value={draft.reviewer_model} onChange={event => update('reviewer_model', event.target.value)} placeholder="例如 claude-opus-5" /></label>
      <label className="sv-field sv-field-wide"><span>API 基址</span><input value={draft.reviewer_api_base} onChange={event => update('reviewer_api_base', event.target.value)} placeholder="审查模型服务商的 API 地址" /></label>
      <label className="sv-field"><span>API 密钥</span><input type="password" value={apiKey} onChange={event => setApiKey(event.target.value)} placeholder={hasKey ? '已保存；留空保持当前密钥' : '尚未配置'} autoComplete="new-password" /></label>
      <div className="sv-key-state"><KeyRound size={15} /><span>{hasKey ? '已有审查模型密钥' : '尚未保存审查密钥'}<small>与执行模型密钥分开保存，只写不读</small></span></div>
      <label className="sv-field"><span>推理强度</span><select value={draft.reviewer_reasoning_effort} onChange={event => update('reviewer_reasoning_effort', event.target.value)}>{[['default', '服务商默认'], ['medium', '中'], ['high', '高'], ['max', '最高']].map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label className="sv-field"><span>协议</span><select value={draft.reviewer_api_protocol} onChange={event => update('reviewer_api_protocol', event.target.value)}>{[['auto', '自动'], ['responses', 'Responses'], ['chat_completions', 'Chat Completions'], ['anthropic', 'Claude Messages'], ['gemini', 'Gemini']].map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label className="sv-field"><span>输入价格（USD / 百万 token）</span><input type="number" min="0" step="0.0001" value={draft.reviewer_input_price_per_million ?? ''} onChange={event => update('reviewer_input_price_per_million', event.target.value === '' ? null : Number(event.target.value))} placeholder="强制预算模式必填" /></label>
      <label className="sv-field"><span>输出价格（USD / 百万 token）</span><input type="number" min="0" step="0.0001" value={draft.reviewer_output_price_per_million ?? ''} onChange={event => update('reviewer_output_price_per_million', event.target.value === '' ? null : Number(event.target.value))} placeholder="强制预算模式必填" /></label>
      <label className="sv-toggle"><input type="checkbox" checked={draft.experiment_audit_enabled} onChange={event => update('experiment_audit_enabled', event.target.checked)} /><span><strong>实验完整性审计</strong><small>代码运行成功后检查硬编码结果、死代码、未声明的数据处理等，每次运行约 1 次审查调用。</small></span></label>
      <label className="sv-toggle"><input type="checkbox" checked={draft.result_claim_gate_enabled} onChange={event => update('result_claim_gate_enabled', event.target.checked)} /><span><strong>结果-主张判定</strong><small>S5 前逐个假设判定 yes / partial / no，写稿措辞不得超过判定。</small></span></label>
    </div>
    {draft.reviewer_enabled && !canSave && <div className="sv-warning"><CircleAlert size={15} />启用独立审查需要填写模型名称、API 基址并保存密钥。</div>}
    <div className="sv-disclosure-actions"><button className="primary-btn" type="button" disabled={busy !== '' || !canSave} onClick={() => void save()}>{busy === 'save' ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />}保存审查设置</button><button className="danger-btn" type="button" disabled={busy !== '' || !hasKey} onClick={() => void clearKey()}>{busy === 'clear' ? <LoaderCircle size={14} className="spin" /> : <X size={14} />}清除审查密钥</button></div>
  </div></details>
}
