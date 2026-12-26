"""Subprocess contracts for the generated standalone sleep-cycle cron script."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import types
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

import pytest

import plugins.memory.cashew as provider_module
from plugins.memory.cashew import CashewMemoryProvider, sleep_cron_script
from plugins.memory.cashew.config import CashewConfig
from plugins.memory.cashew.cron_reconcile import installation_marker


def _install_fake_cron(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provide the small Hermes cron API surface used during registration."""
    cron_package = types.ModuleType("cron")
    cron_package.__path__ = []  # type: ignore[attr-defined]
    cron_jobs = types.ModuleType("cron.jobs")
    cron_jobs.list_jobs = lambda *, include_disabled=False: []
    cron_jobs.remove_job = lambda _job_id: None
    cron_jobs.parse_schedule = lambda schedule: schedule
    cron_jobs.create_job = lambda **_kwargs: {"id": "cashew-sleep-test"}
    cron_jobs.update_job = lambda _job_id, _updates: None
    cron_jobs.use_cron_store = lambda _home: nullcontext()
    monkeypatch.setitem(sys.modules, "cron", cron_package)
    monkeypatch.setitem(sys.modules, "cron.jobs", cron_jobs)


def _write_installation(implementation: Path, identity: str) -> None:
    """Create a minimal loadable provider implementation for a subprocess."""
    implementation.mkdir(parents=True)
    source_template = Path(provider_module.__file__).parent / "sleep_cron_script.py"
    (implementation / "sleep_cron_script.py").write_text(source_template.read_text())
    source_root = Path(__file__).parents[1] / "plugins" / "memory" / "cashew"
    # The generated entry point must exercise the same admission and journal
    # modules as a profile install, rather than a test-only replacement.
    (implementation / "admission.py").write_text(
        (source_root / "admission.py").read_text()
    )
    (implementation / "locking.py").write_text((source_root / "locking.py").read_text())
    (implementation / "config.py").write_text(
        "import json\n"
        "import sqlite3\n"
        "from pathlib import Path\n"
        "class Config:\n"
        "    def __init__(self, values):\n"
        "        self.cashew_db_path = values.get('cashew_db_path', 'cashew/brain.db')\n"
        "        self.sleep_max_nodes = values.get('sleep_max_nodes', 2000)\n"
        "        self.embedding_model = values.get('embedding_model', 'thenlper/gte-large')\n"
        "        self.embedding_device = values.get('embedding_device', 'cpu')\n"
        "        self.sleep_cycles = values.get('sleep_cycles', True)\n"
        "        self.sleep_schedule = values.get('sleep_schedule', 'every 1h')\n"
        "def load_effective_config_snapshot(home, values):\n"
        "    config = Config(values)\n"
        "    db = Path(home) / config.cashew_db_path\n"
        "    db.parent.mkdir(parents=True, exist_ok=True)\n"
        "    with sqlite3.connect(db) as conn:\n"
        "        conn.execute('CREATE TABLE IF NOT EXISTS hermes_provider_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')\n"
        "        conn.executemany('INSERT OR REPLACE INTO hermes_provider_meta VALUES (?, ?)', [('embedding_model', config.embedding_model), ('embedding_dim', '384'), ('vec_dim', '384'), ('maintenance_epoch', '1')])\n"
        "    return config\n"
        "def is_memory_provider_active(hermes_home, provider_name='cashew'):\n"
        "    return True\n"
        "def resolve_db_path(home, raw):\n"
        "    return Path(home) / raw\n"
        "def resolve_model_fn(*, hermes_home, config):\n"
        "    return 'resolved-memory-model'\n"
    )
    (implementation / "companion.py").write_text(f"IDENTITY = {identity!r}\n")
    (implementation / "embedding.py").write_text("MODEL = 'test-embedding'\n")
    (implementation / "embedding_process.py").write_text(
        "import os\n"
        "def _event(value):\n"
        "    path = os.environ.get('CRON_EVENTS')\n"
        "    if path:\n"
        "        with open(path, 'a') as handle: handle.write(value + '\\n')\n"
        "class EmbeddingSupervisor:\n"
        "    def __init__(self, **kwargs): self.kwargs = kwargs; self.dimension = kwargs.get('dimension', 0); self.generation = 'fake-generation'\n"
        "    def start(self): self.dimension = 384; _event('start'); return 384\n"
        "    def close(self): _event('close')\n"
    )
    (implementation / "embedding_worker.py").write_text("# test worker marker\n")
    (implementation / "log_filter.py").write_text(
        (Path(provider_module.__file__).parent / "log_filter.py").read_text()
    )
    (implementation / "sleep_adapter.py").write_text(
        "import logging\n"
        "import os\n"
        "from pathlib import Path\n"
        "from .companion import IDENTITY\n"
        "from . import embedding\n"
        "def _generate_dream():\n"
        "    raise RuntimeError('CONTENT-CANARY /private/profile SECRET-CANARY')\n"
        "def run_sleep_cycle(**kwargs):\n"
        "    path = os.environ.get('CRON_EVENTS')\n"
        "    if path:\n"
        "        with open(path, 'a') as handle: handle.write('run\\n')\n"
        "    if os.environ.get('CRON_RAISE'):\n"
        "        raise RuntimeError('synthetic cron failure')\n"
        "    if os.environ.get('CRON_GENERATE_DREAM_FAILURE'):\n"
        "        root = logging.getLogger()\n"
        "        core = logging.getLogger('core')\n"
        "        root.addHandler(logging.StreamHandler())\n"
        "        core.addHandler(logging.StreamHandler())\n"
        "        try:\n"
        "            _generate_dream()\n"
        "        except RuntimeError as error:\n"
        "            root.warning('dream failed: %s', error, exc_info=True)\n"
        "            core.error('dream failed: %s', error, exc_info=True)\n"
        "    assert kwargs['background_dream'] is False\n"
        "    Path(os.environ['PHASE_MARKER']).write_text(IDENTITY)\n"
        "    return {\n"
        "        'installation': IDENTITY,\n"
        "        'db_path': kwargs['db_path'],\n"
        "        'limit': kwargs['limit'],\n"
        "        'model_fn': kwargs['model_fn'],\n"
        "        'background_dream': kwargs['background_dream'],\n"
        "        'embedding_model': kwargs['embedding_model'],\n"
        "        'embedding_device': kwargs['embedding_device'],\n"
        "        'embedding_client': type(kwargs['embedding_client']).__name__,\n"
        "    }\n"
    )


def _generate_script(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    **config_changes: object,
) -> tuple[Path, Path, Path]:
    """Drive registration itself so tests execute the emitted script."""
    _install_fake_cron(monkeypatch)
    hermes_home = tmp_path / "profile"
    if kind == "flat":
        implementation = (
            hermes_home / "plugins" / "cashew" / "plugins" / "memory" / "cashew"
        )
        _write_installation(implementation, "flat")
    else:
        external = tmp_path / "external-checkout" / "plugins" / "memory" / "cashew"
        _write_installation(external, "development")
        implementation = hermes_home / "hermes-agent" / "plugins" / "memory" / "cashew"
        implementation.parent.mkdir(parents=True)
        implementation.symlink_to(external, target_is_directory=True)

    monkeypatch.setattr(
        provider_module, "__file__", str(implementation / "__init__.py")
    )
    provider = CashewMemoryProvider()
    provider._hermes_home = hermes_home
    provider._config = replace(
        CashewConfig(), sleep_schedule="every 1h", **config_changes
    )
    provider._embedding_identity_ready = True
    provider._register_sleep_cron()

    return (
        hermes_home,
        hermes_home / "scripts" / "cashew-sleep-cycle.py",
        implementation,
    )


@pytest.mark.parametrize("kind", ["flat", "development"])
def test_generated_cron_script_runs_from_registered_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    custom_db = "owned/custom-cashew.db"
    hermes_home, script, _implementation = _generate_script(
        tmp_path,
        monkeypatch,
        kind,
        cashew_db_path=custom_db,
        sleep_max_nodes=7,
        embedding_model="test/embedding-model",
        embedding_device="mps",
    )
    marker = tmp_path / "phase-complete"
    events = tmp_path / "cron-events"
    # This JSON deliberately disagrees with registration. The generated
    # process must retain the provider's validated effective snapshot.
    (hermes_home / "cashew.json").write_text(
        json.dumps(
            {
                "cashew_db_path": "ignored/by/snapshot.db",
                "sleep_max_nodes": 1,
                "embedding_model": "ignored/model",
                "embedding_device": "ignored-device",
            }
        )
    )

    completed = subprocess.run(
        [sys.executable, str(script)],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
        cwd=tmp_path,
        env={
            "HERMES_HOME": str(hermes_home),
            "PATH": os.defpath,
            "PYTHONPATH": "",
            "PHASE_MARKER": str(marker),
            "CRON_EVENTS": str(events),
        },
    )

    result = json.loads(completed.stdout)
    assert marker.read_text() == kind
    assert result["installation"] == kind
    assert result["db_path"] == str(hermes_home / custom_db)
    assert result["limit"] == 7
    assert result["model_fn"] == "resolved-memory-model"
    assert result["background_dream"] is False
    assert result["embedding_model"] == "test/embedding-model"
    assert result["embedding_device"] == "mps"
    assert result["embedding_client"] == "EmbeddingSupervisor"
    assert events.read_text().splitlines() == ["start", "run", "close"]


@pytest.mark.parametrize("kind", ["flat", "development"])
def test_generated_script_executes_real_upstream_sleep_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Both installed layouts must execute the pinned public upstream call."""
    hermes_home, script, implementation = _generate_script(tmp_path, monkeypatch, kind)
    source_root = Path(__file__).parents[1] / "plugins" / "memory" / "cashew"
    import shutil

    shutil.copytree(source_root / "_vendor", implementation / "_vendor")
    config_path = implementation / "config.py"
    config_path.write_text(config_path.read_text().replace("'384'", "'1024'"))
    (implementation / "sleep_adapter.py").write_text(
        (source_root / "sleep_adapter.py").read_text()
    )
    (implementation / "embedding_process.py").write_text(
        "import numpy as np\n"
        "class EmbeddingSupervisor:\n"
        "    dimension = 1024\n"
        "    generation = 'candidate-test'\n"
        "    def __init__(self, **kwargs): pass\n"
        "    def start(self): return self.dimension\n"
        "    def encode(self, texts): return np.zeros((len(texts), self.dimension), dtype=np.float32)\n"
        "    def close(self): pass\n"
    )
    (hermes_home / "cashew.json").write_text(
        json.dumps({"embedding_model": "thenlper/gte-large"})
    )

    completed = subprocess.run(
        [sys.executable, str(script)],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
        cwd=tmp_path,
        env={"HERMES_HOME": str(hermes_home), "PATH": os.defpath, "PYTHONPATH": ""},
    )

    result = json.loads(completed.stdout)
    assert result["status"] == "unavailable"
    assert result["error"] == "no_embeddings_table"


def test_generated_cron_script_closes_owned_child_after_sleep_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hermes_home, script, _implementation = _generate_script(
        tmp_path, monkeypatch, "flat"
    )
    events = tmp_path / "cron-events"
    completed = subprocess.run(
        [sys.executable, str(script)],
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
        cwd=tmp_path,
        env={
            "HERMES_HOME": str(hermes_home),
            "PATH": os.defpath,
            "PYTHONPATH": "",
            "CRON_EVENTS": str(events),
            "CRON_RAISE": "1",
        },
    )

    assert completed.returncode != 0
    assert "synthetic cron failure" in completed.stderr
    assert events.read_text().splitlines() == ["start", "run", "close"]


@pytest.mark.parametrize("kind", ["flat", "development"])
def test_generated_script_uses_registered_anchor_without_stale_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    hermes_home, script, _implementation = _generate_script(tmp_path, monkeypatch, kind)
    decoy = tmp_path / "external-decoy" / "plugins" / "memory" / "cashew"
    _write_installation(decoy, "decoy")
    if kind == "flat":
        other_anchor = hermes_home / "hermes-agent" / "plugins" / "memory" / "cashew"
        other_anchor.parent.mkdir(parents=True)
        other_anchor.symlink_to(decoy, target_is_directory=True)
    else:
        other_anchor = (
            hermes_home / "plugins" / "cashew" / "plugins" / "memory" / "cashew"
        )
        _write_installation(other_anchor, "decoy")
    marker = tmp_path / "phase-complete"

    completed = subprocess.run(
        [sys.executable, str(script)],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
        cwd=tmp_path,
        env={
            "HERMES_HOME": str(hermes_home),
            "PATH": os.defpath,
            "PYTHONPATH": "",
            "PHASE_MARKER": str(marker),
        },
    )

    assert marker.read_text() == kind
    assert json.loads(completed.stdout)["installation"] == kind


def test_generated_script_rejects_moved_or_reinstalled_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hermes_home, script, implementation = _generate_script(
        tmp_path, monkeypatch, "development"
    )
    implementation.unlink()
    implementation.mkdir()

    completed = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=5,
        cwd=tmp_path,
        env={"HERMES_HOME": str(hermes_home), "PATH": os.defpath, "PYTHONPATH": ""},
    )

    assert completed.returncode == 1
    assert "reinitialize Cashew" in completed.stderr


def test_copied_generated_script_rejects_different_hermes_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hermes_home, script, _implementation = _generate_script(
        tmp_path, monkeypatch, "flat"
    )
    other_home = tmp_path / "other-profile"
    _write_installation(
        other_home / "plugins" / "cashew" / "plugins" / "memory" / "cashew",
        "other-profile",
    )
    copied_script = other_home / "scripts" / "cashew-sleep-cycle.py"
    copied_script.parent.mkdir(parents=True)
    copied_script.write_text(script.read_text())

    completed = subprocess.run(
        [sys.executable, str(copied_script)],
        capture_output=True,
        text=True,
        timeout=5,
        cwd=tmp_path,
        env={"HERMES_HOME": str(other_home), "PATH": os.defpath, "PYTHONPATH": ""},
    )

    assert completed.returncode == 1
    assert "reinitialize Cashew" in completed.stderr


@pytest.mark.parametrize("missing_file", ["config.py", "sleep_adapter.py"])
def test_generated_script_rejects_incomplete_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing_file: str
) -> None:
    hermes_home, script, implementation = _generate_script(
        tmp_path, monkeypatch, "flat"
    )
    (implementation / missing_file).unlink()

    completed = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=5,
        cwd=tmp_path,
        env={"HERMES_HOME": str(hermes_home), "PATH": os.defpath, "PYTHONPATH": ""},
    )

    assert completed.returncode == 1
    assert "installation is incomplete" in completed.stderr


def test_generated_script_reports_missing_imported_sibling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hermes_home, script, implementation = _generate_script(
        tmp_path, monkeypatch, "flat"
    )
    (implementation / "embedding.py").unlink()

    completed = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=5,
        cwd=tmp_path,
        env={"HERMES_HOME": str(hermes_home), "PATH": os.defpath, "PYTHONPATH": ""},
    )

    assert completed.returncode == 1
    assert "could not load cron dependencies" in completed.stderr
    assert "reinstall or reinitialize Cashew" in completed.stderr


def test_generated_script_rejects_malformed_installation_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hermes_home, script, _implementation = _generate_script(
        tmp_path, monkeypatch, "flat"
    )
    script.write_text(
        script.read_text().replace("'kind': 'flat'", "'kind': 'unexpected-layout'", 1)
    )

    completed = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=5,
        cwd=tmp_path,
        env={"HERMES_HOME": str(hermes_home), "PATH": os.defpath, "PYTHONPATH": ""},
    )

    assert completed.returncode == 1
    assert "installation marker is malformed" in completed.stderr


def test_wheel_marker_refuses_a_different_interpreter_installation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "profile"
    original_site = tmp_path / "original-env" / "site-packages"
    replacement_site = tmp_path / "replacement-env" / "site-packages"
    package = original_site / "hermes_cashew"
    relative = Path("hermes_cashew/__init__.py")
    dist = types.SimpleNamespace(
        files=[relative], locate_file=lambda path: original_site / path
    )
    monkeypatch.setattr(
        sleep_cron_script.importlib.metadata, "distribution", lambda _: dist
    )
    monkeypatch.setattr(
        sleep_cron_script.sysconfig, "get_path", lambda _: str(original_site)
    )
    marker = installation_marker(home, package, CashewConfig())
    assert marker["kind"] == "wheel"

    monkeypatch.setattr(sleep_cron_script, "_INSTALLATION_MARKER", marker)
    monkeypatch.setattr(
        sleep_cron_script.sysconfig, "get_path", lambda _: str(replacement_site)
    )
    assert sleep_cron_script._installed_wheel_implementation() is None
    with pytest.raises(RuntimeError, match="no longer matches this cron registration"):
        sleep_cron_script._load_profile_modules(home)


def test_main_rejects_invalid_embedded_effective_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cron entry point validates its registered effective snapshot."""
    hermes_home = tmp_path / "profile"
    hermes_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    import plugins.memory.cashew.config as profile_config

    monkeypatch.setattr(
        sleep_cron_script,
        "_load_profile_modules",
        lambda _home: (
            profile_config,
            types.SimpleNamespace(__package__="plugins.memory.cashew"),
            {"config": {"sleep_max_nodes": -1}},
        ),
    )
    with pytest.raises(ValueError, match="configuration snapshot is malformed"):
        sleep_cron_script.main()


def test_unmarked_copied_script_requests_reinitialization(tmp_path: Path) -> None:
    script = tmp_path / "cashew-sleep-cycle.py"
    script.write_text(Path(sleep_cron_script.__file__).read_text())

    completed = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=5,
        cwd=tmp_path,
        env={
            "HERMES_HOME": str(tmp_path / "profile"),
            "PATH": os.defpath,
            "PYTHONPATH": "",
        },
    )

    assert completed.returncode == 1
    assert "reinitialize Cashew" in completed.stderr


def test_generated_cron_scrubs_caught_dream_failure_at_dynamic_root_and_core_handlers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The generated script owns and releases its dynamic logging boundary."""
    hermes_home, script, _implementation = _generate_script(
        tmp_path, monkeypatch, "flat"
    )
    marker = tmp_path / "phase-complete"
    completed = subprocess.run(
        [sys.executable, str(script)],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
        cwd=tmp_path,
        env={
            "HERMES_HOME": str(hermes_home),
            "PATH": os.defpath,
            "PYTHONPATH": "",
            "PHASE_MARKER": str(marker),
            "CRON_GENERATE_DREAM_FAILURE": "1",
        },
    )

    emitted = completed.stderr
    for canary in ("CONTENT-CANARY", "SECRET-CANARY", "/private/profile"):
        assert canary not in emitted
    assert emitted.count("cashew local log event error=RuntimeError") >= 2
    assert marker.read_text() == "flat"


def _write_host_seam_stubs(
    stub_root: Path, *, parked_profiles: set[str] | None = None
) -> None:
    """Install a minimal file-backed Hermes host seam on PYTHONPATH for subprocesses."""
    stub_root.mkdir(parents=True, exist_ok=True)
    (stub_root / "hermes_constants.py").write_text(
        "import contextvars\n"
        "from pathlib import Path\n"
        "_ACTIVE_HOME = contextvars.ContextVar('test_hermes_home', default=None)\n"
        "def set_hermes_home_override(path):\n"
        "    return _ACTIVE_HOME.set(Path(path))\n"
        "def reset_hermes_home_override(token):\n"
        "    _ACTIVE_HOME.reset(token)\n"
        "def get_hermes_home():\n"
        "    return _ACTIVE_HOME.get()\n",
        encoding="utf-8",
    )
    cli_dir = stub_root / "hermes_cli"
    cli_dir.mkdir(exist_ok=True)
    (cli_dir / "__init__.py").write_text("", encoding="utf-8")
    (cli_dir / "config.py").write_text(
        "import yaml\n"
        "from hermes_constants import get_hermes_home\n"
        "def load_config_readonly():\n"
        "    home = get_hermes_home()\n"
        "    if home is None:\n"
        "        return {}\n"
        "    path = home / 'config.yaml'\n"
        "    if not path.is_file():\n"
        "        return {}\n"
        "    return yaml.safe_load(path.read_text(encoding='utf-8')) or {}\n"
        "read_raw_config_readonly = load_config_readonly\n",
        encoding="utf-8",
    )
    if parked_profiles is not None:
        plugins_dir = stub_root / "plugins"
        memory_dir = plugins_dir / "memory"
        memory_dir.mkdir(parents=True, exist_ok=True)
        (plugins_dir / "__init__.py").write_text("", encoding="utf-8")
        (memory_dir / "__init__.py").write_text(
            "from hermes_constants import get_hermes_home\n"
            f"_PARKED = {sorted(parked_profiles)!r}\n"
            "def parked_provider_notice(name):\n"
            "    home = get_hermes_home()\n"
            "    if name == 'cashew' and home is not None and str(home.resolve()) in _PARKED:\n"
            "        return 'cashew is disabled by plugins.disabled'\n"
            "    return None\n",
            encoding="utf-8",
        )


def _seed_synthetic_orphan_db(db_path: Path, node_id: str, model: str) -> None:
    """Create a minimal Cashew brain with one un-embedded synthetic orphan row."""
    import sqlite3

    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS thought_nodes ("
            "  id TEXT PRIMARY KEY, content TEXT, node_type TEXT DEFAULT 'fact',"
            "  domain TEXT DEFAULT 'user', permanent INTEGER DEFAULT 0,"
            "  decayed INTEGER DEFAULT 0, access_count INTEGER DEFAULT 0,"
            "  timestamp TEXT"
            ")"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS embeddings ("
            "  node_id TEXT PRIMARY KEY, vector BLOB, model TEXT, updated_at TEXT"
            ")"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS hermes_provider_meta ("
            "  key TEXT PRIMARY KEY, value TEXT NOT NULL"
            ")"
        )
        conn.executemany(
            "INSERT OR REPLACE INTO hermes_provider_meta VALUES (?, ?)",
            [
                ("embedding_model", model),
                ("embedding_dim", "4"),
                ("vec_dim", "4"),
                ("maintenance_epoch", "1"),
            ],
        )
        conn.execute(
            "INSERT OR REPLACE INTO thought_nodes (id, content, node_type, domain, timestamp) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                node_id,
                f"synthetic orphan {node_id}",
                "fact",
                "user",
                "2026-09-12T00:00:00",
            ),
        )
        conn.commit()


def _install_real_config_profile(
    hermes_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    jobs_by_profile: dict[Path, list[dict]],
) -> tuple[Path, Path]:
    """Install a flat Cashew profile with real config.py and a fake multi-profile cron store."""
    import shutil
    from contextlib import contextmanager

    active_store: list[Path] = [hermes_home]
    cron_package = types.ModuleType("cron")
    cron_package.__path__ = []  # type: ignore[attr-defined]
    cron_jobs = types.ModuleType("cron.jobs")

    @contextmanager
    def use_cron_store(home: Path):
        resolved = Path(home).resolve()
        jobs_by_profile.setdefault(resolved, [])
        previous = active_store[0]
        active_store[0] = resolved
        try:
            yield
        finally:
            active_store[0] = previous

    def list_jobs(*, include_disabled: bool = False):
        return [
            dict(job)
            for job in jobs_by_profile.setdefault(active_store[0], [])
            if include_disabled or job.get("enabled", True) is not False
        ]

    def create_job(**kwargs):
        store = jobs_by_profile.setdefault(active_store[0], [])
        job = {"id": f"job-{active_store[0].name}-{len(store)}", **kwargs}
        store.append(job)
        return dict(job)

    def update_job(job_id: str, updates: dict):
        for job in jobs_by_profile.setdefault(active_store[0], []):
            if job.get("id") == job_id:
                job.update(updates)
                return dict(job)
        return None

    def remove_job(job_id: str):
        store = jobs_by_profile.setdefault(active_store[0], [])
        store[:] = [job for job in store if job.get("id") != job_id]

    cron_jobs.use_cron_store = use_cron_store
    cron_jobs.list_jobs = list_jobs
    cron_jobs.create_job = create_job
    cron_jobs.update_job = update_job
    cron_jobs.remove_job = remove_job
    cron_jobs.parse_schedule = lambda schedule: schedule
    monkeypatch.setitem(sys.modules, "cron", cron_package)
    monkeypatch.setitem(sys.modules, "cron.jobs", cron_jobs)

    source_root = Path(__file__).parents[1] / "plugins" / "memory" / "cashew"
    implementation = (
        hermes_home / "plugins" / "cashew" / "plugins" / "memory" / "cashew"
    )
    implementation.mkdir(parents=True)
    for filename in (
        "config.py",
        "admission.py",
        "locking.py",
        "log_filter.py",
        "sleep_cron_script.py",
    ):
        shutil.copy2(source_root / filename, implementation / filename)
    (implementation / "embedding_worker.py").write_text("# test worker marker\n")
    (implementation / "embedding_process.py").write_text(
        "import os\n"
        "def _event(value):\n"
        "    path = os.environ.get('CRON_EVENTS')\n"
        "    if path:\n"
        "        with open(path, 'a') as handle: handle.write(value + '\\n')\n"
        "class EmbeddingSupervisor:\n"
        "    def __init__(self, **kwargs): self.dimension = 4; self.generation = 'test-gen'\n"
        "    def start(self): _event('start'); return self.dimension\n"
        "    def close(self): _event('close')\n",
        encoding="utf-8",
    )
    (implementation / "sleep_adapter.py").write_text(
        "import os\n"
        "import sqlite3\n"
        "def run_sleep_cycle(**kwargs):\n"
        "    path = os.environ.get('CRON_EVENTS')\n"
        "    if path:\n"
        "        with open(path, 'a') as handle: handle.write('run\\n')\n"
        "    db_path = kwargs['db_path']\n"
        "    with sqlite3.connect(db_path) as conn:\n"
        "        orphans = conn.execute(\n"
        "            'SELECT id FROM thought_nodes WHERE id NOT IN (SELECT node_id FROM embeddings)'\n"
        "        ).fetchall()\n"
        "        for (node_id,) in orphans:\n"
        "            conn.execute(\n"
        "                'INSERT INTO embeddings (node_id, vector, model, updated_at) VALUES (?, ?, ?, ?)',\n"
        "                (node_id, b'\\x00' * 16, kwargs['embedding_model'], '2026-09-12T00:00:00'),\n"
        "            )\n"
        "        conn.commit()\n"
        "    return {'status': 'completed', 'nodes_selected': len(orphans), 'orphans_embedded': len(orphans)}\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        provider_module, "__file__", str(implementation / "__init__.py")
    )
    provider = CashewMemoryProvider()
    provider._hermes_home = hermes_home
    provider._config = replace(
        CashewConfig(),
        sleep_cycles=True,
        sleep_schedule="every 1h",
        llm_aux_role=None,
    )
    provider._embedding_identity_ready = True
    provider._register_sleep_cron()

    db_path = hermes_home / "cashew" / "brain.db"
    return hermes_home / "scripts" / "cashew-sleep-cycle.py", db_path


@pytest.mark.parametrize(
    ("host_config", "expected"),
    [
        ({"memory": {"provider": "cashew"}}, True),
        ({"memory": {"provider": " cashew "}}, True),
        ({"memory": {"provider": "cashew"}, "plugins": {"disabled": ["other"]}}, True),
        ({"memory": {"provider": ""}}, False),
        ({"memory": {"provider": None}}, False),
        ({"memory": {}}, False),
        ({}, False),
        ({"memory": {"provider": "hindsight"}}, False),
        (
            {"memory": {"provider": "cashew"}, "plugins": {"disabled": ["cashew"]}},
            False,
        ),
        (
            {
                "memory": {"provider": "cashew"},
                "plugins": {"disabled": ["plugins/cashew"]},
            },
            False,
        ),
        (
            {
                "memory": {"provider": "cashew"},
                "plugins": {"entries": {"cashew": {"enabled": False}}},
            },
            False,
        ),
        ({"memory": {"provider": "cashew"}, "plugins": "malformed"}, False),
        ({"memory": {"provider": "cashew"}, "plugins": {"disabled": "cashew"}}, False),
        ({"memory": {"provider": "cashew"}, "plugins": {"disabled": [42]}}, False),
    ],
)
def test_is_memory_provider_active_checks_provider_selection_and_plugin_activation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_config: dict,
    expected: bool,
) -> None:
    """Host seam enforces both effective memory.provider selection and plugin activation."""
    import contextvars

    from plugins.memory.cashew.config import is_memory_provider_active

    active_home: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
        "test_active_home", default=None
    )
    constants = types.ModuleType("hermes_constants")
    constants.set_hermes_home_override = lambda p: active_home.set(Path(p))
    constants.reset_hermes_home_override = lambda token: active_home.reset(token)
    hermes_cli = types.ModuleType("hermes_cli")
    hermes_cli.__path__ = []  # type: ignore[attr-defined]
    config_mod = types.ModuleType("hermes_cli.config")
    config_mod.load_config_readonly = lambda: host_config

    monkeypatch.setitem(sys.modules, "hermes_constants", constants)
    monkeypatch.setitem(sys.modules, "hermes_cli", hermes_cli)
    monkeypatch.setitem(sys.modules, "hermes_cli.config", config_mod)

    assert is_memory_provider_active(tmp_path) is expected
    assert active_home.get() is None


def test_is_memory_provider_active_fails_closed_without_host_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unavailable host seam or parked provider notice must never admit writes."""
    from plugins.memory.cashew.config import is_memory_provider_active

    monkeypatch.setitem(sys.modules, "hermes_constants", None)
    assert is_memory_provider_active(tmp_path) is False


@pytest.mark.parametrize("selected", ["wheel", "flat", None])
def test_wheel_activation_requires_the_selected_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, selected: str | None
) -> None:
    from plugins import memory
    from plugins.memory.cashew.config import is_memory_provider_active

    home = tmp_path / "profile"
    wheel = tmp_path / "site-packages" / "hermes_cashew"
    origins = {"wheel": wheel, "flat": home / "plugins" / "cashew"}
    scoped = []
    constants = types.ModuleType("hermes_constants")
    constants.set_hermes_home_override = lambda p: scoped.append(p)
    constants.reset_hermes_home_override = lambda _token: scoped.pop()
    config_mod = types.ModuleType("hermes_cli.config")
    config_mod.load_config_readonly = lambda: {"memory": {"provider": "cashew"}}

    def find_provider_dir(name: str) -> Path | None:
        assert scoped == [home]
        assert name == "cashew"
        return origins[selected] if selected is not None else None

    monkeypatch.setitem(sys.modules, "hermes_constants", constants)
    monkeypatch.setitem(sys.modules, "hermes_cli", types.ModuleType("hermes_cli"))
    monkeypatch.setitem(sys.modules, "hermes_cli.config", config_mod)
    monkeypatch.setattr(memory, "find_provider_dir", find_provider_dir, raising=False)

    assert is_memory_provider_active(home, expected_origin=wheel) is (
        selected == "wheel"
    )
    assert scoped == []


def test_cron_skips_writes_when_memory_off_switched_or_disabled_and_resumes_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Real cron regression for memory off, switching providers, disabling plugin, and re-enabling."""
    import sqlite3

    jobs_by_profile: dict[Path, list[dict]] = {}
    profile_a = tmp_path / "profile-a"
    profile_b = tmp_path / "profile-b"
    host_stubs = tmp_path / "host-stubs"
    _write_host_seam_stubs(host_stubs)

    script_a, db_a = _install_real_config_profile(
        profile_a, monkeypatch, jobs_by_profile
    )
    script_b, db_b = _install_real_config_profile(
        profile_b, monkeypatch, jobs_by_profile
    )
    # Register an unrelated user job in profile A to ensure it is never touched.
    import cron.jobs as cron_jobs

    with cron_jobs.use_cron_store(profile_a):
        unrelated = cron_jobs.create_job(
            prompt="unrelated backup task",
            schedule="every 24h",
            name="unrelated-job",
            no_agent=False,
        )
        initial_cashew_jobs = [
            job
            for job in cron_jobs.list_jobs(include_disabled=True)
            if job.get("name") == "cashew-sleep-cycle"
        ]
    assert len(initial_cashew_jobs) == 1
    initial_job_id = initial_cashew_jobs[0]["id"]

    _seed_synthetic_orphan_db(db_a, "orphan-a", CashewConfig().embedding_model)
    _seed_synthetic_orphan_db(db_b, "orphan-b", CashewConfig().embedding_model)
    (profile_b / "config.yaml").write_text(
        "memory:\n  provider: cashew\n", encoding="utf-8"
    )

    def _run_cron(
        home: Path, script: Path, events_file: Path, *, with_host: bool = True
    ) -> dict:
        completed = subprocess.run(
            [sys.executable, str(script)],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
            cwd=tmp_path,
            env={
                "HERMES_HOME": str(home),
                "PATH": os.defpath,
                "PYTHONPATH": str(host_stubs) if with_host else "",
                "CRON_EVENTS": str(events_file),
            },
        )
        return json.loads(completed.stdout)

    def _is_embedded(db: Path, node_id: str) -> bool:
        with sqlite3.connect(db) as conn:
            return (
                conn.execute(
                    "SELECT 1 FROM embeddings WHERE node_id = ?", (node_id,)
                ).fetchone()
                is not None
            )

    # 1. `hermes memory off` (explicit empty provider and omitted provider)
    #    plus switching providers and disabling the plugin must all skip writes.
    for case_name, yaml_text in (
        ("memory-off-empty", "memory:\n  provider: ''\n"),
        ("memory-off-omitted", "memory: {}\n"),
        ("switched-provider", "memory:\n  provider: hindsight\n"),
        (
            "plugin-disabled",
            "memory:\n  provider: cashew\nplugins:\n  disabled:\n    - cashew\n",
        ),
        (
            "plugin-entry-disabled",
            "memory:\n  provider: cashew\nplugins:\n  entries:\n    cashew:\n      enabled: false\n",
        ),
    ):
        (profile_a / "config.yaml").write_text(yaml_text, encoding="utf-8")
        events_a = tmp_path / f"events-{case_name}"
        assert _run_cron(profile_a, script_a, events_a) == {}
        assert not events_a.exists()
        assert not _is_embedded(db_a, "orphan-a")

    # Missing host seam fails closed without mutating the graph.
    (profile_a / "config.yaml").write_text(
        "memory:\n  provider: cashew\n", encoding="utf-8"
    )
    events_no_host = tmp_path / "events-no-host"
    assert _run_cron(profile_a, script_a, events_no_host, with_host=False) == {}
    assert not events_no_host.exists()
    assert not _is_embedded(db_a, "orphan-a")

    # Parked provider notice from host plugins.memory also skips writes.
    parked_stubs = tmp_path / "parked-stubs"
    _write_host_seam_stubs(parked_stubs, parked_profiles={str(profile_a.resolve())})
    events_parked = tmp_path / "events-parked"
    parked_run = subprocess.run(
        [sys.executable, str(script_a)],
        check=True,
        capture_output=True,
        text=True,
        timeout=5,
        cwd=tmp_path,
        env={
            "HERMES_HOME": str(profile_a),
            "PATH": os.defpath,
            "PYTHONPATH": str(parked_stubs),
            "CRON_EVENTS": str(events_parked),
        },
    )
    assert json.loads(parked_run.stdout) == {}
    assert not events_parked.exists()
    assert not _is_embedded(db_a, "orphan-a")

    # 2. Other active profile B remains unaffected and embeds its own orphan.
    events_b = tmp_path / "events-profile-b"
    result_b = _run_cron(profile_b, script_b, events_b)
    assert result_b["status"] == "completed"
    assert result_b["orphans_embedded"] == 1
    assert _is_embedded(db_b, "orphan-b")
    assert not _is_embedded(db_a, "orphan-a")

    # 3. Re-enable Cashew in profile A and re-initialize: owned job is adopted
    #    without duplicates, unrelated job survives, and cron resumes writes.
    (profile_a / "config.yaml").write_text(
        "memory:\n  provider: cashew\n", encoding="utf-8"
    )
    implementation_a = (
        profile_a / "plugins" / "cashew" / "plugins" / "memory" / "cashew"
    )
    monkeypatch.setattr(
        provider_module, "__file__", str(implementation_a / "__init__.py")
    )
    re_enabled = CashewMemoryProvider()
    re_enabled._hermes_home = profile_a
    re_enabled._config = replace(
        CashewConfig(),
        sleep_cycles=True,
        sleep_schedule="every 1h",
        llm_aux_role=None,
    )
    re_enabled._embedding_identity_ready = True
    re_enabled._register_sleep_cron()

    with cron_jobs.use_cron_store(profile_a):
        all_a = cron_jobs.list_jobs(include_disabled=True)
    cashew_a = [job for job in all_a if job.get("name") == "cashew-sleep-cycle"]
    assert len(cashew_a) == 1
    assert cashew_a[0]["id"] == initial_job_id
    assert any(job["id"] == unrelated["id"] for job in all_a)

    events_resumed = tmp_path / "events-resumed"
    result_a = _run_cron(profile_a, script_a, events_resumed)
    assert result_a["status"] == "completed"
    assert result_a["orphans_embedded"] == 1
    assert events_resumed.read_text().splitlines() == ["start", "run", "close"]
    assert _is_embedded(db_a, "orphan-a")


@pytest.mark.parametrize("wheel", [False, True])
def test_cron_rechecks_provider_activation_after_admission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    wheel: bool,
) -> None:
    """Turning Cashew off or switching origins must block writes at admission."""
    from contextlib import contextmanager

    hermes_home = tmp_path / "profile"
    hermes_home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(hermes_home))

    checks = iter([True, False])
    closed = []
    sleep_calls = []
    origin = tmp_path / "site-packages" / "hermes_cashew"
    marker = {"config": {}}
    if wheel:
        marker.update(kind="wheel", implementation=str(origin))

    class Config:
        cashew_db_path = "cashew/brain.db"
        sleep_max_nodes = 10
        embedding_model = "model-a"
        embedding_device = "cpu"
        sleep_cycles = True
        sleep_schedule = "every 1h"

    class Supervisor:
        dimension = 4
        generation = "gen-1"

        def __init__(self, **_kwargs):
            pass

        def start(self):
            return self.dimension

        def close(self):
            closed.append(True)

    @contextmanager
    def admit_operation(**_kwargs):
        yield None

    def check_active(home, **kwargs):
        assert home == hermes_home
        assert kwargs == ({"expected_origin": origin} if wheel else {})
        return next(checks)

    config_module = types.SimpleNamespace(
        load_effective_config_snapshot=lambda _home, _snapshot: Config(),
        is_memory_provider_active=check_active,
        resolve_db_path=lambda home, raw: Path(home) / raw,
        resolve_model_fn=lambda **_kwargs: None,
    )
    sleep_module = types.SimpleNamespace(
        __package__="toctou_fixture",
        run_sleep_cycle=lambda **kwargs: sleep_calls.append(kwargs),
    )
    modules = {
        "toctou_fixture.log_filter": types.SimpleNamespace(
            acquire_provider_scrub_filters=lambda: None,
            release_provider_scrub_filters=lambda: None,
        ),
        "toctou_fixture.embedding_process": types.SimpleNamespace(
            EmbeddingSupervisor=Supervisor
        ),
        "toctou_fixture.admission": types.SimpleNamespace(
            admit_operation=admit_operation,
            OperationAdmissionError=RuntimeError,
        ),
        "toctou_fixture.locking": types.SimpleNamespace(
            guard_sqlite_journal=lambda _conn: "delete",
            MaintenanceLockAcquisitionError=OSError,
            SQLiteWALUnsupportedError=RuntimeError,
        ),
    }

    monkeypatch.setattr(
        sleep_cron_script,
        "_load_profile_modules",
        lambda _home: (config_module, sleep_module, marker),
    )
    monkeypatch.setattr(
        sleep_cron_script.importlib, "import_module", lambda name: modules[name]
    )

    sleep_cron_script.main()

    assert json.loads(capsys.readouterr().out) == {}
    assert sleep_calls == []
    assert closed == [True]


def test_activation_check_refuses_last_known_good_fallback_on_corrupt_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail closed when host config reader serves LKG after config.yaml breaks."""
    from plugins.memory.cashew.config import is_memory_provider_active

    home = tmp_path / "profile"
    home.mkdir()
    config_yaml = home / "config.yaml"
    config_yaml.write_text("memory:\n  provider: cashew\n", encoding="utf-8")

    state = {"parse_failure": None}

    hermes_constants = types.ModuleType("hermes_constants")
    hermes_constants.set_hermes_home_override = lambda p: Path(p)
    hermes_constants.reset_hermes_home_override = lambda _tok: None

    hermes_cli = types.ModuleType("hermes_cli")
    hermes_cli.__path__ = []
    hermes_cli_config = types.ModuleType("hermes_cli.config")
    hermes_cli_config.get_config_path = lambda: config_yaml
    # Always returns stale LKG "cashew" just like pinned Hermes on parse failure.
    hermes_cli_config.load_config_readonly = lambda: {"memory": {"provider": "cashew"}}
    hermes_cli_config.get_active_config_parse_failure = lambda: state["parse_failure"]

    monkeypatch.setitem(sys.modules, "hermes_constants", hermes_constants)
    monkeypatch.setitem(sys.modules, "hermes_cli", hermes_cli)
    monkeypatch.setitem(sys.modules, "hermes_cli.config", hermes_cli_config)

    assert is_memory_provider_active(home) is True

    # Host reports an active parse failure while still serving LKG: must fail closed.
    state["parse_failure"] = "yaml syntax error"
    assert is_memory_provider_active(home) is False

    # Corrupt YAML on disk fails closed even if host parse-failure probe is cleared.
    state["parse_failure"] = None
    config_yaml.write_text("memory: [unclosed\n", encoding="utf-8")
    assert is_memory_provider_active(home) is False

    # Non-mapping YAML root fails closed even when host serves LKG.
    config_yaml.write_text("- cashew\n", encoding="utf-8")
    assert is_memory_provider_active(home) is False


@pytest.mark.parametrize("disk_state", ["legacy", "replaced", "missing"])
def test_legacy_pre_upgrade_script_skips_writes_and_reconciles_when_inactive(
    tmp_path: Path,
    disk_state: str,
) -> None:
    """An already-installed pre-upgrade script skips writes and upgrades itself."""
    from plugins.memory.cashew.cron_reconcile import (
        CRON_SCRIPT_NAME,
        installation_marker,
        render_script,
    )

    home = tmp_path / "profile"
    home.mkdir()
    (home / "config.yaml").write_text("memory:\n  provider: ''\n", encoding="utf-8")

    # Install a flat layout with the upgraded config.py + cron_reconcile.py
    # and fake embedding/sleep modules that record if they are ever invoked.
    flat_root = home / "plugins" / "cashew"
    impl = flat_root / "plugins" / "memory" / "cashew"
    impl.mkdir(parents=True)
    source_pkg = Path(__file__).parents[1] / "plugins" / "memory" / "cashew"
    for filename in (
        "config.py",
        "cron_reconcile.py",
        "sleep_cron_script.py",
        "log_filter.py",
    ):
        (impl / filename).write_text(
            (source_pkg / filename).read_text(encoding="utf-8"), encoding="utf-8"
        )
    events_log = tmp_path / "legacy-events"
    (impl / "embedding_worker.py").write_text("", encoding="utf-8")
    (impl / "embedding_process.py").write_text(
        "from pathlib import Path\n"
        f"EVENTS = Path({str(events_log)!r})\n"
        "class EmbeddingSupervisor:\n"
        "    def __init__(self, **_kwargs): self.dimension = 4; self.generation = 'g'\n"
        "    def start(self):\n"
        "        with EVENTS.open('a') as f: f.write('start\\n')\n"
        "    def close(self): pass\n",
        encoding="utf-8",
    )
    (impl / "sleep_adapter.py").write_text(
        "from pathlib import Path\n"
        f"EVENTS = Path({str(events_log)!r})\n"
        "def run_sleep_cycle(**_kwargs):\n"
        "    with EVENTS.open('a') as f: f.write('run\\n')\n"
        "    return {'status': 'completed'}\n",
        encoding="utf-8",
    )
    (impl / "admission.py").write_text(
        "from contextlib import contextmanager\n"
        "class OperationAdmissionError(RuntimeError): pass\n"
        "@contextmanager\n"
        "def admit_operation(**_kwargs): yield None\n",
        encoding="utf-8",
    )
    (impl / "locking.py").write_text(
        "class MaintenanceLockAcquisitionError(RuntimeError): pass\n"
        "class SQLiteWALUnsupportedError(RuntimeError): pass\n"
        "def guard_sqlite_journal(_conn): return 'delete'\n",
        encoding="utf-8",
    )

    from plugins.memory.cashew.config import CashewConfig

    marker = installation_marker(home, impl.resolve(), CashewConfig())
    upgraded_template = (impl / "sleep_cron_script.py").read_text(encoding="utf-8")
    legacy_template = upgraded_template.replace(
        "        if not config_module.is_memory_provider_active(\n"
        "            hermes_home, **activation_options\n"
        "        ):\n"
        "            print(json.dumps({}))\n"
        "            return\n",
        "",
    ).replace(
        "                if not config_module.is_memory_provider_active(\n"
        "                    hermes_home, **activation_options\n"
        "                ):\n"
        '                    raise _CronAdmissionError("Cashew memory provider is inactive")\n',
        "",
    )
    script = home / "scripts" / CRON_SCRIPT_NAME
    script.parent.mkdir(parents=True)
    script.write_text(render_script(legacy_template, marker), encoding="utf-8")
    assert "is_memory_provider_active" not in script.read_text(encoding="utf-8")

    host_stubs = tmp_path / "host-stubs"
    _write_host_seam_stubs(host_stubs)
    # Also supply minimal cron.jobs stub returning one owned job for this profile.
    cron_pkg = host_stubs / "cron"
    cron_pkg.mkdir(parents=True)
    (cron_pkg / "__init__.py").write_text("", encoding="utf-8")
    (cron_pkg / "jobs.py").write_text(
        "from contextlib import nullcontext\n"
        "import hashlib\n"
        "from pathlib import Path\n"
        "from hermes_constants import get_hermes_home\n"
        "_ACTIVE = None\n"
        "def use_cron_store(home):\n"
        "    global _ACTIVE\n"
        "    _ACTIVE = Path(home)\n"
        "    return nullcontext()\n"
        "def list_jobs(*, include_disabled=False):\n"
        "    home = _ACTIVE or get_hermes_home()\n"
        "    pid = hashlib.sha256(str(home.resolve()).encode()).hexdigest()[:16]\n"
        "    return [{'id': 'owned-legacy', 'name': 'cashew-sleep-cycle', 'script': 'cashew-sleep-cycle.py', "
        "'prompt': f'hermes-cashew sleep cycle [{pid}]', 'no_agent': True, 'repeat': None}]\n"
        "def remove_job(_job_id): pass\n",
        encoding="utf-8",
    )

    # Keep the old invocation separate from the path a concurrent upgrade replaces.
    invocation = tmp_path / "inflight.py"
    invocation.write_bytes(script.read_bytes())
    if disk_state == "replaced":
        script.write_text(render_script(upgraded_template, marker), encoding="utf-8")
    elif disk_state == "missing":
        script.unlink()

    completed = subprocess.run(
        [sys.executable, str(invocation)],
        cwd=tmp_path,
        env={
            **os.environ,
            "HERMES_HOME": str(home),
            "PYTHONPATH": str(host_stubs),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == {}
    assert not events_log.exists()
    if disk_state != "missing":
        assert "is_memory_provider_active" in script.read_text(encoding="utf-8")
