"""Behavior and provenance contracts for the selected Cashew source baseline."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from plugins.memory.cashew._vendor.core import integrity
from tests.candidate_contracts import run_promotion_contracts

CASHEW_ARCHIVE_URL = (
    "https://github.com/magnus919/true/archive/"
    "544cff507137eb69193b45689a5ba1f40f7a853d.tar.gz"
)
CASHEW_SESSION_SHA256 = (
    "0f8715372795a5be4f3113fbba9ed26e61ceb692f3da1ef912f071e4a1c8149d"
)
CASHEW_INTEGRITY_SHA256 = (
    "80e928c4a073aadb9340095a27b65f03512393d9c1e03cfd025e9aa70d99b9ba"
)
CASHEW_ARCHIVE_SHA256 = (
    "e51caf207ed1feeddd4c8d4162d2246830e45d3ec3d893abe83206b57191f8c5"
)
MINIMUM_SQLITE = (3, 35, 0)


def test_installed_cashew_has_selected_source_provenance() -> None:
    from plugins.memory.cashew._vendor.verify import verify

    manifest = verify()
    assert manifest["commit"] == "544cff507137eb69193b45689a5ba1f40f7a853d"
    assert manifest["tree"] == "94f632e252bf4a9cbbc553e366861cbdfe124ff2"
    assert manifest["archive_url"] == CASHEW_ARCHIVE_URL
    assert manifest["archive_sha256"] == CASHEW_ARCHIVE_SHA256
    files = manifest["files"]
    assert files["core/session.py"]["runtime_sha256"] == CASHEW_SESSION_SHA256
    assert files["core/integrity.py"]["runtime_sha256"] == CASHEW_INTEGRITY_SHA256


def test_installed_cashew_exposes_connection_owned_integrity_api() -> None:
    assert callable(integrity.inspect_integrity)
    assert callable(integrity.repair_integrity)


def test_sqlite_supports_selected_upstream_legacy_migrations() -> None:
    assert sqlite3.sqlite_version_info >= MINIMUM_SQLITE, (
        f"SQLite {sqlite3.sqlite_version} is unsupported by this baseline; "
        "upstream legacy v1 migration requires SQLite >= 3.35"
    )


@pytest.mark.parametrize(
    "key",
    [
        "schema_startup_held_writer",
        "migration_fresh",
        "migration_legacy",
        "integrity_caller_connection",
        "repair_caller_rollback",
    ],
)
def test_baseline_contract(tmp_path: Path, key: str) -> None:
    result = run_promotion_contracts(tmp_path, key)[key]
    assert result["status"] == "pass", result["reason"]
