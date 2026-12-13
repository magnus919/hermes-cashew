"""Offline candidate and production identity checks."""

import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import pytest

from plugins.memory.cashew._vendor import verify
from scripts.cashew_archive import PRISTINE_GZIP_HEADER, pack_pristine

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "plugins/memory/cashew/_vendor"
FIXTURE = ROOT / "tests/fixtures/cashew-v1.2.1"
TAG = json.loads((FIXTURE / "CANDIDATE.json").read_text())
_DEFAULT_HERMES_HOME = object()


def _run(
    archive,
    *,
    commit=TAG["commit"],
    ref=TAG["ref"],
    digest=None,
    scratch=None,
    home=None,
    hermes_home=_DEFAULT_HERMES_HOME,
):
    base = archive.parent
    env = {
        **os.environ,
        "HOME": str(home if home is not None else base / "home"),
    }
    if hermes_home is _DEFAULT_HERMES_HOME:
        env["HERMES_HOME"] = str(base / "profile")
    elif hermes_home is None:
        env.pop("HERMES_HOME", None)
    else:
        env["HERMES_HOME"] = str(hermes_home)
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
            str(scratch if scratch is not None else base / "scratch"),
        ],
        cwd=base,
        capture_output=True,
        text=True,
        env=env,
    )
    report = json.loads(result.stdout)
    assert (result.returncode == 0) == report["eligible"], result.stderr
    return report


def _control_archive(tmp_path, *, name="control.tar.gz", mutate=None):
    # Restore the archive prefix from the verified, unrelocated source subset.
    path = tmp_path / name
    with (
        tarfile.open(VENDOR / "pristine-core.tar.gz") as source,
        tarfile.open(path, "w:gz", pax_headers={"comment": verify.COMMIT}) as archive,
    ):
        archive.add(VENDOR / "LICENSE", arcname="cashew/LICENSE")
        for member in source:
            stream = source.extractfile(member)
            assert stream is not None
            payload = stream.read()
            if mutate is not None:
                payload = mutate(member.name, payload)
            info = tarfile.TarInfo("cashew/" + member.name)
            info.size = len(payload)
            info.mode = member.mode
            archive.addfile(info, io.BytesIO(payload))
    return path


@pytest.fixture
def external_tmp(tmp_path):
    if not tmp_path.resolve().is_relative_to(ROOT):
        yield tmp_path
        return
    with tempfile.TemporaryDirectory(
        prefix="cashew-candidate-", dir="/tmp"
    ) as directory:
        yield Path(directory)


@pytest.fixture
def release(external_tmp):
    path = external_tmp / "release.tar.gz"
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
        ({"scratch": release.parent / "home/.hermes/db"}, "~/.hermes"),
    ]:
        report = _run(release, **options)
        assert not report["eligible"]
        assert reason in report["contracts"]["bounded_sleep"]["reason"]
    assert not (release.parent / "profile").exists()
    assert not (release.parent / "home/.hermes").exists()


def test_scratch_rejects_default_and_configured_hermes_home_before_creation(
    external_tmp,
):
    # Use a passing control archive so preflight would proceed to scratch creation
    # if destination validation missed either default ~/.hermes or alternate HERMES_HOME.
    control = _control_archive(external_tmp)
    home = external_tmp / "home"
    alt_home = external_tmp / "alt-hermes"
    default_hermes = home / ".hermes"
    default_link = external_tmp / "link-default"
    alt_link = external_tmp / "link-alt"
    default_link.symlink_to(default_hermes / "scratch")
    alt_link.symlink_to(alt_home / "scratch")

    for scratch, hermes_home in [
        (default_hermes, alt_home),
        (default_hermes / "scratch", alt_home),
        ("~/.hermes/scratch", alt_home),
        (default_link, alt_home),
        (alt_home, alt_home),
        (alt_home / "scratch", alt_home),
        (alt_link, alt_home),
        (default_hermes / "scratch", None),
    ]:
        report = _run(
            control,
            ref="composite",
            commit=verify.COMMIT,
            scratch=scratch,
            home=home,
            hermes_home=hermes_home,
        )
        assert not report["eligible"]
        assert all(
            item["status"] == "not_run"
            and "~/.hermes" in item["reason"]
            and "HERMES_HOME" in item["reason"]
            for item in report["contracts"].values()
        )
        assert not default_hermes.exists()
        assert not alt_home.exists()


def test_verified_control(external_tmp):
    manifest = verify.verify(VENDOR)
    assert manifest["archive_sha256"] == verify.ARCHIVE_SHA256
    assert manifest["commit"] == verify.COMMIT
    path = _control_archive(external_tmp)
    report = _run(path, ref="composite", commit=verify.COMMIT)
    assert report["eligible"], report["contracts"]
    assert len(report["contracts"]) == 9
    assert all(item["status"] == "pass" for item in report["contracts"].values())
    assert set(external_tmp.iterdir()) == {path, external_tmp / "scratch"}
    candidate = next((external_tmp / "scratch").glob("*/plugins/memory/cashew/_vendor"))
    for name in manifest["files"]:
        assert (candidate / name).read_bytes() == (VENDOR / name).read_bytes()
    assert verify.verify(VENDOR) == manifest


@pytest.mark.parametrize(
    ("label", "old", "new"),
    [
        (
            "ignore-limit",
            b"ids = _select_cycle_node_ids(conn, limit)",
            b"ids = _select_cycle_node_ids(conn, None)",
        ),
        (
            "ignore-max-edges",
            b"max_edges=max_edges,",
            b"max_edges=None,",
        ),
    ],
)
def test_bounded_sleep_mutation_proof(external_tmp, label, old, new):
    # Preserve the run_sleep_cycle signature so static preflight passes and
    # the dynamic bounded_sleep contract must catch the unbounded behavior.
    mutated = False

    def mutate(name, payload):
        nonlocal mutated
        if name == "core/sleep.py":
            assert old in payload
            mutated = True
            return payload.replace(old, new, 1)
        return payload

    path = _control_archive(external_tmp, name=f"{label}.tar.gz", mutate=mutate)
    assert mutated
    report = _run(path, ref=label, commit=verify.COMMIT)
    assert not report["eligible"]
    assert report["contracts"]["bounded_sleep"]["status"] == "fail"


def test_pristine_pack_uses_deterministic_gzip_header():
    committed = (VENDOR / "pristine-core.tar.gz").read_bytes()
    files = {}
    with tarfile.open(fileobj=io.BytesIO(committed), mode="r:gz") as archive:
        for member in archive.getmembers():
            stream = archive.extractfile(member)
            assert stream is not None
            files[member.name] = stream.read()
    rebuilt = pack_pristine(files)
    assert rebuilt[:10] == PRISTINE_GZIP_HEADER
    assert gzip.decompress(rebuilt) == gzip.decompress(committed)
    assert hashlib.sha256(rebuilt).hexdigest() == verify.PRISTINE_SHA256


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
