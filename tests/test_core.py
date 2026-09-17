from fastapi.testclient import TestClient

from server.app import create_app


def client(tmp_path):
    app = create_app(tmp_path)
    c = TestClient(app)
    token = c.get("/api/bootstrap").json()["csrf_token"]
    c.headers.update({"X-CSRF-Token": token})
    return c


def test_projects_are_isolated(tmp_path):
    c = client(tmp_path)
    p1 = c.post("/api/projects", json={"title": "A", "goal": "g1", "mode": "demo"}).json()
    p2 = c.post("/api/projects", json={"title": "B", "goal": "g2", "mode": "demo"}).json()
    c.post(f"/api/projects/{p1['id']}/sources/text", json={"title": "secret", "content": "only-a"})
    assert c.get(f"/api/projects/{p2['id']}").json()["sources"] == []
    assert c.get(f"/api/projects/{p2['id']}/sources/" + p1["id"]).status_code in (404, 405)


def test_duplicate_run_command_is_idempotent(tmp_path):
    c = client(tmp_path)
    p = c.post("/api/projects", json={"title": "A", "goal": "g", "mode": "demo"}).json()
    payload = {"command_id": "cmd-1", "plan_version": 1, "max_steps": 1}
    a = c.post(f"/api/projects/{p['id']}/runs", json=payload)
    b = c.post(f"/api/projects/{p['id']}/runs", json=payload)
    assert a.status_code == b.status_code == 200
    assert a.json()["id"] == b.json()["id"]


def test_live_run_without_budget_or_model_does_not_call_model(tmp_path):
    c = client(tmp_path)
    p = c.post("/api/projects", json={"title": "L", "goal": "g", "mode": "live"}).json()
    r = c.post(f"/api/projects/{p['id']}/runs", json={"command_id": "live-1", "plan_version": 1})
    assert r.status_code == 200
    assert r.json()["status"] == "waiting_resource"
    snap = c.get(f"/api/projects/{p['id']}").json()
    assert snap["runs"][0]["cost_usd"] == 0


def test_malicious_restore_archive_is_rejected(tmp_path):
    c = client(tmp_path)
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../escape.txt", "x")
    r = c.post("/api/projects/restore", files={"file": ("bad.zip", buf.getvalue(), "application/zip")})
    assert r.status_code == 422


def test_changed_stale_manuscript_cannot_be_accepted_export(tmp_path):
    c = client(tmp_path)
    p = c.post("/api/projects", json={"title": "A", "goal": "g", "mode": "demo"}).json()
    manuscript = c.post(f"/api/projects/{p['id']}/manuscript", json={"title": "draft", "content": "claim"}).json()
    c.patch(f"/api/projects/{p['id']}", json={"goal": "changed", "plan_version": 1})
    c.post(f"/api/artifacts/{manuscript['id']}/decision", json={"value": "accepted"})
    r = c.get(f"/api/projects/{p['id']}/export?format=md&accepted=true")
    assert r.status_code == 422


def test_quote_match_is_not_semantic_verification_and_export_stays_blocked(tmp_path):
    c = client(tmp_path)
    p = c.post("/api/projects", json={"title": "A", "goal": "g", "mode": "demo"}).json()
    source = c.post(f"/api/projects/{p['id']}/sources/text", json={"title": "s", "content": "quoted text"}).json()
    evidence = c.post(f"/api/projects/{p['id']}/evidence", json={"source_id": source["id"], "claim": "claim", "quote": "quoted text", "locator": "p1"}).json()
    assert evidence["status"] == "quote_found"
    manuscript = c.post(f"/api/projects/{p['id']}/manuscript", json={"title": "draft", "content": "claim"}).json()
    c.post(f"/api/artifacts/{manuscript['id']}/decision", json={"value": "accepted"})
    assert c.get(f"/api/projects/{p['id']}/export?format=md&accepted=true").status_code == 422


def test_non_loopback_host_is_rejected(tmp_path):
    app = create_app(tmp_path)
    c = TestClient(app)
    assert c.get("/api/health", headers={"host": "attacker.example"}).status_code == 403


def test_api_key_is_write_only_and_not_in_backup(tmp_path):
    c = client(tmp_path)
    result = c.patch("/api/settings", json={"api_key": "super-secret", "model": "model-x"})
    assert result.status_code == 200
    assert "super-secret" not in result.text
    assert "api_key" not in result.json()
    p = c.post("/api/projects", json={"title": "A", "goal": "g", "mode": "demo"}).json()
    z = c.get(f"/api/projects/{p['id']}/export?format=zip").content
    assert b"super-secret" not in z


def test_budget_patch_uses_microdollars_without_changing_plan(tmp_path):
    c = client(tmp_path)
    p = c.post("/api/projects", json={"title": "A", "goal": "g", "mode": "live"}).json()
    r = c.patch(f"/api/projects/{p['id']}", json={"budget_usd": 0.000001, "plan_version": 1})
    assert r.status_code == 200
    assert r.json()["budget_usd"] == 0.000001
    assert r.json()["plan_version"] == 1
