"""Check writable bootstrap against legacy and malformed embedding stores."""

from __future__ import annotations

import importlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest
import sqlite_vec

from plugins.memory.cashew import CashewMemoryProvider, storage
from plugins.memory.cashew._vendor.core.db import ensure_schema
from plugins.memory.cashew._vendor.core.decay import auto_decay
from plugins.memory.cashew._vendor.core.decay_audit import ensure_decay_audit_schema
from plugins.memory.cashew._vendor.core.integrity import inspect_integrity
from plugins.memory.cashew._vendor.core.sleep import _garbage_collect

MODEL = "all-MiniLM-L6-v2"


@pytest.mark.real_embedding_child
@pytest.mark.parametrize("mode", ["soft", "hard"])
@pytest.mark.parametrize("fail_once", [False, True])
def test_pinned_decay_does_not_block_model_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fail_once: bool, mode: str
) -> None:
    importlib.reload(
        importlib.import_module("plugins.memory.cashew._vendor.core.embeddings")
    )
    migration = importlib.reload(
        importlib.import_module(
            "plugins.memory.cashew._vendor.scripts.migrate_embeddings"
        )
    )
    provider = CashewMemoryProvider()
    provider.save_config(
        {"embedding_model": MODEL, "llm_aux_role": None, "sleep_cycles": False},
        str(tmp_path),
    )
    provider.initialize("decay", hermes_home=str(tmp_path))
    assert provider._embedding_identity_ready, provider.health_status()
    provider.shutdown()
    db = tmp_path / "cashew" / "brain.db"
    original = sqlite_vec.serialize_float32([1.0] + [0.0] * 383)

    def snapshot(path: Path) -> tuple:
        with closing(sqlite3.connect(path)) as conn:
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
            return tuple(
                conn.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in (
                    "thought_nodes",
                    "decay_audit",
                    "embeddings",
                    "vec_embeddings",
                    "hermes_provider_meta",
                )
            )

    with closing(sqlite3.connect(db)) as conn, conn:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        ensure_decay_audit_schema(conn)
        conn.executemany(
            "INSERT INTO thought_nodes "
            "(id, content, node_type, domain, timestamp, access_count) "
            "VALUES (?, ?, 'fact', 'test', '2000-01-01', ?)",
            [("old", "old archived atlas", 0), ("live", "live amber compass", 1)],
        )
        conn.executemany(
            "INSERT INTO embeddings (node_id, vector, model, updated_at) "
            "VALUES (?, ?, ?, '2000-01-01')",
            [(node, original, MODEL) for node in ("old", "live")],
        )
        conn.executemany(
            "INSERT INTO vec_embeddings (node_id, embedding) VALUES (?, ?)",
            [(node, original) for node in ("old", "live")],
        )
    if mode == "hard":
        with closing(sqlite3.connect(db)) as conn:
            assert _garbage_collect(
                conn,
                {"old": {"fitness": 0.0}, "live": {"fitness": 1.0}},
                threshold=0.5,
                sample_k=1,
                mode="hard",
            ) == ["old"]
    else:
        assert auto_decay(str(db))["total"] == 1
    before = snapshot(db)
    assert before[1]
    assert [row[0] for row in before[2]] == (
        ["live"] if mode == "hard" else ["live", "old"]
    )
    assert [row[0] for row in before[3]] == ["live", "old"]

    target, dimension = (MODEL, 384) if mode == "hard" else ("thenlper/gte-large", 1024)
    provider.save_config({"embedding_model": target}, str(tmp_path))
    if fail_once:
        actual_migrate = migration.migrate_embeddings

        def fail_after_rebuild(*args, **kwargs):
            actual_migrate(*args, **kwargs)
            raise RuntimeError("interrupted after pinned rebuild")

        with monkeypatch.context() as patch:
            patch.setattr(migration, "migrate_embeddings", fail_after_rebuild)
            provider.initialize("interrupted", hermes_home=str(tmp_path))
            try:
                assert provider.health_status()["reason_code"] == "identity_unresolved"
                assert provider.health_status()["fallback"] == "keyword"
            finally:
                provider.shutdown()
        assert snapshot(db) == before
        backups = sorted(db.parent.glob("backups/graph.db.*"))
        assert len(backups) == 1
        assert snapshot(backups[0]) == before

    provider.initialize("retry", hermes_home=str(tmp_path))
    try:
        assert provider.health_status()["state"] == "ready", provider.health_status()
        assert provider._vector_available
        after = snapshot(db)
        assert after[:2] == before[:2]
        assert [(row[0], row[2], len(row[1])) for row in after[2]] == [
            ("live", target, dimension * 4)
        ]
        assert after[3] == [after[2][0][:2]]
        with closing(sqlite3.connect(db)) as conn:
            assert (
                inspect_integrity(
                    conn, expected_model=target, expected_dimension=dimension
                )["status"]
                == "ok"
            )
    finally:
        provider.shutdown()
    backups = sorted(db.parent.glob("backups/graph.db.*"))
    assert len(backups) == (2 if fail_once else 1)
    assert all(snapshot(backup) == before for backup in backups)
    provider.initialize("restart", hermes_home=str(tmp_path))
    try:
        assert provider.health_status()["state"] == "ready", provider.health_status()
        assert snapshot(db) == after
        assert sorted(db.parent.glob("backups/graph.db.*")) == backups
    finally:
        provider.shutdown()


@pytest.mark.real_embedding_child
@pytest.mark.parametrize(
    "damage",
    [
        "legacy-rowid",
        "legacy-unmapped",
        "partial-float",
        "stale-vec",
        "no-source",
        "vec-only",
        "vec-orphan",
    ],
)
def test_existing_profile_retains_usable_embedding_parity(
    tmp_path: Path, damage: str
) -> None:
    importlib.reload(
        importlib.import_module("plugins.memory.cashew._vendor.core.embeddings")
    )
    importlib.reload(
        importlib.import_module(
            "plugins.memory.cashew._vendor.scripts.migrate_embeddings"
        )
    )
    db = tmp_path / "cashew" / "brain.db"
    db.parent.mkdir()
    ensure_schema(str(db))
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.execute("DROP TABLE IF EXISTS vec_embeddings")
        legacy = damage.startswith("legacy-")
        vec_id = "" if legacy else "node_id TEXT PRIMARY KEY, "
        conn.execute(
            f"CREATE VIRTUAL TABLE vec_embeddings USING vec0({vec_id}"
            "embedding float[384] distance_metric=cosine)"
        )
        original = sqlite_vec.serialize_float32([1.0] + [0.0] * 383)
        stale = sqlite_vec.serialize_float32([0.0, 1.0] + [0.0] * 382)
        ordinary = (
            original + b"\xff" if damage in {"partial-float", "no-source"} else original
        )
        conn.execute(
            "INSERT INTO thought_nodes (id, content, node_type, domain, timestamp) "
            "VALUES ('n1', 'amber compass', 'fact', 'test', '2026-01-01')"
        )
        if damage not in {"vec-only", "vec-orphan"}:
            conn.execute(
                "INSERT INTO embeddings (node_id, vector, model, updated_at) "
                "VALUES ('n1', ?, ?, '2026-01-01')",
                (ordinary, MODEL),
            )
        if legacy:
            conn.execute(
                "INSERT INTO vec_embeddings (embedding) VALUES (?)", (original,)
            )
            if damage == "legacy-unmapped":
                conn.execute(
                    "INSERT INTO vec_embeddings (embedding) VALUES (?)", (stale,)
                )
        else:
            conn.execute(
                "INSERT INTO vec_embeddings (node_id, embedding) VALUES ('n1', ?)",
                (stale if damage == "stale-vec" else original,),
            )
        if damage in {"no-source", "vec-only"}:
            conn.execute("UPDATE thought_nodes SET content = '' WHERE id='n1'")
        elif damage == "vec-orphan":
            conn.execute("DELETE FROM thought_nodes WHERE id='n1'")

    provider = CashewMemoryProvider()
    target = "thenlper/gte-large" if damage == "vec-only" else MODEL
    provider.save_config({"embedding_model": target}, str(tmp_path))
    provider.initialize("parity", hermes_home=str(tmp_path))
    try:
        if damage == "legacy-unmapped":
            assert provider.health_status()["reason_code"] == "identity_unresolved"
            assert provider.health_status()["fallback"] == "keyword"
            with closing(sqlite3.connect(db)) as conn:
                conn.enable_load_extension(True)
                sqlite_vec.load(conn)
                assert conn.execute(
                    "SELECT embedding FROM vec_embeddings ORDER BY rowid"
                ).fetchall() == [(original,), (stale,)]
                assert conn.execute("SELECT vector FROM embeddings").fetchall() == [
                    (original,)
                ]
            assert not list(db.parent.glob("backups/*"))
            return
        if damage in {"no-source", "vec-only", "vec-orphan"}:
            assert provider.health_status()["reason_code"] == "identity_unresolved"
            assert provider.health_status()["fallback"] == "keyword"
            with closing(sqlite3.connect(db)) as conn:
                assert conn.execute(
                    "SELECT id, content FROM thought_nodes"
                ).fetchall() == ([] if damage == "vec-orphan" else [("n1", "")])
                assert conn.execute("SELECT vector FROM embeddings").fetchone() == (
                    (ordinary,) if damage == "no-source" else None
                )
                conn.enable_load_extension(True)
                sqlite_vec.load(conn)
                assert conn.execute(
                    "SELECT node_id, embedding FROM vec_embeddings"
                ).fetchall() == [("n1", original)]
            assert not list(db.parent.glob("backups/*"))
            return
        assert provider._embedding_identity_ready is True, provider.health_status()
        with closing(sqlite3.connect(db)) as conn:
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            assert conn.execute("SELECT id, content FROM thought_nodes").fetchall() == [
                ("n1", "amber compass")
            ]
            ordinary_rows = conn.execute(
                "SELECT node_id, vector, model FROM embeddings"
            ).fetchall()
            assert len(ordinary_rows) == 1
            assert ordinary_rows[0][2] == MODEL
            assert len(ordinary_rows[0][1]) == 384 * 4
            assert conn.execute(
                "SELECT node_id, embedding FROM vec_embeddings"
            ).fetchall() == [ordinary_rows[0][:2]]
    finally:
        provider.shutdown()

    backups = list(db.parent.glob("backups/graph.db.*"))
    assert len(backups) == 1
    provider.initialize("unchanged-restart", hermes_home=str(tmp_path))
    try:
        assert provider._embedding_identity_ready
        assert list(db.parent.glob("backups/graph.db.*")) == backups
        assert storage.runtime_metadata(db)["maintenance_epoch"] == "1"
    finally:
        provider.shutdown()


def test_repeated_snapshots_keep_distinct_committed_wal_recovery_points(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FixedTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 25)

    monkeypatch.setattr(storage, "datetime", FixedTime)
    db = tmp_path / "brain.db"
    with closing(sqlite3.connect(db)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("CREATE TABLE facts (value TEXT)")
        writer.execute("INSERT INTO facts VALUES ('first committed snapshot')")
        writer.commit()
        first = storage._create_embedding_backup(db)
        writer.execute("INSERT INTO facts VALUES ('second committed snapshot')")
        writer.commit()
        second = storage._create_embedding_backup(db)
        assert first != second
        with closing(sqlite3.connect(first)) as conn:
            assert conn.execute("SELECT value FROM facts").fetchall() == [
                ("first committed snapshot",)
            ]
        with closing(sqlite3.connect(second)) as conn:
            assert conn.execute(
                "SELECT value FROM facts ORDER BY rowid"
            ).fetchall() == [
                ("first committed snapshot",),
                ("second committed snapshot",),
            ]


def test_restore_probe_checks_only_the_expected_prior_graph(tmp_path: Path) -> None:
    from integration import storage_migration_scenarios as probe

    root = tmp_path / "cashew-managed-restore-probe"
    home, user = root / "profile", root / "user"
    user.mkdir(parents=True)
    graph = home / probe.GRAPH
    graph.parent.mkdir(parents=True)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(user),
        "HERMES_HOME": str(home),
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_DATASETS_OFFLINE": "1",
    }

    def verify(phase: str = "verify-restored") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-B",
                probe.__file__,
                "--phase",
                phase,
                "--profile",
                str(home),
            ],
            env=env,
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )

    (home / "cashew" / "brain.db").touch()
    missing = verify()
    assert missing.returncode != 0
    assert "missing fixture database" in missing.stderr
    assert not graph.exists()
    ensure_schema(str(graph))
    with probe._graph(graph) as conn:
        conn.execute("DROP TABLE IF EXISTS vec_embeddings")
        conn.execute(
            "CREATE VIRTUAL TABLE vec_embeddings USING vec0("
            "node_id TEXT PRIMARY KEY, embedding float[384] distance_metric=cosine)"
        )
        conn.executemany(
            "INSERT INTO thought_nodes (id, content, node_type, domain, timestamp) "
            "VALUES (?, ?, 'fact', 'migration', '2026-12-24T00:00:00')",
            probe.NODES,
        )
        conn.execute(
            "INSERT INTO derivation_edges (parent_id, child_id, weight, reasoning) "
            "VALUES (?, ?, ?, ?)",
            probe.EDGE,
        )
        rows = [
            (node, probe.vector(probe.ORIGINAL, text)) for node, text in probe.NODES
        ]
        conn.executemany(
            "INSERT INTO embeddings (node_id, vector, model, updated_at) "
            "VALUES (?, ?, ?, '2026-12-24')",
            [(node, blob, probe.ORIGINAL) for node, blob in rows],
        )
        conn.executemany(
            "INSERT INTO vec_embeddings (node_id, embedding) VALUES (?, ?)", rows
        )
    before = graph.read_bytes()
    restored = verify()
    assert restored.returncode == 0, restored.stderr
    marker = "storage scenario passed: restored prior managed graph"
    assert restored.stdout.splitlines().count(marker) == 1
    prefix = "MANAGED_STORAGE_RECEIPT "
    assert [
        json.loads(line.removeprefix(prefix))
        for line in restored.stdout.splitlines()
        if line.startswith(prefix)
    ] == [
        {
            "schema_version": 1,
            "phase": "verify-restored",
            "case": "restored prior managed graph",
            "graph": "cashew/storage-migration/brain.db",
        }
    ]
    assert graph.read_bytes() == before

    sibling = root / "sibling" / probe.GRAPH
    sibling.parent.mkdir(parents=True)
    shutil.copyfile(graph, sibling)
    saved = graph.parent.with_name("saved")
    graph.parent.rename(saved)
    graph.parent.symlink_to(sibling.parent, target_is_directory=True)
    for phase in ("verify-restored", "seed", "verify"):
        aliased = verify(phase)
        assert aliased.returncode != 0
        assert "unsafe fixture path" in aliased.stderr
        assert prefix not in aliased.stdout
        assert sibling.read_bytes() == before
        assert list(sibling.parent.iterdir()) == [sibling]
    other = root / "new" / probe.GRAPH
    with pytest.raises(ValueError, match="unsafe fixture path"):
        probe._copy_database(graph, other)
    assert not other.parent.exists()
    with pytest.raises(ValueError, match="unsafe fixture path"):
        probe._copy_database(saved / graph.name, graph)
    assert sibling.read_bytes() == before
    graph.parent.unlink()
    saved.rename(graph.parent)

    for path in (
        graph,
        graph.with_name(f"{graph.name}-wal"),
        home / probe.CACHE,
    ):
        saved_file = path.with_name(f"{path.name}.saved")
        if path.exists():
            path.rename(saved_file)
        os.link(sibling, path)
        aliased = verify()
        assert aliased.returncode != 0
        assert "unsafe fixture path" in aliased.stderr
        assert prefix not in aliased.stdout
        assert sibling.read_bytes() == before
        path.unlink()
        if saved_file.exists():
            saved_file.rename(path)

    with probe._graph(graph) as conn:
        conn.execute("UPDATE embeddings SET model = ?", (probe.SAME_DIM,))
    wrong = verify()
    assert wrong.returncode != 0
    assert marker not in wrong.stdout
    assert prefix not in wrong.stdout
