"""Offline tests for the managed release lane's profile and fixture plumbing."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from integration.hermes_host import (
    _reject_ignored_source,
    _reject_masked_source,
    fixture_python,
    isolated_env,
    write_embedding_fixture,
)


@pytest.mark.parametrize("flag", ["--skip-worktree", "--assume-unchanged"])
def test_masked_tracked_source_is_rejected(tmp_path: Path, flag: str) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, timeout=30)

    git("init", "-q")
    (tmp_path / "tracked.py").write_text("VALUE = 1\n")
    git("add", "tracked.py")
    _reject_masked_source(tmp_path)
    git("update-index", flag, "tracked.py")
    (tmp_path / "tracked.py").write_text("VALUE = 2\n")
    with pytest.raises(ValueError, match="masked in the Git index: tracked.py"):
        _reject_masked_source(tmp_path)


def test_only_dependency_virtualenv_may_be_ignored_in_host_checkout(
    tmp_path: Path,
) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=30)
    (tmp_path / ".git/info/exclude").write_text(".venv\n-generated.py\n")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv/bootstrap.py").touch()
    _reject_ignored_source(tmp_path)
    (tmp_path / "-generated.py").touch()
    with pytest.raises(ValueError, match="ignored source input: -generated.py"):
        _reject_ignored_source(tmp_path)


@pytest.mark.parametrize("name", ["home", "user", "runtime"])
def test_reused_lane_refuses_symlinks_to_outside_paths(
    tmp_path: Path, name: str
) -> None:
    root, outside = tmp_path / "lane", tmp_path / "outside"
    root.mkdir()
    (root / name).symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="disposable"):
        isolated_env(root, root / "home", tmp_path)
    assert not outside.exists()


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
