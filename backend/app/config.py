"""Application settings, loaded from environment variables.

Every field has a safe default so the app boots with no `.env` file at all
(priority #1 in CLAUDE.md: `docker compose up --build` must work out of the box).
"""

from datetime import date
from decimal import Decimal
from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Core services -----------------------------------------------------
    database_url: str = "postgresql+asyncpg://docintel:docintel@postgres:5432/docintel"
    database_url_sync: str = "postgresql+psycopg://docintel:docintel@postgres:5432/docintel"
    redis_url: str = "redis://redis:6379/0"

    # --- API auth ------------------------------------------------------------
    api_keys: str = "dev-local-key"

    # --- LLM (optional) -------------------------------------------------------
    llm_provider: Literal["none", "ollama", "gemini", "openai", "openai_compatible"] = "none"
    llm_base_url: str = "http://host.docker.internal:11434/v1"
    llm_model: str = "qwen2.5:7b-instruct"
    llm_api_key: str = ""
    # Decimal, not float: these multiply directly into llm_calls.cost_usd,
    # which is NUMERIC(10,6) end to end (CLAUDE.md's money rule makes no
    # exception for a price constant just because it comes from an env var).
    llm_price_input_per_m: Decimal = Decimal("0")
    llm_price_output_per_m: Decimal = Decimal("0")
    max_llm_input_tokens: int = 6000
    llm_request_timeout_s: int = 60

    # --- Embeddings ------------------------------------------------------------
    embedding_provider: Literal["local", "openai"] = "local"
    embedding_model_local: str = "BAAI/bge-small-en-v1.5"
    embedding_model_openai: str = "text-embedding-3-small"

    # --- Pipeline tuning ----------------------------------------------------------
    page_batch_size: int = 20
    ocr_dpi: int = 200
    max_file_mb: int = 500
    max_pages: int = 2000
    max_files_per_request: int = 50
    max_unzipped_mb: int = 2000
    review_confidence_threshold: float = 0.75
    date_order: Literal["MDY", "DMY", "YMD"] = "MDY"
    dollar_sign_currency: str = "USD"

    # --- Validation tolerances (SPEC §8) --------------------------------------------
    # Replaces llm.py's informally-duplicated 0.01 (M6 flagged this as
    # provisional pending a real validator; this is that validator's real
    # source of truth, and llm.py's gate now imports it from here too).
    line_item_math_tolerance: Decimal = Decimal("0.01")
    total_mismatch_tolerance: Decimal = Decimal("0.02")
    tax_rate_min: Decimal = Decimal("0")
    tax_rate_max: Decimal = Decimal("0.25")
    # SPEC says POSSIBLE_DUPLICATE needs "same ... date" -- exact match is
    # the literal reading; 0 keeps that, override-able without a code change.
    duplicate_date_tolerance_days: int = 0
    max_amount: Decimal = Decimal("1000000000")
    min_valid_date: date = date(2000, 1, 1)
    max_future_days: int = 30
    watchdog_timeout_minutes: int = 30

    # --- Cross-verification (SPEC §9) -----------------------------------------------
    # SPEC calls these "optional tolerances" on the request -- these are just
    # the defaults when a POST /cross-verify body doesn't override them.
    cross_verify_date_tolerance_days: int = 3
    cross_verify_total_tolerance: Decimal = Decimal("0.01")

    # --- Demo data -----------------------------------------------------------------
    seed_demo: bool = True

    # --- Security (SPEC §14) --------------------------------------------------------
    # Defense-in-depth, not the primary boundary: the Next.js frontend's own
    # /api/[...path] proxy is the only thing that ever calls this backend from
    # a browser context, so a real cross-origin attack via a shipped frontend
    # isn't actually reachable today. Still built and locked down per SPEC's
    # literal wording, and in case a second frontend/direct API consumer
    # shows up later. See PROGRESS.md's M10 decisions log.
    cors_allowed_origin: str = "http://localhost:3000"
    # slowapi limit-string format ("N/period"), applied to POST /documents/upload
    # only (SPEC's literal "upload rate limit per key" -- not a blanket API limit).
    upload_rate_limit: str = "10/minute"

    @property
    def api_key_set(self) -> set[str]:
        return {k.strip() for k in self.api_keys.split(",") if k.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
