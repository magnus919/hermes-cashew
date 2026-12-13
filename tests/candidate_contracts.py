"""Shared offline scenarios for the pinned and prospective engines."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
import traceback
from contextlib import closing
from pathlib import Path
from typing import Any

import numpy as np

from plugins.memory import cashew
from plugins.memory.cashew import sleep_adapter
from plugins.memory.cashew._vendor.core import integrity
from plugins.memory.cashew._vendor.core.backup import create_backup
from plugins.memory.cashew._vendor.core.db import (
    NODE_COLUMNS,
    ensure_schema,
    schema_version,
)
from plugins.memory.cashew.config import resolve_db_path

MODEL = "thenlper/gte-large"
DIMENSION = 1024


class _EmbeddingClient:
    dimension = DIMENSION

    def encode(self, texts: list[str]) -> np.ndarray:
        return np.zeros((len(texts), DIMENSION), dtype=np.float32)


def _brain(tmp_path: Path) -> Path:
    db_path = tmp_path / "brain.db"
    ensure_schema(str(db_path))
    with sqlite3.connect(db_path) as conn:
        for index, node_id in enumerate(("left", "right", "third")):
            conn.execute(
                "INSERT INTO thought_nodes "
                "(id, content, node_type, domain, timestamp, source_file, permanent) "
                "VALUES (?, ?, 'observation', 'test', '2026-09-12T00:00:00Z', ?, ?)",
                (
                    node_id,
                    f"memory {node_id}",
                    f"source-{index}",
                    1 if index == 0 else 0,
                ),
            )
            vector = np.zeros(DIMENSION, dtype=np.float32)
            if index == 0:
                vector[0] = 1.0
            else:
                vector[0] = 0.92
                vector[index] = np.sqrt(1.0 - 0.92**2)
            conn.execute(
                "INSERT INTO embeddings (node_id, vector, model, updated_at) "
                "VALUES (?, ?, ?, '2026-09-12T00:00:00Z')",
                (node_id, vector.tobytes(), MODEL),
            )
    return db_path


def _snapshot(db_path: Path) -> dict[str, Any]:
    sqlite_vec = __import__("sqlite_vec")
    with sqlite3.connect(db_path) as conn:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        return {
            "nodes": conn.execute(
                "SELECT id, content, node_type, domain, timestamp, access_count, "
                "last_accessed, source_file, decayed, metadata, permanent, tags "
                "FROM thought_nodes ORDER BY id"
            ).fetchall(),
            "meta": conn.execute(
                "SELECT key, value FROM hermes_provider_meta ORDER BY key"
            ).fetchall(),
            "embeddings": conn.execute(
                "SELECT node_id, vector, model, updated_at FROM embeddings ORDER BY node_id"
            ).fetchall(),
            "vec": conn.execute(
                "SELECT node_id, embedding FROM vec_embeddings ORDER BY node_id"
            ).fetchall(),
        }


def _adapter_preserves_profile_backup_and_before_after_identity(
    tmp_path: Path,
) -> None:
    db_path = resolve_db_path(tmp_path, "cashew/brain.db")
    db_path.parent.mkdir(parents=True)
    ensure_schema(str(db_path))
    sqlite_vec = __import__("sqlite_vec")
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS hermes_provider_meta "
            "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        conn.executemany(
            "INSERT OR REPLACE INTO hermes_provider_meta (key, value) VALUES (?, ?)",
            [
                ("embedding_model", MODEL),
                ("embedding_dim", str(DIMENSION)),
                ("vec_dim", str(DIMENSION)),
                ("maintenance_epoch", "1"),
            ],
        )
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.execute(
            "CREATE VIRTUAL TABLE vec_embeddings USING vec0("
            f"node_id TEXT PRIMARY KEY, embedding float[{DIMENSION}] distance_metric=cosine)"
        )
        for index, node_id in enumerate(("left", "right", "third", "z-fourth")):
            vector = np.zeros(DIMENSION, dtype=np.float32)
            if index == 0:
                vector[0] = 1.0
            elif index < 3:
                vector[0] = 0.92
                vector[index] = np.sqrt(1.0 - 0.92**2)
            else:
                vector[index] = 1.0
            conn.execute(
                "INSERT INTO thought_nodes "
                "(id, content, node_type, domain, timestamp, source_file, permanent) "
                "VALUES (?, ?, 'observation', 'test', '2026-09-12T00:00:00Z', ?, ?)",
                (
                    node_id,
                    f"memory {node_id}",
                    f"source-{index}",
                    1 if index in {0, 3} else 0,
                ),
            )
            blob = vector.tobytes()
            conn.execute(
                "INSERT INTO embeddings (node_id, vector, model, updated_at) "
                "VALUES (?, ?, ?, '2026-09-12T00:00:00Z')",
                (node_id, blob, MODEL),
            )
            conn.execute(
                "INSERT INTO vec_embeddings (node_id, embedding) VALUES (?, ?)",
                (node_id, blob),
            )
    # Cashew, via core.backup.create_backup, owns this pre-change backup.
    backup_path = Path(create_backup(str(db_path), str(db_path.parent / "backups")))
    before = _snapshot(db_path)
    assert db_path == tmp_path / "cashew" / "brain.db"
    assert dict(before["meta"])["embedding_model"] == MODEL
    backup_hash = hashlib.sha256(backup_path.read_bytes()).hexdigest()

    result = sleep_adapter.run_sleep_cycle(
        str(db_path),
        limit=3,
        max_edges=1,
        model_fn=None,
        embedding_model=MODEL,
        embedding_device="cpu",
        embedding_client=_EmbeddingClient(),
    )

    assert result["status"] in {"completed", "partial", "unavailable"}
    assert result["dream_generation"] == "skipped"
    assert result["nodes_selected"] == 3
    assert result["nodes_with_embeddings"] == 3
    assert result["total_nodes"] == 4
    assert result["cross_link_directed_rows"] == result["cross_links_created"] * 2
    after = _snapshot(db_path)
    before_nodes = {row[0]: row for row in before["nodes"]}
    after_nodes = {row[0]: row for row in after["nodes"]}
    assert set(after_nodes) == set(before_nodes)
    for node_id, before_row in before_nodes.items():
        after_row = after_nodes[node_id]
        # Upstream may promote top-sqrt(N) nodes to core_memory (which also sets
        # permanent=1). Every other persisted node field remains invariant.
        assert after_row[0:2] == before_row[0:2]
        assert after_row[3:10] == before_row[3:10]
        assert after_row[11:] == before_row[11:]
        if after_row[2] == "core_memory":
            assert after_row[10] == 1
        else:
            assert after_row[2] == before_row[2]
            assert after_row[10] == before_row[10]
    assert after["meta"] == before["meta"]
    assert after["embeddings"] == before["embeddings"]
    assert after["vec"] == before["vec"]
    assert hashlib.sha256(backup_path.read_bytes()).hexdigest() == backup_hash
    assert backup_path.parent == db_path.parent / "backups"
    with sqlite3.connect(db_path) as conn:
        audit_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(decay_audit)")
        }
        assert {"node_id", "decay_reason", "decay_timestamp"} <= audit_columns


def _configured_model_fn_runs_for_real_cross_source_pair(tmp_path: Path) -> None:
    db_path = _brain(tmp_path)
    calls: list[str] = []

    def model_fn(prompt: str) -> str:
        calls.append(prompt)
        return "A shared invariant connects these two memories."

    result = sleep_adapter.run_sleep_cycle(
        str(db_path),
        limit=3,
        max_edges=2,
        model_fn=model_fn,
        embedding_model=MODEL,
        embedding_client=_EmbeddingClient(),
    )

    assert result["dream_generation"] == "ran"
    assert calls and "SNIPPET A" in calls[0]
    with sqlite3.connect(db_path) as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM thought_nodes WHERE node_type = 'dream'"
            ).fetchone()[0]
            == 1
        )


def _cross_link_cap_reports_truthful_persisted_directed_rows(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "cap.db"
    ensure_schema(str(db_path))
    with sqlite3.connect(db_path) as conn:
        vectors = [
            ("a", 0, None),
            ("b", 0, 1),
            ("c", 2, None),
            ("d", 2, 3),
            ("e", 4, None),
            ("f", 4, 5),
        ]
        for index, (node_id, axis, extra) in enumerate(vectors):
            vector = np.zeros(DIMENSION, dtype=np.float32)
            vector[axis] = 1.0 if extra is None else 0.92
            if extra is not None:
                vector[extra] = np.sqrt(1.0 - 0.92**2)
            conn.execute(
                "INSERT INTO thought_nodes "
                "(id, content, node_type, domain, timestamp, source_file) "
                "VALUES (?, ?, 'observation', 'test', '2026-09-12T00:00:00Z', ?)",
                (node_id, f"cap memory {node_id}", f"cap-source-{index}"),
            )
            conn.execute(
                "INSERT INTO embeddings (node_id, vector, model, updated_at) "
                "VALUES (?, ?, ?, '2026-09-12T00:00:00Z')",
                (node_id, vector.tobytes(), MODEL),
            )

    result = sleep_adapter.run_sleep_cycle(
        str(db_path),
        limit=4,
        max_edges=1,
        model_fn=None,
        embedding_model=MODEL,
        embedding_client=_EmbeddingClient(),
    )

    assert result["status"] == "completed"
    assert result["nodes_selected"] == 4
    assert result["nodes_with_embeddings"] == 4
    assert result["total_nodes"] == 6
    assert result["cross_link_candidates"] == 2
    assert result["cross_link_capped"] is True
    assert result["cross_links_created"] == 1
    assert result["cross_link_directed_rows"] == 2
    with sqlite3.connect(db_path) as conn:
        edges = conn.execute(
            "SELECT parent_id, child_id FROM derivation_edges WHERE reasoning LIKE 'cross%'"
        ).fetchall()
    assert len(edges) == result["cross_link_directed_rows"] == 2
    assert {node for pair in edges for node in pair} <= {"a", "b", "c", "d"}


def _gc_audit_and_permanence_are_preserved_at_upstream_boundary(
    tmp_path: Path,
) -> None:
    db_path = _brain(tmp_path)
    with sqlite3.connect(db_path) as conn:
        for index in range(55):
            vector = np.zeros(DIMENSION, dtype=np.float32)
            vector[10 + index] = 1.0
            conn.execute(
                "INSERT INTO thought_nodes "
                "(id, content, node_type, domain, timestamp, source_file, permanent) "
                "VALUES (?, 'old', 'observation', 'test', '2020-01-01', ?, ?)",
                (f"stale-{index}", f"stale-{index}", 1 if index == 0 else 0),
            )
            conn.execute(
                "INSERT INTO embeddings (node_id, vector, model, updated_at) "
                "VALUES (?, ?, ?, '2020-01-01')",
                (f"stale-{index}", vector.tobytes(), MODEL),
            )

    result = sleep_adapter.run_sleep_cycle(
        str(db_path),
        limit=60,
        model_fn=None,
        embedding_model=MODEL,
        embedding_client=_EmbeddingClient(),
    )

    assert result["nodes_gc_decayed"] == 50
    with sqlite3.connect(db_path) as conn:
        assert (
            conn.execute(
                "SELECT decayed FROM thought_nodes WHERE id = 'stale-0'"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM thought_nodes "
                "WHERE id LIKE 'stale-%' AND decayed = 1"
            ).fetchone()[0]
            == 50
        )
        assert conn.execute("SELECT COUNT(*) FROM decay_audit").fetchone()[0] == 50


def _real_vec_rows_survive_upstream_cycle_and_malformed_row_is_ignored(
    tmp_path: Path,
) -> None:
    sqlite_vec = __import__("sqlite_vec")
    db_path = _brain(tmp_path)
    vector = np.zeros(DIMENSION, dtype=np.float32)
    vector[0] = 1.0
    with sqlite3.connect(db_path) as conn:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.execute(
            "CREATE VIRTUAL TABLE vec_embeddings USING vec0("
            f"node_id TEXT PRIMARY KEY, embedding float[{DIMENSION}] distance_metric=cosine)"
        )
        conn.execute(
            "INSERT INTO vec_embeddings (node_id, embedding) VALUES (?, ?)",
            ("left", vector.tobytes()),
        )
        conn.execute(
            "INSERT INTO thought_nodes "
            "(id, content, node_type, domain, timestamp, source_file) "
            "VALUES ('malformed', 'active malformed blob', 'observation', 'test', "
            "'2026-09-12T00:00:00Z', 'malformed')"
        )
        conn.execute(
            "INSERT INTO embeddings (node_id, vector, model, updated_at) "
            "VALUES ('malformed', ?, ?, '2026-09-12T00:00:00Z')",
            (b"bad", MODEL),
        )
        for node_id, blob in (
            ("nan-node", np.full(DIMENSION, np.nan, dtype=np.float32).tobytes()),
            ("wrong-dimension", np.ones(2, dtype=np.float32).tobytes()),
            ("zero-node", np.zeros(DIMENSION, dtype=np.float32).tobytes()),
        ):
            conn.execute(
                "INSERT INTO thought_nodes "
                "(id, content, node_type, domain, timestamp, source_file) "
                "VALUES (?, ?, 'observation', 'test', '2026-09-12T00:00:00Z', ?)",
                (node_id, f"active malformed {node_id}", node_id),
            )
            conn.execute(
                "INSERT INTO embeddings (node_id, vector, model, updated_at) "
                "VALUES (?, ?, ?, '2026-09-12T00:00:00Z')",
                (node_id, blob, MODEL),
            )
    result = sleep_adapter.run_sleep_cycle(
        str(db_path),
        limit=10,
        model_fn=None,
        embedding_model=MODEL,
        embedding_client=_EmbeddingClient(),
    )
    assert result["status"] in {"completed", "partial", "unavailable"}
    with sqlite3.connect(db_path) as conn:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        assert {
            row[0] for row in conn.execute("SELECT node_id FROM vec_embeddings")
        } == {"left", "right", "third"}
        assert {
            row[0]
            for row in conn.execute(
                "SELECT node_id FROM embeddings WHERE node_id IN "
                "('left', 'right', 'third')"
            )
        } == {"left", "right", "third"}
        assert (
            conn.execute(
                "SELECT vector FROM embeddings WHERE node_id = 'malformed'"
            ).fetchone()[0]
            == b"bad"
        )
        assert (
            conn.execute(
                "SELECT vector FROM embeddings WHERE node_id = 'nan-node'"
            ).fetchone()[0]
            == np.full(DIMENSION, np.nan, dtype=np.float32).tobytes()
        )
        assert (
            conn.execute(
                "SELECT length(vector) FROM embeddings WHERE node_id = 'wrong-dimension'"
            ).fetchone()[0]
            == 8
        )


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def _current_schema_check_does_not_wait_for_held_writer(tmp_path: Path) -> None:
    db_path = tmp_path / "brain.db"
    ensure_schema(str(db_path))

    with closing(sqlite3.connect(db_path)) as setup:
        assert setup.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"

    writer = sqlite3.connect(db_path, timeout=0)
    writer.execute("BEGIN IMMEDIATE")
    try:
        started = time.perf_counter()
        ensure_schema(str(db_path))
        elapsed = time.perf_counter() - started
    finally:
        writer.rollback()
        writer.close()

    assert elapsed < 0.5, f"current schema check waited {elapsed:.3f}s for a writer"


def _selected_upstream_creates_current_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "fresh.db"
    ensure_schema(str(db_path))

    with closing(sqlite3.connect(db_path)) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {"thought_nodes", "derivation_edges", "embeddings", "hotspots"} <= (
            tables
        )
        assert set(NODE_COLUMNS) <= _columns(conn, "thought_nodes")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == schema_version()


def _selected_upstream_migrates_legacy_schema_without_data_loss(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "CREATE TABLE thought_nodes ("
            "id TEXT PRIMARY KEY, content TEXT NOT NULL, node_type TEXT NOT NULL, "
            "timestamp TEXT, confidence REAL)"
        )
        conn.execute(
            "INSERT INTO thought_nodes VALUES (?, ?, ?, ?, ?)",
            ("legacy-1", "preserve me", "seed", "2024-01-01T00:00:00Z", 0.9),
        )
        conn.commit()

    ensure_schema(str(db_path))

    with closing(sqlite3.connect(db_path)) as conn:
        assert set(NODE_COLUMNS) <= _columns(conn, "thought_nodes")
        assert "confidence" not in _columns(conn, "thought_nodes")
        assert conn.execute(
            "SELECT id, content, node_type, timestamp, permanent "
            "FROM thought_nodes WHERE id='legacy-1'"
        ).fetchone() == (
            "legacy-1",
            "preserve me",
            "seed",
            "2024-01-01T00:00:00Z",
            1,
        )
        assert conn.execute("PRAGMA user_version").fetchone()[0] == schema_version()


def _past_first_batch(tmp_path: Path) -> None:
    db = tmp_path / "pending.db"
    ensure_schema(str(db))
    with sqlite3.connect(db) as conn:
        conn.executemany(
            "INSERT INTO thought_nodes (id, content, node_type, timestamp) "
            "VALUES (?, ?, 'observation', '2026-09-12T00:00:00Z')",
            [(str(i), str(i)) for i in range(6)],
        )

    batches = []

    class Client(_EmbeddingClient):
        def encode(self, texts: list[str]) -> np.ndarray:
            batches.append(texts)
            return np.eye(DIMENSION, dtype=np.float32)[list(map(int, texts))]

    result = sleep_adapter.run_sleep_cycle(
        str(db),
        limit=4,
        orphan_limit=5,
        orphan_batch_size=2,
        embedding_client=Client(),
        embedding_model=MODEL,
    )
    assert result["nodes_selected"] == 4
    assert result["nodes_with_embeddings"] == 4
    assert result["total_nodes"] == 6
    assert [len(batch) for batch in batches] == [2, 2, 1], batches
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute("SELECT node_id, vector FROM embeddings").fetchall()
        assert len(rows) == 5
        for node_id, vector in rows:
            assert np.frombuffer(vector, dtype=np.float32)[int(node_id)] == 1


def _journal_policy(tmp_path: Path) -> None:
    db = _brain(tmp_path)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
    result = sleep_adapter.run_sleep_cycle(str(db), embedding_client=_EmbeddingClient())
    assert result["status"] in {"completed", "partial"}
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone() == ("delete",)


def _orphan(tmp_path: Path) -> Path:
    db = tmp_path / "repair.db"
    ensure_schema(str(db))
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO embeddings (node_id, vector, model, updated_at) "
            "VALUES ('missing', ?, ?, '2026-09-12')",
            (bytes(4), MODEL),
        )
    return db


def _inspect(tmp_path: Path) -> None:
    with closing(sqlite3.connect(_orphan(tmp_path))) as conn:
        conn.execute("BEGIN IMMEDIATE")
        report = integrity.inspect_integrity(conn)
        assert report["transaction_owner"] == "caller"
        assert report["counts"]["orphan_embeddings"] == 1
        assert report["mutated"] is False
        assert conn.in_transaction and conn.total_changes == 0
        conn.rollback()


def _repair(tmp_path: Path) -> None:
    db = _orphan(tmp_path)
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        report = integrity.repair_integrity(
            conn,
            actions=["remove_orphan_embeddings"],
            require_vec_parity=False,
        )
        assert report["transaction_owner"] == "caller"
        assert conn.in_transaction
        assert conn.execute("SELECT node_id FROM embeddings").fetchall() == []
        conn.rollback()
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT node_id FROM embeddings").fetchall() == [
            ("missing",)
        ]


def run_promotion_contracts(
    root: Path, only: str | None = None
) -> dict[str, dict[str, str]]:
    scenarios = {
        "schema_startup_held_writer": (
            _current_schema_check_does_not_wait_for_held_writer,
        ),
        "migration_fresh": (_selected_upstream_creates_current_schema,),
        "migration_legacy": (
            _selected_upstream_migrates_legacy_schema_without_data_loss,
        ),
        "bounded_sleep": (_cross_link_cap_reports_truthful_persisted_directed_rows,),
        "sleep_past_first_batch": (_past_first_batch,),
        "sleep_durable_results": (
            _adapter_preserves_profile_backup_and_before_after_identity,
            _configured_model_fn_runs_for_real_cross_source_pair,
            _gc_audit_and_permanence_are_preserved_at_upstream_boundary,
            _real_vec_rows_survive_upstream_cycle_and_malformed_row_is_ignored,
        ),
        "sleep_journal_policy": (_journal_policy,),
        "integrity_caller_connection": (_inspect,),
        "repair_caller_rollback": (_repair,),
    }
    results = {}
    for key, checks in scenarios.items():
        if only and key != only:
            continue
        try:
            for check in checks:
                directory = root / check.__name__
                directory.mkdir()
                check(directory)
        except Exception:
            results[key] = {"status": "fail", "reason": traceback.format_exc()}
        else:
            results[key] = {"status": "pass", "reason": "all assertions passed"}
    return results


if __name__ == "__main__":
    assert Path(cashew.__file__).resolve().is_relative_to(Path.cwd())
    results = run_promotion_contracts(Path(os.environ["HERMES_HOME"]))
    Path("results.json").write_text(json.dumps(results))
