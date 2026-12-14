"""Behavior and provenance contracts for the selected Cashew source baseline."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from plugins.memory.cashew._vendor.core import integrity
from tests.candidate_contracts import run_promotion_contracts

CASHEW_ARCHIVE_URL = (
    "https://github.com/magnus919/true/archive/"
    "fcb4919ac37144bfbeb822eaafc668a4bdceb791.tar.gz"
)
CASHEW_SESSION_SHA256 = (
    "0ce60cc63adf4fb7136581aee722bb10e9a344e556b6fb98f4d46855d53c36cd"
)
CASHEW_INTEGRITY_SHA256 = (
    "80e928c4a073aadb9340095a27b65f03512393d9c1e03cfd025e9aa70d99b9ba"
)
CASHEW_ARCHIVE_SHA256 = (
    "23765a473ab550db86856fd4b8f0a011d6046196f2e87ebb263a752e8d114db3"
)
MINIMUM_SQLITE = (3, 35, 0)


def test_installed_cashew_has_selected_source_provenance() -> None:
    from plugins.memory.cashew._vendor.verify import verify

    assert verify()["commit"] == "fcb4919ac37144bfbeb822eaafc668a4bdceb791"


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
