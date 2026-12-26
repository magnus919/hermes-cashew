"""Fingerprint a synthetic migration graph through the managed sqlite-vec runtime."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import stat
import sys
from contextlib import closing
from pathlib import Path

import sqlite_vec

TABLES = ("thought_nodes", "derivation_edges", "embeddings", "vec_embeddings")
METADATA = "hermes_provider_meta"


def _encode(value: bytes) -> dict[str, str]:
    if not isinstance(value, bytes):
        raise TypeError("unexpected SQLite value")
    return {"blob": value.hex()}


def graph_fingerprint(path: Path) -> str:
    entry = path.lstat()
    if (
        path.resolve(strict=True) != path
        or not stat.S_ISREG(entry.st_mode)
        or entry.st_nlink != 1
    ):
        raise ValueError("non-private custom migration graph snapshot")
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.enable_load_extension(True)
        try:
            sqlite_vec.load(conn)
        finally:
            conn.enable_load_extension(False)
        conn.execute("BEGIN")
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("custom migration graph failed SQLite integrity check")

        schema = dict(
            conn.execute("SELECT name, sql FROM sqlite_schema WHERE type = 'table'")
        )
        if not all(name in schema for name in TABLES):
            raise ValueError("custom migration graph is missing its required tables")
        if not re.search(r"\busing\s+vec0\s*\(", schema["vec_embeddings"], re.I):
            raise ValueError("custom migration graph has no native vec0 table")

        digest = hashlib.sha256()
        for name in (*TABLES, METADATA):
            if name not in schema:
                continue  # The prior installed revision may not have provider metadata.
            rows = sorted(
                json.dumps(row, default=_encode, separators=(",", ":"))
                for row in conn.execute(f"SELECT * FROM {name}")
            )
            if name in TABLES and not rows:
                raise ValueError(f"custom migration graph has no rows in {name}")
            digest.update(
                json.dumps([name, schema[name], rows], separators=(",", ":")).encode()
            )
    return digest.hexdigest()


if __name__ == "__main__":
    print(graph_fingerprint(Path(sys.argv[1])))
