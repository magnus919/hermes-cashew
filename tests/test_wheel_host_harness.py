"""Offline tests for wheel-lane editable host provenance."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from integration import hermes_host, run_wheel_host


@pytest.fixture
def exact_tag(monkeypatch: pytest.MonkeyPatch) -> None:
    git_source = hermes_host._git_source

    def source_command(source: Path, *args: str) -> str:
        if args == ("rev-parse", "HEAD"):
            return hermes_host.HERMES_110_REVISION
        return git_source(source, *args)

    monkeypatch.setattr(hermes_host, "_git_source", source_command)
    monkeypatch.setitem(sys.modules, "hermes_host", hermes_host)


@pytest.mark.parametrize("input_path", [".env", "cron/jobs.py"])
@pytest.mark.parametrize("host_index", [0, 1])
def test_editable_preflight_rejects_contaminated_actual_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    input_path: str,
    host_index: int,
    exact_tag: None,
) -> None:
    reference = tmp_path / "reference"
    hosts = [
        run_wheel_host.HostInstallation(tmp_path / f"site{i}", tmp_path / f"host{i}")
        for i in range(2)
    ]
    for host in hosts:
        subprocess.run(["git", "init", "-q", str(host.source)], check=True, timeout=10)
        (host.source / ".git/info/exclude").write_text(".env\n*.egg-info/\n")
        metadata = host.source / "hermes_agent.egg-info"
        metadata.mkdir()
        (metadata / "PKG-INFO").touch()
    python_names = ["candidate-python", "previous-python"]
    monkeypatch.setattr(
        run_wheel_host,
        "_probe_editable_host",
        lambda python, **_kwargs: hosts[python_names.index(python)],
    )
    assert (
        run_wheel_host._verify_editable_hosts(
            reference, python_names, cwd=tmp_path, env={}
        )
        == hosts
    )
    with pytest.raises(
        ValueError, match="ignored source input: hermes_agent.egg-info/"
    ):
        hermes_host.verify_hermes_110(hosts[0].source)

    contamination = hosts[host_index].source / input_path
    contamination.parent.mkdir(exist_ok=True)
    contamination.touch()
    with pytest.raises(ValueError, match=input_path.replace(".", r"\.")):
        run_wheel_host._verify_editable_hosts(
            reference, python_names, cwd=tmp_path, env={}
        )


@pytest.mark.parametrize(
    "kind", ["unexpected-file", "metadata-symlink", "file-symlink"]
)
def test_editable_metadata_exception_only_allows_known_regular_files(
    tmp_path: Path, kind: str, exact_tag: None
) -> None:
    source = tmp_path / "editable-source"
    subprocess.run(["git", "init", "-q", str(source)], check=True, timeout=10)
    (source / ".git/info/exclude").write_text("*.egg-info/\n")
    metadata = source / "hermes_agent.egg-info"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "PKG-INFO").touch()
    if kind == "metadata-symlink":
        metadata.symlink_to(outside, target_is_directory=True)
    else:
        metadata.mkdir()
        if kind == "file-symlink":
            (metadata / "PKG-INFO").symlink_to(outside / "PKG-INFO")
        else:
            (metadata / "sitecustomize.py").touch()
    with pytest.raises(ValueError, match=r"hermes_agent\.egg-info"):
        hermes_host.verify_hermes_110(source, editable=True)
