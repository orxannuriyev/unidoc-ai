"""Central settings. All secrets come from environment variables / .env — never hardcoded."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_ROOT = REPO_ROOT / "backend"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env",), env_prefix="NEXUS_", extra="ignore"
    )

    # --- storage -----------------------------------------------------------
    data_dir: Path = Field(default=REPO_ROOT / "var", description="runtime state (warehouse versions, uploads, indexes)")
    demo_data_dir: Path = Field(default=REPO_ROOT / "data" / "demo" / "raw")
    models_dir: Path | None = Field(default=None, description="local model cache (embeddings / reranker); "
                                    "default <data_dir>/models. Shared across data dirs to avoid re-downloads")
    upload_max_mb: int = 200
    allowed_upload_ext: tuple[str, ...] = (".csv", ".tsv", ".xlsx", ".xls", ".json", ".jsonl", ".parquet", ".pdf", ".md", ".txt", ".docx")

    # --- time anchoring ------------------------------------------------------
    # "yesterday"/"last week" are resolved relative to this. Empty => max event timestamp in the data.
    as_of: str | None = None
    # time zone for naive timestamps without header/override/site evidence (see ingest pipeline policy)
    naive_timezone: str | None = None

    # --- LLM (provider-independent; OpenAI primary) ---------------------------
    llm_provider: str = Field(default="openai", description="openai | anthropic | gemini | openai_compatible | none")
    # Defaults per RESEARCH.md (gpt-5 / gpt-5-mini are retired by OpenAI on 2026-12-11; the GPT-6 family
    # needs the Responses API for tool calling). Override with NEXUS_LLM_MODEL* env vars.
    llm_model: str = "gpt-6-luna"          # planner / tool-calling / text-to-SQL (budget default)
    llm_model_strong: str = "gpt-6.1-terra"  # synthesis (gpt-6.2-sol only if budget allows)
    llm_model_fast: str = "gpt-6-luna"     # cheap classification / reformulation
    llm_reasoning_effort: dict[str, str] = Field(
        default_factory=lambda: {"planner": "low", "sql": "low", "synthesis": "low", "verify": "low"})
    llm_base_url: str | None = None        # for OpenAI-compatible endpoints (later: local models)
    llm_seed_with_plan: bool = True       # run the deterministic plan before the LLM tool loop (cheaper, deeper)
    llm_direct_synthesis: bool = True     # direct questions answered by the plan skip the tool-planning turn (faster)
    llm_timeout_s: float = 60.0
    llm_max_retries: int = 2
    embedding_provider: str = Field(default="auto", description="auto | openai | local | none")
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int | None = None  # None = model default; record with the index (spec())
    local_embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

    # --- agent / safety limits --------------------------------------------------
    max_agent_steps: int = 12
    max_tool_calls: int = 24
    sql_timeout_s: float = 10.0
    sql_max_rows: int = 5000
    tool_timeout_s: float = 30.0

    @property
    def warehouse_dir(self) -> Path:
        return self.data_dir / "warehouse"

    @property
    def model_cache_dir(self) -> Path:
        return self.models_dir or (self.data_dir / "models")

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def index_dir(self) -> Path:
        return self.data_dir / "index"

    @property
    def audit_log_path(self) -> Path:
        return self.data_dir / "audit.jsonl"


def provider_api_key(provider: str) -> str | None:
    """Keys are read from the conventional provider env vars (OPENAI_API_KEY, ...)."""
    import os

    env = {
        "openai": "OPENAI_API_KEY",
        "openai_compatible": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
        "gemini": "GEMINI_API_KEY",
    }.get(provider)
    if not env:
        return None
    if os.environ.get(env):
        return os.environ[env]
    # fall back to .env file without exporting it globally
    from dotenv import dotenv_values  # type: ignore

    vals = dotenv_values(REPO_ROOT / ".env") if (REPO_ROOT / ".env").exists() else {}
    return vals.get(env) or None


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    for p in (s.data_dir, s.warehouse_dir, s.uploads_dir, s.index_dir):
        p.mkdir(parents=True, exist_ok=True)
    return s
