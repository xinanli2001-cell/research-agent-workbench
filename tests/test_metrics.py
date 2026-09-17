import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from server.archive import create_archive, restore_archive
from server.db import Database, utcnow
from server.metrics import install_metrics_routes


@pytest.fixture
def effort_store(tmp_path):
    db = Database(tmp_path)
    def require_project(pid):
        row = db.one('SELECT * FROM projects WHERE id=?', (pid,))
        if not row:
            raise KeyError('project not found')
        return dict(row)
    wf = SimpleNamespace(db=db, data_dir=tmp_path, _dispatch_lock=threading.RLock(), require_project=require_project)
    now = utcnow()
    db.execute('INSERT INTO projects(id,title,goal,mode,language,status,stage,plan_version,budget_usd,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
               ('p_effort', '用时测试', '核验人工记录', 'demo', 'zh', 'draft', 'S1', 1, 0, now, now))
    app = FastAPI()
    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return JSONResponse({'detail': str(exc)}, status_code=409 if 'version' in str(exc) else 422)
    install_metrics_routes(app, wf, lambda: None)
    with TestClient(app) as client:
        yield client, wf
    db.close()


def test_effort_revision_preserves_original_and_rejects_stale_edit(effort_store):
    client, wf = effort_store
    created = client.post('/api/projects/p_effort/time-entries', json={'task_label': '检查引用', 'seconds': 600, 'activity': 'review'}).json()
    response = client.patch(f'/api/time-entries/{created["id"]}', json={'seconds': 720, 'reason': '补记核对时间', 'expected_revision': 1})
    assert response.status_code == 200
    assert response.json()['revision'] == 2
    stale = client.patch(f'/api/time-entries/{created["id"]}', json={'seconds': 800, 'reason': '过期页面', 'expected_revision': 1})
    assert stale.status_code == 409
    history = client.get(f'/api/time-entries/{created["id"]}/history').json()
    assert len(history) == 2
    assert history[0]['new_seconds'] == 600
    assert history[1]['old_seconds'] == 600
    assert history[1]['new_seconds'] == 720
    summary = client.get('/api/projects/p_effort/time-entries').json()
    assert summary['total_seconds'] == 720
    assert summary['by_activity']['review'] == 720
    assert summary['measurement_status'] == 'user_attested'
    assert summary['efficiency_conclusion'] == 'not_evaluated'


def test_effort_archive_round_trip_remaps_history_and_does_not_invent_measurements(effort_store):
    client, wf = effort_store
    empty = client.get('/api/projects/p_effort/time-entries').json()
    assert empty['entries'] == []
    assert empty['total_seconds'] == 0
    old = client.post('/api/projects/p_effort/time-entries', json={'task_label': '修复脚本', 'seconds': 900}).json()
    restored = restore_archive(create_archive('p_effort', wf), wf)
    entries = client.get(f'/api/projects/{restored["id"]}/time-entries').json()['entries']
    assert len(entries) == 1
    assert entries[0]['id'] != old['id']
    history = client.get(f'/api/time-entries/{entries[0]["id"]}/history').json()
    assert history[0]['entry_id'] == entries[0]['id']
    assert history[0]['project_id'] == restored['id']
    assert history[0]['new_seconds'] == 900


@pytest.mark.parametrize('body', [{'task_label': '  ', 'seconds': 60}, {'task_label': '非法用时', 'seconds': -1}, {'task_label': '非法方式', 'seconds': 60, 'method': 'automatically_inferred'}])
def test_effort_invalid_input_does_not_create_records(effort_store, body):
    client, wf = effort_store
    assert client.post('/api/projects/p_effort/time-entries', json=body).status_code == 422
    assert client.get('/api/projects/p_effort/time-entries').json()['entries'] == []
