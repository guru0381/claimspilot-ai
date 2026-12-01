"""HTTP API and static UI.

    GET  /api/system                         provider, routing, corpus size, demo status
    GET  /api/claims                         claim queue with latest copilot status
    GET  /api/claims/{n}                     claim file + latest review + activities + Q&A
    POST /api/claims/{n}/review              run the review workflow
    POST /api/claims/{n}/review/stream       the same, reporting each step as it runs
    POST /api/claims/{n}/ask                 ask the Q&A agent
    GET  /api/clauses/{id}                   one policy clause
    GET  /api/checkpoints                    reviews waiting at a control point
    POST /api/checkpoints/{id}/decision      approve (with changes) or stop, role-checked
    POST /api/checkpoints/{id}/decision/stream   the same, reporting each step as it runs
    GET  /api/clients, PUT /api/clients/{id} client workflow profiles (edit: supervisor)
    GET  /api/alerts, POST .../ack           alert inbox
    GET  /api/activities                     approval queue
    POST /api/activities/{id}/decision       approve or reject (role-checked)
    GET  /api/traces, /api/traces/{run_id}   run traces
    GET  /api/guardrails/events              guardrail event log
    GET  /api/eval/reports                   evaluation reports on disk
    GET  /api/demo/scenarios                 the claims the guided demo walks through
    POST /api/demo/reset                     clear this visitor's sandbox (public demo only)

In the public demo every browser is a separate visitor with its own data, identified by a
random cookie. That is isolation between strangers sharing a link, not authentication.
"""
from __future__ import annotations

import json
import logging
import queue
import re
import secrets
import threading
import tomllib
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import lru_cache

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..config import get_settings
from ..controls import budget
from ..controls.profile import ROLE_RANK, STAGE_LABELS, STAGES, ClientProfile
from ..domain.models import Checkpoint, ReviewOutcome
from ..service import DEFAULT_CLIENT, CheckpointError, CopilotService

# Demo identities. This is a stand-in for the carrier's identity provider: it shows where
# the role check sits, it is not authentication.
USERS = {
    "Priya Nair": "Adjuster I",
    "Marcus Webb": "Adjuster II",
    "Elena Sokolova": "Claims Supervisor",
}
SETTINGS_ROLE = "Claims Supervisor"      # minimum role that may change a client's workflow profile
VISITOR_COOKIE = "cp_visitor"
VISITOR_FORMAT = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
log = logging.getLogger("claimspilot.api")


@lru_cache
def get_service() -> CopilotService:
    svc = CopilotService()
    if svc.settings.demo_mode:
        svc.store.prune_visitors(svc.settings.demo_retention_days)
    return svc


@asynccontextmanager
async def lifespan(_: FastAPI):
    get_service()          # build indexes and seed the database before the first request
    yield


app = FastAPI(title="ClaimsPilot AI", version="0.2.0", lifespan=lifespan)


class AskRequest(BaseModel):
    question: str = Field(min_length=3, max_length=1000)


class DecisionRequest(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=500)


class CheckpointDecision(BaseModel):
    approve: bool
    note: str | None = Field(default=None, max_length=500)
    edits: dict = {}


# ---------------------------------------------------------------- who is calling
@dataclass
class Visitor:
    id: str                 # "" when not in the public demo: one shared workspace
    is_new: bool = False
    secure: bool = False

    def remember(self, response: Response) -> None:
        if self.is_new:
            response.set_cookie(VISITOR_COOKIE, self.id, max_age=7 * 24 * 3600, httponly=True, samesite="lax",
                                secure=self.secure)


def current_visitor(request: Request, response: Response, svc: CopilotService = Depends(get_service)) -> Visitor:
    if not svc.settings.demo_mode:
        return Visitor("")
    token = request.cookies.get(VISITOR_COOKIE, "")
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    visitor = Visitor(token) if VISITOR_FORMAT.match(token) else Visitor(secrets.token_urlsafe(24), True, secure)
    visitor.remember(response)          # for ordinary JSON responses; streamed ones set it themselves
    return visitor


def scoped(visitor: Visitor = Depends(current_visitor), svc: CopilotService = Depends(get_service)) -> CopilotService:
    """The service bound to this visitor's data. For reading and for human decisions."""
    return svc.for_visitor(visitor.id)


def metered(visitor: Visitor = Depends(current_visitor), svc: CopilotService = Depends(get_service)) -> CopilotService:
    """The same, for endpoints that may call a model: over budget, it runs on the offline baseline."""
    status = budget.check(svc.settings, svc.store.scoped(visitor.id), svc.router is not None)
    return svc.for_visitor(visitor.id, live=status.live)


def current_user(x_user: str = Header(default="Priya Nair")) -> tuple[str, str]:
    if x_user not in USERS:
        raise HTTPException(401, f"unknown user '{x_user}'")
    return x_user, USERS[x_user]


def current_client(x_client: str = Header(default=DEFAULT_CLIENT), svc: CopilotService = Depends(scoped)) -> str:
    if svc.store.get_profile(x_client) is None:
        raise HTTPException(404, f"unknown client '{x_client}'")
    return x_client


# ---------------------------------------------------------------- views
def _checkpoint_view(cp: Checkpoint | None) -> dict | None:
    """A checkpoint as the UI needs it. The memo is internal replay state and is not exposed."""
    return cp.model_dump(exclude={"memo"}) if cp else None


def _outcome_view(outcome: ReviewOutcome) -> dict:
    return {"status": outcome.status,
            "review": outcome.review.model_dump(mode="json") if outcome.review else None,
            "checkpoint": _checkpoint_view(outcome.checkpoint)}


def _demo_status(svc: CopilotService, base: CopilotService) -> dict:
    """`svc` is visitor-scoped; `base` knows whether a model is configured at all."""
    return budget.check(base.settings, svc.store, base.router is not None).to_dict()


def _stream(visitor: Visitor, run: Callable[[Callable[[dict], None]], dict]) -> StreamingResponse:
    """Run `run(on_step)` on a worker thread and send what it reports as server-sent events:
    one `step` event per workflow step, then a single `result` or `error`."""
    events: queue.Queue = queue.Queue()

    def work() -> None:
        try:
            events.put({"type": "result", **run(lambda step: events.put({"type": "step", **step}))})
        except HTTPException as exc:
            events.put({"type": "error", "status": exc.status_code, "detail": exc.detail})
        except Exception:  # the stream is already open, so the failure has to travel inside it
            log.exception("streamed run failed")       # the detail goes to the server log, not to the browser
            events.put({"type": "error", "status": 500, "detail": "The review failed on the server. Run it again."})
        finally:
            events.put(None)

    threading.Thread(target=work, daemon=True).start()

    def body():
        while (event := events.get()) is not None:
            yield f"data: {json.dumps(event)}\n\n"

    response = StreamingResponse(body(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})
    visitor.remember(response)
    return response


# ---------------------------------------------------------------- system
@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/system")
def system(svc: CopilotService = Depends(scoped), base: CopilotService = Depends(get_service)) -> dict:
    s = base.settings
    return {**base.describe(), "users": [{"name": n, "role": r} for n, r in USERS.items()],
            "clients": [{"id": p["profile"].id, "name": p["profile"].name, "description": p["profile"].description}
                        for p in svc.store.list_profiles()],
            "default_client": DEFAULT_CLIENT, "storage": base.store.backend,
            "storage_durable": base.store.backend == "postgres" or not s.demo_mode,
            "demo": _demo_status(svc, base),
            "links": {"author_name": s.author_name, "author_url": s.author_url, "repo_url": s.repo_url}}


@lru_cache
def _scenarios() -> list[dict]:
    path = get_settings().routing_file.parent / "demo.toml"
    return tomllib.loads(path.read_text()).get("scenarios", []) if path.exists() else []


@app.get("/api/demo/scenarios")
def demo_scenarios(svc: CopilotService = Depends(scoped)) -> list[dict]:
    out = []
    for item in _scenarios():
        claim = svc.store.get_claim(item["claim"])
        if claim:
            out.append({**item, "number": len(out) + 1, "lob": claim.lob, "insured": claim.insured.name,
                        "estimate": sum(e.estimate or 0 for e in claim.exposures),
                        "loss_description": claim.loss_description})
    return out


@app.post("/api/demo/reset")
def demo_reset(visitor: Visitor = Depends(current_visitor), svc: CopilotService = Depends(scoped)) -> dict:
    if not visitor.id:
        raise HTTPException(409, "Reset is for the public demo. Locally, delete claimspilot.db to start over.")
    svc.store.reset_visitor()
    return {"reset": True}


# ---------------------------------------------------------------- claims and reviews
@app.get("/api/claims")
def list_claims(svc: CopilotService = Depends(scoped)) -> list[dict]:
    reviews = svc.store.review_index()
    waiting = {cp.claim_number: cp.stage for cp in svc.store.list_checkpoints(status="waiting")}
    return [{
        "claim_number": c.claim_number, "lob": c.lob, "insured": c.insured.name, "loss_date": str(c.loss_date),
        "reported_date": str(c.reported_date), "loss_location": c.loss_location,
        "loss_description": c.loss_description, "adjuster": c.adjuster.name,
        "total_estimate": sum(e.estimate or 0 for e in c.exposures), "review": reviews.get(c.claim_number),
        "waiting_at": waiting.get(c.claim_number),
    } for c in svc.store.list_claims()]


@app.get("/api/claims/{claim_number}")
def get_claim(claim_number: str, svc: CopilotService = Depends(scoped)) -> dict:
    claim = svc.store.get_claim(claim_number)
    if claim is None:
        raise HTTPException(404, "claim not found")
    review = svc.store.latest_review(claim_number)
    waiting = svc.store.list_checkpoints(status="waiting", claim_number=claim_number)
    return {"claim": claim.model_dump(mode="json"),
            "review": review.model_dump(mode="json") if review else None,
            "checkpoint": _checkpoint_view(waiting[0] if waiting else None),
            "activities": [a.model_dump() for a in svc.store.list_activities(claim_number=claim_number)],
            "questions": svc.store.list_questions(claim_number)}


def _start_review(svc: CopilotService, claim_number: str, client: str, user: str, on_step=None) -> dict:
    try:
        return _outcome_view(svc.start_review(claim_number, client_id=client, user=user, on_step=on_step))
    except KeyError:
        raise HTTPException(404, "claim not found") from None


@app.post("/api/claims/{claim_number}/review")
def review_claim(claim_number: str, user: tuple[str, str] = Depends(current_user),
                 client: str = Depends(current_client), svc: CopilotService = Depends(metered)) -> dict:
    """Start a review under the client's workflow profile. The response says whether it completed
    or is waiting at a control point."""
    return _start_review(svc, claim_number, client, user[0])


@app.post("/api/claims/{claim_number}/review/stream")
def review_claim_stream(claim_number: str, user: tuple[str, str] = Depends(current_user),
                        client: str = Depends(current_client), svc: CopilotService = Depends(metered),
                        visitor: Visitor = Depends(current_visitor)) -> StreamingResponse:
    if svc.store.get_claim(claim_number) is None:
        raise HTTPException(404, "claim not found")
    return _stream(visitor, lambda on_step: _start_review(svc, claim_number, client, user[0], on_step))


@app.get("/api/checkpoints")
def list_checkpoints(status: str | None = "waiting", svc: CopilotService = Depends(scoped)) -> list[dict]:
    return [_checkpoint_view(cp) for cp in svc.store.list_checkpoints(status=status or None)]  # type: ignore[misc]


def _decide_checkpoint(svc: CopilotService, checkpoint_id: str, body: CheckpointDecision, user: tuple[str, str],
                       on_step=None) -> dict:
    name, role = user
    try:
        outcome = svc.decide_checkpoint(checkpoint_id, user=name, role=role, approve=body.approve, note=body.note,
                                        edits=body.edits, on_step=on_step)
    except KeyError:
        raise HTTPException(404, "checkpoint not found") from None
    except CheckpointError as exc:
        raise HTTPException(exc.status, str(exc)) from None
    return _outcome_view(outcome)


@app.post("/api/checkpoints/{checkpoint_id}/decision")
def decide_checkpoint(checkpoint_id: str, body: CheckpointDecision, user: tuple[str, str] = Depends(current_user),
                      svc: CopilotService = Depends(metered)) -> dict:
    return _decide_checkpoint(svc, checkpoint_id, body, user)


@app.post("/api/checkpoints/{checkpoint_id}/decision/stream")
def decide_checkpoint_stream(checkpoint_id: str, body: CheckpointDecision,
                             user: tuple[str, str] = Depends(current_user), svc: CopilotService = Depends(metered),
                             visitor: Visitor = Depends(current_visitor)) -> StreamingResponse:
    return _stream(visitor, lambda on_step: _decide_checkpoint(svc, checkpoint_id, body, user, on_step))


# ---------------------------------------------------------------- client workflow profiles
@app.get("/api/clients")
def list_clients(svc: CopilotService = Depends(scoped)) -> dict:
    return {"stages": [{"id": s, "label": STAGE_LABELS[s]} for s in STAGES], "roles": list(ROLE_RANK),
            "settings_role": SETTINGS_ROLE,
            "clients": [{"profile": p["profile"].model_dump(), "updated_at": p["updated_at"],
                         "updated_by": p["updated_by"], "stage_summary": p["profile"].stage_summary(),
                         "rule_text": [r.when.describe() for r in p["profile"].checkpoints],
                         "alert_text": [a.when.describe() for a in p["profile"].alerts]}
                        for p in svc.store.list_profiles()]}


@app.put("/api/clients/{client_id}")
def save_client(client_id: str, profile: ClientProfile, user: tuple[str, str] = Depends(current_user),
                svc: CopilotService = Depends(scoped)) -> dict:
    name, role = user
    if ROLE_RANK[role] < ROLE_RANK[SETTINGS_ROLE]:
        raise HTTPException(403, f"Workflow settings can be changed by a {SETTINGS_ROLE} or above; "
                                 f"you are signed in as {role}.")
    if profile.id != client_id or svc.store.get_profile(client_id) is None:
        raise HTTPException(404, "client not found")
    svc.store.save_profile(profile, f"{name} ({role})")      # in the public demo this is the visitor's own copy
    return {"saved": True, "stage_summary": profile.stage_summary()}


@app.get("/api/alerts")
def list_alerts(open_only: bool = False, svc: CopilotService = Depends(scoped)) -> list[dict]:
    return [a.model_dump() for a in svc.store.list_alerts(open_only=open_only)]


@app.post("/api/alerts/{alert_id}/ack")
def acknowledge_alert(alert_id: str, user: tuple[str, str] = Depends(current_user),
                      svc: CopilotService = Depends(scoped)) -> dict:
    alert = svc.store.acknowledge_alert(alert_id, f"{user[0]} ({user[1]})")
    if alert is None:
        raise HTTPException(404, "alert not found")
    return alert.model_dump()


# ---------------------------------------------------------------- questions, clauses, activities
@app.post("/api/claims/{claim_number}/ask")
def ask(claim_number: str, body: AskRequest, svc: CopilotService = Depends(metered)) -> dict:
    try:
        answer, run_id = svc.ask(claim_number, body.question)
    except KeyError:
        raise HTTPException(404, "claim not found") from None
    usage = (svc.store.get_trace(run_id) or {}).get("usage", {})
    return {"run_id": run_id, "question": body.question, "reasoner": svc.workflow.reasoner.name, "usage": usage,
            **answer.model_dump()}


@app.get("/api/clauses/{clause_id}")
def get_clause(clause_id: str, svc: CopilotService = Depends(get_service)) -> dict:
    clause = svc.retriever.get(clause_id)
    if clause is None:
        raise HTTPException(404, "clause not found")
    return clause.to_dict()


@app.get("/api/activities")
def list_activities(status: str | None = None, svc: CopilotService = Depends(scoped)) -> list[dict]:
    return [a.model_dump() for a in svc.store.list_activities(status=status)]


@app.post("/api/activities/{activity_id}/decision")
def decide(activity_id: str, body: DecisionRequest, user: tuple[str, str] = Depends(current_user),
           svc: CopilotService = Depends(scoped)) -> dict:
    name, role = user
    pending = svc.store.get_activity(activity_id)
    if pending is None:
        raise HTTPException(404, "activity not found")
    if pending.status != "pending_approval":
        raise HTTPException(409, f"already {pending.status} by {pending.decided_by}")
    required = ROLE_RANK.get(pending.assigned_role)
    if body.approve and required and ROLE_RANK[role] < required:
        raise HTTPException(403, f"This activity must be approved by a {pending.assigned_role} or above; "
                                 f"you are signed in as {role}.")
    decided = svc.store.decide_activity(activity_id, body.approve, f"{name} ({role})", body.note)
    return decided.model_dump()  # type: ignore[union-attr]


# ---------------------------------------------------------------- traces, guardrails, evaluation
@app.get("/api/traces")
def list_traces(svc: CopilotService = Depends(scoped)) -> list[dict]:
    return svc.store.list_traces()


@app.get("/api/traces/{run_id}")
def get_trace(run_id: str, svc: CopilotService = Depends(scoped)) -> dict:
    trace = svc.store.get_trace(run_id)
    if trace is None:
        raise HTTPException(404, "trace not found")
    return trace


@app.get("/api/guardrails/events")
def guardrail_events(svc: CopilotService = Depends(scoped)) -> list[dict]:
    return svc.store.list_guardrail_events()


@app.get("/api/eval/reports")
def eval_reports(svc: CopilotService = Depends(get_service)) -> list[dict]:
    """Every per-reasoner report on disk, so a baseline run and a model run can be compared."""
    out = []
    for path in sorted(svc.settings.reports_dir.glob("eval_*.json")):
        if path.name == "eval_latest.json":
            continue
        try:
            report = json.loads(path.read_text())
        except json.JSONDecodeError:
            continue
        if p := report.get("pipeline"):
            p.pop("rows", None)       # per-claim rows are for offline analysis, not the dashboard
        out.append(report)
    return out


@app.get("/")
def index() -> FileResponse:
    return FileResponse(get_settings().ui_dir / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/ui", StaticFiles(directory=str(get_settings().ui_dir)), name="ui")
