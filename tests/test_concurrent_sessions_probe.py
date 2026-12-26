from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
import sqlite_vec

from integration.check_concurrent_sessions import MARKERS, MODELS, _verify_graphs


@pytest.mark.parametrize("state", ["seed-only", "missing-vec", "mismatched", "valid"])
def test_concurrency_probe_verifies_marker_vector_parity(
    tmp_path: Path,
    state: str,
) -> None:
    profiles = ("a", "a", "b")
    for profile, (model, dim) in MODELS.items():
        db = tmp_path / profile / "cashew" / "brain.db"
        db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db)) as conn:
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)
            conn.executescript(
                """
                CREATE TABLE thought_nodes (id TEXT PRIMARY KEY, content TEXT);
                CREATE TABLE embeddings (node_id TEXT PRIMARY KEY, vector BLOB, model TEXT);
                """
            )
            conn.execute(
                f"CREATE VIRTUAL TABLE vec_embeddings USING vec0("
                f"node_id TEXT PRIMARY KEY, embedding float[{dim}])"
            )
            conn.execute("INSERT INTO thought_nodes VALUES ('seed', 'Unrelated seed')")
            conn.execute(
                "INSERT INTO embeddings VALUES ('seed', ?, ?)", (bytes(4 * dim), model)
            )
            conn.execute(
                "INSERT INTO vec_embeddings VALUES ('seed', ?)", (bytes(4 * dim),)
            )
            for i, (marker, owner) in enumerate(zip(MARKERS, profiles)):
                if profile == owner:
                    conn.execute(
                        "INSERT INTO thought_nodes VALUES (?, ?)", (f"n{i}", marker)
                    )
                    if state != "seed-only":
                        conn.execute(
                            "INSERT INTO embeddings VALUES (?, ?, ?)",
                            (f"n{i}", bytes(4 * dim), model),
                        )
                    if state in {"valid", "mismatched"}:
                        vector = (
                            bytes(4 * dim)
                            if state == "valid"
                            else bytes([1]) * (4 * dim)
                        )
                        conn.execute(
                            "INSERT INTO vec_embeddings VALUES (?, ?)",
                            (f"n{i}", vector),
                        )
            conn.commit()

    markers = dict(zip(MARKERS, profiles, strict=True))
    if state == "valid":
        _verify_graphs(tmp_path, markers)
    else:
        with pytest.raises(AssertionError, match=MARKERS[0]):
            _verify_graphs(tmp_path, markers)
