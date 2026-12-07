"""Embeddings (SPEC §10's semantic ranker needs document_pages.embedding
populated). `embedding`/`search_tsv` are deliberately NOT ORM-mapped
(see models.py's own comment on DocumentPage) -- every read/write of
`embedding` here goes through raw SQL, never ORM attribute access.
"""

import time
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import openai
import structlog
from sqlalchemy import select, text

from app.config import Settings
from app.models import DocumentPage

logger = structlog.get_logger()

EMBEDDING_DIM = 384

# fastembed's TextEmbedding is expensive to construct (loads the ONNX
# model) -- a lazy module-level singleton, mirroring progress.py's
# _get_redis() pattern, so it's built once per worker process, not once
# per document.
_local_model = None


def _get_local_model(settings: Settings):
    global _local_model
    if _local_model is None:
        from fastembed import TextEmbedding

        _local_model = TextEmbedding(settings.embedding_model_local)
    return _local_model


@dataclass
class EmbeddingOutcome:
    vectors: list[list[float] | None]
    input_tokens: int  # 0 for the local path -- not a metered call
    latency_ms: int


def _embed_local(texts: list[str], settings: Settings) -> EmbeddingOutcome:
    start = time.monotonic()
    model = _get_local_model(settings)
    # fastembed's embed() skips nothing itself -- empty strings are
    # filtered out before this call (see embed_texts below) so every
    # text reaching here is non-empty and gets a real vector.
    raw_vectors = list(model.embed(texts)) if texts else []
    latency_ms = int((time.monotonic() - start) * 1000)
    return EmbeddingOutcome(
        vectors=[vec.tolist() for vec in raw_vectors], input_tokens=0, latency_ms=latency_ms
    )


def _embed_openai(texts: list[str], settings: Settings) -> EmbeddingOutcome:
    """Hits the real OpenAI embeddings API directly -- unlike
    extraction/llm.py's client (which points at settings.llm_base_url,
    e.g. a local Ollama endpoint), embeddings with provider="openai"
    always mean the real api.openai.com, so this builds its own client
    rather than reusing llm.py's base_url-configurable one."""
    client = openai.OpenAI(
        api_key=settings.llm_api_key or "not-required-by-this-provider",
        timeout=settings.llm_request_timeout_s,
    )
    start = time.monotonic()
    response = client.embeddings.create(
        model=settings.embedding_model_openai, input=texts, dimensions=EMBEDDING_DIM
    )
    latency_ms = int((time.monotonic() - start) * 1000)
    vectors = [item.embedding for item in response.data]
    input_tokens = response.usage.prompt_tokens if response.usage else 0
    return EmbeddingOutcome(vectors=vectors, input_tokens=input_tokens, latency_ms=latency_ms)


def embed_texts(texts: list[str], settings: Settings) -> EmbeddingOutcome:
    """Batches all texts into one call (both fastembed and the OpenAI
    embeddings endpoint accept lists) rather than one call per page.
    Empty/whitespace-only entries are mapped to None, never a fabricated
    embedding -- consistent with "grounded or null." Non-empty entries
    keep their original list position in the returned vectors."""
    non_empty_indices = [i for i, t in enumerate(texts) if t and t.strip()]
    non_empty_texts = [texts[i] for i in non_empty_indices]

    if not non_empty_texts:
        return EmbeddingOutcome(vectors=[None] * len(texts), input_tokens=0, latency_ms=0)

    if settings.embedding_provider == "openai":
        outcome = _embed_openai(non_empty_texts, settings)
    else:
        outcome = _embed_local(non_empty_texts, settings)

    vectors: list[list[float] | None] = [None] * len(texts)
    for position, vector in zip(non_empty_indices, outcome.vectors, strict=True):
        vectors[position] = vector
    return EmbeddingOutcome(vectors=vectors, input_tokens=outcome.input_tokens, latency_ms=outcome.latency_ms)


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(str(x) for x in vector) + "]"


def index_document(session, document_id, settings: Settings) -> dict:
    """Embeds every document_pages row's raw_text for this document and
    writes the vectors back via raw SQL (embedding isn't ORM-mapped).
    Returns {"pages_embedded", "pages_skipped", "input_tokens", "latency_ms"}
    for the caller's audit log entry."""
    pages = session.execute(
        select(DocumentPage.id, DocumentPage.raw_text).where(DocumentPage.document_id == document_id)
    ).all()

    texts = [page.raw_text or "" for page in pages]
    outcome = embed_texts(texts, settings)

    pages_embedded = 0
    pages_skipped = 0
    for page, vector in zip(pages, outcome.vectors, strict=True):
        if vector is None:
            pages_skipped += 1
            continue
        session.execute(
            text("UPDATE document_pages SET embedding = :vec WHERE id = :id"),
            {"vec": _vector_literal(vector), "id": page.id},
        )
        pages_embedded += 1

    return {
        "pages_embedded": pages_embedded,
        "pages_skipped": pages_skipped,
        "input_tokens": outcome.input_tokens,
        "latency_ms": outcome.latency_ms,
    }


def embedding_cost_usd(input_tokens: int, settings: Settings) -> Decimal:
    """Only meaningful for the OpenAI provider -- the local path never
    calls this (see tasks.py's index_document task: no LlmCall row is
    written for local embeddings, since there's no real external cost
    or latency worth auditing the way a billed round-trip is)."""
    return (Decimal(input_tokens) / Decimal(1_000_000) * settings.llm_price_input_per_m).quantize(
        Decimal("0.000001"), rounding=ROUND_HALF_UP
    )
