"""Runtime settings. Everything is overridable with CLAIMSPILOT_* environment variables."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

load_dotenv()   # so ANTHROPIC_API_KEY / OPENAI_API_KEY in a local .env reach the provider SDKs

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if not (PROJECT_ROOT / "data").is_dir():      # installed as a package: the project files are in the working directory
    PROJECT_ROOT = Path.cwd()


ON_VERCEL = bool(os.getenv("VERCEL"))


def _database_url() -> str | None:
    """A hosted Postgres, if one is configured. CLAIMSPILOT_DATABASE_URL always counts. The generic
    DATABASE_URL / POSTGRES_URL that a database integration sets are honoured only when hosted, so
    a variable left over from another project on a laptop is never picked up by accident."""
    hosted = (os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")) if ON_VERCEL else None
    return os.getenv("CLAIMSPILOT_DATABASE_URL") or hosted or None


def _db_path() -> Path:
    # A serverless bundle is read-only; /tmp is the only writable place. It is per-instance and
    # short-lived, so this is a fallback that keeps the app up, not a substitute for a database.
    return Path("/tmp/claimspilot.db") if ON_VERCEL else PROJECT_ROOT / "claimspilot.db"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CLAIMSPILOT_", env_file=".env", extra="ignore")

    # auto = Anthropic if ANTHROPIC_API_KEY is set, else OpenAI if OPENAI_API_KEY is set,
    # else the deterministic offline baseline (no network, no key).
    provider: str = "auto"
    data_dir: Path = PROJECT_ROOT / "data"
    db_path: Path = Field(default_factory=_db_path)
    database_url: str | None = Field(default_factory=_database_url)   # set = Postgres, unset = the SQLite file above
    routing_file: Path = PROJECT_ROOT / "config" / "routing.toml"
    ui_dir: Path = PROJECT_ROOT / "ui"
    reports_dir: Path = PROJECT_ROOT / "reports"

    embeddings: str = "lsa"          # lsa | sentence-transformers
    st_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    retrieval_mode: str = "hybrid"   # bm25 | dense | hybrid
    top_k: int = 8
    llm_max_tokens: int = 1500
    llm_timeout_s: float = 60.0
    agent_max_steps: int = 6

    # Public demo. On by default when hosted on Vercel (which sets VERCEL=1), off locally.
    # Each browser gets its own sandbox, and model use is capped so a shared link cannot run up a bill.
    demo_mode: bool = ON_VERCEL
    demo_runs_per_visitor: int = 15        # model-backed reviews and questions per visitor per day
    demo_daily_budget_usd: float = 2.0     # all visitors together; past this, runs use the offline baseline
    demo_run_reserve_usd: float = 0.03     # held against the budget when a run starts, settled when it ends
    demo_retention_days: int = 7           # visitor data older than this is deleted
    author_name: str = ""                  # shown in the page footer when set
    author_url: str = ""                   # e.g. a LinkedIn profile
    repo_url: str = ""                     # e.g. the GitHub repository

    @property
    def storage(self) -> Path | str:
        return self.database_url or self.db_path

    def resolved_provider(self) -> str:
        if self.provider != "auto":
            return self.provider
        if os.getenv("ANTHROPIC_API_KEY"):
            return "anthropic"
        if os.getenv("OPENAI_API_KEY"):
            return "openai"
        return "offline"


@lru_cache
def get_settings() -> Settings:
    return Settings()
