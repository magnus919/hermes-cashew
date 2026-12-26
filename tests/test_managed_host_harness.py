"""Offline tests for the managed release lane's profile and fixture plumbing."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from integration.hermes_host import (
    fixture_python,
    isolated_env,
    write_embedding_fixture,
)


def test_clean_environment_ignores_ambient_profile_and_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HERMES_HOME", "/should-not-use")
    monkeypatch.setenv("HERMES_PROFILE", "other-profile")
    monkeypatch.setenv("SYNTHETIC_API_KEY", "do-not-copy")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    home = tmp_path / "profile"
    env = isolated_env(tmp_path, home, tmp_path / "synthetic-host")
    assert env["HERMES_HOME"] == str(home.resolve())
    assert env["HOME"] == str((tmp_path / "user").resolve())
    assert set(env).isdisjoint(
        {"HERMES_PROFILE", "SYNTHETIC_API_KEY", "GIT_CONFIG_COUNT"}
    )
    assert all(
        env[key] == "1"
        for key in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_DATASETS_OFFLINE")
    )
    with pytest.raises(ValueError, match="disposable Hermes home"):
        isolated_env(tmp_path, tmp_path.parent / "not-in-lane", tmp_path)


def test_worker_launcher_keeps_fixture_after_pythonpath_is_scrubbed(
    tmp_path: Path,
) -> None:
    root = tmp_path / "worker data"
    fixture = write_embedding_fixture(root)
    launcher = fixture_python(root, sys.executable, fixture, root)
    script = root / "fixture-probe.py"
    script.write_text(
        "import json, sys\n"
        "from sentence_transformers import SentenceTransformer\n"
        "m = SentenceTransformer('thenlper/gte-large')\n"
        "print(json.dumps([sys.executable, sys.prefix, list(m.encode(['one']).shape)]))\n",
        encoding="utf-8",
    )
    stdout = subprocess.check_output(
        [str(launcher), str(script)], env={}, text=True, timeout=30
    )
    executable, prefix, shape = json.loads(stdout)
    assert executable == str(launcher)
    assert prefix == sys.prefix
    assert shape == [1, 1024]


def test_worker_launcher_forwards_hermes_cron_isolation_flags(tmp_path: Path) -> None:
    fixture = write_embedding_fixture(tmp_path)
    launcher = fixture_python(tmp_path, sys.executable, fixture, tmp_path)
    script = tmp_path / "cron-registration.py"
    script.write_text(
        "import sys\n"
        "print(sys.flags.isolated, sys.flags.no_site, sys.dont_write_bytecode)\n",
        encoding="utf-8",
    )
    out = subprocess.check_output(
        [str(launcher), "-I", "-S", "-B", str(script)], env={}, text=True, timeout=30
    )
    assert out.strip() == "1 1 True"
