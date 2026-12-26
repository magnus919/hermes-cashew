"""Check consolidation outcomes without touching an installed Hermes profile."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.util
import inspect
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable
from unittest.mock import patch

import numpy as np
import sqlite_vec

MODEL = "thenlper/gte-large"
DIM = 1024
OLD = "The workshop has 17 stools."
NEW = "The workshop now has 25 stools."
MERGED = "The workshop now has 25 stools, up from 17."
EARLY = "2024-01-01T00:00:00+00:00"
LATE = "2024-02-01T00:00:00+00:00"


def _vector(axis: int) -> bytes:
    vector = np.zeros(DIM, dtype=np.float32)
    vector[axis] = 1.0
    return vector.tobytes()


class Worker:
    dimension = DIM

    def __init__(self, failure: type[BaseException] | None = None) -> None:
        self.failure = failure
        self.requests: list[str] = []

    def encode(self, texts: list[str]) -> np.ndarray:
        self.requests.extend(texts)
        if self.failure:
            raise self.failure("synthetic worker interruption")
        return np.stack(
            [np.frombuffer(_vector(DIM - 1), dtype=np.float32)] * len(texts)
        )


def _connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.enable_load_extension(True)
    try:
        sqlite_vec.load(conn)
    finally:
        conn.enable_load_extension(False)
    return conn


def _new_brain(db: Any, audit: Any, path: Path) -> None:
    db.ensure_schema(str(path))
    with closing(_connect(path)) as conn, conn:
        audit.ensure_decay_audit_schema(conn)
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS vec_embeddings USING vec0("
            f"node_id TEXT PRIMARY KEY, embedding float[{DIM}] distance_metric=cosine)"
        )


def _node(
    conn: sqlite3.Connection,
    node_id: str,
    content: str,
    axis: int | None,
    *,
    kind: str = "fact",
    timestamp: str = EARLY,
    permanent: int = 0,
    accesses: int = 0,
) -> None:
    conn.execute(
        "INSERT INTO thought_nodes"
        "(id, content, node_type, timestamp, source_file, permanent, access_count) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (node_id, content, kind, timestamp, node_id, permanent, accesses),
    )
    if axis is not None:
        blob = _vector(axis)
        conn.execute(
            "INSERT INTO embeddings VALUES (?, ?, ?, ?)",
            (node_id, blob, MODEL, timestamp),
        )
        conn.execute("INSERT INTO vec_embeddings VALUES (?, ?)", (node_id, blob))


def _pair(
    path: Path,
    *,
    old_pin: int = 0,
    new_pin: int = 0,
    old_kind: str = "fact",
    old_accesses: int = 0,
) -> None:
    with closing(_connect(path)) as conn, conn:
        _node(
            conn, "old", OLD, 0, permanent=old_pin, kind=old_kind, accesses=old_accesses
        )
        _node(conn, "new", NEW, 0, permanent=new_pin, timestamp=LATE)
        _node(conn, "other", "The workshop moved downtown.", 2)


def _rows(path: Path, query: str) -> list[tuple[Any, ...]]:
    with closing(_connect(path)) as conn:
        return conn.execute(query).fetchall()


def _snapshot(path: Path, destination: Path) -> None:
    with closing(_connect(path)) as source, closing(_connect(destination)) as copy:
        source.backup(copy)
    assert _rows(destination, "PRAGMA integrity_check") == [("ok",)]


def _vector_state(path: Path, node_id: str) -> dict[str, str]:
    with closing(_connect(path)) as conn:
        states = {}
        for table, column in (
            ("embeddings", "vector"),
            ("vec_embeddings", "embedding"),
        ):
            row = conn.execute(
                f"SELECT {column} FROM {table} WHERE node_id = ?", (node_id,)
            ).fetchone()
            states[table] = (
                "missing"
                if row is None
                else "fresh"
                if row[0] == _vector(DIM - 1)
                else "original"
                if row[0] == _vector(0)
                else "unexpected"
            )
    return states


def _kept_fact_without_worker(
    outcome: dict[str, Any], live: list[tuple[Any, ...]], states: dict[str, str]
) -> bool:
    return (
        outcome.get("dedup_components") == 1
        and outcome.get("dedup_llm_merges") == 0
        and live == [("new", NEW)]
        and states == {"embeddings": "original", "vec_embeddings": "original"}
    )


def _check_graph(
    brain: Callable[[str], Path],
    cycle: Callable[..., dict[str, Any]],
    record: Callable[..., None],
    sleep: Any,
    decay_audit: Any,
) -> None:
    closure = brain("closure")
    expected_closed = "aaaaaaaaaaa1"
    with closing(_connect(closure)) as conn, conn:
        for axis, (node_id, label, pin) in enumerate(
            (
                (expected_closed, "Renew passport", 0),
                ("bbbbbbbbbbb2", "Gather evidence", 0),
                ("ccccccccccc3", "File taxes", 0),
                ("ddddddddddd4", "Fix roof", 0),
                ("eeeeeeeeeee5", "Ship release", 2),
            )
        ):
            _node(
                conn, node_id, f"TODO: {label}", axis, kind="commitment", permanent=pin
            )
        for axis, content in enumerate(
            (
                f"Completed: renewed passport ({expected_closed}). Still tracking bbbbbbbbbbb2.",
                "Completed: blocked on ccccccccccc3.",
                "Completed: may have fixed ddddddddddd4, needs verification.",
                "Completed: shipped eeeeeeeeeee5.",
            ),
            start=5,
        ):
            _node(conn, f"note-{axis}", content, axis)
        conn.execute(
            "INSERT INTO decay_audit(node_id, decay_reason, decay_timestamp) "
            "VALUES ('historical', 'gc_fitness', datetime('now', '-15 days'))"
        )
    backup = closure.with_name("before-closure.db")
    _snapshot(closure, backup)
    first = cycle(closure, Worker())
    second = cycle(closure, Worker())
    decayed = _rows(closure, "SELECT id FROM thought_nodes WHERE decayed=1 ORDER BY id")
    events = _rows(
        closure,
        "SELECT node_id FROM decay_audit WHERE decay_reason='completed_todo' ORDER BY node_id",
    )
    record(
        "completion_closure",
        decayed == events == [(expected_closed,)] and second.get("todos_closed") == 0,
        decayed=decayed,
        audit=events,
        first=first.get("todos_closed"),
        second=second.get("todos_closed"),
    )
    retained = _rows(
        closure, "SELECT node_id FROM decay_audit WHERE node_id='historical'"
    )
    with closing(_connect(closure)) as conn, conn:
        explicitly_deleted = decay_audit.gc_decay_audit(conn, retention_days=7)
    record(
        "audit_retention",
        retained == [("historical",)] and explicitly_deleted == 1,
        retained=bool(retained),
        explicitly_deleted=explicitly_deleted,
    )
    restored = closure.with_name("restored.db")
    _snapshot(backup, restored)
    record(
        "backup_restore",
        _rows(restored, "SELECT id FROM thought_nodes WHERE decayed=1") == []
        and _rows(restored, "SELECT node_id FROM decay_audit") == [("historical",)],
    )

    fitness = brain("fitness")
    with closing(_connect(fitness)) as conn, conn:
        for axis in range(8):
            _node(conn, f"n{axis}", f"Independent fixture {axis}", axis)
        _node(conn, "former", "Former core memory", 20, kind="core_memory", permanent=1)
        _node(
            conn,
            "manual",
            "Manually pinned core memory",
            21,
            kind="core_memory",
            permanent=2,
        )
        conn.executemany(
            "INSERT INTO derivation_edges(parent_id, child_id, weight, reasoning) VALUES (?, ?, 1, '')",
            [(f"n{i}", "n7") for i in range(7)],
        )
        metrics = sleep._compute_metrics(conn)
    cycle(fitness, Worker())
    core = dict(
        _rows(
            fitness,
            "SELECT id, permanent FROM thought_nodes WHERE id IN ('manual','former')",
        )
    )
    record(
        "directional_fitness",
        metrics["n7"]["fitness"] == 7 and metrics["n0"]["fitness"] == 1,
        incoming=metrics["n7"]["fitness"],
        outgoing=metrics["n0"]["fitness"],
    )
    record("core_demotion", core == {"former": 0, "manual": 2}, permanence=core)


def _check_merges(
    brain: Callable[[str], Path],
    cycle: Callable[..., dict[str, Any]],
    record: Callable[..., None],
) -> None:
    for label in (
        "fallback",
        "merge",
        "refusal",
        "empty",
        "failure",
        "dream",
        "keeper_pin",
        "two_pins",
        "worker_failure",
        "interruption",
    ):
        path = brain(label)
        _pair(
            path,
            old_pin=2 if label in ("keeper_pin", "two_pins") else 0,
            new_pin=2 if label == "two_pins" else 0,
            old_kind="dream" if label == "dream" else "fact",
            old_accesses=3 if label == "merge" else 0,
        )
        requests = []

        def model(prompt: str) -> str:
            requests.append(
                {"bytes": len(prompt.encode()), "merge": "NOTE 1" in prompt}
            )
            if label == "failure":
                raise TimeoutError("synthetic model failure")
            if label == "refusal":
                return "I cannot confidently reconcile these notes."
            return "" if label == "empty" else MERGED

        worker = Worker(
            KeyboardInterrupt
            if label == "interruption"
            else RuntimeError
            if label == "worker_failure"
            else None
        )
        started = time.perf_counter()
        try:
            outcome = cycle(
                path, worker, model_fn=None if label == "fallback" else model
            )
        except KeyboardInterrupt:
            outcome = {"status": "interrupted"}
        duration = time.perf_counter() - started
        live = _rows(
            path,
            "SELECT id, content, permanent FROM thought_nodes WHERE id IN ('old','new') AND decayed=0 ORDER BY id",
        )
        states = _vector_state(
            path, "old" if label in ("merge", "keeper_pin") else "new"
        )
        merge_calls = sum(int(request["merge"]) for request in requests)
        if label == "merge":
            passed = (
                len(live) == 1
                and live[0][:2] == ("old", MERGED)
                and set(states.values()) == {"fresh"}
                and merge_calls == 1
            )
        elif label in ("worker_failure", "interruption"):
            passed = (
                outcome.get("status") in {"partial", "failed", "interrupted"}
                and states["embeddings"] == states["vec_embeddings"] == "missing"
            )
        elif label == "keeper_pin":
            passed = live == [("old", OLD, 2)] and merge_calls == 0
        elif label == "two_pins":
            passed = live == [("new", NEW, 2), ("old", OLD, 2)] and merge_calls == 0
        else:
            passed = (
                len(live) == 1
                and live[0][:2] == ("new", NEW)
                and merge_calls == int(label in ("refusal", "empty", "failure"))
            )
        record(
            label,
            passed,
            live=live,
            embeddings=states,
            merge_calls=merge_calls,
            total_model_calls=len(requests),
            embedding_requests=len(worker.requests),
            elapsed_seconds=round(duration, 4),
            fixture_model_cost_usd=0,
            status=outcome.get("status"),
            error=outcome.get("error"),
        )


def _check_worker_boundaries(
    brain: Callable[[str], Path],
    cycle: Callable[..., dict[str, Any]],
    record: Callable[..., None],
    diagnose: Callable[..., None],
    sleep: Any,
    embedding_service: Any,
) -> None:
    no_worker = brain("no-worker")
    _pair(no_worker)
    with closing(_connect(no_worker)) as conn, conn:
        _node(conn, "orphan", "Synthetic orphan with no embedding", None)
    with patch.object(
        embedding_service,
        "LocalBackend",
        side_effect=RuntimeError("no local backend allowed"),
    ) as local:
        outcome = cycle(no_worker)
    record(
        "adapter_no_local_encoder",
        local.call_count == 0
        and outcome.get("status") in {"completed", "partial"}
        and _rows(no_worker, "SELECT node_id FROM embeddings WHERE node_id='orphan'")
        == [],
        local_constructor_calls=local.call_count,
        status=outcome.get("status"),
    )
    if "auto_embed" in inspect.signature(sleep.run_sleep_cycle).parameters:
        configured_model = brain("adapter-no-worker-configured-model")
        _pair(configured_model)
        calls = []
        with patch.object(
            embedding_service,
            "LocalBackend",
            side_effect=RuntimeError("no local backend allowed"),
        ) as local:
            configured_outcome = cycle(
                configured_model, model_fn=lambda prompt: calls.append(prompt) or MERGED
            )
        configured_live = _live_pair(configured_model)
        configured_states = _vector_state(configured_model, "new")
        record(
            "adapter_no_worker_configured_model",
            local.call_count == 0
            and not calls
            and _kept_fact_without_worker(
                configured_outcome, configured_live, configured_states
            ),
            local_constructor_calls=local.call_count,
            model_calls=len(calls),
            components=configured_outcome.get("dedup_components"),
            merges=configured_outcome.get("dedup_llm_merges"),
            live=configured_live,
            embeddings=configured_states,
        )
        safe = brain("no-worker-no-model")
        _pair(safe)
        with patch.object(
            embedding_service,
            "LocalBackend",
            side_effect=RuntimeError("no local backend allowed"),
        ) as local:
            safe_outcome = sleep.run_sleep_cycle(
                db_path=str(safe), auto_embed=False, journal_policy="preserve"
            )
        diagnose(
            "upstream_no_worker_no_model_opt_out",
            local.call_count == 0
            and safe_outcome.get("status") in {"completed", "partial"}
            and set(_vector_state(safe, "new").values()) == {"original"},
            local_constructor_calls=local.call_count,
            status=safe_outcome.get("status"),
        )
        no_worker = brain("no-worker-opt-out")
        _pair(no_worker)
        outcome = sleep.run_sleep_cycle(
            db_path=str(no_worker),
            model_fn=lambda _: MERGED,
            auto_embed=False,
            journal_policy="preserve",
        )
        states = _vector_state(no_worker, "new")
        live = _live_pair(no_worker)
        diagnose(
            "upstream_no_worker_no_stale_vectors",
            _kept_fact_without_worker(outcome, live, states),
            components=outcome.get("dedup_components"),
            merges=outcome.get("dedup_llm_merges"),
            live=live,
            embeddings=states,
        )


def _live_pair(path: Path) -> list[tuple[Any, ...]]:
    return _rows(
        path,
        "SELECT id, content FROM thought_nodes "
        "WHERE id IN ('old','new') AND decayed=0 ORDER BY id",
    )


def _check_model_cap(
    brain: Callable[[str], Path],
    cycle: Callable[..., dict[str, Any]],
    record: Callable[..., None],
) -> None:
    cap = brain("merge-cap")
    with closing(_connect(cap)) as conn, conn:
        for axis in range(27):
            _node(conn, f"old-{axis}", f"Room {axis} used to have 17 stools.", axis)
            _node(
                conn,
                f"new-{axis}",
                f"Room {axis} now has 25 stools.",
                axis,
                timestamp=LATE,
            )
    requests: list[int] = []

    def model(prompt: str) -> str:
        requests.append(len(prompt.encode()))
        return MERGED

    started = time.perf_counter()
    outcome = cycle(cap, Worker(), model_fn=model)
    record(
        "model_call_cap",
        len(requests) == outcome.get("dedup_llm_merges") == 25
        and outcome.get("dedup_components") == 27,
        calls=len(requests),
        input_bytes=sum(requests),
        fixture_model_cost_usd=0,
        elapsed_seconds=round(time.perf_counter() - started, 4),
        merged=outcome.get("dedup_llm_merges"),
        components=outcome.get("dedup_components"),
    )


def _diagnose_legacy_no_touch(
    brain: Callable[[str], Path],
    diagnose: Callable[..., None],
    session: Any,
) -> None:
    user = brain("user")
    automated = brain("automated")
    access_query = "SELECT access_count FROM thought_nodes WHERE id='old'"
    for path in (user, automated):
        _pair(path)
    session._update_access_tracking(str(user), ["old"])
    user_before = _rows(user, access_query)
    # Exercise whether upstream's automated toggle can coexist with an
    # ordinary read in a second profile in the same process.
    with patch.dict(os.environ, CASHEW_NO_TOUCH="1"):
        session._update_access_tracking(str(automated), ["old"])
        session._update_access_tracking(str(user), ["old"])
    user_after = _rows(user, access_query)
    automated_after = _rows(automated, access_query)
    diagnose(
        "legacy_process_global_access",
        user_before == [(1,)] and user_after == [(2,)] and automated_after == [(0,)],
        user_before=user_before,
        user_after=user_after,
        automated_after=automated_after,
    )


def qualify(root: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    from plugins.memory.cashew import sleep_adapter
    from plugins.memory.cashew._vendor.core import (
        db,
        decay_audit,
        embedding_service,
        session,
        sleep,
    )

    def brain(label: str) -> Path:
        path = root / f"{label}.db"
        _new_brain(db, decay_audit, path)
        return path

    def cycle(
        path: Path, worker: Worker | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        return sleep_adapter.run_sleep_cycle(
            str(path), embedding_model=MODEL, embedding_client=worker, **kwargs
        )

    checks: dict[str, Any] = {}
    diagnostics: dict[str, Any] = {}

    def record(name: str, passed: bool, **detail: Any) -> None:
        checks[name] = {"pass": passed, **detail}

    def diagnose(name: str, expected_safe: bool, **detail: Any) -> None:
        diagnostics[name] = {"safe_in_this_fixture": expected_safe, **detail}

    _check_graph(brain, cycle, record, sleep, decay_audit)
    _check_merges(brain, cycle, record)
    _check_worker_boundaries(brain, cycle, record, diagnose, sleep, embedding_service)
    _check_model_cap(brain, cycle, record)
    _diagnose_legacy_no_touch(brain, diagnose, session)
    return checks, diagnostics


def _probe_provenance(root: Path) -> dict[str, Any]:
    name = "plugins.memory.cashew"
    implementation = root / "plugins" / "memory" / "cashew"
    entry = implementation / "__init__.py"
    if not entry.is_file() or not entry.resolve().is_relative_to(root):
        raise ValueError("no Cashew implementation in requested plugin root")
    spec = importlib.util.find_spec(name)
    if (
        spec is None
        or spec.origin is None
        or Path(spec.origin).resolve() != entry.resolve()
    ):
        raise ValueError("Python resolved Cashew outside the requested plugin root")
    modules = {
        name: "__init__.py",
        f"{name}.sleep_adapter": "sleep_adapter.py",
        f"{name}._vendor.core.db": "_vendor/core/db.py",
        f"{name}._vendor.core.decay_audit": "_vendor/core/decay_audit.py",
        f"{name}._vendor.core.embedding_service": "_vendor/core/embedding_service.py",
        f"{name}._vendor.core.session": "_vendor/core/session.py",
        f"{name}._vendor.core.sleep": "_vendor/core/sleep.py",
    }
    hashes = {}
    for module_name, relative in modules.items():
        found = Path(importlib.import_module(module_name).__file__).resolve()
        if found != (implementation / relative).resolve() or not found.is_relative_to(
            root
        ):
            raise ValueError(f"{module_name} loaded outside the requested plugin root")
        hashes[relative] = hashlib.sha256(found.read_bytes()).hexdigest()
    manifest = implementation / "_vendor" / "provenance.json"
    return {
        "files_sha256": hashes,
        "manifest_commit": json.loads(manifest.read_bytes()).get("commit")
        if manifest.is_file()
        else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plugin-root", type=Path, required=True)
    args = parser.parse_args()
    root = args.plugin_root.resolve()
    sys.path.insert(0, str(root))
    with TemporaryDirectory(prefix="cashew-sleep-probe-") as tmp:
        original_cwd = Path.cwd()
        try:
            os.chdir(tmp)
            with patch.dict(os.environ, clear=True):
                os.environ.update(
                    HOME=tmp,
                    HERMES_HOME=tmp,
                    HF_HUB_OFFLINE="1",
                    TRANSFORMERS_OFFLINE="1",
                    HF_DATASETS_OFFLINE="1",
                    PATH=os.defpath,
                )
                try:
                    provenance = _probe_provenance(root)
                except (ImportError, OSError, ValueError) as exc:
                    parser.error(str(exc))
                checks, diagnostics = qualify(Path(tmp))
        finally:
            os.chdir(original_cwd)
    print(
        json.dumps(
            {
                "provenance": provenance,
                "checks": checks,
                "historical_diagnostics": diagnostics,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return int(not all(item["pass"] for item in checks.values()))


if __name__ == "__main__":
    raise SystemExit(main())
