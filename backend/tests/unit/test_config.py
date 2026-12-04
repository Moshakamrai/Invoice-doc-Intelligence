"""Settings must load with every field defaulted — no .env required.

This is the concrete test for CLAUDE.md priority #1: a clean machine with
no .env file must still boot.
"""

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
