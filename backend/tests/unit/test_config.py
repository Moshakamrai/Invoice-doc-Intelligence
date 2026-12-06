"""Settings must load with every field defaulted — no .env required.

This is the concrete test for CLAUDE.md priority #1: a clean machine with
no .env file must still boot.
"""

from decimal import Decimal

from app.config import Settings


def test_settings_load_with_no_env_vars():
    # _env_file=None ignores any .env on disk, proving defaults alone are
    # enough to boot (CLAUDE.md priority #1: works with no .env at all).
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.llm_provider == "none"
    assert settings.seed_demo is True
    assert settings.page_batch_size == 20
    assert settings.api_key_set == {"dev-local-key"}


def test_api_key_set_parses_comma_separated_list():
    settings = Settings(_env_file=None, api_keys="key-one, key-two,key-three")  # type: ignore[call-arg]
    assert settings.api_key_set == {"key-one", "key-two", "key-three"}


def test_llm_price_settings_default_to_decimal_zero():
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.llm_price_input_per_m == Decimal("0")
    assert settings.llm_price_output_per_m == Decimal("0")
    assert isinstance(settings.llm_price_input_per_m, Decimal)


def test_llm_price_settings_parse_from_env_string_as_decimal():
    # Money is Decimal, never float (CLAUDE.md) -- this is the concrete
    # proof that an env-var-sourced price constant isn't silently a float
    # just because it comes from outside the extracted-document path.
    settings = Settings(_env_file=None, llm_price_input_per_m="0.15")  # type: ignore[call-arg]
    assert settings.llm_price_input_per_m == Decimal("0.15")
    assert isinstance(settings.llm_price_input_per_m, Decimal)
    assert not isinstance(settings.llm_price_input_per_m, float)


def test_max_llm_input_tokens_default_matches_spec():
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.max_llm_input_tokens == 6000


def test_llm_request_timeout_default():
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.llm_request_timeout_s == 60
