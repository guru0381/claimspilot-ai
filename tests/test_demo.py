"""The public demo: per-visitor sandboxes, the spend cap, live step reporting, and the
storage layer on both engines.

The Postgres half runs only when CLAIMSPILOT_TEST_DATABASE_URL points at a database that
can be thrown away (CI provides one); the same assertions run on SQLite everywhere.
"""
import json
import os

import pytest
from conftest import FakeProvider, ToolCall
from fastapi.testclient import TestClient
from test_llm import script_with

from claimspilot.api.main import app, get_service
from claimspilot.config import Settings
from claimspilot.controls import budget
from claimspilot.service import CopilotService
from claimspilot.store.db import Store

PG_URL = os.getenv("CLAIMSPILOT_TEST_DATABASE_URL")
BACKENDS = ["sqlite", pytest.param("postgres", marks=pytest.mark.skipif(not PG_URL, reason="no test database"))]


def _reset_postgres() -> None:
    import psycopg
    with psycopg.connect(PG_URL, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")


@pytest.fixture(params=BACKENDS)
def store(request, tmp_path):
    if request.param == "postgres":
        _reset_postgres()
        return Store(PG_URL)
    return Store(tmp_path / "s.db")


def _demo_settings(settings: Settings, **overrides) -> Settings:
    return settings.model_copy(update={"demo_mode": True, **overrides})


# ---------------------------------------------------------------- storage, both engines
def test_a_full_review_round_trips_on_either_engine(store, settings, retriever):
    svc = CopilotService(settings, store=store, retriever=retriever)
    assert len(store.list_claims()) == 34 and {p["profile"].id for p in store.list_profiles()} >= {"harborline"}

    paused = svc.start_review("CLM-2002", client_id="harborline", user="Priya Nair")
    assert paused.status == "paused" and store.list_checkpoints(status="waiting")[0].id == paused.checkpoint.id
    done = svc.decide_checkpoint(paused.checkpoint.id, user="Priya Nair", role="Adjuster I", approve=True)
    assert done.status == "completed"

    review = store.latest_review("CLM-2002")
    assert review.run_id == done.review.run_id and review.checkpoints[0]["decision"] == "approved"
    acts = store.list_activities(claim_number="CLM-2002")
    assert acts and store.decide_activity(acts[0].id, True, "Elena Sokolova", None).status == "approved"
    assert store.get_activity(acts[0].id).decided_by == "Elena Sokolova"
    alert = store.list_alerts()[0]
    assert alert.id and store.acknowledge_alert(alert.id, "Elena Sokolova").acknowledged_by == "Elena Sokolova"
    assert len(store.list_alerts(open_only=True)) == len(store.list_alerts()) - 1
    assert store.get_trace(done.review.run_id)["spans"] and len(store.list_traces()) == 2
    assert store.review_index()["CLM-2002"]["determination"] == "not_covered"

    # Reopening the same database finds everything and seeds nothing twice.
    again = Store(PG_URL) if store.backend == "postgres" else None
    if again:
        assert again.seed_claims(settings.data_dir / "seed" / "claims.json") == 0
        assert again.latest_review("CLM-2002").run_id == review.run_id


def test_the_latest_of_two_reviews_in_the_same_second_wins(store, settings, retriever):
    svc = CopilotService(settings, store=store, retriever=retriever)
    first, second = svc.review("CLM-1010"), svc.review("CLM-1010")
    assert first.created_at[:16] == second.created_at[:16]
    assert store.latest_review("CLM-1010").run_id == second.run_id
    assert store.list_traces()[0]["run_id"] == second.run_id


def test_visitors_cannot_see_or_touch_each_others_data(store, settings, retriever):
    base = CopilotService(_demo_settings(settings), store=store, retriever=retriever)
    ana, ben = base.for_visitor("visitor-ana"), base.for_visitor("visitor-ben")

    paused = ana.start_review("CLM-2002", client_id="harborline", user="Priya Nair")
    assert ben.store.list_checkpoints() == [] and ben.store.get_checkpoint(paused.checkpoint.id) is None
    with pytest.raises(KeyError):
        ben.decide_checkpoint(paused.checkpoint.id, user="Elena Sokolova", role="Claims Supervisor", approve=True)
    done = ana.decide_checkpoint(paused.checkpoint.id, user="Priya Nair", role="Adjuster I", approve=True)

    assert ben.store.latest_review("CLM-2002") is None and ben.store.review_index() == {}
    assert ben.store.list_activities() == [] and ben.store.list_alerts() == [] and ben.store.list_traces() == []
    assert ben.store.get_trace(done.review.run_id) is None
    activity = ana.store.list_activities()[0]
    assert ben.store.decide_activity(activity.id, True, "Elena Sokolova", None) is None
    assert ana.store.get_activity(activity.id).status == "pending_approval"

    # A workflow edit is the visitor's own copy; everyone else keeps the shipped profile.
    strict = ana.profile("quickline").model_copy(update={"description": "edited by ana"})
    ana.store.save_profile(strict, "Elena Sokolova (Claims Supervisor)")
    assert ana.profile("quickline").description == "edited by ana"
    assert ben.profile("quickline").description != "edited by ana"
    assert base.profile("quickline").description != "edited by ana"

    ana.store.reset_visitor()
    assert ana.store.latest_review("CLM-2002") is None and ana.store.list_alerts() == []
    assert ana.profile("quickline").description != "edited by ana"
    with pytest.raises(ValueError):
        base.store.reset_visitor()


def test_usage_adds_up_per_visitor_and_across_visitors(store):
    ana, ben = store.scoped("visitor-ana"), store.scoped("visitor-ben")
    ana.record_usage(1, 0.02)
    ana.record_usage(0, 0.01)          # a resumed segment costs money but is not a new run
    ben.record_usage(1, None)
    assert ana.usage_today()["runs"] == 1 and ben.usage_today()["runs"] == 1
    assert ana.usage_today()["spent_usd"] == pytest.approx(0.03) == ben.usage_today()["spent_usd"]
    ana.reset_visitor()
    assert ana.usage_today()["runs"] == 1           # a reset does not refill the allowance


def test_old_visitor_data_is_pruned_and_shared_data_is_kept(store, settings, retriever):
    base = CopilotService(_demo_settings(settings), store=store, retriever=retriever)
    base.review("CLM-1010")
    base.for_visitor("visitor-ana").review("CLM-1010")
    store.prune_visitors(older_than_days=-1)        # a cutoff in the future: every visitor row is "old"
    assert store.scoped("visitor-ana").latest_review("CLM-1010") is None
    assert store.latest_review("CLM-1010") is not None


def test_a_database_from_before_visitors_existed_is_upgraded_in_place(tmp_path, settings, retriever):
    import sqlite3
    old = sqlite3.connect(tmp_path / "old.db")
    old.executescript("""
        CREATE TABLE reviews (run_id TEXT PRIMARY KEY, claim_number TEXT NOT NULL, created_at TEXT NOT NULL, data TEXT NOT NULL);
        CREATE TABLE alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, claim_number TEXT NOT NULL, created_at TEXT NOT NULL,
                             acknowledged INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL);""")
    fresh = CopilotService(settings, store=Store(tmp_path / "fresh.db"), retriever=retriever).review("CLM-1010")
    old.execute("INSERT INTO reviews VALUES (?, ?, ?, ?)", (fresh.run_id, fresh.claim_number, fresh.created_at,
                                                           fresh.model_dump_json()))
    old.commit()
    old.close()
    upgraded = Store(tmp_path / "old.db")
    assert upgraded.latest_review("CLM-1010").run_id == fresh.run_id      # the old row is still there
    assert upgraded.scoped("someone").latest_review("CLM-1010") is None


# ---------------------------------------------------------------- spend cap
def _llm_service(settings, retriever, tmp_path, **overrides) -> tuple[CopilotService, FakeProvider]:
    provider = FakeProvider(script_with({}))
    return CopilotService(_demo_settings(settings, **overrides), store=Store(tmp_path / "demo.db"),
                          retriever=retriever, provider=provider), provider


def test_over_the_daily_budget_runs_fall_back_to_the_baseline_and_say_so(settings, retriever, tmp_path):
    base, provider = _llm_service(settings, retriever, tmp_path, demo_daily_budget_usd=0.0001)
    ana = base.store.scoped("visitor-ana")
    assert budget.check(base.settings, ana, True).live

    first = base.for_visitor("visitor-ana").start_review("CLM-1010", client_id="quickline")
    assert first.review.reasoner == "llm:anthropic" and first.review.usage["cost_usd"] > 0.0001
    status = budget.check(base.settings, ana, True)
    assert not status.live and "budget" in status.reason and status.runs_used == 1

    calls = len(provider.calls)                      # another visitor is held to the same shared budget
    other = budget.check(base.settings, base.store.scoped("visitor-ben"), True)
    second = base.for_visitor("visitor-ben", live=other.live).start_review("CLM-1010", client_id="quickline")
    assert not other.live and second.review.reasoner == "baseline" and second.review.provider == "offline"
    assert len(provider.calls) == calls and second.review.usage["llm_calls"] == 0


def test_a_visitor_gets_a_fixed_number_of_live_runs_a_day(settings, retriever, tmp_path):
    base, _ = _llm_service(settings, retriever, tmp_path, demo_runs_per_visitor=2, demo_daily_budget_usd=100)
    ana = base.for_visitor("visitor-ana")
    ana.start_review("CLM-1010", client_id="quickline")
    paused = ana.start_review("CLM-2002", client_id="harborline", user="Priya Nair")
    ana.decide_checkpoint(paused.checkpoint.id, user="Priya Nair", role="Adjuster I", approve=True)
    status = budget.check(base.settings, ana.store, True)
    assert status.runs_used == 2 and not status.live and "2 model runs" in status.reason   # resuming is not a run
    assert budget.check(base.settings, base.store.scoped("visitor-ben"), True).live


def test_a_run_is_counted_when_it_starts_and_settled_at_its_real_cost(settings, retriever, tmp_path):
    base, provider = _llm_service(settings, retriever, tmp_path, demo_daily_budget_usd=100)
    ana = base.for_visitor("visitor-ana")
    seen: list[dict] = []
    original = provider.script

    def script(key, *rest):
        seen.append(ana.store.usage_today())
        if key == "agent":
            return [ToolCall(id="c1", name="final_answer", arguments={"answer": "Not established.", "citations": []})]
        return original(key, *rest)

    provider.script = script

    done = ana.start_review("CLM-1010", client_id="quickline")
    # While the first model call was in flight the run was already on the books, at the estimate.
    assert seen[0] == {"runs": 1, "spent_usd": pytest.approx(base.settings.demo_run_reserve_usd)}
    assert ana.store.usage_today() == {"runs": 1, "spent_usd": pytest.approx(done.review.usage["cost_usd"])}

    _, run_id = ana.ask("CLM-1010", "Which deductible applies?")
    spent = done.review.usage["cost_usd"] + (ana.store.get_trace(run_id)["usage"]["cost_usd"] or 0)
    assert ana.store.usage_today() == {"runs": 2, "spent_usd": pytest.approx(spent)}


def test_outside_the_demo_nothing_is_metered(settings, retriever, tmp_path):
    svc = CopilotService(settings, store=Store(tmp_path / "local.db"), retriever=retriever,
                         provider=FakeProvider(script_with({})))
    svc.start_review("CLM-1010", client_id="quickline")
    assert svc.store.usage_today() == {"runs": 0, "spent_usd": 0.0}
    status = budget.check(svc.settings, svc.store, True)
    assert status.live and not status.enabled
    assert not budget.check(svc.settings, svc.store, False).live          # no key: offline, and it says why


# ---------------------------------------------------------------- the API as a visitor sees it
@pytest.fixture()
def demo_app(settings, retriever, tmp_path):
    base = CopilotService(_demo_settings(settings), store=Store(tmp_path / "api-demo.db"), retriever=retriever)
    app.dependency_overrides[get_service] = lambda: base
    yield base
    app.dependency_overrides.clear()


def _events(response) -> list[dict]:
    return [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ")]


def test_each_browser_is_its_own_sandbox(demo_app):
    ana, ben = TestClient(app), TestClient(app)
    system = ana.get("/api/system").json()
    assert system["demo"]["enabled"] and not system["demo"]["live"] and "API key" in system["demo"]["reason"]
    cookie = ana.cookies.get("cp_visitor")
    assert cookie and len(cookie) >= 20 and ana.get("/api/system").cookies.get("cp_visitor") is None   # set once

    outcome = ana.post("/api/claims/CLM-2002/review").json()
    assert outcome["status"] == "paused"
    assert ana.get("/api/checkpoints").json() and ben.get("/api/checkpoints").json() == []
    assert ben.get("/api/claims/CLM-2002").json()["checkpoint"] is None
    stolen = ben.post(f"/api/checkpoints/{outcome['checkpoint']['id']}/decision", json={"approve": True},
                      headers={"X-User": "Elena Sokolova"})
    assert stolen.status_code == 404

    assert ana.post("/api/demo/reset").json() == {"reset": True}
    assert ana.get("/api/checkpoints").json() == [] and len(ana.get("/api/claims").json()) == 34

    forged = TestClient(app, cookies={"cp_visitor": "../../etc/passwd"}).get("/api/system")
    assert "cp_visitor=" in forged.headers["set-cookie"] and "passwd" not in forged.headers["set-cookie"]


def test_a_review_reports_each_step_as_it_runs_then_the_result(demo_app):
    client = TestClient(app)
    response = client.post("/api/claims/CLM-2002/review/stream")
    assert response.headers["content-type"].startswith("text/event-stream") and client.cookies.get("cp_visitor")
    events = _events(response)
    steps, last = [e for e in events if e["type"] == "step"], events[-1]
    assert [e["node"] for e in steps if e["phase"] == "start"][:4] == ["screen_input", "prechecks", "gate_intake", "extract_facts"]
    ended = {e["node"]: e for e in steps if e["phase"] == "end"}
    assert ended["extract_facts"]["kind"] == "baseline" and ended["retrieve"]["kind"] == "search"
    assert "clause" in ended["retrieve"]["note"] and "word for word" in ended["verify_citations"]["note"]
    assert ended["gate_coverage"]["note"].startswith("Stopped for an Adjuster I to sign")
    assert last["type"] == "result" and last["status"] == "paused" and "memo" not in last["checkpoint"]

    resumed = _events(client.post(f"/api/checkpoints/{last['checkpoint']['id']}/decision/stream", json={"approve": True}))
    nodes = [e["node"] for e in resumed if e["type"] == "step" and e["phase"] == "end"]
    assert nodes[0] == "restore" and "extract_facts" not in nodes and nodes[-1] == "summarize"
    assert resumed[-1]["status"] == "completed" and resumed[-1]["review"]["activities"]

    refused = _events(client.post(f"/api/checkpoints/{last['checkpoint']['id']}/decision/stream", json={"approve": True}))
    assert refused == [{"type": "error", "status": 409, "detail": refused[0]["detail"]}]
    assert client.post("/api/claims/CLM-9999/review/stream").status_code == 404


def test_the_guided_demo_lists_real_claims(demo_app):
    scenarios = TestClient(app).get("/api/demo/scenarios").json()
    assert len(scenarios) >= 3 and all(s["title"] and s["tests"] and s["watch"] and s["loss_description"] for s in scenarios)
    assert [s["number"] for s in scenarios] == list(range(1, len(scenarios) + 1))
    assert {s["claim"] for s in scenarios} <= {c.claim_number for c in demo_app.store.list_claims()}


def test_reset_is_refused_outside_the_demo():
    with TestClient(app) as client:
        assert client.post("/api/demo/reset").status_code == 409
        assert client.cookies.get("cp_visitor") is None and not client.get("/api/system").json()["demo"]["enabled"]
