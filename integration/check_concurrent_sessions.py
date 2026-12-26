"""Qualify concurrent sessions on Hermes 1.1.0 with python -m integration.check_concurrent_sessions."""

from __future__ import annotations

import argparse
import importlib
import inspect
import json
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

MODELS = {"a": ("thenlper/gte-large", 1024), "b": ("all-MiniLM-L6-v2", 384)}
MARKERS = ("mahogany lantern", "indigo astrolabe", "tangerine sundial")
RECOVERY_MARKER = "cobalt telescope"


def _verify_graphs(root: Path, markers: dict[str, str]) -> None:
    import sqlite_vec

    for profile, (model, dim) in MODELS.items():
        db = root / profile / "cashew" / "brain.db"
        with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as conn:
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)
            rows = conn.execute(
                "SELECT DISTINCT model, length(vector) / 4 FROM embeddings"
            ).fetchall()
            assert rows == [(model, dim)], (profile, rows)
            for marker, owner in markers.items():
                matches = conn.execute(
                    """
                    SELECT n.id, e.model, e.vector, v.embedding
                    FROM thought_nodes AS n
                    LEFT JOIN embeddings AS e ON e.node_id = n.id
                    LEFT JOIN vec_embeddings AS v ON v.node_id = n.id
                    WHERE instr(lower(n.content), ?) > 0
                    """,
                    (marker,),
                ).fetchall()
                assert bool(matches) == (owner == profile), (profile, marker, owner)
                for node_id, stored_model, ordinary, vector in matches:
                    assert (
                        stored_model == model
                        and ordinary is not None
                        and len(ordinary) == dim * 4
                        and vector == ordinary
                    ), (
                        profile,
                        marker,
                        node_id,
                        "missing or mismatched marker vectors",
                    )


def _await_provider_write(provider, completed: int) -> None:
    deadline = time.monotonic() + 10.0
    while True:
        work = provider.health_status()["work"]
        if work["completed"] == completed:
            return
        if (
            work["failed"]
            or work["dropped"]
            or work["rejected"]
            or work.get("partial")
            or work.get("uncertain")
            or time.monotonic() >= deadline
        ):
            raise AssertionError(f"provider did not complete the accepted turn: {work}")
        time.sleep(0.01)


def _restart_worker(victim, survivor, recall: Callable[[int, str], str]):
    worker = victim._embedding_supervisor
    dead_process = worker._process
    b_process = survivor._embedding_supervisor._process
    dead_process.kill()
    dead_process.wait(timeout=5.0)
    recall(1, f"{MARKERS[1]} during crash")
    assert victim.health_status()["reason_code"] == "vector_unavailable"
    assert MARKERS[2] in recall(2, MARKERS[2])
    assert survivor._embedding_supervisor._process is b_process
    deadline = time.monotonic() + 5.0
    while worker._process is None or worker._process is dead_process:
        assert time.monotonic() < deadline, victim.health_status()
        recall(1, f"{MARKERS[1]} after crash")
        if worker._process is None:
            time.sleep(0.05)
    restarted_process = worker._process
    assert restarted_process.poll() is None
    return worker, restarted_process


def _check_shutdown(shutdown, target, peers) -> None:
    stopped = target._embedding_supervisor._process
    workers = [peer._embedding_supervisor for peer in peers]
    processes = [worker._process for worker in workers]
    assert stopped.poll() is None
    shutdown()
    assert stopped.poll() is not None
    for worker, process in zip(workers, processes, strict=True):
        assert worker._process is process and process.poll() is None


def _probe(root: Path, host: Path) -> None:
    checkout_integration = Path(__file__).resolve().parent
    assert sys.flags.safe_path
    assert checkout_integration not in {Path(entry).resolve() for entry in sys.path}

    from agent.memory_manager import MemoryManager
    from hermes_constants import reset_hermes_home_override, set_hermes_home_override

    from plugins.memory import load_memory_provider

    assert Path(inspect.getfile(MemoryManager)).resolve().is_relative_to(host)
    fixture_launcher = root / "fixture-python"

    @contextmanager
    def scope(profile: str):
        home = root / profile
        token = set_hermes_home_override(home)
        try:
            yield home
        finally:
            reset_hermes_home_override(token)

    def load(profile: str):
        with scope(profile) as home:
            provider = load_memory_provider("cashew", register_skills=False)
            assert provider is not None
            package = type(provider).__module__
            process = importlib.import_module(f"{package}.embedding_process")
            # Inject only the executable for the real production worker protocol.
            process.sys = SimpleNamespace(executable=str(fixture_launcher))
            manager = MemoryManager(external_prefetch_timeout=3.0)
            manager.add_provider(provider)
            return home, provider, manager

    sessions = ("a1", "a2", "b1")
    profiles = ("a", "a", "b")
    markers = dict(zip(MARKERS, profiles, strict=True))
    handles = [load(profile) for profile in profiles]
    managers = [manager for _, _, manager in handles]

    def ready(provider) -> bool:
        health = provider.health_status()
        return (
            health["state"] in {"ready", "degraded"}
            and health["runtime"]["worker_running"]
            and provider._embedding_identity_ready
        )

    def initialize(profile, session, handle) -> None:
        home, provider, manager = handle
        with scope(profile):
            manager.initialize_all(
                session, hermes_home=str(home), platform="integration"
            )
        health = provider.health_status()
        print(
            f"INIT {session} {health['state']} {health['reason_code']} "
            f"available={provider.is_available()}",
            flush=True,
        )

    try:
        for profile, session, handle in zip(profiles, sessions, handles):
            initialize(profile, session, handle)
        assert len({id(provider) for _, provider, _ in handles}) == 3
        sources = [
            Path(inspect.getfile(type(provider))).resolve()
            == home
            / "plugins"
            / "cashew"
            / "plugins"
            / "memory"
            / "cashew"
            / "__init__.py"
            for home, provider, _ in handles
        ]
        print(
            f"SOURCE checkout_integration_on_sys_path=False "
            f"own_archive={dict(zip(sessions, sources))}",
            flush=True,
        )
        assert all(sources), sources
        for _, provider, _ in handles:
            assert ready(provider), provider.health_status()

        start = Barrier(3, timeout=5.0)

        def persist(index: int, marker: str, completed: int) -> None:
            manager = managers[index]
            with scope(profiles[index]):
                manager.sync_all(
                    f"I prefer using the {marker} for stargazing.",
                    f"I will remember your preference for the {marker}.",
                    session_id=sessions[index],
                )
                assert manager.flush_pending(timeout=10.0)
                _await_provider_write(handles[index][1], completed)

        def persist_initial(index: int) -> None:
            start.wait()
            persist(index, MARKERS[index], 1)

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(persist_initial, range(3)))

        def recall(index: int, marker: str) -> str:
            with scope(profiles[index]):
                payload = json.loads(
                    managers[index].handle_tool_call(
                        "cashew_query", {"query": marker}, session_id=sessions[index]
                    )
                )
            assert payload["ok"], payload
            return payload["context"].lower()

        def verify_recall(index: int) -> None:
            start.wait()
            result = recall(index, MARKERS[index])
            assert MARKERS[index] in result, result
            for marker, profile in zip(MARKERS, profiles):
                if profile != profiles[index]:
                    assert marker not in result, result

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(verify_recall, range(3)))

        _verify_graphs(root, markers)

        with scope("a"):
            _check_shutdown(
                managers[0].shutdown_all,
                handles[0][1],
                (handles[1][1], handles[2][1]),
            )
        assert MARKERS[0] in recall(1, MARKERS[0])
        assert MARKERS[2] in recall(2, MARKERS[2])

        worker, restarted_process = _restart_worker(
            handles[1][1], handles[2][1], recall
        )
        persist(1, RECOVERY_MARKER, 2)
        assert worker._process is restarted_process and restarted_process.poll() is None
        _verify_graphs(root, {**markers, RECOVERY_MARKER: "a"})

        # A new provider for the stopped session can join while its peers run.
        replacement = load("a")
        try:
            initialize("a", "a-recovered", replacement)
            assert ready(replacement[1]), replacement[1].health_status()
            with scope("a"):
                recovered = replacement[2].prefetch_all(
                    MARKERS[1], session_id="a-recovered"
                )
            assert MARKERS[1] in recovered.lower(), recovered
        finally:
            with scope("a"):
                replacement[2].shutdown_all()
        print(
            "PASS concurrent persistence, recall, independent shutdown, durable post-restart write and rejoin"
        )
    finally:
        for profile, manager in zip(profiles, managers):
            with scope(profile):
                manager.shutdown_all()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes-source", type=Path, required=True)
    parser.add_argument("--plugin-source", type=Path)
    parser.add_argument("--candidate")
    parser.add_argument("--probe-root", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    host = args.hermes_source.resolve()
    if args.probe_root is not None:
        _probe(args.probe_root, host)
        return
    if args.plugin_source is None or not args.candidate:
        parser.error("--plugin-source and --candidate are required")

    from .hermes_host import (
        fixture_python,
        isolated_env,
        verify_hermes_110,
        write_embedding_fixture,
    )

    verify_hermes_110(host)
    source = args.plugin_source.resolve()
    with tempfile.TemporaryDirectory(prefix="cashew-concurrent-") as directory:
        root = Path(directory).resolve()
        env = isolated_env(root, root / "a", host)
        candidate = subprocess.check_output(
            ["git", "-C", str(source), "rev-parse", f"{args.candidate}^{{commit}}"],
            env=env,
            text=True,
            timeout=30,
        ).strip()
        fixture_python(root, sys.executable, write_embedding_fixture(root), host)
        archive = root / "candidate.tar"
        subprocess.run(
            ["git", "-C", str(source), "archive", "--output", str(archive), candidate],
            check=True,
            env=env,
            timeout=30,
        )
        for profile, (model, _) in MODELS.items():
            home = root / profile
            install = home / "plugins" / "cashew"
            install.mkdir(parents=True)
            with tarfile.open(archive) as bundle:
                bundle.extractall(install, filter="data")
            (home / "config.yaml").write_text("memory:\n  provider: cashew\n")
            (home / "cashew.json").write_text(
                json.dumps(
                    {
                        "embedding_model": model,
                        "embedding_device": "cpu",
                        "sleep_cycles": False,
                        "think_cycles": False,
                    }
                )
            )
        print(
            f"CANDIDATE {candidate} python={sys.version.split()[0]} "
            f"sqlite={sqlite3.sqlite_version}",
            flush=True,
        )
        subprocess.run(
            [
                sys.executable,
                "-P",
                str(Path(__file__).resolve()),
                "--hermes-source",
                str(host),
                "--probe-root",
                str(root),
            ],
            cwd=root,
            env=env,
            check=True,
            timeout=90,
        )


if __name__ == "__main__":
    main()
