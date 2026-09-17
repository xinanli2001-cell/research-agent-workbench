from __future__ import annotations

import pytest
from decimal import Decimal

from server.app import create_app
from server.db import dumps
from server.usage import estimate_cost, normalize_usage, usage_report


def test_cache_write_read_and_reasoning_are_not_charged_twice():
    usage = normalize_usage({"input_tokens": 100, "output_tokens": 50,
                             "cached_input_tokens": 20, "cache_creation_input_tokens": 10,
                             "reasoning_tokens": 20})
    prices = {"input_price_per_million": 2, "output_price_per_million": 6,
              "cached_input_price_per_million": 0.2, "cache_creation_price_per_million": 2.5}
    assert estimate_cost(usage, prices) == Decimal("0.000469")
    assert estimate_cost(usage, {**prices, "output_price_per_million": None}) is None


def set_settings(wf, **values):
    for key, value in values.items():
        wf.db.execute(
            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, dumps(value)),
        )


def enforced_settings(wf, *, global_limit=1.0):
    set_settings(
        wf,
        budget_mode="enforced",
        budget_limit_usd=global_limit,
        paid_calls_enabled=True,
        model="fixture-model",
        input_price_per_million=1.0,
        output_price_per_million=1.0,
    )


def monitor_settings(wf):
    set_settings(
        wf,
        budget_mode="monitor",
        budget_limit_usd=1.0,
        paid_calls_enabled=True,
        model="fixture-model",
        input_price_per_million=0,
        output_price_per_million=0,
    )


def test_monitor_priced_history_counts_when_switching_to_enforced(tmp_path):
    app = create_app(tmp_path)
    wf = app.state.workflow
    monitor_settings(wf)
    project = wf.create_project("p", "g", "live", budget_usd=1.0)
    operation = wf.record_external_operation(
        project["id"], "responses", "history", run_id="run-history", request_id="history", amount=0,
        settings=wf._settings(),
    )
    wf.db.execute(
        "UPDATE external_operations SET status='known',cost_usd=0.2,price_configured=1 WHERE id=?",
        (operation["id"],),
    )

    enforced_settings(wf)
    report = usage_report(wf.db, project["id"])
    assert report["summary"]["reserved_usd"] == 0
    assert report["budget"]["remaining_usd"] == pytest.approx(0.8)

    next_operation = wf.record_external_operation(
        project["id"], "responses", "next", run_id="run-next", request_id="next", amount=0.7,
    )
    assert next_operation["id"]
    wf._finish_operation(next_operation["id"], "known", None, 0.7)
    with pytest.raises(ValueError, match="budget"):
        wf.record_external_operation(
            project["id"], "responses", "over", run_id="run-over", request_id="over", amount=0.2,
        )


def test_enforced_transition_fails_closed_for_cross_project_unknown_or_unpriced_history(tmp_path):
    app = create_app(tmp_path)
    wf = app.state.workflow
    monitor_settings(wf)
    project = wf.create_project("p", "g", "live", budget_usd=1.0)
    other = wf.create_project("other", "g", "live", budget_usd=1.0)
    unknown = wf.record_external_operation(
        other["id"], "responses", "unknown", run_id="run-unknown", request_id="unknown", amount=0,
        settings=wf._settings(),
    )
    wf.mark_operation_unknown(unknown["id"], "billing pending")

    enforced_settings(wf)
    report = usage_report(wf.db, project["id"])
    assert report["summary"]["total_calls"] == 0
    assert report["budget"]["remaining_usd"] is None
    with pytest.raises(ValueError, match="budget|reconcil|unknown|预算|账"):
        wf.record_external_operation(
            project["id"], "responses", "blocked", run_id="run-blocked", request_id="blocked", amount=0.01,
        )

    # A known operation without prices is also unresolved when enforcement is
    # enabled, even though monitor mode allowed it to be recorded.
    wf.db.execute("UPDATE external_operations SET status='known',cost_usd=NULL,price_configured=0 WHERE id=?", (unknown["id"],))
    report = usage_report(wf.db, project["id"])
    assert report["budget"]["remaining_usd"] is None
    with pytest.raises(ValueError, match="budget|reconcil|unknown|预算|账"):
        wf.record_external_operation(
            project["id"], "responses", "blocked-unpriced", run_id="run-blocked-unpriced", request_id="blocked-unpriced", amount=0.01,
        )


def test_failed_zero_cost_uses_settled_zero_not_original_reservation(tmp_path):
    app = create_app(tmp_path)
    wf = app.state.workflow
    enforced_settings(wf)
    project = wf.create_project("p", "g", "live", budget_usd=1.0)
    operation = wf.record_external_operation(
        project["id"], "responses", "failed", run_id="run-failed", request_id="failed", amount=0.2,
    )
    reservation = wf.db.one("SELECT amount_micros FROM budget_reservations WHERE operation_id=?", (operation["id"],))
    assert reservation["amount_micros"] == 200000
    wf._finish_operation(operation["id"], "failed", "definitive provider rejection", 0)
    reservation = wf.db.one("SELECT amount_micros,settled_usd FROM budget_reservations WHERE operation_id=?", (operation["id"],))
    assert reservation["amount_micros"] == 0
    assert reservation["settled_usd"] == 0
    assert usage_report(wf.db, project["id"])["budget"]["remaining_usd"] == pytest.approx(1.0)


def test_independent_reservation_is_included_in_enforced_spend(tmp_path):
    app = create_app(tmp_path)
    wf = app.state.workflow
    enforced_settings(wf)
    project = wf.create_project("p", "g", "live", budget_usd=1.0)
    wf.reserve_budget(project["id"], 0.2, "reservation-only")
    assert usage_report(wf.db, project["id"])["budget"]["remaining_usd"] == pytest.approx(0.8)
    with pytest.raises(ValueError, match="budget"):
        wf.record_external_operation(project["id"], "responses", "over", run_id="run-over", request_id="over", amount=0.9)
    operation = wf.record_external_operation(project["id"], "responses", "fits", run_id="run-fits", request_id="fits", amount=0.7)
    assert operation["id"]


def test_enforced_zero_global_and_project_limits_do_not_look_like_available_quota(tmp_path):
    app = create_app(tmp_path)
    wf = app.state.workflow
    enforced_settings(wf, global_limit=0)
    project = wf.create_project("p", "g", "live", budget_usd=0)
    report = usage_report(wf.db, project["id"])
    assert report["budget"]["remaining_usd"] is None
    with pytest.raises(ValueError, match="budget"):
        wf.record_external_operation(project["id"], "responses", "blocked", run_id="run", request_id="blocked", amount=0.01)
