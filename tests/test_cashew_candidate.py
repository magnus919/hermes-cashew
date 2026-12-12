"""Offline candidate and production identity checks."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from plugins.memory.cashew._vendor import verify

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "plugins/memory/cashew/_vendor"
FIXTURE = ROOT / "tests/fixtures/cashew-v1.2.1"
TAG = json.loads((FIXTURE / "CANDIDATE.json").read_text())


def _run(archive, *, commit=TAG["commit"], ref=TAG["ref"], digest=None, scratch=None):
    base = archive.parent
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/check-cashew-candidate.py"),
            "--archive",
            str(archive),
            "--sha256",
            digest or hashlib.sha256(archive.read_bytes()).hexdigest(),
            "--commit",
            commit,
            "--ref",
            ref,
            "--scratch",
            str(scratch or base / "scratch"),
        ],
        cwd=base,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "HOME": str(base / "home"),
            "HERMES_HOME": str(base / "profile"),
        },
    )
    report = json.loads(result.stdout)
    assert (result.returncode == 0) == report["eligible"], result.stderr
    return report


@pytest.fixture
def release(tmp_path):
    path = tmp_path / "release.tar.gz"
    with tarfile.open(path, "w:gz", pax_headers={"comment": TAG["commit"]}) as archive:
        archive.add(FIXTURE, arcname="cashew")
    return path


def test_prebounded_release_stops_before_import(release):
    report = _run(release)
    assert not report["eligible"]
    assert report["ref"] == TAG["ref"]
    for key, item in report["contracts"].items():
        assert item["status"] == (
            "fail" if key in {"bounded_sleep", "repair_caller_rollback"} else "not_run"
        )
    assert "journal_policy" in report["contracts"]["bounded_sleep"]["reason"]
    assert "repair_integrity" in report["contracts"]["repair_caller_rollback"]["reason"]
    assert not (release.parent / "scratch").exists()


def test_digest_precedes_unpack_and_import(release):
    digest = hashlib.sha256(release.read_bytes()).hexdigest()
    release.write_bytes(b"tampered")
    report = _run(release, digest=digest)
    assert not report["eligible"]
    assert all(
        "SHA-256 mismatch" in item["reason"] for item in report["contracts"].values()
    )
    assert not (release.parent / "scratch").exists()


def test_commit_and_resolved_destinations(release):
    alias = release.parent / "alias"
    alias.symlink_to(VENDOR)
    for options, reason in [
        ({"commit": verify.COMMIT}, "commit mismatch"),
        ({"scratch": alias}, "checkout"),
        ({"scratch": ROOT}, "checkout"),
        ({"scratch": release.parent / "profile/db"}, "HERMES_HOME"),
    ]:
        report = _run(release, **options)
        assert not report["eligible"]
        assert reason in report["contracts"]["bounded_sleep"]["reason"]


def test_verified_control(tmp_path):
    manifest = verify.verify(VENDOR)
    assert manifest["archive_sha256"] == verify.ARCHIVE_SHA256
    assert manifest["commit"] == verify.COMMIT
    # Restore the archive prefix from the verified, unrelocated source subset.
    path = tmp_path / "control.tar.gz"
    with (
        tarfile.open(VENDOR / "pristine-core.tar.gz") as source,
        tarfile.open(path, "w:gz", pax_headers={"comment": verify.COMMIT}) as archive,
    ):
        archive.add(VENDOR / "LICENSE", arcname="cashew/LICENSE")
        for member in source:
            stream = source.extractfile(member)
            member.name = "cashew/" + member.name
            archive.addfile(member, stream)
    report = _run(path, ref="composite", commit=verify.COMMIT)
    assert report["eligible"], report["contracts"]
    assert len(report["contracts"]) == 9
    assert all(item["status"] == "pass" for item in report["contracts"].values())
    assert set(tmp_path.iterdir()) == {path, tmp_path / "scratch"}
    candidate = next((tmp_path / "scratch").glob("*/plugins/memory/cashew/_vendor"))
    for name in manifest["files"]:
        assert (candidate / name).read_bytes() == (VENDOR / name).read_bytes()
    assert verify.verify(VENDOR) == manifest


def test_production_verifier_rejects_changed_copy(tmp_path):
    target = tmp_path / VENDOR.relative_to(ROOT)
    shutil.copytree(VENDOR, target)
    script = tmp_path / "scripts/verify-cashew-baseline.py"
    script.parent.mkdir()
    shutil.copy(ROOT / script.relative_to(tmp_path), script)
    sleep = target / "core/sleep.py"
    sleep.write_bytes(sleep.read_bytes() + b" ")
    result = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True
    )
    assert result.returncode != 0
    assert "differs from import-only relocation: core/sleep.py" in result.stderr
    verify.verify(VENDOR)
