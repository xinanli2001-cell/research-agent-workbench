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
        if not check or check['result'] != 'supported' or check['plan_version'] != project['plan_version']:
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
