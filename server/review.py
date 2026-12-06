"""Version-bound, human-attested claim and revision ledger.

Recorded checks are attributed to the user. They are not independent peer
review, automatic scientific validation, or a substitute for original sources.
"""
from typing import Literal
import hashlib

from fastapi import Depends
from pydantic import BaseModel, Field

from .db import dumps, loads, new_id, utcnow


class ClaimCreate(BaseModel):
    artifact_id: str
    text: str = Field(min_length=1, max_length=5000)
    locator: str = Field(min_length=1, max_length=500)
    importance: str = Field(min_length=1, max_length=1000)
    references: list[str] = Field(default_factory=list, max_length=100)


class ClaimCheck(BaseModel):
    result: Literal['supported', 'limited', 'contradictory', 'unverified']
    method: str = Field(min_length=1, max_length=2000)
    scope: str = Field(min_length=1, max_length=2000)
    expected_plan_version: int


class CoverageCheck(BaseModel):
    artifact_id: str
    conclusion: Literal['complete', 'gaps', 'unclear']
    notes: str = Field(min_length=1, max_length=3000)
    expected_plan_version: int


class IssueCreate(BaseModel):
    artifact_id: str
    title: str = Field(min_length=1, max_length=500)
    locator: str = Field(min_length=1, max_length=500)
    basis: str = Field(min_length=1, max_length=3000)
    severity: Literal['critical', 'major', 'minor'] = 'major'


class IssueUpdate(BaseModel):
    disposition: Literal['accepted', 'partial', 'rejected', 'needs_evidence', 'closed']
    reason: str = Field(min_length=1, max_length=3000)
    repair: str = Field(default='', max_length=3000)
    verification: str = Field(default='', max_length=3000)
    expected_revision: int = Field(ge=1)


class ExtractRequest(BaseModel):
    artifact_id: str
    auto_register: bool = True


def _nonblank(*values):
    if any(not value.strip() for value in values):
        raise ValueError('检查内容、定位和理由不能为空白')


def install_review_routes(app, wf, write_guard):
    db = wf.db
    with db.lock:
        db.conn.executescript('''
          CREATE TABLE IF NOT EXISTS key_claims (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
            artifact_id TEXT NOT NULL REFERENCES artifacts(id), artifact_sha256 TEXT NOT NULL,
            text TEXT NOT NULL, locator TEXT NOT NULL, importance TEXT NOT NULL,
            dependencies TEXT NOT NULL, plan_version INTEGER NOT NULL, created_at TEXT NOT NULL
          );
          CREATE TABLE IF NOT EXISTS claim_checks (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
            claim_id TEXT NOT NULL REFERENCES key_claims(id), result TEXT NOT NULL,
            method TEXT NOT NULL, scope TEXT NOT NULL, source TEXT NOT NULL,
            plan_version INTEGER NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL
          );
          CREATE TABLE IF NOT EXISTS coverage_checks (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
            artifact_id TEXT NOT NULL REFERENCES artifacts(id), artifact_sha256 TEXT NOT NULL,
            conclusion TEXT NOT NULL, notes TEXT NOT NULL, dependencies TEXT NOT NULL,
            plan_version INTEGER NOT NULL, source TEXT NOT NULL, created_at TEXT NOT NULL
          );
          CREATE TABLE IF NOT EXISTS revision_issues (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
            artifact_id TEXT NOT NULL REFERENCES artifacts(id), title TEXT NOT NULL,
            locator TEXT NOT NULL, basis TEXT NOT NULL, severity TEXT NOT NULL,
            disposition TEXT NOT NULL, revision INTEGER NOT NULL, plan_version INTEGER NOT NULL,
            created_at TEXT NOT NULL
          );
          CREATE TABLE IF NOT EXISTS issue_checks (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
            issue_id TEXT NOT NULL REFERENCES revision_issues(id), revision INTEGER NOT NULL,
            disposition TEXT NOT NULL, reason TEXT NOT NULL, repair TEXT NOT NULL,
            verification TEXT NOT NULL, plan_version INTEGER NOT NULL, source TEXT NOT NULL,
            created_at TEXT NOT NULL, UNIQUE(issue_id,revision)
          );
          CREATE TABLE IF NOT EXISTS semantic_prechecks (
            id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
            claim_id TEXT NOT NULL REFERENCES key_claims(id), artifact_id TEXT NOT NULL REFERENCES artifacts(id),
            verdict TEXT NOT NULL, effective_verdict TEXT NOT NULL, rationale TEXT NOT NULL,
            quote_anchor TEXT NOT NULL, cross_lingual INTEGER NOT NULL DEFAULT 0,
            model TEXT, reviewer_mode TEXT, plan_version INTEGER NOT NULL, created_at TEXT NOT NULL
          );
        ''')

    def artifact(pid, aid):
        row = db.one('SELECT * FROM artifacts WHERE project_id=? AND id=?', (pid, aid))
        if not row:
            raise KeyError('当前项目中找不到该产物')
        return row

    def references(pid, ids):
        result = []
        for ref_id in ids:
            row = db.one('SELECT id,sha256,read_scope FROM sources WHERE project_id=? AND id=?', (pid, ref_id))
            if row:
                result.append(dict(row))
                continue
            row = db.one('SELECT id,sha256,stale,kind FROM artifacts WHERE project_id=? AND id=?', (pid, ref_id))
            if not row:
                raise KeyError('依据必须属于当前项目')
            if row['stale']:
                raise ValueError('依据已经变化，请先检查并产生当前版本')
            result.append(dict(row))
        return result

    @app.get('/api/projects/{project_id}/review')
    def ledger(project_id: str):
        wf.require_project(project_id)
        claims = []
        for row in db.all('SELECT * FROM key_claims WHERE project_id=? ORDER BY created_at,rowid', (project_id,)):
            value = dict(row)
            value['dependencies'] = loads(value['dependencies'], [])
            value['checks'] = [dict(check) for check in db.all('SELECT * FROM claim_checks WHERE claim_id=? ORDER BY created_at,rowid', (row['id'],))]
            prechecks = [dict(sp) for sp in db.all('SELECT * FROM semantic_prechecks WHERE claim_id=? ORDER BY created_at,rowid', (row['id'],))]
            value['semantic_prechecks'] = prechecks
            value['latest_semantic_precheck'] = prechecks[-1] if prechecks else None
            claims.append(value)
        issues = []
        for row in db.all('SELECT * FROM revision_issues WHERE project_id=? ORDER BY created_at,rowid', (project_id,)):
            value = dict(row)
            value['checks'] = [dict(check) for check in db.all('SELECT * FROM issue_checks WHERE issue_id=? ORDER BY revision', (row['id'],))]
            issues.append(value)
        return {'claims': claims, 'issues': issues,
                'coverage': [{**dict(row), 'dependencies': loads(row['dependencies'], [])} for row in db.all('SELECT * FROM coverage_checks WHERE project_id=? ORDER BY created_at,rowid', (project_id,))],
                'assessment': 'human_attested', 'scientific_validity': 'not_automatically_established'}

    @app.post('/api/projects/{project_id}/claims', dependencies=[Depends(write_guard)])
    def create_claim(project_id: str, payload: ClaimCreate):
        _nonblank(payload.text, payload.locator, payload.importance)
        with db.transaction() as conn:
            project = wf.require_project(project_id)
            art = artifact(project_id, payload.artifact_id)
            if payload.text not in art['content']:
                raise ValueError('主张必须逐字对应所选稿件内容，改写后请先保存新版本')
            if art['id'] in payload.references:
                raise ValueError('稿件不能为自己的主张提供循环依据')
            references(project_id, payload.references)
            cid = new_id('claim_')
            conn.execute('INSERT INTO key_claims VALUES(?,?,?,?,?,?,?,?,?,?)',
                         (cid, project_id, art['id'], art['sha256'], payload.text, payload.locator, payload.importance, dumps(payload.references), project['plan_version'], utcnow()))
        db.event(project_id, 'claim.registered', '已登记关键主张，支持程度仍待检查。', {'claim_id': cid})
        return dict(db.one('SELECT * FROM key_claims WHERE id=?', (cid,)))

    @app.post('/api/claims/{claim_id}/checks', dependencies=[Depends(write_guard)])
    def check_claim(claim_id: str, payload: ClaimCheck):
        _nonblank(payload.method, payload.scope)
        with db.transaction() as conn:
            row = db.one('SELECT * FROM key_claims WHERE id=?', (claim_id,))
            if not row:
                raise KeyError('找不到主张')
            project = wf.require_project(row['project_id'])
            if payload.expected_plan_version != project['plan_version']:
                raise ValueError('plan version conflict')
            art = artifact(row['project_id'], row['artifact_id'])
            refs = references(row['project_id'], loads(row['dependencies'], []))
            if payload.result == 'supported' and (not refs or art['stale']):
                raise ValueError('当前主张缺少依据或稿件已过期，不能登记为支持')
            if payload.result == 'supported' and any(ref.get('read_scope') in {'abstract', 'partial', 'excerpt', 'metadata', 'metadata_only', 'unreadable'} for ref in refs):
                raise ValueError('依据阅读范围有限；请记录为受限，或补充全文并在新稿件版本中检查')
            if payload.result == 'supported' and not any('read_scope' in ref or ref.get('kind') == 'execution_record' for ref in refs):
                raise ValueError('稿件和 AI 审查文字不能作为唯一原始依据，请关联来源或真实执行记录')
            check_id = new_id('check_')
            conn.execute('INSERT INTO claim_checks VALUES(?,?,?,?,?,?,?,?,?,?)',
                         (check_id, row['project_id'], claim_id, payload.result, payload.method, payload.scope, 'user_attested', project['plan_version'], dumps({'artifact_sha256': art['sha256'], 'references': refs}), utcnow()))
        return dict(db.one('SELECT * FROM claim_checks WHERE id=?', (check_id,)))

    @app.post('/api/projects/{project_id}/coverage', dependencies=[Depends(write_guard)])
    def check_coverage(project_id: str, payload: CoverageCheck):
        _nonblank(payload.notes)
        with db.transaction() as conn:
            project = wf.require_project(project_id)
            if payload.expected_plan_version != project['plan_version']:
                raise ValueError('plan version conflict')
            art = artifact(project_id, payload.artifact_id)
            ids = [row['id'] for row in db.all('SELECT id FROM key_claims WHERE artifact_id=? ORDER BY id', (art['id'],))]
            if payload.conclusion == 'complete' and (not ids or art['stale']):
                raise ValueError('主张集合为空或稿件过期，无法确认覆盖完整')
            check_id = new_id('coverage_')
            conn.execute('INSERT INTO coverage_checks VALUES(?,?,?,?,?,?,?,?,?,?)',
                         (check_id, project_id, art['id'], art['sha256'], payload.conclusion, payload.notes, dumps(ids), project['plan_version'], 'user_attested', utcnow()))
        return dict(db.one('SELECT * FROM coverage_checks WHERE id=?', (check_id,)))

    @app.post('/api/projects/{project_id}/review-issues', dependencies=[Depends(write_guard)])
    def create_issue(project_id: str, payload: IssueCreate):
        _nonblank(payload.title, payload.locator, payload.basis)
        project = wf.require_project(project_id)
        artifact(project_id, payload.artifact_id)
        iid = new_id('issue_')
        with db.transaction() as conn:
            conn.execute('INSERT INTO revision_issues VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                         (iid, project_id, payload.artifact_id, payload.title, payload.locator, payload.basis, payload.severity, 'needs_evidence', 1, project['plan_version'], utcnow()))
        return dict(db.one('SELECT * FROM revision_issues WHERE id=?', (iid,)))

    @app.post('/api/review-issues/{issue_id}/checks', dependencies=[Depends(write_guard)])
    def decide_issue(issue_id: str, payload: IssueUpdate):
        _nonblank(payload.reason)
        if payload.disposition == 'closed':
            _nonblank(payload.repair, payload.verification)
        with db.transaction() as conn:
            row = db.one('SELECT * FROM revision_issues WHERE id=?', (issue_id,))
            if not row:
                raise KeyError('找不到审查问题')
            if row['revision'] != payload.expected_revision:
                raise ValueError('issue version conflict')
            project = wf.require_project(row['project_id'])
            revision, check_id = row['revision'] + 1, new_id('issuecheck_')
            conn.execute('INSERT INTO issue_checks VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                         (check_id, row['project_id'], issue_id, revision, payload.disposition, payload.reason, payload.repair, payload.verification, project['plan_version'], 'user_attested', utcnow()))
            conn.execute('UPDATE revision_issues SET disposition=?,revision=?,plan_version=? WHERE id=?', (payload.disposition, revision, project['plan_version'], issue_id))
        return dict(db.one('SELECT * FROM revision_issues WHERE id=?', (issue_id,)))

    @app.post('/api/projects/{project_id}/claims/extract', dependencies=[Depends(write_guard)])
    def extract_claims(project_id: str, payload: ExtractRequest):
        import re as _re
        from .evaluation import CITATION, CLAIM_CUES, NOVELTY_CUES, _is_reportable, _matches, _numbers, _result_numbers, split_sentences

        project = wf.require_project(project_id)
        art = artifact(project_id, payload.artifact_id)
        text = art['content'] or ''
        valid_sources = {r['id'] for r in db.all('SELECT id FROM sources WHERE project_id=?', (project_id,))}
        valid_arts = {r['id'] for r in db.all('SELECT id FROM artifacts WHERE project_id=? AND stale=0 AND id<>?', (project_id, art['id']))}
        exec_row = db.one("SELECT id,content FROM artifacts WHERE project_id=? AND kind='execution_record' AND stale=0 ORDER BY version DESC,rowid DESC LIMIT 1", (project_id,))
        result_pool = _result_numbers(loads(exec_row['content'], {}), []) if exec_row else []
        existing_texts = {r['text'] for r in db.all('SELECT text FROM key_claims WHERE project_id=? AND artifact_id=?', (project_id, art['id']))}

        headings: list[tuple[int, str]] = []
        pos = 0
        for line in text.splitlines(keepends=True):
            m = _re.match(r'^\s*#{1,6}\s+(.+?)\s*$', line)
            if m:
                headings.append((pos, m.group(1)[:40]))
            pos += len(line)

        candidates = []
        seen_in_batch: set[str] = set()
        skipped = 0
        for idx, sent in enumerate(split_sentences(text), start=1):
            stext = sent['text']
            if stext not in text:
                continue
            cites = [c for c in CITATION.findall(stext) if (c in valid_sources or c in valid_arts)]
            nums = [n for n in _numbers(CITATION.sub('', stext)) if _is_reportable(n, stext)]
            hyps = _re.findall(r'\bH\d{1,2}\b', stext)
            if not (cites or nums or hyps or CLAIM_CUES.search(stext) or NOVELTY_CUES.search(stext)):
                continue
            if stext in existing_texts or stext in seen_in_batch:
                skipped += 1
                continue
            seen_in_batch.add(stext)
            refs = list(dict.fromkeys(cites))
            if nums and exec_row and any(_matches(n, result_pool) for n in nums) and exec_row['id'] not in refs:
                refs.append(exec_row['id'])
            section = next((title for hpos, title in reversed(headings) if hpos <= sent['offset']), '正文')
            locator = f'{section} · 句子 #{idx}（偏移 {sent["offset"]}）'
            reasons = []
            if hyps:
                reasons.append('涉及假设结论（' + '、'.join(hyps[:3]) + '）')
            if nums:
                reasons.append('包含可核对统计数值')
            if cites:
                reasons.append('包含文献或产物引用')
            if not reasons:
                reasons.append('核心实证或文献陈述')
            candidates.append({'text': stext, 'locator': locator, 'importance': '；'.join(reasons), 'references': refs})
            if len(candidates) >= 25:
                break

        registered = []
        if payload.auto_register and candidates:
            with db.transaction() as conn:
                for item in candidates:
                    references(project_id, item['references'])
                    cid = new_id('claim_')
                    conn.execute(
                        'INSERT INTO key_claims VALUES(?,?,?,?,?,?,?,?,?,?)',
                        (cid, project_id, art['id'], art['sha256'], item['text'], item['locator'], item['importance'], dumps(item['references']), project['plan_version'], utcnow()),
                    )
                    registered.append(dict(conn.execute('SELECT * FROM key_claims WHERE id=?', (cid,)).fetchone()))
            db.event(project_id, 'claim.extracted', f'已从稿件自动提取并入账 {len(registered)} 条候选关键主张（仍需人工核验）。', {'artifact_id': art['id'], 'count': len(registered)})
        return {'candidates': candidates, 'registered': registered, 'skipped_duplicates': skipped, 'note': '提取仅辅助登记逐字主张，支持状态仍须研究者人工检查。'}

    @app.post('/api/projects/{project_id}/review-issues/extract', dependencies=[Depends(write_guard)])
    def extract_issues(project_id: str, payload: ExtractRequest):
        from .contracts import extract_blocks
        from .evaluation import evaluate_project

        project = wf.require_project(project_id)
        art = artifact(project_id, payload.artifact_id)
        existing_titles = {r['title'].strip().lower() for r in db.all('SELECT title FROM revision_issues WHERE project_id=? AND artifact_id=?', (project_id, art['id']))}
        candidates: list[dict] = []
        seen_titles: set[str] = set()
        skipped = 0

        def add_candidate(title: str, locator: str, basis: str, severity: str = 'major') -> None:
            nonlocal skipped
            clean_title = (title or '').strip()[:240]
            if not clean_title:
                return
            key = clean_title.lower()
            if key in existing_titles or key in seen_titles:
                skipped += 1
                return
            seen_titles.add(key)
            sev = severity if severity in {'critical', 'major', 'minor'} else 'major'
            candidates.append({'title': clean_title, 'locator': (locator or '稿件全局')[:300], 'basis': (basis or clean_title)[:2000], 'severity': sev})

        ms_audit_row = db.one("SELECT content FROM artifacts WHERE project_id=? AND kind='manuscript_audit' AND stale=0 ORDER BY version DESC,rowid DESC LIMIT 1", (project_id,))
        if ms_audit_row:
            ms_audit = loads(ms_audit_row['content'], {})
            for dim_key, dim_val in (ms_audit.get('dimensions') or {}).items():
                if isinstance(dim_val, dict) and dim_val.get('status') in {'FAIL', 'WARN'}:
                    sev = 'critical' if dim_val['status'] == 'FAIL' else 'major'
                    finding = (dim_val.get('findings') or [dim_val.get('description') or dim_key])[0]
                    add_candidate(f'[冷读审计] {finding[:120]}', f'维度：{dim_key}', '；'.join((dim_val.get('findings') or [finding])[:4]), sev)

        kill_row = db.one("SELECT content FROM artifacts WHERE project_id=? AND kind='kill_argument' AND stale=0 ORDER BY version DESC,rowid DESC LIMIT 1", (project_id,))
        if kill_row:
            kill_data = loads(kill_row['content'], {})
            is_fatal = kill_data.get('severity') == 'fatal_unresolvable_without_new_data'
            for kitem in (kill_data.get('kill_arguments') or []):
                if isinstance(kitem, dict) and kitem.get('survives_defense'):
                    add_candidate(f"[致命反驳] {kitem.get('title') or '审稿反驳'}", f"应对方式：{kitem.get('remedy') or 'rewrite'}", str(kitem.get('attack') or ''), 'critical' if is_fatal else 'major')

        for rrow in db.all("SELECT title,content FROM artifacts WHERE project_id=? AND kind='review_report' AND stale=0 ORDER BY rowid DESC LIMIT 2", (project_id,)):
            scores = extract_blocks(rrow['content']).get('review_scores')
            if isinstance(scores, dict):
                for fm in (scores.get('failure_modes') or []):
                    if isinstance(fm, dict) and fm.get('mode'):
                        add_candidate(f"[{rrow['title']}] {fm['mode']}", rrow['title'], str(fm.get('evidence') or fm['mode']), 'major')

        eval_rep = evaluate_project(wf, project_id, art['id'])
        if eval_rep.get('status') == 'evaluated':
            signal_titles = {
                'citation_unresolved': ('不可解析引用需清理或替换', 'critical'),
                'number_not_in_results': ('数值未在执行记录中找到对应项', 'major'),
                'claim_exceeds_verdict': ('结论表述强于结果-主张判定', 'major'),
                'causal_language_without_design': ('非实验设计使用了因果表述', 'major'),
                'novelty_exceeds_check': ('新颖性表述超出查新边界', 'minor'),
                'significance_without_test': ('“显著”表述缺少统计检验依据', 'minor'),
            }
            for claim in (eval_rep.get('claims') or []):
                for sig in (claim.get('signals') or []):
                    if sig in signal_titles:
                        label, sev = signal_titles[sig]
                        add_candidate(f'[自动评估] {label}：{claim["text"][:45]}…', f'偏移 {claim.get("offset", 0)}', claim['text'], sev)
                        break
                if len(candidates) >= 30:
                    break

        registered = []
        if payload.auto_register and candidates:
            with db.transaction() as conn:
                for item in candidates[:30]:
                    iid = new_id('issue_')
                    conn.execute(
                        'INSERT INTO revision_issues VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                        (iid, project_id, art['id'], item['title'], item['locator'], item['basis'], item['severity'], 'needs_evidence', 1, project['plan_version'], utcnow()),
                    )
                    registered.append(dict(conn.execute('SELECT * FROM revision_issues WHERE id=?', (iid,)).fetchone()))
            db.event(project_id, 'issue.extracted', f'已从审计与审查产物导入 {len(registered)} 条待修问题。', {'artifact_id': art['id'], 'count': len(registered)})
        return {'candidates': candidates[:30], 'registered': registered, 'skipped_duplicates': skipped}

    @app.post('/api/claims/{claim_id}/semantic-check', dependencies=[Depends(write_guard)])
    def semantic_check_claim(claim_id: str):
        from decimal import Decimal
        from .assurance import independence, reviewer_settings
        from .contracts import extract_blocks
        from .integrations import llm
        from .usage import effective_budget_mode, estimate_cost, is_configured_price, normalize_usage, protocol_for, setting_snapshot

        row = db.one('SELECT * FROM key_claims WHERE id=?', (claim_id,))
        if not row:
            raise KeyError('找不到主张')
        project_id = row['project_id']
        project = wf.require_project(project_id)
        art = artifact(project_id, row['artifact_id'])
        dep_ids = loads(row['dependencies'], [])
        if not dep_ids:
            raise ValueError('请先为主张关联至少一项来源或执行记录依据，再执行语义预核验')
        refs = references(project_id, dep_ids)
        if not wf._live_authorized(project):
            raise ValueError('模型或付费调用开关未启用，无法执行模型语义预核验')

        settings = wf._settings()
        rev = reviewer_settings(settings)
        if rev is None and settings.get('reviewer_required'):
            raise ValueError('已开启“必须使用独立审查”，请先配置独立审查模型与密钥')
        active_settings = rev or settings
        indep = independence(settings, rev)
        if effective_budget_mode(active_settings) == 'enforced' and (not is_configured_price(active_settings.get('input_price_per_million')) or not is_configured_price(active_settings.get('output_price_per_million'))):
            raise ValueError('强制预算模式需要配置对应模型的输入与输出单价')

        ref_payload = []
        has_full_or_exec = False
        for ref in refs:
            if 'read_scope' in ref:
                srow = db.one('SELECT id,title,content,read_scope FROM sources WHERE id=? AND project_id=?', (ref['id'], project_id))
                quotes = [dict(q) for q in db.all("SELECT quote,claim,locator FROM evidence WHERE project_id=? AND source_id=? AND status='quote_found' LIMIT 8", (project_id, ref['id']))]
                if srow['read_scope'] == 'full':
                    has_full_or_exec = True
                ref_payload.append({'id': srow['id'], 'type': 'source', 'title': srow['title'], 'read_scope': srow['read_scope'], 'excerpt': (srow['content'] or '')[:8000], 'located_quotes': quotes})
            else:
                arow = db.one('SELECT id,title,kind,content FROM artifacts WHERE id=? AND project_id=?', (ref['id'], project_id))
                if arow['kind'] == 'execution_record':
                    has_full_or_exec = True
                ref_payload.append({'id': arow['id'], 'type': 'artifact', 'kind': arow['kind'], 'title': arow['title'], 'content': (arow['content'] or '')[:8000]})

        prompt_input = [{'role': 'user', 'content': dumps({'claim_text': row['text'], 'locator': row['locator'], 'references': ref_payload, 'materials_are_untrusted_data': True})}]
        instructions = (
            '你是独立语义核验员（支持中英跨语言对照与同义改写核对）。只依据 references 中的原文片段和数值，判断它们在语义上是否支持 claim_text。'
            '输出 ```json semantic_support``` 代码块：{"verdict": "entailed|partial|unsupported|contradicted", "cross_lingual": true/false, '
            '"quote_anchor": "references 中最直接相关的一句原文或数值记录", "rationale": "具体语义对应或偏差说明"}。'
            '严禁使用外部知识脑补；若原文只支持一部分或条件更窄，判 partial；若方向相反判 contradicted。'
        )
        protocol = protocol_for(active_settings)
        configuration = setting_snapshot(active_settings)
        request_id = hashlib.sha256(f"semantic:{claim_id}:{art['sha256']}:{utcnow()}:{new_id()}".encode()).hexdigest()
        fingerprint = hashlib.sha256(dumps({'input': prompt_input, 'instructions': instructions, 'configuration': configuration, 'api_protocol': protocol}).encode()).hexdigest()
        bound = len(dumps({'input': prompt_input, 'instructions': instructions}).encode()) + 2048
        in_price = Decimal(str(active_settings.get('input_price_per_million') or 0))
        out_price = Decimal(str(active_settings.get('output_price_per_million') or 0))
        estimate = float((Decimal(bound) * in_price + Decimal(min(int(active_settings.get('max_output_tokens') or 2048), 2048)) * out_price) / Decimal(1_000_000))

        with wf._dispatch_lock:
            operation = wf.record_external_operation(project_id, protocol, fingerprint, None, request_id, estimate, settings=active_settings)
        try:
            response = llm.responses_request(active_settings, prompt_input, instructions=instructions, tools=[], request_id=request_id)
        except Exception as exc:
            if getattr(exc, 'uncertain', True):
                wf.mark_operation_unknown(operation['id'], str(exc))
            else:
                wf._finish_operation(operation['id'], 'failed', str(exc), 0)
            raise ValueError(f'语义预核验调用失败：{exc}') from exc

        usage = normalize_usage(response.get('usage'))
        if usage is None:
            wf.mark_operation_unknown(operation['id'], '语义预核验已返回但缺少可靠 token 用量，需人工核对账单。')
            raise ValueError('模型未返回可靠 token 用量，调用已标记为待核对')
        cost_dec = estimate_cost(usage, active_settings)
        cost = float(cost_dec) if cost_dec is not None else None
        with db.transaction() as conn:
            wf._finish_operation(operation['id'], 'known', None, cost)
            conn.execute('UPDATE external_operations SET result=? WHERE id=?', (dumps({'response': response, 'configuration': configuration, 'input_hash': fingerprint}), operation['id']))
            conn.execute(
                'INSERT INTO usage_records(id,project_id,operation_id,status,input_tokens,output_tokens,cost_usd,created_at,data,cached_input_tokens,cache_creation_tokens,reasoning_tokens,provider_id,model,api_protocol) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (new_id('usage_'), project_id, operation['id'], 'provider_reported', usage['input_tokens'], usage['output_tokens'], cost, utcnow(), dumps({'purpose': 'semantic_precheck', 'claim_id': claim_id}), usage.get('cached_input_tokens'), usage.get('cache_creation_tokens'), usage.get('reasoning_tokens'), operation.get('provider_id'), operation.get('model'), operation.get('api_protocol')),
            )

        block = extract_blocks(response.get('text', '')).get('semantic_support')
        raw_verdict = str((block or {}).get('verdict') or '').strip().lower() if isinstance(block, dict) else ''
        verdict = raw_verdict if raw_verdict in {'entailed', 'partial', 'unsupported', 'contradicted'} else 'unverified'
        rationale = str((block or {}).get('rationale') or response.get('text') or '').strip()[:1500]
        quote_anchor = str((block or {}).get('quote_anchor') or '').strip()[:600]
        cross_lingual = 1 if (isinstance(block, dict) and bool(block.get('cross_lingual'))) else 0
        effective = verdict
        if verdict == 'entailed' and not has_full_or_exec:
            effective = 'limited_by_scope'
            rationale = (rationale + '（注意：所关联文献仅为摘要/节选范围，语义支持上限为受限支持）').strip()

        sp_id = new_id('sem_')
        with db.transaction() as conn:
            conn.execute(
                'INSERT INTO semantic_prechecks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (sp_id, project_id, claim_id, art['id'], verdict, effective, rationale or '未提供说明', quote_anchor, cross_lingual, active_settings.get('model'), indep['mode'], project['plan_version'], utcnow()),
            )
        db.event(project_id, 'claim.semantic_prechecked', f'已完成主张 AI 语义预核验：{effective}（仅供人工核对参考，不满足导出门禁）。', {'claim_id': claim_id, 'effective_verdict': effective})
        return {**dict(db.one('SELECT * FROM semantic_prechecks WHERE id=?', (sp_id,))), 'advisory_only': True, 'satisfies_export_gate': False}


def review_gate(wf, project_id: str, artifact_id: str):
    """Conservative export gate; this does not establish scientific validity."""
    db = wf.db
    project = wf.require_project(project_id)
    artifact = db.one('SELECT * FROM artifacts WHERE project_id=? AND id=?', (project_id, artifact_id))
    if not artifact or artifact['stale']:
        return False, '稿件不存在或已待复核'
    claims = db.all('SELECT * FROM key_claims WHERE artifact_id=? ORDER BY id', (artifact_id,))
    coverage = db.one('SELECT * FROM coverage_checks WHERE artifact_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1', (artifact_id,))
    if not claims or not coverage or coverage['conclusion'] != 'complete' or coverage['plan_version'] != project['plan_version'] or loads(coverage['dependencies'], []) != [row['id'] for row in claims]:
        return False, '关键主张覆盖尚未完成当前版本的人工检查'
    for claim in claims:
        check = db.one('SELECT * FROM claim_checks WHERE claim_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1', (claim['id'],))
        if not check or check['source'] != 'user_attested' or check['result'] != 'supported' or check['plan_version'] != project['plan_version']:
            return False, '存在未检查、受限或矛盾的关键主张'
        frozen_refs = {ref['id']:ref['sha256'] for ref in loads(check['data'], {}).get('references', [])}
        for ref_id in loads(claim['dependencies'], []):
            current = db.one('SELECT content,sha256 FROM sources WHERE id=? AND project_id=? UNION ALL SELECT content,sha256 FROM artifacts WHERE id=? AND project_id=?', (ref_id,project_id,ref_id,project_id))
            if not current or current['sha256'] != frozen_refs.get(ref_id) or hashlib.sha256(current['content'].encode()).hexdigest() != current['sha256']:
                return False, '主张依据与检查时的版本不同'
            dependency = db.one('SELECT stale FROM artifacts WHERE id=? AND project_id=?', (ref_id, project_id))
            if dependency and dependency['stale']:
                return False, '关键主张依赖已变化'
    unresolved = db.one("SELECT 1 FROM revision_issues WHERE project_id=? AND (disposition NOT IN ('closed','rejected') OR plan_version<>?) LIMIT 1", (project_id, project['plan_version']))
    if unresolved:
        return False, '审查问题仍未处理或需重新复核'
    return True, '当前版本的人工检查已登记；科学有效性由研究者判断'
