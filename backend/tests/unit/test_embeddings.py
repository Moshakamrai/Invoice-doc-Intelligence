"""Unit tests for services/embeddings.py's pure/mockable logic: empty-text
filtering (never fabricate an embedding for empty text), vector literal
formatting, and embedding cost calculation. The real fastembed/OpenAI
calls are mocked -- no model load, no network call.
"""

from decimal import Decimal
from unittest.mock import MagicMock, patch

from app.config import Settings
from app.services.embeddings import _vector_literal, embed_texts, embedding_cost_usd


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_vector_literal_formats_as_bracketed_csv():
    assert _vector_literal([0.1, 0.2, 0.3]) == "[0.1,0.2,0.3]"


def test_vector_literal_empty_list():
    assert _vector_literal([]) == "[]"


@patch("app.services.embeddings._embed_local")
def test_embed_texts_skips_empty_and_whitespace_only(mock_embed_local):
    mock_embed_local.return_value = MagicMock(
        vectors=[[0.1] * 384, [0.2] * 384], input_tokens=0, latency_ms=5
    )
    outcome = embed_texts(["real text", "", "   ", "more text"], _settings())

    # Only the two non-empty texts were actually sent to the embedder.
    call_args = mock_embed_local.call_args[0]
    assert call_args[0] == ["real text", "more text"]
    assert outcome.vectors[0] == [0.1] * 384
    assert outcome.vectors[1] is None
    assert outcome.vectors[2] is None
    assert outcome.vectors[3] == [0.2] * 384


@patch("app.services.embeddings._embed_local")
def test_embed_texts_all_empty_never_calls_embedder(mock_embed_local):
    outcome = embed_texts(["", "   ", ""], _settings())
    mock_embed_local.assert_not_called()
    assert outcome.vectors == [None, None, None]
    assert outcome.input_tokens == 0


@patch("app.services.embeddings._embed_openai")
def test_embed_texts_routes_to_openai_provider(mock_embed_openai):
    mock_embed_openai.return_value = MagicMock(vectors=[[0.5] * 384], input_tokens=12, latency_ms=100)
    outcome = embed_texts(["hello"], _settings(embedding_provider="openai"))
    mock_embed_openai.assert_called_once()
    assert outcome.vectors == [[0.5] * 384]
    assert outcome.input_tokens == 12


def test_embedding_cost_usd_zero_for_zero_tokens():
    assert embedding_cost_usd(0, _settings()) == Decimal("0.000000")


def test_embedding_cost_usd_scales_with_price_per_million():
    settings = _settings(llm_price_input_per_m=Decimal("0.02"))
    cost = embedding_cost_usd(1_000_000, settings)
    assert cost == Decimal("0.020000")
