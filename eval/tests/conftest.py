"""Shared fixture: generate the --small dataset once per test session.
Running Playwright once and reusing the output across tests keeps the
suite fast; individual tests only read files, never regenerate them."""

import shutil

import pytest

from eval.generate_dataset import generate_dataset


@pytest.fixture(scope="session")
def small_dataset_dir(tmp_path_factory):
    out_dir = tmp_path_factory.mktemp("eval_small")
    generate_dataset(seed=42, small=True, out_dir=out_dir)
    yield out_dir
    shutil.rmtree(out_dir, ignore_errors=True)
