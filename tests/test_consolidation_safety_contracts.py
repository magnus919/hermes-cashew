"""Boundary contracts for the upstream sleep implementation (#193)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from plugins.memory.cashew import sleep_adapter
from plugins.memory.cashew.locking import try_maintenance_lock
from tests.candidate_contracts import (
    DIMENSION,
    MODEL,
    _brain,
    _EmbeddingClient,
    run_promotion_contracts,
)


@pytest.mark.parametrize(
    "key",
    [
        "bounded_sleep",
        "sleep_past_first_batch",
        "sleep_durable_results",
        "sleep_journal_policy",
    ],
)
def test_sleep_contract(tmp_path: Path, key: str) -> None:
    result = run_promotion_contracts(tmp_path, key)[key]
    assert result["status"] == "pass", result["reason"]


def test_upstream_failure_degrades_silently(monkeypatch: Any, tmp_path: Path) -> None:
    db_path = _brain(tmp_path)

    def fail(**kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("candidate failure")

    monkeypatch.setattr(sleep_adapter, "_upstream_run_sleep_cycle", fail)
    assert sleep_adapter.run_sleep_cycle(str(db_path), model_fn=None) == {}


def test_background_dream_is_rejected_until_hermes_can_retain_its_lease(
    tmp_path: Path,
) -> None:
    result = sleep_adapter.run_sleep_cycle(str(_brain(tmp_path)), background_dream=True)
    assert result == {"status": "rejected", "error": "background_dream_unsupported"}


def test_adapter_skips_when_maintenance_lease_is_held(tmp_path: Path) -> None:
    db_path = _brain(tmp_path)
    with try_maintenance_lock(db_path) as lease:
        assert lease is not None
        assert sleep_adapter.run_sleep_cycle(str(db_path), model_fn=None) == {}


def test_configured_model_and_profile_are_forwarded(
    monkeypatch: Any, tmp_path: Path
) -> None:
    db_path = _brain(tmp_path)
    captured: dict[str, Any] = {}

    def fake_upstream(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {"status": "completed", "dream_generation": "skipped"}

    monkeypatch.setattr(sleep_adapter, "_upstream_run_sleep_cycle", fake_upstream)
    client = _EmbeddingClient()

    def model_fn(prompt: str) -> str:
        del prompt
        return "{}"

    result = sleep_adapter.run_sleep_cycle(
        str(db_path),
        limit=7,
        max_edges=3,
        model_fn=model_fn,
        embedding_model=MODEL,
        embedding_device="cpu",
        embedding_client=client,
    )

    assert result["status"] == "completed"
    assert captured["model_fn"] is model_fn
    assert captured["embedding_model"] == MODEL
    assert captured["expected_dimension"] == DIMENSION
    assert captured["journal_policy"] == "preserve"
    assert captured["limit"] == 7
    assert captured["max_edges"] == 3
    assert "auto_embed" not in captured


@pytest.mark.parametrize("use_worker", [False, True])
def test_adapter_disables_optional_local_encoder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, use_worker: bool
) -> None:
    db_path = _brain(tmp_path)
    seen: dict[str, Any] = {}

    def candidate_upstream(*, auto_embed: bool = True, **kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs, auto_embed=auto_embed)
        return {"status": "completed"}

    client = _EmbeddingClient() if use_worker else None
    monkeypatch.setattr(sleep_adapter, "_upstream_run_sleep_cycle", candidate_upstream)
    result = sleep_adapter.run_sleep_cycle(
        str(db_path), embedding_model=MODEL, embedding_client=client
    )

    assert result == {"status": "completed"}
    assert seen["auto_embed"] is False
    assert seen["embedding_client"] is client
    assert seen["embedding_model"] == (MODEL if use_worker else None)
    assert seen["expected_dimension"] == (DIMENSION if use_worker else None)
    assert seen["journal_policy"] == "preserve"
