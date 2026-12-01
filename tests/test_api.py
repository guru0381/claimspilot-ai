import json

import pytest
from fastapi.testclient import TestClient

from claimspilot.api.main import app, get_service
from claimspilot.evals.runner import check_gate, run


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_system_and_claim_queue(client):
    system = client.get("/api/system").json()
    assert system["provider"] == "offline" and system["corpus_clauses"] > 100
    claims = client.get("/api/claims").json()
    assert len(claims) == 34 and claims[0]["claim_number"] == "CLM-1001"
    assert client.get("/api/claims/CLM-9999").status_code == 404
    assert client.get("/").status_code == 200 and client.get("/ui/main.js").status_code == 200


def test_review_then_role_checked_approval(client):
    outcome = client.post("/api/claims/CLM-2002/review", headers={"X-Client": "quickline"}).json()
    assert outcome["status"] == "completed" and outcome["checkpoint"] is None
    assert outcome["review"]["findings"][0]["determination"] == "not_covered"
    assert outcome["review"]["client_id"] == "quickline"
    acts = {a["subject"]: a for a in client.get("/api/claims/CLM-2002").json()["activities"]}
    supervisor_only = acts["Request supervisor review of coverage position"]

    as_adjuster = client.post(f"/api/activities/{supervisor_only['id']}/decision", json={"approve": True},
                              headers={"X-User": "Priya Nair"})
    assert as_adjuster.status_code == 403 and "Claims Supervisor" in as_adjuster.json()["detail"]

    as_supervisor = client.post(f"/api/activities/{supervisor_only['id']}/decision", json={"approve": True},
                                headers={"X-User": "Elena Sokolova"})
    assert as_supervisor.status_code == 200
    assert as_supervisor.json()["status"] == "approved" and "Elena Sokolova" in as_supervisor.json()["decided_by"]

    again = client.post(f"/api/activities/{supervisor_only['id']}/decision", json={"approve": False},
                        headers={"X-User": "Elena Sokolova"})
    assert again.status_code == 409                                    # decisions are final

    unknown = client.post(f"/api/activities/{supervisor_only['id']}/decision", json={"approve": True},
                          headers={"X-User": "Mallory"})
    assert unknown.status_code == 401


def test_ask_clause_trace_and_guardrail_endpoints(client):
    answer = client.post("/api/claims/CLM-2002/ask", json={"question": "Which exclusion applies?"}).json()
    assert answer["citations"] and client.get(f"/api/traces/{answer['run_id']}").status_code == 200
    assert client.post("/api/claims/CLM-2002/ask", json={"question": ""}).status_code == 422
    assert client.get("/api/clauses/HO-300:I.X3").json()["type"] == "exclusion"
    assert client.get("/api/clauses/NOPE").status_code == 404
    client.post("/api/claims/CLM-2018/review", headers={"X-Client": "quickline"})
    events = client.get("/api/guardrails/events").json()
    assert any(e["kind"] == "prompt_injection" and e["claim_number"] == "CLM-2018" for e in events)
    assert client.get("/api/traces").json()


def test_eval_suites_and_regression_gate(tmp_path):
    service = get_service()
    results = run(service, ("retrieval", "pipeline", "pii"))
    assert results["pipeline"]["n_claims"] == 34
    assert results["pipeline"]["grounding"]["citation_validity"] == 1.0
    assert results["pii"]["recall"] == 1.0
    checks = check_gate(results, service.settings.routing_file.parent / "eval_thresholds.toml")
    assert checks and all(c["passed"] for c in checks), [c for c in checks if not c["passed"]]

    strict = tmp_path / "gate.toml"
    strict.write_text('[gate.impossible]\nmetric = "pipeline.decision.all.accuracy"\nmin = 1.01\n')
    assert check_gate(results, strict)[0]["passed"] is False
    json.dumps(results, default=str)                                   # report is serialisable


def test_paused_review_is_decided_through_the_api(client):
    outcome = client.post("/api/claims/CLM-2006/review", headers={"X-User": "Priya Nair"}).json()   # default client
    assert outcome["status"] == "paused" and outcome["review"] is None
    cp = outcome["checkpoint"]
    assert cp["stage"] == "coverage" and "memo" not in cp and cp["snapshot"]["findings"]
    assert client.get("/api/claims/CLM-2006").json()["checkpoint"]["id"] == cp["id"]
    assert any(c["id"] == cp["id"] for c in client.get("/api/checkpoints").json())
    assert any(c["waiting_at"] == "coverage" for c in client.get("/api/claims").json() if c["claim_number"] == "CLM-2006")

    done = client.post(f"/api/checkpoints/{cp['id']}/decision", json={"approve": True, "note": "Reviewed."},
                       headers={"X-User": "Priya Nair"}).json()
    assert done["status"] == "completed" and done["review"]["checkpoints"][-1]["decided_by"] == "Priya Nair (Adjuster I)"
    again = client.post(f"/api/checkpoints/{cp['id']}/decision", json={"approve": True}, headers={"X-User": "Priya Nair"})
    assert again.status_code == 409
    assert client.get("/api/claims/CLM-2006").json()["checkpoint"] is None
    assert client.post("/api/checkpoints/nope/decision", json={"approve": True}).status_code == 404
    assert client.post("/api/claims/CLM-2006/review", headers={"X-Client": "no-such-client"}).status_code == 404


def test_workflow_profiles_are_listed_and_only_a_supervisor_can_change_them(client):
    data = client.get("/api/clients").json()
    profiles = {c["profile"]["id"]: c for c in data["clients"]}
    assert set(profiles) == {"harborline", "northgate", "quickline"}
    assert profiles["northgate"]["stage_summary"]["facts"] == "approve"
    assert profiles["quickline"]["stage_summary"]["facts"] == "auto"

    edited = profiles["quickline"]["profile"]
    edited["checkpoints"][1]["when"]["estimate_over"] = 10000        # lower the large-loss threshold
    as_adjuster = client.put("/api/clients/quickline", json=edited, headers={"X-User": "Marcus Webb"})
    assert as_adjuster.status_code == 403
    assert client.put("/api/clients/quickline", json=edited, headers={"X-User": "Elena Sokolova"}).status_code == 200

    # the change governs the next review: a $14,800 claim now waits for a supervisor
    outcome = client.post("/api/claims/CLM-2002/review", headers={"X-Client": "quickline"}).json()
    assert outcome["status"] == "paused" and outcome["checkpoint"]["approver_role"] == "Claims Supervisor"

    bad = {**edited, "checkpoints": [{"stage": "coverage", "mode": "sometimes"}]}
    assert client.put("/api/clients/quickline", json=bad, headers={"X-User": "Elena Sokolova"}).status_code == 422
    wrong_role = {**edited, "checkpoints": [{"stage": "coverage", "mode": "approve", "approver_role": "Intern"}]}
    assert client.put("/api/clients/quickline", json=wrong_role, headers={"X-User": "Elena Sokolova"}).status_code == 422


def test_alerts_are_raised_and_acknowledged(client):
    client.post("/api/claims/CLM-2007/review", headers={"X-Client": "harborline"})   # late notice, large loss
    alerts = client.get("/api/alerts?open_only=true").json()
    waiting = next(a for a in alerts if a["claim_number"] == "CLM-2007" and a["title"].startswith("Waiting for approval"))
    seen = client.post(f"/api/alerts/{waiting['id']}/ack", headers={"X-User": "Elena Sokolova"}).json()
    assert seen["acknowledged_by"] == "Elena Sokolova (Claims Supervisor)"
    assert waiting["id"] not in [a["id"] for a in client.get("/api/alerts?open_only=true").json()]
    assert client.post("/api/alerts/999999/ack").status_code == 404
