"""Disposable prior-release storage upgrade and rollback using Hermes' real loader."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import inspect
import io
import json
import logging
import os
import pwd
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import types
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator

import sqlite_vec

ORIGINAL = "all-MiniLM-L6-v2"
SAME_DIM = "thenlper/gte-small"
NEW_DIM = "thenlper/gte-large"
DIMENSIONS = {ORIGINAL: 384, SAME_DIM: 384, NEW_DIM: 1024}
NODES = (
    ("migration-alpha", "Migration sentinel alpha records an amber compass."),
    ("migration-beta", "Migration sentinel beta records a violet telescope."),
)
ARCHIVED = ("migration-legacy", "Decay sentinel records a retired brass sextant.")
EDGE = ("migration-alpha", "migration-beta", 0.75, "synthetic relationship")
GRAPH = Path("cashew/storage-migration/brain.db")
CACHE = GRAPH.with_name("embedding-cache.db")
METADATA = ("embedding_model", "embedding_dim", "vec_dim", "maintenance_epoch")


def _receipt(phase: str, case: str, graph: Path) -> None:
    _checked_database(graph, required=True)
    print(f"storage scenario passed: {case}", flush=True)
    print(
        "MANAGED_STORAGE_RECEIPT "
        + json.dumps(
            {
                "schema_version": 1,
                "phase": phase,
                "case": case,
                "graph": GRAPH.as_posix(),
            }
        ),
        flush=True,
    )


def vector(model: str, text: str) -> bytes:
    """Model-distinct unit basis vectors, including at the same dimension."""
    dimension = DIMENSIONS[model]
    values = [0.0] * dimension
    digest = hashlib.sha256(f"{model}:{text}".encode()).digest()
    values[int.from_bytes(digest[:4], "big") % dimension] = 1.0
    return struct.pack(f"={dimension}f", *values)


def _install_model_fixture(root: Path) -> Path:
    """Shadow only sentence-transformers in the host and all embedding children."""
    package = root / "sentence_transformers"
    package.mkdir()
    (package / "__init__.py").write_text(
        f"""\
import os
from hashlib import sha256
from pathlib import Path
import numpy as np

DIMENSIONS = {DIMENSIONS!r}
INTERRUPT = Path({str(root / "interrupt")!r})

class SentenceTransformer:
    device = "cpu"

    def __init__(self, model, *args, **kwargs):
        self.model = model

    def get_sentence_embedding_dimension(self):
        return DIMENSIONS[self.model]

    def to(self, device):
        assert str(device) == "cpu"
        return self

    def eval(self):
        return self

    def encode(self, sentences, *args, **kwargs):
        if INTERRUPT.exists():
            os._exit(74)
        single = isinstance(sentences, str)
        texts = [sentences] if single else sentences
        dimension = DIMENSIONS[self.model]
        result = np.zeros((len(texts), dimension), dtype=np.float32)
        for i, text in enumerate(texts):
            digest = sha256((self.model + ":" + text).encode()).digest()
            result[i, int.from_bytes(digest[:4], "big") % dimension] = 1.0
        return result[0] if single else result
""",
        encoding="utf-8",
    )
    sys.path.insert(0, str(root))
    return root


def _install_worker_launcher(provider: Any, root: Path, fixture: Path) -> None:
    from agent.memory_manager import MemoryManager
    from hermes_host import fixture_python

    module = sys.modules[type(provider).__module__]
    supervisor = getattr(module, "EmbeddingSupervisor", None)
    if supervisor is not None:
        process = sys.modules[supervisor.__module__]
        source = Path(inspect.getfile(MemoryManager)).resolve().parents[1]
        launcher = fixture_python(root, sys.executable, fixture, source)
        process.sys = types.SimpleNamespace(executable=str(launcher))


def _fixture_path(path: Path, *, directory: bool = False) -> Path:
    """Resolve platform temp-root aliases, but never aliases inside the lane."""
    path = path.absolute()
    lane = next(
        (
            parent
            for parent in reversed((path, *path.parents))
            if parent.name.startswith("cashew-managed-")
        ),
        None,
    )
    if lane is None or ".." in path.relative_to(lane).parts:
        raise ValueError(f"unsafe fixture path outside a disposable lane: {path}")
    current = lane.parent.resolve(strict=True)
    device = current.stat().st_dev
    parts = (lane.name, *path.relative_to(lane).parts)
    for index, part in enumerate(parts):
        current /= part
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if directory or index < len(parts) - 1:
            safe = stat.S_ISDIR(info.st_mode) and not os.path.ismount(current)
        else:
            safe = stat.S_ISREG(info.st_mode) and info.st_nlink == 1
        if not safe or info.st_dev != device:
            raise ValueError(f"unsafe fixture path alias: {current}")
    return current


def _checked_database(path: Path, *, required: bool = False) -> Path:
    path = _fixture_path(path)
    for suffix in ("-wal", "-shm", "-journal"):
        _fixture_path(path.with_name(path.name + suffix))
    if required and not path.is_file():
        raise FileNotFoundError(f"missing fixture database: {path}")
    return path


def _check_profile(home: Path) -> None:
    graph = _checked_database(home / GRAPH)
    _checked_database(home / CACHE)
    _fixture_path(home / "cashew.json")
    _backups(graph)


@contextmanager
def _graph(
    path: Path, *, load_vec: bool = True, read_only: bool = False
) -> Iterator[sqlite3.Connection]:
    path = _checked_database(path, required=read_only)
    target = f"{path.as_uri()}?mode=ro" if read_only else str(path)
    with closing(sqlite3.connect(target, uri=read_only)) as conn, conn:
        if load_vec:
            conn.enable_load_extension(True)
            try:
                sqlite_vec.load(conn)
            finally:
                conn.enable_load_extension(False)
        yield conn


def _copy_database(source: Path, destination: Path) -> None:
    source = _checked_database(source, required=True)
    destination = _checked_database(destination)
    if destination.exists():
        raise FileExistsError(f"refusing to replace fixture database: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".snapshot-", dir=destination.parent
    ) as tmp:
        staged = Path(tmp) / "snapshot.db"
        with (
            closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)) as origin,
            closing(sqlite3.connect(staged)) as target,
        ):
            origin.backup(target)
            assert target.execute("PRAGMA journal_mode=DELETE").fetchone() == (
                "delete",
            )
        _checked_database(destination)
        os.link(staged, destination)


def _load_managed_provider(home: Path) -> Any:
    from plugins.memory import load_memory_provider

    provider = load_memory_provider("cashew", register_skills=False)
    assert provider is not None, "managed Cashew provider did not load"
    origin = Path(inspect.getfile(type(provider))).resolve()
    assert origin.is_relative_to((home / "plugins" / "cashew").resolve()), origin
    return provider


@contextmanager
def _running(provider: Any, profile: Path, model: str) -> Iterator[Any]:
    from agent.memory_manager import MemoryManager

    _check_profile(profile)
    provider.save_config(
        {
            "cashew_db_path": str(GRAPH),
            "embedding_model": model,
            "embedding_device": "cpu",
            "llm_aux_role": None,
            "sleep_cycles": False,
            "think_cycles": False,
            "auto_extraction": False,
        },
        str(profile),
    )
    manager = MemoryManager()
    manager.add_provider(provider)
    try:
        manager.initialize_all("storage-verification", hermes_home=str(profile))
        assert provider._db_path == profile / GRAPH, "managed graph did not initialize"
        yield provider
    finally:
        manager.shutdown_all()


def _seed(provider: Any, home: Path) -> None:
    assert not (home / GRAPH).exists(), "refusing to replace a graph"
    with _running(provider, home, ORIGINAL):
        with _graph(home / GRAPH) as conn:
            conn.executemany(
                "INSERT INTO thought_nodes (id, content, node_type, domain, timestamp) "
                "VALUES (?, ?, 'fact', 'migration', '2026-12-24T00:00:00')",
                NODES,
            )
            conn.execute(
                "INSERT INTO derivation_edges (parent_id, child_id, weight, reasoning) "
                "VALUES (?, ?, ?, ?)",
                EDGE,
            )
            rows = [(node, vector(ORIGINAL, text)) for node, text in NODES]
            conn.executemany(
                "INSERT INTO embeddings (node_id, vector, model, updated_at) "
                "VALUES (?, ?, ?, '2026-12-24')",
                [(node, blob, ORIGINAL) for node, blob in rows],
            )
            conn.executemany(
                "INSERT INTO vec_embeddings (node_id, embedding) VALUES (?, ?)", rows
            )
    _assert_graph(home / GRAPH, ORIGINAL)
    print(
        json.dumps(
            {
                "phase": "seed",
                "cashew_brain": importlib.metadata.version("cashew-brain"),
            }
        )
    )


def _assert_graph(path: Path, model: str, *, archived: bool = False) -> dict[str, str]:
    expected = [(node, vector(model, text)) for node, text in NODES]
    nodes = [(node, text, 0) for node, text in NODES]
    if archived:
        nodes.append((*ARCHIVED, 1))
    with _graph(path, read_only=True) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert (
            conn.execute(
                "SELECT id, content, COALESCE(decayed, 0) FROM thought_nodes ORDER BY id"
            ).fetchall()
            == nodes
        )
        assert conn.execute(
            "SELECT parent_id, child_id, weight, reasoning FROM derivation_edges"
        ).fetchall() == [EDGE]
        assert conn.execute(
            "SELECT node_id, vector, model FROM embeddings ORDER BY node_id"
        ).fetchall() == [(node, blob, model) for node, blob in expected]
        assert (
            conn.execute(
                "SELECT node_id, embedding FROM vec_embeddings ORDER BY node_id"
            ).fetchall()
            == expected
        )
        for node, blob in expected:
            assert conn.execute(
                "SELECT node_id, distance FROM vec_embeddings "
                "WHERE embedding MATCH ? AND k = 1 ORDER BY distance",
                (blob,),
            ).fetchone() == (node, 0.0)
        if conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='hermes_provider_meta'"
        ).fetchone():
            return dict(conn.execute("SELECT key, value FROM hermes_provider_meta"))
        return {}


def _assert_seed_graph(home: Path) -> None:
    assert _assert_graph(home / GRAPH, ORIGINAL) == {}, "unexpected candidate metadata"


def _assert_identity(
    path: Path, model: str, epoch: int, *, archived: bool = False
) -> None:
    metadata = _assert_graph(path / GRAPH, model, archived=archived)
    dimension = DIMENSIONS[model]
    assert [metadata[key] for key in METADATA] == [
        model,
        str(dimension),
        str(dimension),
        str(epoch),
    ]
    with _graph(path / CACHE, load_vec=False) as conn:
        assert conn.execute(
            "SELECT embedding_dim FROM hermes_cashew_cache_meta WHERE model=?", (model,)
        ).fetchone() == (dimension,)
        for key, digest, blob in conn.execute(
            "SELECT model, hash, vector FROM embedding_cache"
        ):
            assert len(blob) == DIMENSIONS[key] * 4
            for _, text in NODES:
                if digest == hashlib.sha256(text.encode()).hexdigest():
                    assert blob == vector(key, text)


def _snapshot(path: Path) -> tuple[tuple, ...]:
    with _graph(path, read_only=True) as conn:
        return tuple(
            tuple(conn.execute(f"SELECT * FROM {table} ORDER BY 1"))
            for table in (
                "thought_nodes",
                "derivation_edges",
                "embeddings",
                "vec_embeddings",
                "hermes_provider_meta",
            )
        )


def _backups(graph: Path) -> list[Path]:
    # A read-only WAL snapshot can still have files ending in -wal and -shm.
    directory = _fixture_path(graph.parent / "backups", directory=True)
    return [
        _checked_database(path, required=True)
        for path in sorted(directory.glob("graph.db.????-??-??T??-??-??"))
    ]


def _retry_migration(script: Path, home: Path, retry: Path) -> None:
    from hermes_host import pm_probe_command

    # A bare script launch gives the probe directory precedence over the PM workspace.
    subprocess.run(
        pm_probe_command(
            sys.executable,
            Path(sys.prefix).resolve(strict=True),
            script,
            "--phase",
            "verify",
            "--profile",
            str(home),
            "--retry-profile",
            str(retry),
            record_origins=False,
        ),
        check=True,
        timeout=60,
    )


def _run_matrix(provider: Any, home: Path, root: Path) -> None:
    cls = type(provider)
    _assert_seed_graph(home)

    def clone(name: str, from_profile: Path) -> Path:
        destination = root / name
        _copy_database(from_profile / GRAPH, destination / GRAPH)
        cache = _checked_database(from_profile / CACHE)
        if cache.is_file():
            _copy_database(cache, destination / CACHE)
        return destination

    baseline = clone("candidate-baseline", home)
    for _ in range(2):
        with _running(cls(), baseline, ORIGINAL) as candidate:
            assert candidate.health_status()["state"] == "ready", (
                candidate.health_status()
            )
            assert not candidate._cache_writes_disabled, (
                "matrix requires WAL-safe SQLite"
            )
        _assert_identity(baseline, ORIGINAL, 1)
        assert not _backups(baseline / GRAPH)
    _receipt("verify", "prior release, unchanged model, stable epoch", baseline / GRAPH)

    for case, model in (
        ("same-dimension-model", SAME_DIM),
        ("larger-dimension-model", NEW_DIM),
        ("mixed-ordinary", ORIGINAL),
        ("legacy-rowid-vec", ORIGINAL),
        ("malformed-ordinary", ORIGINAL),
        ("stale-canonical-vec", ORIGINAL),
    ):
        profile = clone(case, baseline)
        with _graph(profile / GRAPH) as conn:
            if case == "mixed-ordinary":
                conn.execute(
                    "UPDATE embeddings SET vector=? WHERE node_id=?",
                    (vector(NEW_DIM, NODES[0][1]), NODES[0][0]),
                )
            elif case == "legacy-rowid-vec":
                conn.execute("DROP TABLE vec_embeddings")
                conn.execute(
                    "CREATE VIRTUAL TABLE vec_embeddings USING vec0(embedding float[384])"
                )
                conn.executemany(
                    "INSERT INTO vec_embeddings (embedding) VALUES (?)",
                    [(vector(ORIGINAL, text),) for _, text in NODES],
                )
            elif case == "malformed-ordinary":
                conn.execute(
                    "UPDATE embeddings SET vector=? WHERE node_id=?",
                    (vector(ORIGINAL, NODES[0][1]) + b"\xff", NODES[0][0]),
                )
            elif case == "stale-canonical-vec":
                conn.execute(
                    "UPDATE vec_embeddings SET embedding=? WHERE node_id=?",
                    (vector(SAME_DIM, NODES[0][1]), NODES[0][0]),
                )
        with _running(cls(), profile, model) as candidate:
            assert candidate.health_status()["state"] == "ready", (
                candidate.health_status()
            )
        _assert_identity(profile, model, 1 if model == ORIGINAL else 2)
        _receipt("verify", case, profile / GRAPH)

    decayed = clone("decayed-history", baseline)
    graph = decayed / GRAPH
    package = cls.__module__
    decay = importlib.import_module(f"{package}._vendor.core.decay")
    audit = importlib.import_module(f"{package}._vendor.core.decay_audit")
    with _graph(graph) as conn:
        audit.ensure_decay_audit_schema(conn)
        conn.execute(
            "INSERT INTO thought_nodes "
            "(id, content, node_type, domain, timestamp, access_count) "
            "VALUES (?, ?, 'fact', 'migration', '2000-01-01', 0)",
            ARCHIVED,
        )
        node, text = ARCHIVED
        blob = vector(ORIGINAL, text)
        conn.execute(
            "INSERT INTO embeddings (node_id, vector, model, updated_at) "
            "VALUES (?, ?, ?, '2000-01-01')",
            (node, blob, ORIGINAL),
        )
        conn.execute(
            "INSERT INTO vec_embeddings (node_id, embedding) VALUES (?, ?)",
            (node, blob),
        )
    assert decay.auto_decay(str(graph))["total"] == 1
    hard_gc = clone("hard-gc-residue", decayed)
    before_decay_migration = _snapshot(graph)
    with _graph(graph, read_only=True) as conn:
        audit_rows = conn.execute("SELECT * FROM decay_audit").fetchall()
        assert len(audit_rows) == 1
    with _running(cls(), decayed, NEW_DIM) as candidate:
        assert candidate.health_status()["state"] == "ready", candidate.health_status()
    _assert_identity(decayed, NEW_DIM, 2, archived=True)
    with _graph(graph, read_only=True) as conn:
        assert conn.execute("SELECT * FROM decay_audit").fetchall() == audit_rows
    decay_backups = _backups(graph)
    assert len(decay_backups) == 1
    assert _snapshot(decay_backups[0]) == before_decay_migration
    _receipt("verify", "pinned decay history and live model migration", graph)

    hard_graph = hard_gc / GRAPH
    sleep = importlib.import_module(f"{package}._vendor.core.sleep")
    with _graph(hard_graph) as conn:
        node = ARCHIVED[0]
        assert sleep._garbage_collect(
            conn,
            {node: {"fitness": 0.0}, NODES[0][0]: {"fitness": 1.0}},
            threshold=0.5,
            sample_k=1,
            mode="hard",
        ) == [node]
        assert (
            conn.execute("SELECT 1 FROM thought_nodes WHERE id=?", (node,)).fetchone()
            is None
        )
        assert (
            conn.execute("SELECT 1 FROM embeddings WHERE node_id=?", (node,)).fetchone()
            is None
        )
        assert conn.execute(
            "SELECT 1 FROM vec_embeddings WHERE node_id=?", (node,)
        ).fetchone() == (1,)
        hard_audit = conn.execute("SELECT * FROM decay_audit").fetchall()
    before_gc_cleanup = _snapshot(hard_graph)
    with _running(cls(), hard_gc, ORIGINAL) as candidate:
        assert candidate.health_status()["state"] == "ready", candidate.health_status()
    _assert_identity(hard_gc, ORIGINAL, 1)
    with _graph(hard_graph, read_only=True) as conn:
        assert conn.execute("SELECT * FROM decay_audit").fetchall() == hard_audit
    gc_backups = _backups(hard_graph)
    assert len(gc_backups) == 1
    assert _snapshot(gc_backups[0]) == before_gc_cleanup
    _receipt("verify", "audited hard-GC residue cleared on restart", hard_graph)

    unmapped = clone("legacy-unmapped", baseline)
    unmapped_graph = unmapped / GRAPH
    with _graph(unmapped_graph) as conn:
        conn.execute("DROP TABLE vec_embeddings")
        conn.execute(
            "CREATE VIRTUAL TABLE vec_embeddings USING vec0(embedding float[384])"
        )
        supported = [vector(ORIGINAL, text) for _, text in NODES]
        unique = vector(SAME_DIM, ARCHIVED[1])
        assert unique not in supported
        conn.executemany(
            "INSERT INTO vec_embeddings (embedding) VALUES (?)",
            [(blob,) for blob in (*supported, unique)],
        )
    before_unmapped = _snapshot(unmapped_graph)
    with _running(cls(), unmapped, ORIGINAL) as candidate:
        health = candidate.health_status()
        assert health["reason_code"] == "identity_unresolved", health
        assert health["fallback"] == "keyword", health
    assert _snapshot(unmapped_graph) == before_unmapped
    assert not _backups(unmapped_graph)
    _receipt("verify", "unmapped legacy rowid vector preserved", unmapped_graph)

    ambiguous = clone("canonical-vec-only-no-source", baseline)
    with _graph(ambiguous / GRAPH) as conn:
        conn.execute("DELETE FROM embeddings WHERE node_id=?", (NODES[0][0],))
        conn.execute("UPDATE thought_nodes SET content='' WHERE id=?", (NODES[0][0],))
    before_ambiguous = _snapshot(ambiguous / GRAPH)
    with _running(cls(), ambiguous, NEW_DIM) as candidate:
        health = candidate.health_status()
        assert health["reason_code"] == "identity_unresolved", health
        assert health["fallback"] == "keyword", health
    assert _snapshot(ambiguous / GRAPH) == before_ambiguous
    assert not _backups(ambiguous / GRAPH)
    _receipt("verify", "unreconstructable canonical vec preserved", ambiguous / GRAPH)

    unavailable = clone("unavailable-native-vector", baseline)
    load_vec = sqlite_vec.load

    def unavailable_vec(_conn: sqlite3.Connection) -> None:
        raise sqlite3.OperationalError("simulated unavailable sqlite-vec")

    sqlite_vec.load = unavailable_vec
    try:
        with _running(cls(), unavailable, ORIGINAL) as candidate:
            health = candidate.health_status()
            assert health["reason_code"] == "vector_unavailable", health
            assert health["fallback"] == "keyword", health
            assert "amber compass" in candidate.prefetch("amber compass")
    finally:
        sqlite_vec.load = load_vec
    _assert_identity(unavailable, ORIGINAL, 1)
    _receipt("verify", "unsupported native vector extension", unavailable / GRAPH)

    interrupted = clone("interrupted", baseline)
    before = _snapshot(interrupted / GRAPH)
    marker = root / "interrupt"
    worker_output = io.StringIO()
    handler = logging.StreamHandler(worker_output)
    worker_log = logging.getLogger(sys.modules[package].EmbeddingSupervisor.__module__)
    marker.touch()
    worker_log.addHandler(handler)
    try:
        with _running(cls(), interrupted, NEW_DIM) as candidate:
            health = candidate.health_status()
            assert health["reason_code"] == "identity_unresolved", health
            assert health["fallback"] == "keyword", health
            assert "amber compass" in candidate.prefetch("amber compass")
    finally:
        worker_log.removeHandler(handler)
        marker.unlink()
    assert any(
        "operation=encode " in line and "exit_code=74 " in line
        for line in worker_output.getvalue().splitlines()
    ), worker_output.getvalue()
    assert _snapshot(interrupted / GRAPH) == before
    backups = _backups(interrupted / GRAPH)
    assert len(backups) == 1, backups
    assert _snapshot(backups[0]) == before
    restored_copy = root / "restored"
    _copy_database(backups[0], restored_copy / GRAPH)
    with _running(cls(), restored_copy, ORIGINAL):
        _assert_identity(restored_copy, ORIGINAL, 1)
    _retry_migration(Path(__file__), home, interrupted)
    assert _snapshot(backups[0]) == before
    _assert_seed_graph(home)
    _receipt(
        "verify",
        "child interruption, keyword fallback, backup restore, retry",
        interrupted / GRAPH,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--phase", required=True, choices=("seed", "verify", "verify-restored")
    )
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--retry-profile", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.retry_profile is not None and args.phase != "verify":
        parser.error("--retry-profile requires --phase verify")
    home = _fixture_path(args.profile, directory=True)
    user = _fixture_path(Path(os.environ["HOME"]), directory=True)
    if (
        _fixture_path(Path(os.environ["HERMES_HOME"]), directory=True) != home
        or not home.is_dir()
        or not user.is_dir()
        or home == user
        or home.parent != user.parent
        or user == Path(pwd.getpwuid(os.getuid()).pw_dir).resolve()
        or not home.parent.name.startswith("cashew-managed-")
    ):
        parser.error(
            "expected a disposable managed home beside the runner's isolated HOME"
        )
    if any(
        os.environ.get(name) != "1"
        for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE")
    ):
        parser.error("embedding fixture requires offline mode")
    _check_profile(home)
    if args.phase == "verify-restored":
        _assert_seed_graph(home)
        _receipt("verify-restored", "restored prior managed graph", home / GRAPH)
        print(
            json.dumps({"phase": args.phase, "sqlite_version": sqlite3.sqlite_version})
        )
        return
    with tempfile.TemporaryDirectory(
        prefix="cashew-storage-probe-", dir=home.parent
    ) as tmp:
        root = Path(tmp)
        fixture = _install_model_fixture(root)
        if args.phase == "seed":
            # In v0.10.3 the upstream schema dimension is set at import time,
            # before the provider reads the profile's embedding model.
            os.environ["CASHEW_EMBEDDING_MODEL"] = ORIGINAL
        provider = _load_managed_provider(home)
        _install_worker_launcher(provider, root, fixture)
        if args.phase == "seed":
            if (home / GRAPH).exists():
                parser.error("refusing to replace an existing migration fixture")
            seed_home = root / "prior-release"
            _seed(provider, seed_home)
            _copy_database(seed_home / GRAPH, home / GRAPH)
            _assert_seed_graph(home)
            _receipt("seed", "seeded prior managed graph", home / GRAPH)
        elif args.retry_profile is not None:
            retry = _fixture_path(args.retry_profile, directory=True)
            if (
                not retry.is_dir()
                or retry.parent.parent != home.parent
                or not retry.parent.name.startswith("cashew-storage-probe-")
            ):
                parser.error("retry profile is not in the disposable migration matrix")
            with _running(provider, retry, NEW_DIM) as candidate:
                assert candidate.health_status()["state"] == "ready", (
                    candidate.health_status()
                )
                _assert_identity(retry, NEW_DIM, 2)
            completed_backups = _backups(retry / GRAPH)
            assert len(completed_backups) == 2, completed_backups
            with _running(type(provider)(), retry, NEW_DIM) as candidate:
                assert candidate.health_status()["state"] == "ready", (
                    candidate.health_status()
                )
                _assert_identity(retry, NEW_DIM, 2)
            assert _backups(retry / GRAPH) == completed_backups
            _receipt(
                "verify", "retry in fresh process and unchanged restart", retry / GRAPH
            )
        else:
            _run_matrix(provider, home, root)
    print(json.dumps({"phase": args.phase, "sqlite_version": sqlite3.sqlite_version}))


if __name__ == "__main__":
    main()
