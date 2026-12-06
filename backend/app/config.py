"""Application settings, loaded from environment variables.

Every field has a safe default so the app boots with no `.env` file at all
(priority #1 in CLAUDE.md: `docker compose up --build` must work out of the box).
"""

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

    # --- Demo data -----------------------------------------------------------------
    seed_demo: bool = True

    @property
    def api_key_set(self) -> set[str]:
        return {k.strip() for k in self.api_keys.split(",") if k.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
