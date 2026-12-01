"""Spend control for the public demo.

A shared link means anyone can start a model call that the owner pays for. Two limits
bound that: a number of model-backed runs per visitor per day, and a total spend per day
across all visitors. Past either one the product keeps working, on the offline rules
baseline, and says so. Nothing is refused, so a visitor who arrives late in the day still
sees the workflow, the control points and the approvals.

The per-visitor count is a courtesy limit (a new browser session starts a new count). The
daily budget is the one that protects the account, together with a spend limit set on the
provider's side.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from ..config import Settings
from ..store.db import Store


@dataclass
class BudgetStatus:
    enabled: bool                 # is this the public demo
    live: bool                    # will the next run call a model
    reason: str | None            # why not, in words a visitor can read
    runs_used: int = 0
    runs_limit: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def check(settings: Settings, store: Store, has_model: bool) -> BudgetStatus:
    if not has_model:
        return BudgetStatus(enabled=settings.demo_mode, live=False,
                            reason="No model API key is configured, so this is the offline rules baseline.")
    if not settings.demo_mode:
        return BudgetStatus(enabled=False, live=True, reason=None)
    used = store.usage_today()
    status = BudgetStatus(enabled=True, live=True, reason=None, runs_used=used["runs"],
                          runs_limit=settings.demo_runs_per_visitor)
    if used["spent_usd"] >= settings.demo_daily_budget_usd:
        status.live, status.reason = False, ("Today's shared model budget for this demo is used up, so runs now use "
                                             "the offline rules baseline. Model runs are back tomorrow (UTC).")
    elif used["runs"] >= settings.demo_runs_per_visitor:
        status.live, status.reason = False, (f"You have used today's {settings.demo_runs_per_visitor} model runs, "
                                             "so runs now use the offline rules baseline.")
    return status
