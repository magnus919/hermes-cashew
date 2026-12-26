"""Exercise one exact Cashew wheel in an owner-managed Hermes v1.1.0 interpreter."""

from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from contextlib import closing
from importlib.metadata import distribution
from pathlib import Path

ENTRY_GROUP = "hermes_agent.memory_providers"
PACKAGE = "hermes_cashew"
SENTENCE = "Orchid lighthouse"
UPGRADE_SENTENCE = "Amber observatory"
PREVIOUS_SHA256 = "98a971170f5150b6dfe5a2909cb61d55641d0f2be14dce6401c17542bd680b25"
SCRIPT = Path(__file__).resolve()


def _installed_package(wheel: Path, *, previous: bool = False) -> Path:
    target = "plugins.memory.cashew" if previous else PACKAGE
    relative = target.replace(".", "/")
    entry_group = "hermes_agent.plugins" if previous else ENTRY_GROUP
    installed = distribution("hermes-cashew")
    entries = [entry for entry in installed.entry_points if entry.name == "cashew"]
    assert [(entry.group, entry.value) for entry in entries] == [(entry_group, target)]
    assert installed.files is not None
    files = {
        str(path)
        for path in installed.files
        if str(path).startswith(f"{relative}/") and path.suffix != ".pyc"
    }
    package = Path(installed.locate_file(relative)).resolve()
    assert package.is_relative_to(Path(sys.prefix).resolve()), package
    assert not package.is_relative_to(SCRIPT.parents[1]), package
    with zipfile.ZipFile(wheel) as artifact:
        members = {
            name
            for name in artifact.namelist()
            if name.startswith(f"{relative}/") and not name.endswith("/")
        }
        assert files == members and f"{relative}/__init__.py" in members
        for name in members:
            path = Path(installed.locate_file(name))
            assert path.resolve().is_relative_to(package), name
            assert path.read_bytes() == artifact.read(name), name
        for name in ("METADATA", "WHEEL", "entry_points.txt"):
            (member,) = (
                item
                for item in artifact.namelist()
                if item.endswith(f".dist-info/{name}")
            )
            assert installed.read_text(name) == artifact.read(member).decode(), name
    return package


def _eligible_node(db: Path) -> None:
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.execute(
            "INSERT INTO thought_nodes (id, content, node_type, domain, timestamp)"
            " VALUES (?, ?, 'fact', 'integration', CURRENT_TIMESTAMP)",
            ("wheel-orphan", "A synthetic record for scheduled orphan embedding"),
        )


def _assert_embedding(db: Path, expected: tuple[int] | None) -> None:
    with closing(sqlite3.connect(db)) as connection:
        assert (
            connection.execute(
                "SELECT LENGTH(vector) FROM embeddings WHERE node_id = 'wheel-orphan'"
            ).fetchone()
            == expected
        )


def _seed_previous(wheel: Path) -> None:
    from agent.memory_manager import MemoryManager
    from cron.jobs import list_jobs

    from plugins.memory import find_provider_entry_point, load_memory_provider

    package = _installed_package(wheel, previous=True)
    assert distribution("cashew-brain").version == "1.2.1"
    assert find_provider_entry_point("cashew") is None
    home = Path(os.environ["HERMES_HOME"])
    legacy_link = home / "plugins" / "cashew"
    legacy_link.parent.mkdir(exist_ok=True)
    legacy_link.symlink_to(package, target_is_directory=True)
    provider = load_memory_provider("cashew")
    assert provider is not None
    assert Path(inspect.getfile(type(provider))).resolve() == package / "__init__.py"
    manager = MemoryManager()
    manager.add_provider(provider)
    manager.initialize_all("old-wheel-session", hermes_home=str(home), platform="cli")
    try:
        assert manager.get_provider("cashew") is provider
        assert (
            len([job for job in list_jobs() if job["name"] == "cashew-sleep-cycle"])
            == 1
        )
        manager.sync_all(
            f"We decided to visit {UPGRADE_SENTENCE} this winter.",
            "That sounds like a good plan.",
            session_id="old-wheel-session",
        )
        assert manager.flush_pending(timeout=10.0)
    finally:
        manager.shutdown_all()
    assert not [job for job in list_jobs() if job["name"] == "cashew-sleep-cycle"]
    with closing(sqlite3.connect(home / "cashew" / "brain.db")) as connection:
        assert connection.execute(
            "SELECT id FROM thought_nodes WHERE content LIKE ?",
            (f"%{UPGRADE_SENTENCE}%",),
        ).fetchone()
    legacy_link.unlink()
    print(
        "PASS published 0.10.2: legacy discovery, external engine, durable history and clean stop"
    )


def _exercise(wheel: Path, source: Path, launcher: Path, *, phase: str) -> None:
    from agent.agent_init_memory_provider import resolve_memory_provider
    from agent.memory_manager import MemoryManager
    from cron.jobs import list_jobs
    from cron.scheduler import run_job
    from hermes_cli.config import load_config_readonly

    from plugins import memory

    logging.basicConfig(level=logging.WARNING)
    assert Path(memory.__file__).resolve().is_relative_to(source), memory
    checkout = SCRIPT.parents[1]
    assert not any(
        Path(item).resolve().is_relative_to(checkout) for item in sys.path
    ), sys.path
    package = _installed_package(wheel)
    home = Path(os.environ["HERMES_HOME"])
    assert not (home / "hermes-agent").exists()
    discovered = [
        row for row in memory.discover_memory_providers() if row[0] == "cashew"
    ]
    assert len(discovered) == 1 and discovered[0][2] is True, discovered
    name = load_config_readonly()["memory"]["provider"]
    assert name == "cashew"
    provider = resolve_memory_provider(name)
    assert provider is not None
    origin = Path(inspect.getfile(type(provider))).resolve()
    if phase == "flat-precedence":
        flat = home / "plugins" / "cashew"
        assert origin.is_relative_to(flat) and "hermes_cashew" not in sys.modules
        print("PASS Cashew is discovered once; flat provider wins over installed wheel")
        return
    assert memory.find_provider_entry_point(name).value == PACKAGE
    assert memory.find_provider_dir(name).resolve() == package
    assert not (home / "plugins" / "cashew").exists()
    assert origin == package / "__init__.py", origin
    other = memory.load_memory_provider(name, register_skills=False)
    assert other is not provider and type(other) is type(provider)

    # Only the SentenceTransformer implementation is synthetic.
    sys.executable = str(launcher)
    manager = MemoryManager(external_prefetch_timeout=2.0)
    manager.add_provider(provider)
    manager.initialize_all("wheel-session", hermes_home=str(home), platform="cli")
    db = home / "cashew" / "brain.db"
    try:
        assert manager.get_provider(name) is provider and provider.is_available()
        assert {"cashew_query", "cashew_extract"} <= set(manager.get_all_tool_names())
        if phase == "initialize":
            manager.sync_all(
                f"We decided to visit {SENTENCE} this summer.",
                "That sounds like a good plan.",
                session_id="wheel-session",
            )
            assert manager.flush_pending(timeout=10.0)
        elif phase == "restart":
            recall = manager.prefetch_all(SENTENCE, session_id="wheel-session")
            assert SENTENCE.casefold() in recall.casefold(), recall
        if (home / "wheel-upgrade").exists():
            prior = manager.prefetch_all(UPGRADE_SENTENCE, session_id="wheel-session")
            assert UPGRADE_SENTENCE.casefold() in prior.casefold(), prior
            assert json.loads((home / "cashew.json").read_text())["recall_k"] == 7
            assert not any(
                module == "core" or module.startswith("core.") for module in sys.modules
            ), "candidate imported the predecessor's external engine"
        manager.on_session_end([])
    finally:
        manager.shutdown_all()
    with closing(sqlite3.connect(db)) as connection:
        assert connection.execute(
            "SELECT id FROM thought_nodes WHERE content LIKE ?", (f"%{SENTENCE}%",)
        ).fetchone()

    jobs = [job for job in list_jobs() if job["name"] == "cashew-sleep-cycle"]
    assert len(jobs) == 1, (jobs, provider.health_status())
    (job,) = jobs
    assert job["no_agent"] is True
    job_receipt = home / "wheel-job-id"
    if phase == "initialize":
        job_receipt.write_text(job["id"])
        _eligible_node(db)
        print("PASS native wheel discovery, fresh instances, persistence and shutdown")
        return
    assert job_receipt.read_text() == job["id"], jobs
    _assert_embedding(db, None)
    ok, doc, response, error = run_job(job)
    assert ok and error is None, (doc, error)
    cron = json.loads(response)
    assert cron["status"] in {"completed", "partial"}, cron
    assert cron["orphans_embedded"] >= 1 and cron["dream_generation"] == "skipped", cron
    _assert_embedding(db, (384 * 4,))
    print(
        f"PASS restart recall, same cron job, durable orphan embedding: {cron['status']}"
    )
    if (home / "wheel-upgrade").exists():
        print(
            "PASS upgrade retained predecessor recall and config using bundled engine"
        )


def main() -> None:
    from hermes_host import (
        HERMES_110_REVISION,
        fixture_python,
        isolated_env,
        verify_hermes_110,
        write_embedding_fixture,
    )

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes-source", type=Path, required=True)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--previous-python", type=Path)
    parser.add_argument("--previous-wheel", type=Path)
    args = parser.parse_args()
    if bool(args.previous_python) != bool(args.previous_wheel):
        parser.error("--previous-python and --previous-wheel must be provided together")
    source, wheel = args.hermes_source.resolve(), args.wheel.resolve()
    verify_hermes_110(source)
    package = _installed_package(wheel)
    print(
        f"Hermes: {HERMES_110_REVISION}; wheel SHA-256: {hashlib.sha256(wheel.read_bytes()).hexdigest()}",
        flush=True,
    )

    with tempfile.TemporaryDirectory(prefix="hermes-wheel-") as tmp:
        root = Path(tmp).resolve()
        home = root / "profile"
        fixture = write_embedding_fixture(root)
        launcher = fixture_python(root, sys.executable, fixture, source)
        env = isolated_env(root, home, source)
        (home / "config.yaml").write_text("memory:\n  provider: cashew\n")
        (home / "cashew.json").write_text(
            json.dumps(
                {
                    "embedding_model": "all-MiniLM-L6-v2",
                    "embedding_device": "cpu",
                    "llm_aux_role": None,
                    "think_cycles": False,
                    "sleep_cycles": True,
                    "sleep_schedule": "every 12h",
                    "recall_k": 7,
                }
            )
        )
        if args.previous_python:
            previous = args.previous_wheel.resolve()
            assert hashlib.sha256(previous.read_bytes()).hexdigest() == PREVIOUS_SHA256
            subprocess.run(
                [
                    str(args.previous_python.absolute()),
                    "-P",
                    "-c",
                    "import runpy, sys; from pathlib import Path; "
                    "runpy.run_path(sys.argv[1])['_seed_previous'](Path(sys.argv[2]))",
                    str(SCRIPT),
                    str(previous),
                ],
                check=True,
                timeout=120,
                cwd=root,
                env={**env, "PYTHONPATH": os.pathsep.join((str(fixture), str(source)))},
            )
            (home / "wheel-upgrade").touch()
            print(f"Published 0.10.2 wheel SHA-256: {PREVIOUS_SHA256}", flush=True)
        for phase in ("initialize", "restart", "flat-precedence"):
            if phase == "flat-precedence":
                env = isolated_env(root, root / "flat-profile", source)
                flat = Path(env["HERMES_HOME"]) / "plugins" / "cashew"
                shutil.copytree(
                    package,
                    flat / "plugins" / "memory" / "cashew",
                    ignore=shutil.ignore_patterns("__pycache__"),
                )
                shutil.copyfile(SCRIPT.parents[1] / "__init__.py", flat / "__init__.py")
                shutil.copyfile(package / "plugin.yaml", flat / "plugin.yaml")
                (flat.parent.parent / "config.yaml").write_text(
                    "memory:\n  provider: cashew\n"
                )
            subprocess.run(
                [
                    sys.executable,
                    "-P",
                    "-c",
                    "import runpy, sys; from pathlib import Path; "
                    "runpy.run_path(sys.argv[1])['_exercise']("
                    "*map(Path, sys.argv[2:5]), phase=sys.argv[5])",
                    str(SCRIPT),
                    str(wheel),
                    str(source),
                    str(launcher),
                    phase,
                ],
                check=True,
                timeout=120,
                env=env,
                cwd=root,
            )


if __name__ == "__main__":
    main()
