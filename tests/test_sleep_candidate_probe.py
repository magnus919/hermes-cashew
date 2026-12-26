"""Validate the independent qualification probe's fail-closed checks."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from integration.check_sleep_candidate import NEW, _kept_fact_without_worker

ROOT = Path(__file__).resolve().parents[1]


def test_probe_rejects_empty_root_even_with_an_importable_adapter(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "integration" / "check_sleep_candidate.py"),
            "--plugin-root",
            str(tmp_path),
        ],
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 2
    assert "no Cashew implementation in requested plugin root" in result.stderr


@pytest.mark.parametrize(
    ("merges", "content", "vec", "expected"),
    [
        (0, NEW, "original", True),
        (None, NEW, "original", False),
        (0, "Refusal became a fact", "original", False),
        (0, NEW, "missing", False),
        (1, NEW, "original", False),
    ],
)
def test_no_worker_requires_reported_no_merge_unchanged_fact_and_parity(
    merges, content, vec, expected
):
    outcome = {"dedup_components": 1}
    if merges is not None:
        outcome["dedup_llm_merges"] = merges
    states = {"embeddings": "original", "vec_embeddings": vec}
    assert _kept_fact_without_worker(outcome, [("new", content)], states) is expected
