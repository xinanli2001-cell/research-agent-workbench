from __future__ import annotations

import json

import httpx

from server.contracts import extract_blocks, merge_memory, strip_blocks, validate_contract
from server.evaluation import evaluate_project, split_sentences
from server.integrations import literature, retrieval, sandbox
from tests.test_runner import create_live_project, live_app, wait_run


class FakeResponse:
    def __init__(self, payload=None, text=None, status_code=200):
        self.status_code, self._payload = status_code, payload
        self.text = text if text is not None else json.dumps(payload or {})

    def json(self):
        return self._payload


def test_new_literature_providers_parse_and_dedupe(monkeypatch):
    openalex = {"results": [{"id": "https://openalex.org/W1", "title": "Sleep and exercise", "doi": "https://doi.org/10.1/abc",
                             "abstract_inverted_index": {"Exercise": [0], "improves": [1], "sleep": [2]}, "publication_year": 2024,
                             "authorships": [{"author": {"display_name": "A. Author"}}], "open_access": {"oa_url": "https://oa.example/pdf"}}]}
    s2 = {"data": [{"paperId": "p1", "title": "Sleep and Exercise", "abstract": "duplicate", "externalIds": {"DOI": "10.1/ABC"}},
                   {"paperId": "p2", "title": "Another paper", "abstract": "Second abstract", "externalIds": {}, "tldr": {"text": "short"}}]}
    esearch = {"esearchresult": {"idlist": ["123"]}}
    efetch = """<PubmedArticleSet><PubmedArticle><MedlineCitation><PMID>123</PMID><Article><ArticleTitle>Trial title</ArticleTitle>
      <Abstract><AbstractText>Background text.</AbstractText><AbstractText>Results text.</AbstractText></Abstract>
      <AuthorList><Author><ForeName>B</ForeName><LastName>Writer</LastName></Author></AuthorList></Article></MedlineCitation>
      <PubmedData><ArticleIdList><ArticleId IdType="doi">10.2/xyz</ArticleId></ArticleIdList></PubmedData></PubmedArticle></PubmedArticleSet>"""

    class Client:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def get(self, url, **kwargs):
            if "openalex" in url: return FakeResponse(openalex)
            if "semanticscholar" in url: return FakeResponse(s2)
            if "esearch" in url: return FakeResponse(esearch)
            if "efetch" in url: return FakeResponse(text=efetch)
            raise httpx.TimeoutException("timeout")

    monkeypatch.setattr(literature.httpx, "Client", Client)
    result = literature.search_literature("sleep", limit=5, providers=["openalex", "semantic_scholar", "pubmed"])
    titles = [item["title"] for item in result["sources"]]
    assert titles == ["Sleep and exercise", "Another paper", "Trial title"]
    assert result["sources"][0]["content"] == "Exercise improves sleep"
    assert result["sources"][0]["metadata"]["open_access_url"] == "https://oa.example/pdf"
    assert result["sources"][2]["doi"] == "10.2/xyz" and "Results text." in result["sources"][2]["content"]
    assert result["errors"] == []


def test_retrieval_ranks_chunks_and_locates_normalized_quotes():
    sources = [{"id": "src_a", "title": "A", "content": "Unrelated gardening notes. " * 30, "read_scope": "full"},
               {"id": "src_b", "title": "B", "content": "Intro. Aerobic exercise   improved sleep quality in older adults.\nMore text.", "read_scope": "abstract"}]
    ranked = retrieval.retrieve(sources, ["exercise sleep quality"], top_k=3)
    assert ranked[0]["source_id"] == "src_b"
    assert retrieval.locate_quote("aerobic exercise improved sleep quality", sources[1]["content"]) is not None
    assert retrieval.locate_quote("exercise cures insomnia entirely", sources[1]["content"]) is None
    assert retrieval.lexical_support("exercise improved sleep", sources[1]["content"]) == 1.0
    assert len(retrieval.chunk("x" * 3000)) >= 3


def test_contract_blocks_validation_and_memory_merge():
    text = "设计正文\n```json analysis_contract\n{\"design_type\": \"correlational\", \"hypotheses\": [{\"id\": \"H1\", \"statement\": \"x predicts y\", \"test\": \"OLS\", \"success_criterion\": \"p<0.05\"}], \"datasets\": [{\"source_id\": \"src_1\", \"unit_of_analysis\": \"sample\", \"variables\": [{\"name\": \"x\"}, {\"name\": \"z\"}]}]}\n```\n```json state_update\n{\"hypotheses\": [{\"id\": \"H1\", \"status\": \"proposed\"}]}\n```"
    blocks = extract_blocks(text)
    assert set(blocks) == {"analysis_contract", "state_update"}
    assert "```" not in strip_blocks(text, {"analysis_contract", "state_update"})
    assert validate_contract(blocks["analysis_contract"], {"src_1": ["x", "y"]}) == ["变量 z 不在数据 src_1 的列中"]
    assert validate_contract(None) == ["缺少 analysis_contract JSON 块"]
    memory = merge_memory({}, {"hypotheses": [{"id": "H1", "statement": "a"}], "search_queries": ["q1"]}, stage="S1", artifact_id="art_1")
    memory = merge_memory(memory, {"hypotheses": [{"id": "H1", "status": "tested"}], "search_queries": ["q1", "q2"]}, stage="S5", artifact_id="art_2")
    assert memory["hypotheses"] == [{"id": "H1", "statement": "a", "status": "tested"}]
    assert memory["search_queries"] == ["q1", "q2"]


def test_sandbox_code_extraction_and_preflight():
    code = sandbox.extract_code("text\n```python\nimport json\njson.dump({}, open('/output/results.json','w'))\n```")
    assert code and sandbox.preflight(code) == []
    assert any("socket" in item for item in sandbox.preflight("import socket\nopen('/output/results.json','w')"))
    assert any("results.json" in item for item in sandbox.preflight("print('/output')"))
    assert sandbox.preflight("def broken(:\n") [0].startswith("语法错误")
    assert sandbox.safe_input_name("../my data?.csv", set()) == "my_data_.csv"


def test_sentence_split_skips_code_and_headings():
    sentences = split_sentences("# Title\n```python\nx = 1.5. y\n```\n第一句话表明效果为 1.25。Second sentence shows 3.5 here. ")
    assert [s["text"] for s in sentences] == ["第一句话表明效果为 1.25。", "Second sentence shows 3.5 here."]


def _pipeline_model(state):
    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        payload = json.loads(input_items[0]["content"]) if isinstance(input_items, list) and isinstance(input_items[0].get("content"), str) else {}
        state["calls"].append(instructions[:60])
        state.setdefault("models", []).append((settings.get("model"), instructions))

        def reply(text):
            return {"id": request_id, "status": "completed", "text": text, "output": [], "tool_calls": [], "usage": {"input_tokens": 10, "output_tokens": 10}, "raw": {}}

        if "提取证据" in instructions:
            chunk = payload["chunks"][0]
            state["literature_id"] = chunk["source_id"]
            return reply("```json evidence\n" + json.dumps({"evidence": [
                {"chunk_id": chunk["chunk_id"], "source_id": chunk["source_id"], "quote": "positively associated with sleep quality", "claim": "运动与睡眠质量正相关", "relevance": 8, "stance": "supports"},
                {"chunk_id": chunk["chunk_id"], "source_id": chunk["source_id"], "quote": "halves all-cause mortality in every population", "claim": "fabricated", "relevance": 9},
            ]}, ensure_ascii=False) + "\n```")
        if "形成明确的研究问题" in instructions:
            return reply("研究问题正文\n```json state_update\n" + json.dumps({"research_question": "运动时长是否与睡眠质量相关", "hypotheses": [{"id": "H1", "statement": "x 与 y 正相关", "status": "proposed"}], "search_queries": ["exercise sleep quality"]}) + "\n```")
        if "文献查新与贡献边界检查" in instructions:
            lit = state["literature_id"]
            return reply("```json novelty_check\n" + json.dumps({"status": "novel_angle", "closest_works": [{"source_id": lit, "relation": "related_method", "summary": "cohort association"}], "marginal_contribution": "独立小样本验证"}) + "\n```")
        if "组织文献综述" in instructions:
            assert payload.get("evidence") and payload.get("novelty_check"), "S2 synthesis must receive verified evidence and novelty check"
            return reply("文献综述正文\n```json state_update\n{\"key_findings\": [{\"text\": \"已有正相关证据\", \"basis\": \"evidence\"}]}\n```")
        if "提出可供研究者确认的研究设计" in instructions:
            data = payload["data_files"][0]
            assert [c["name"] for c in data["profile"]["columns"]] == ["x", "y"]
            contract = {"design_type": "correlational", "hypotheses": [{"id": "H1", "statement": "x 与 y 正相关", "test": "Pearson r", "success_criterion": "p < 0.05"}],
                        "datasets": [{"source_id": data["source_id"], "unit_of_analysis": "sample", "variables": [{"name": "x", "role": "predictor"}, {"name": "y", "role": "outcome"}]}],
                        "analysis_steps": ["pearson"], "expected_outputs": ["results.json"], "random_seed": 1, "causal_claims_allowed": False}
            return reply("设计正文\n```json analysis_contract\n" + json.dumps(contract, ensure_ascii=False) + "\n```\n```json state_update\n{\"key_decisions\": [\"使用 Pearson 相关\"]}\n```")
        if "根据执行契约编写完整分析脚本" in instructions:
            assert payload["data_files"][0]["container_path"] == "/input/data.csv"
            return reply("```python\nimport json\nraise SystemExit('bug: /output/results.json not written')\n```")
        if "上一版脚本失败" in instructions:
            assert "bug" in payload["previous_attempt"]["stderr_tail"]
            return reply("```python\nimport json\njson.dump({'hypotheses': {'H1': {'statistic': 0.987}}}, open('/output/results.json', 'w'))\n```")
        if "实验完整性审计" in instructions:
            assert "code" in payload and "deterministic_checks" in payload and "stdout" not in json.dumps(payload.get("results"))
            dims = {key: {"status": "PASS", "evidence": ["main.py"]} for key in ("ground_truth_provenance", "score_normalization", "result_existence", "dead_code", "scope_assessment", "evaluation_type", "assumption_ledger")}
            return reply("```json experiment_audit\n" + json.dumps({"dimensions": dims, "evaluation_type": "real_data"}) + "\n```")
        if "判断执行结果是否支持每个预设假设" in instructions:
            assert payload["prechecks"]["H1"]["status"] == "verified"
            return reply("```json claim_verdicts\n" + json.dumps({"claims": [{"id": "H1", "claim_supported": "yes", "confidence": "high", "what_results_support": "r=0.987"}]}) + "\n```")
        if "只解释 execution_record" in instructions:
            assert payload["claim_verdicts"]["verdicts"]["H1"]["final"] == "partial"
            return reply("解释正文\n```json state_update\n{\"hypotheses\": [{\"id\": \"H1\", \"status\": \"supported\"}]}\n```")
        if "形成可编辑的研究草稿" in instructions:
            lit = state["literature_id"]
            fake = "src_" + "0" * 32
            manuscript = (f"# 草稿\n\n已有研究表明运动与睡眠质量正相关 [{lit}]。\n\n分析显示相关系数为 0.987。\n\n补充分析显示效应值为 4.321。\n\n"
                          f"运动导致睡眠质量显著提高 [{fake}]。\n\n```json state_update\n{{}}\n```")
            return reply(manuscript)
        if "零上下文冷读审计" in instructions:
            assert "goal" not in payload and "research_memory" not in payload and "decisions" not in payload
            dims = {k: {"status": "PASS", "findings": []} for k in ("placeholder_hygiene", "internal_consistency", "self_contained_method", "limitations_disclosure", "overclaim_control", "structure_completeness")}
            return reply("```json manuscript_audit\n" + json.dumps({"dimensions": dims, "blocking_issues": []}) + "\n```")
        if "致命反驳 Kill-Argument 检查" in instructions:
            assert payload["deterministic_triggers"]["fatal"]
            return reply("```json kill_argument\n" + json.dumps({"severity": "minor_or_none", "kill_arguments": [{"title": "混杂偏倚", "attack": "未控制年龄与基线睡眠", "survives_defense": True, "remedy": "reframe_and_downgrade_claim"}], "claim_downgrade_required": False}) + "\n```")
        if "审查 A" in instructions or "审查 B" in instructions:
            assert "auto_checks" in payload
            score = 6 if "审查 A" in instructions else 4
            return reply("审查意见\n```json review_scores\n" + json.dumps({"soundness": 3, "evidence": 2, "novelty": 3, "clarity": 4, "reproducibility": 4, "overall": score, "decision": "major_revision"}) + "\n```")
        if "综合两份" in instructions:
            return reply("综合意见")
        raise AssertionError("unexpected model call: " + instructions[:80])
    return model


def test_generated_code_pipeline_with_evidence_memory_contract_and_evaluation(tmp_path, monkeypatch):
    state = {"calls": [], "runs": []}

    def search(query, limit=5, providers=None):
        return {"sources": [{"title": "Cohort study", "doi": "10.9/cohort", "url": "https://doi.org/10.9/cohort", "read_scope": "abstract", "kind": "literature_metadata",
                             "content": "Across three cohorts, exercise duration was positively associated with sleep quality in adults."}], "errors": []}

    def run_script(code, inputs, output_dir, *, timeout=300, cancel_event=None, **kwargs):
        state["runs"].append(code)
        assert [name for _, name in inputs] == ["data.csv"]
        output_dir.mkdir(parents=True, exist_ok=True)
        if "raise SystemExit" in code:
            return {"status": "failed", "results": None, "files": [], "stdout": "", "stderr": "SystemExit: bug", "exit_code": 1, "container_id": "c1", "environment": {"image": "mock"}}
        (output_dir / "results.json").write_text(json.dumps({"hypotheses": {"H1": {"statistic": 0.987}}}))
        (output_dir / "fig_1.png").write_bytes(b"\x89PNG fake")
        return {"status": "completed", "results": {"hypotheses": {"H1": {"statistic": 0.987}}}, "files": [{"name": "fig_1.png"}, {"name": "results.json"}],
                "stdout": "ok", "stderr": "", "exit_code": 0, "container_id": "c2", "environment": {"image": "mock"}, "duration_seconds": 0.1}

    monkeypatch.setattr(sandbox, "capability", lambda: {"available": True, "image": "mock", "packages": ["pandas"], "network": "none"})
    monkeypatch.setattr(sandbox, "run_script", run_script)
    with live_app(tmp_path, monkeypatch, model=_pipeline_model(state), search=search) as (client, wf):
        assert client.patch("/api/settings", json={"model": "gpt-test", "reviewer_enabled": True, "reviewer_model": "claude-reviewer", "reviewer_api_key": "reviewer-key", "reviewer_input_price_per_million": 2, "reviewer_output_price_per_million": 2, "max_review_rounds": 1}).json()["has_reviewer_api_key"] is True
        project = create_live_project(client)
        pid = project["id"]
        client.post(f"/api/projects/{pid}/sources/text", json={"title": "data.csv", "content": "x,y\n1,2\n2,4\n3,5\n", "kind": "csv", "read_scope": "full"})
        client.post(f"/api/projects/{pid}/runs", json={"command_id": "run-1", "plan_version": 1, "max_steps": 7})
        snap = wait_run(client, pid, lambda r, s: r["status"] == "waiting_user" and any(i["kind"] == "method_confirmation" and i["status"] == "open" for i in s["inbox"]))
        design = next(i for i in snap["inbox"] if i["kind"] == "method_confirmation")
        assert "已通过结构检查" in design["question"]
        assert client.post(f"/api/inbox/{design['id']}/answer", json={"value": "confirm", "plan_version": 1, "command_id": "a1"}).status_code == 200
        snap = wait_run(client, pid, lambda r, s: r["status"] == "waiting_user" and any(i["kind"] == "code_approval" and i["status"] == "open" for i in s["inbox"]))
        approval = next(i for i in snap["inbox"] if i["kind"] == "code_approval")
        assert "raise SystemExit" in approval["question"] and not state["runs"], "code must not run before approval"
        assert client.post(f"/api/inbox/{approval['id']}/answer", json={"value": "approve", "plan_version": 1, "command_id": "a2"}).status_code == 200
        final = wait_run(client, pid, lambda r, _: r["status"] in {"completed", "failed"}, timeout=15)
        assert final["runs"][0]["status"] == "completed", final["runs"][0]
        kinds = [a["kind"] for a in final["artifacts"]]
        assert kinds.count("execution_attempt") == 2 and "analysis_contract" in kinds and "evaluation_report" in kinds
        assert len(state["runs"]) == 2, "repair must be auto-approved after 'approve'"
        record = next(a for a in final["artifacts"] if a["kind"] == "execution_record")
        assert json.loads(record["content"]) == {"hypotheses": {"H1": {"statistic": 0.987}}}
        assert {f["name"] for f in record["metadata"]["files"]} == {"main.py", "fig_1.png", "results.json"}
        assert record["metadata"]["contract_coverage"]["missing"] == []
        manuscript = next(a for a in final["artifacts"] if a["kind"] == "manuscript")
        assert "state_update" not in manuscript["content"]
        assert final["memory"]["version"] >= 4 and final["memory"]["data"]["hypotheses"][0]["status"] == "partially_supported"
        assert [e["origin"] for e in final["evidence"]] == ["model_extracted"] and final["evidence"][0]["status"] == "quote_found"

        evaluation = client.get(f"/api/projects/{pid}/evaluation").json()
        metrics = evaluation["metrics"]
        assert metrics["unresolved_citations"] == ["src_" + "0" * 32]
        assert metrics["numbers_matched"] == 1 and metrics["numbers_reported"] == 2
        assert metrics["causal_language_flags"] == 1 and metrics["significance_flags"] == 1
        assert metrics["contract_tested_rate"] == 1.0 and metrics["reviewer_disagreement"]["overall"] == 2
        assert evaluation["failure_mode_signals"]["citation_fabrication"]["flagged"]
        report = json.loads(next(a for a in final["artifacts"] if a["kind"] == "evaluation_report")["content"])
        assert report["metrics"]["claim_count"] == metrics["claim_count"]
        audit = json.loads(next(a for a in final["artifacts"] if a["kind"] == "experiment_audit")["content"])
        assert audit["overall"] == "FAIL", "literal 0.987 copied into results must be flagged"
        assert any("0.987" in finding for finding in audit["dimensions"]["result_existence"]["findings"])
        verdicts = json.loads(next(a for a in final["artifacts"] if a["kind"] == "claim_verdicts")["content"])["verdicts"]
        assert verdicts["H1"]["final"] == "partial" and verdicts["H1"]["confidence"] == "low"
        novelty = json.loads(next(a for a in final["artifacts"] if a["kind"] == "novelty_check")["content"])
        assert novelty["status"] == "insufficient_literature", "single abstract source must downgrade novel_angle"
        ms_audit = json.loads(next(a for a in final["artifacts"] if a["kind"] == "manuscript_audit")["content"])
        assert ms_audit["overall"] == "FAIL"
        kill_arg = json.loads(next(a for a in final["artifacts"] if a["kind"] == "kill_argument")["content"])
        assert kill_arg["severity"] == "fatal_unresolvable_without_new_data" and kill_arg["claim_downgrade_required"] is True
        review = next(a for a in final["artifacts"] if a["kind"] == "review_report")
        assert review["metadata"]["reviewer"]["mode"] == "cross_family"
        reviewer_calls = [m for m, text in state["models"] if any(tag in text for tag in ("实验完整性审计", "判断执行结果", "文献查新", "零上下文冷读审计", "致命反驳 Kill-Argument 检查", "审查 A"))]
        executor_calls = [m for m, text in state["models"] if "编写完整分析脚本" in text or "研究草稿" in text]
        assert set(reviewer_calls) == {"claude-reviewer"} and set(executor_calls) == {"gpt-test"}
        assert "reviewer-key" not in json.dumps(client.get("/api/settings").json())
        # automatic signals never satisfy the human-attested export gate
        assert wf.accepted_export_ok(pid)[0] is False


def test_start_stage_runs_only_requested_stages_and_marks_missing_upstream(tmp_path, monkeypatch):
    seen = []

    def model(settings, input_items, *, instructions="", tools=None, request_id=None):
        payload = json.loads(input_items[0]["content"])
        seen.append(payload)
        text = "稿件正文" if "研究草稿" in instructions else "报告\n```json review_scores\n{\"overall\": 5}\n```"
        return {"id": request_id, "status": "completed", "text": text, "output": [], "tool_calls": [], "usage": {"input_tokens": 1, "output_tokens": 1}, "raw": {}}

    with live_app(tmp_path, monkeypatch, model=model) as (client, wf):
        pid = create_live_project(client)["id"]
        run = client.post(f"/api/projects/{pid}/runs", json={"command_id": "r", "plan_version": 1, "max_steps": 2, "start_stage": "S6"}).json()
        assert [step["stage"] for step in run["steps"]] == ["S6", "S7"]
        final = wait_run(client, pid, lambda r, _: r["status"] in {"completed", "failed", "paused"})
        assert final["runs"][0]["status"] == "completed"
        assert seen[0]["missing_upstream"] == ["S1", "S2", "S3", "S4", "S5"]
        assert evaluate_project(wf, pid)["status"] == "evaluated"


def test_domain_selects_providers_and_guidance(tmp_path, monkeypatch):
    captured = {}

    def search(query, limit=5, providers=None):
        captured["providers"] = providers
        return {"sources": [], "errors": []}

    with live_app(tmp_path, monkeypatch, model=lambda *a, **k: None, search=search) as (client, wf):
        project = client.post("/api/projects", json={"title": "bio", "goal": "g", "mode": "live", "domain": "biomedicine"}).json()
        assert project["domain"] == "biomedicine"
        client.post(f"/api/projects/{project['id']}/search", json={"query": "q"})
        assert captured["providers"][0] == "pubmed"
        assert any(d["id"] == "cs_ml" for d in client.get("/api/domains").json()["domains"])


def _minimal_pdf(body_text: str) -> bytes:
    stream_data = f"BT /F1 12 Tf 72 720 Td ({body_text}) Tj ET".encode("latin-1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        f"5 0 obj << /Length {len(stream_data)} >> stream\n".encode("ascii") + stream_data + b"\nendstream endobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def test_open_access_pdf_fetch_ssrf_guards_and_source_upgrade(tmp_path, monkeypatch):
    import pytest
    from server.integrations.literature import _safe_public_url, fetch_open_access_pdf

    # Block non-HTTPS, credentials, localhost, private/link-local IPs
    for bad in ("http://arxiv.org/pdf/2401.00001.pdf", "https://user:pw@oa.example/a.pdf", "https://localhost/a.pdf",
                "https://127.0.0.1/a.pdf", "https://169.254.169.254/latest", "https://internal.local/a.pdf"):
        with pytest.raises(ValueError):
            _safe_public_url(bad, resolve_dns=False)

    pdf_bytes = _minimal_pdf("Full open access paper detailing cohort methods sample N=450 and adjusted regression slopes across follow-up waves.")

    class RawResp:
        def __init__(self, status_code=200, content=b"", headers=None):
            self.status_code, self.content, self.headers = status_code, content, headers or {}

    class OAClient:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def get(self, url, **kw):
            if "paywall.example" in url:
                return RawResp(200, b"<html><body>Sign in to purchase</body></html>", {"content-type": "text/html"})
            if "evil-redirect.example" in url:
                return RawResp(302, b"", {"location": "https://127.0.0.1/secret.pdf"})
            if "oa.example/paper.pdf" in url:
                return RawResp(200, pdf_bytes, {"content-type": "application/pdf"})
            raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr(literature.httpx, "Client", OAClient)
    assert fetch_open_access_pdf("https://paywall.example/p")["reason"] == "html_landing_or_paywall"
    with pytest.raises(ValueError, match="blocked non-public"):
        fetch_open_access_pdf("https://evil-redirect.example/p")

    with live_app(tmp_path, monkeypatch, model=lambda *a, **k: None) as (client, wf):
        pid = create_live_project(client)["id"]
        src = wf.add_text_source(pid, "Cohort OA study", "Short abstract.", "literature_metadata", "abstract",
                                 doi="10.1000/oa1", metadata={"open_access_url": "https://oa.example/paper.pdf"})
        assert src["read_scope"] == "abstract"
        res = client.post(f"/api/projects/{pid}/sources/{src['id']}/fetch-oa")
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "upgraded"
        assert body["source"]["read_scope"] == "full"
        assert body["source"]["version"] == 2
        assert "N=450" in body["source"]["content"]
