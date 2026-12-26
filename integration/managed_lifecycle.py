"""Process-isolated lifecycle checks for a CLI-managed Cashew profile."""

from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import inspect
import json
import logging
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

OLD = "marzipan observatory"
NEW = "saffron telescope"
ORPHAN = "cashew-managed-orphan"
SESSION = "managed-lifecycle"


def query(db: Path, sql: str, *params: str) -> list[tuple]:
    with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as conn:
        return conn.execute(sql, params).fetchall()


def check_sqlite(db: Path) -> None:
    import sqlite_vec

    with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as conn:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def add_node(db: Path, key: str, text: str) -> None:
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO thought_nodes (id, content, node_type, domain, timestamp) "
            "VALUES (?, ?, 'fact', 'integration', datetime('now'))",
            (key, text),
        )


def cron(job: dict, *, inactive: bool = False) -> dict:
    from cron.scheduler import run_job

    start = time.monotonic()
    ok, doc, response, error = run_job(job)
    assert ok and error is None, (doc, error)
    payload = json.loads(response)
    assert isinstance(payload, dict), response
    if inactive:
        assert payload == {}, payload
    else:
        assert payload.get("status") in {"completed", "partial"}, payload
        assert payload.get("orphans_embedded", 0) >= 1, payload
        assert payload.get("dream_generation") == "skipped", payload
    print(f"CRON seconds={time.monotonic() - start:.3f} result={json.dumps(payload)}")
    return payload


def dependencies(code: Path) -> None:
    declarations = importlib.import_module("pm.plugin_declarations")
    requirements = declarations.read_python_declaration(code).install_requirements
    installed = {
        name: distribution_version(name)
        for name in (
            "cashew-brain",
            "numpy",
            "scikit-learn",
            "sentence-transformers",
            "sqlite-vec",
            "PyYAML",
        )
    }
    manifest = code / "plugins/memory/cashew/_vendor/provenance.json"
    engine = (
        json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else None
    )
    print(
        "RUNTIME",
        json.dumps(
            {
                "python": sys.version.split()[0],
                "sqlite": sqlite3.sqlite_version,
                "requirements": requirements,
                "installed": installed,
                "engine": {
                    key: engine[key] for key in ("commit", "archive_sha256", "tree")
                }
                if engine
                else None,
            },
            sort_keys=True,
        ),
    )


def distribution_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "phase", choices=("seed", "upgrade", "restart", "inactive", "restored")
    )
    phase = parser.parse_args().phase
    home = Path(os.environ["HERMES_HOME"]).resolve()
    code = home / "plugins" / "cashew"
    from agent.memory_manager import MemoryManager
    from cron.jobs import list_jobs
    from hermes_cli.config import load_config

    from plugins.memory import load_memory_provider

    dependencies(code)

    def owned() -> dict:
        jobs = [
            row
            for row in list_jobs(include_disabled=True)
            if row.get("name") == "cashew-sleep-cycle"
        ]
        assert len(jobs) == 1, jobs
        job = jobs[0]
        assert job["no_agent"] and job["enabled"], job
        return job

    active = load_config()["memory"]["provider"]
    if phase == "inactive":
        assert not active, active
        db = home / "cashew" / "brain.db"
        marker = ORPHAN + "-inactive"
        before = query(db, "SELECT COUNT(*) FROM embeddings")
        assert query(db, "SELECT id FROM thought_nodes WHERE id = ?", marker)
        assert not query(db, "SELECT node_id FROM embeddings WHERE node_id = ?", marker)
        job = owned()
        cron(job, inactive=True)
        assert query(db, "SELECT COUNT(*) FROM embeddings") == before
        assert not query(db, "SELECT node_id FROM embeddings WHERE node_id = ?", marker)
    else:
        assert active == "cashew", active
        provider = load_memory_provider(active, register_skills=False)
        assert provider is not None
        origin = Path(inspect.getfile(type(provider))).resolve()
        assert origin.is_relative_to(code), origin
        if phase == "seed":
            provider.save_config(
                {
                    "embedding_model": "all-MiniLM-L6-v2",
                    "embedding_device": "cpu",
                    "llm_aux_role": None,
                    "sleep_cycles": True,
                    "sleep_schedule": "every 17h",
                    "think_cycles": False,
                    "auto_extraction": True,
                },
                str(home),
            )
        manager = MemoryManager(external_prefetch_timeout=3.0)
        manager.add_provider(provider)
        try:
            manager.initialize_all(
                SESSION,
                hermes_home=str(home),
                platform="integration",
                agent_context="primary",
            )
            assert manager.get_provider("cashew") is provider
            assert provider.is_available()
            health = getattr(provider, "health_status", lambda: {})()
            assert provider._db_path is not None, health
            db = Path(provider._db_path).resolve()
            assert db.is_relative_to(home) and db.is_file(), db
            check_sqlite(db)
            if phase == "seed":
                add_node(
                    db, "cashew-managed-baseline", f"I visit the {OLD} on Sundays."
                )
            recall = manager.prefetch_all(OLD, session_id=SESSION)
            assert OLD in recall.lower(), recall
            assert {"cashew_extract", "cashew_query"} <= manager.get_all_tool_names()
            if phase in {"upgrade", "restart"}:
                payload = json.loads(
                    manager.handle_tool_call(
                        "cashew_query", {"query": OLD}, session_id=SESSION
                    )
                )
                assert (
                    payload.get("ok") is True and OLD in payload["context"].lower()
                ), payload
            if phase == "upgrade":
                manager.on_session_switch(
                    "managed-new-session", parent_session_id=SESSION, reset=True
                )
                assert isinstance(
                    manager.on_pre_compress(
                        [
                            {"role": "user", "content": "managed lifecycle checkpoint"},
                        ]
                    ),
                    str,
                )
                started = time.perf_counter()
                manager.sync_all(
                    f"I prefer using the {NEW} for stargazing.",
                    f"I will remember your preference for the {NEW}.",
                    session_id="managed-new-session",
                )
                elapsed = time.perf_counter() - started
                assert elapsed < 0.010, elapsed
                assert manager.flush_pending(timeout=10.0)
                print(f"SYNC_HANDOFF_MS {elapsed * 1000:.3f}")
            elif phase == "restart":
                assert NEW in manager.prefetch_all(NEW, session_id=SESSION).lower()
            elif phase == "restored":
                assert not query(
                    db,
                    "SELECT id FROM thought_nodes WHERE lower(content) LIKE ?",
                    f"%{NEW}%",
                )
            job = owned()
        finally:
            manager.shutdown_all()

        if phase == "restart":
            add_node(db, ORPHAN, "Cinnabar constellation maintenance marker.")
            assert not query(
                db, "SELECT node_id FROM embeddings WHERE node_id = ?", ORPHAN
            )
            cron(job)
            assert query(
                db, "SELECT LENGTH(vector) FROM embeddings WHERE node_id = ?", ORPHAN
            ) == [
                (384 * 4,),
            ]
            add_node(db, ORPHAN + "-inactive", "Inactive profile control marker.")
        assert owned()["id"] == job["id"], job
    print(
        json.dumps(
            {
                "job": job["id"],
                "schedule": job["schedule"],
                "db": str(db),
                "phase": phase,
            }
        )
    )


if __name__ == "__main__":
    main()
