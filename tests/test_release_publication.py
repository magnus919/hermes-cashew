"""Verify exact public artifact parity with synthetic destinations."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify-release-publication.py"
SPEC = importlib.util.spec_from_file_location("verify_release_publication", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
publication = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publication)
require_promoted_files = publication.require_promoted_files
verify_managed = publication.verify_managed
TAG = "v0.11.0"
SHA = "a" * 40
WHEEL = "hermes_cashew-0.11.0-py3-none-any.whl"
SDIST = "hermes_cashew-0.11.0.tar.gz"
API = publication.GITHUB_API
WARNING = (
    "**Managed GitHub v0.10.3 upgrades: backup and manual cron migration required.** "
    "Before replacing the plugin, stop the target profile and all writers to its scheduler "
    "store. Select the target with explicit `--profile` and verify its resolved home. "
    "Verify a restorable backup of the exact prior pin and archive, profile and memory "
    "(including any custom graph), full job ID, schedule, next run, enabled state, "
    "and original script bytes.\n\n"
    "Cashew does not adopt an unmarked sleep job automatically. Manually transition only "
    "the exact prior Cashew job when its owner and private script are verified. Stop if "
    "a job or script reference is shared, unknown, or ambiguous. Do not rewrite the shared "
    "script or create a second job. Follow the [cron migration and rollback guide]"
    f"(https://github.com/magnus919/hermes-cashew/blob/{SHA}/"
    "docs/cron-upgrade.md#migrate-an-unmarked-sleep-job).\n\n"
    "Do not use stock Hermes backup/import as a named-profile restore pair. Stock Hermes "
    "v1.1.0 import can install or start a gateway even when none is running. Use a verified "
    "offline restore plan. Limit any stock-import rehearsal to a disposable, isolated "
    "environment with a verified service guard. Do not use it to restore live/default homes "
    "or named profiles. If the upgrade fails, restore the exact prior code, scheduler state, "
    "script and memory, and verify the restoration before resuming. The PyPI 0.10.2 wheel "
    "upgrade is a separate path."
)
GENERATED = "## What's Changed\n- A generated note"
NOTES = f"{WARNING}\n\n{GENERATED}"


@pytest.fixture
def public(tmp_path, monkeypatch):
    content = {WHEEL: b"synthetic wheel dist", SDIST: b"synthetic sdist dist"}
    for filename, data in content.items():
        (tmp_path / filename).write_bytes(data)
    expected = publication.expected_files(tmp_path, "0.11.0")
    metadata = {
        f"{API}/git/ref/tags/{TAG}": {
            "ref": f"refs/tags/{TAG}",
            "object": {"type": "tag", "sha": "b" * 40},
        },
        f"{API}/git/tags/{'b' * 40}": {
            "sha": "b" * 40,
            "tag": TAG,
            "object": {"type": "commit", "sha": SHA},
        },
    }
    pypi = {
        "info": {"name": "hermes-cashew", "version": "0.11.0"},
        "urls": [],
    }
    github = {
        "tag_name": TAG,
        "draft": False,
        "prerelease": False,
        "assets": [],
        "body": NOTES,
    }
    blobs = {}
    for filename, file in expected.items():
        pypi_url = f"https://files.pythonhosted.org/packages/{filename}"
        github_url = (
            f"https://github.com/{publication.REPO}/releases/download/{TAG}/{filename}"
        )
        pypi["urls"].append(
            {
                "filename": filename,
                "size": file.size,
                "digests": {"sha256": file.sha256},
                "url": pypi_url,
                "yanked": False,
            }
        )
        github["assets"].append(
            {
                "name": filename,
                "size": file.size,
                "digest": f"sha256:{file.sha256}",
                "browser_download_url": github_url,
                "state": "uploaded",
            }
        )
        blobs[pypi_url] = blobs[github_url] = content[filename]
    metadata["https://pypi.org/pypi/hermes-cashew/0.11.0/json"] = pypi
    metadata[f"{API}/releases/tags/{TAG}"] = github
    fetched = []

    def fetch(url, hosts, limit):
        publication.validate_url(url, hosts)
        fetched.append(url)
        assert limit == len(blobs[url])
        yield blobs[url]

    monkeypatch.setattr(publication, "public_json", lambda url, _host: metadata[url])
    monkeypatch.setattr(publication, "fetch", fetch)
    return expected, pypi, github, metadata, blobs, fetched


def test_public_verifier_reads_exact_files_on_both_destinations(public):
    expected, _, github, metadata, blobs, fetched = public
    github["assets"][0].pop("digest")
    publication.verify_public(TAG, SHA, expected, False)
    assert len(fetched) == 2 and all("pythonhosted.org" in url for url in fetched)
    fetched.clear()
    publication.verify_public(TAG, SHA, expected, True)
    assert set(fetched) == set(blobs) and len(fetched) == 4
    metadata[f"{API}/git/ref/tags/{TAG}"]["object"] = {"type": "commit", "sha": SHA}
    publication.verify_public(TAG, SHA, expected, True)


@pytest.mark.parametrize(
    ("source", "names", "message"),
    [
        ("pypi", "urls", "PyPI"),
        ("github", "assets", "GitHub"),
    ],
)
def test_public_extra_duplicate_missing_or_bad_bytes_never_pass(
    public, source, names, message
):
    expected, pypi, github, _, blobs, _ = public
    records = (pypi if source == "pypi" else github)[names]
    extra = records[0].copy()
    key = "filename" if source == "pypi" else "name"
    extra[key] = "unexpected.tgz"
    for row in (extra, records[0]):
        records.append(row)
        with pytest.raises(
            ValueError, match=f"{message} returned unexpected or duplicate"
        ):
            publication.verify_public(TAG, SHA, expected, True)
        records.pop()
    removed = records.pop()
    with pytest.raises(
        publication.NotAvailableError, match=f"{message} does not yet list both"
    ):
        publication.verify_public(TAG, SHA, expected, True)
    records.append(removed)
    url = removed["url"] if source == "pypi" else removed["browser_download_url"]
    blobs[url] = b"?" * removed["size"]
    with pytest.raises(ValueError, match=f"{message} bytes mismatch"):
        publication.verify_public(TAG, SHA, expected, True)


def test_version_tag_draft_and_declared_digests_fail_closed(public):
    expected, pypi, github, metadata, _, _ = public
    commit = metadata[f"{API}/git/tags/{'b' * 40}"]["object"]
    commit["sha"] = "f" * 40
    with pytest.raises(ValueError, match="public tag"):
        publication.verify_public(TAG, SHA, expected, True)
    commit["sha"] = SHA
    github["draft"] = True
    with pytest.raises(ValueError, match="published stable"):
        publication.verify_public(TAG, SHA, expected, True)
    github["draft"] = False
    pypi["info"]["version"] = "0.10.2"
    with pytest.raises(ValueError, match="PyPI did not identify"):
        publication.verify_public(TAG, SHA, expected, True)
    pypi["info"]["version"] = "0.11.0"
    github["assets"][0]["digest"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="GitHub digest mismatch"):
        publication.verify_public(TAG, SHA, expected, True)
    pypi["urls"][0]["digests"]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="PyPI digest mismatch"):
        publication.verify_public(TAG, SHA, expected, True)


def test_bounded_retries_only_for_availability():
    calls, sleeps = [], []

    def missing():
        calls.append(None)
        raise publication.NotAvailableError("missing")

    with pytest.raises(ValueError, match="did not become available"):
        publication.wait_for_public(missing, sleeps.append)
    assert sleeps == [3, 6, 12, 24] and len(calls) == 5
    calls.clear()
    sleeps.clear()

    def finally_available():
        if not calls:
            missing()

    publication.wait_for_public(finally_available, sleeps.append)
    assert sleeps == [3]
    sleeps.clear()

    def mismatch():
        raise ValueError("different bytes")

    with pytest.raises(ValueError, match="different bytes"):
        publication.wait_for_public(mismatch, sleeps.append)
    assert not sleeps


def test_rejects_wrong_and_extra_local_dist_files(tmp_path):
    (tmp_path / WHEEL).write_bytes(b"wheel")
    (tmp_path / SDIST).write_bytes(b"sdist")
    (tmp_path / "checksums.txt").write_bytes(b"extra")
    with pytest.raises(ValueError, match="exactly the release wheel and sdist"):
        publication.expected_files(tmp_path, "0.11.0")
    (tmp_path / "checksums.txt").unlink()
    (tmp_path / SDIST).unlink()
    (tmp_path / SDIST).symlink_to(tmp_path / WHEEL)
    with pytest.raises(ValueError, match="regular dist files"):
        publication.expected_files(tmp_path, "0.11.0")


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/file",
        "https://github.com.evil.example/file",
        "https://username@github.com/file",
        "https://github.com:443/file",
    ],
)
def test_public_url_cannot_leave_expected_https_host(url):
    with pytest.raises(ValueError, match="unexpected public download URL"):
        publication.validate_url(url, publication.GITHUB_FILES)


def test_download_transport_checks_redirects_and_bounds_response(monkeypatch):
    remote = "https://github.com/file"
    safe_redirect = "https://release-assets.githubusercontent.com/file?signature=opaque"

    class Opener:
        def open(self, request, timeout):
            assert request.header_items() == [
                ("User-agent", "hermes-cashew-release-gate"),
                ("Cache-control", "no-cache"),
            ]
            assert timeout == 5
            return io.BytesIO(b"four")

    def make_opener(handler):
        request = Request(remote)
        redirect = handler.redirect_request(request, None, 302, "", {}, safe_redirect)
        assert redirect.full_url == safe_redirect
        assert "Authorization" not in redirect.headers
        with pytest.raises(ValueError, match="unexpected public download URL"):
            handler.redirect_request(
                request, None, 302, "", {}, "https://example.invalid"
            )
        return Opener()

    monkeypatch.setattr(publication, "build_opener", make_opener)
    assert b"".join(publication.fetch(remote, publication.GITHUB_FILES, 4)) == b"four"
    with pytest.raises(ValueError, match="exceeded the expected response size"):
        list(publication.fetch(remote, publication.GITHUB_FILES, 3))


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (404, publication.NotAvailableError),
        (503, publication.NotAvailableError),
        (403, ValueError),
    ],
)
def test_download_transport_distinguishes_unavailability(monkeypatch, status, error):
    class Opener:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, status, "", {}, None)

    monkeypatch.setattr(publication, "build_opener", lambda *_: Opener())
    with pytest.raises(error, match=f"HTTP {status}"):
        list(publication.fetch("https://github.com/file", publication.GITHUB_FILES, 3))


@pytest.fixture
def draft_service(public, tmp_path, monkeypatch):
    monkeypatch.setattr(publication, "require_promoted_files", lambda *args: None)
    expected, _, github, _, _, _ = public
    calls = []
    state = {
        "draft": {
            **github,
            "id": 42,
            "target_commitish": "main",
            "name": TAG,
            "draft": True,
            "assets": [],
        },
        "listing": [],
        "approval": None,
        "tag_after_upload": None,
    }
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "output"))
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "2")

    def live_tag(tag, sha):
        calls.append(("tag", tag, sha))
        if state.get("deleted"):
            raise publication.NotAvailableError("tag returned HTTP 404")
        if state.get("moved"):
            raise ValueError("public tag does not resolve to the release SHA")

    def managed(stage, *, defer=False):
        calls.append(("managed", stage))
        if state.get("approval"):
            raise ValueError(state["approval"])

    def default_head(sha):
        calls.append(("default", sha))
        if state.get("advanced_main"):
            raise ValueError("release SHA is not the current default-branch head")

    def github_json(url, *, method="GET", body=None):
        calls.append((method, url))
        if url.endswith("/releases?per_page=100&page=1"):
            return state["listing"]
        if url.endswith("/releases") and method == "POST":
            assert body == {
                "tag_name": TAG,
                "target_commitish": SHA,
                "name": TAG,
                "draft": True,
                "prerelease": False,
                "generate_release_notes": True,
                "body": WARNING + "\n\n",
            }
            state["listing"].append({"id": 42, "tag_name": TAG, "draft": True})
        elif url.endswith("/releases/42") and method == "PATCH":
            assert body == {"draft": False}
            return {**state["draft"], "draft": False, **state.get("patch_response", {})}
        else:
            assert url.endswith("/releases/42") and method == "GET"
        return state["draft"]

    def github_request(url, limit, **kwargs):
        if kwargs.get("upload"):
            filename = url.split("?name=")[1]
            assert kwargs["method"] == "POST"
            assert url.startswith(f"{publication.GITHUB_UPLOADS}/releases/42/assets?")
            assert kwargs["data"] == (tmp_path / filename).read_bytes()
            row = next(row for row in github["assets"] if row["name"] == filename)
            asset_id = len(state["draft"]["assets"]) + 100
            row = {**row, "id": asset_id, "url": f"{API}/releases/assets/{asset_id}"}
            state["draft"]["assets"].append(row)
            calls.append(("upload", filename))
            if len(state["draft"]["assets"]) == 2 and state["tag_after_upload"]:
                state[state["tag_after_upload"]] = True
            yield json.dumps(row).encode()
        else:
            assert kwargs["binary"]
            row = next(row for row in state["draft"]["assets"] if row["url"] == url)
            data = (tmp_path / row["name"]).read_bytes()
            calls.append(("download", row["name"]))
            assert limit == len(data)
            yield state.get("override_bytes", data)

    monkeypatch.setattr(publication, "verify_tag", live_tag)
    monkeypatch.setattr(publication, "verify_managed", managed)
    monkeypatch.setattr(publication, "require_default_head", default_head)
    monkeypatch.setattr(publication, "github_json", github_json)
    monkeypatch.setattr(publication, "github_request", github_request)
    return expected, state, calls


def test_exact_id_staging_and_public_transition(tmp_path, draft_service):
    expected, _, calls = draft_service
    publication.prepare_pypi(TAG, SHA)
    assert calls == [
        ("tag", TAG, SHA),
        ("managed", "pypi"),
        ("default", SHA),
        ("tag", TAG, SHA),
    ]
    calls.clear()
    publication.stage_draft(TAG, SHA, expected, tmp_path)
    assert (tmp_path / "output").read_text() == "release-id=42\n"
    create_idx = calls.index(("POST", f"{API}/releases"))
    assert calls[create_idx - 3 : create_idx] == [
        ("managed", "github"),
        ("default", SHA),
        ("tag", TAG, SHA),
    ]
    assert {call[1] for call in calls[create_idx + 1 :] if call[0] == "upload"} == {
        WHEEL,
        SDIST,
    }
    calls.clear()
    publication.publish_draft(TAG, SHA, expected, 42)
    assert {call[1] for call in calls if call[0] == "download"} == {WHEEL, SDIST}
    assert calls[-6:] == [
        ("managed", "github"),
        ("default", SHA),
        ("GET", f"{API}/releases?per_page=100&page=1"),
        ("GET", f"{API}/releases/42"),
        ("tag", TAG, SHA),
        ("PATCH", f"{API}/releases/42"),
    ]


@pytest.mark.parametrize(
    "body",
    [
        None,
        GENERATED,
        WARNING[:100] + "\n\n" + GENERATED,
        NOTES.replace(SHA, "b" * 40),
        f"{GENERATED}\n\n{WARNING}",
        WARNING + " \n\n",
        WARNING + "lookalike suffix",
    ],
)
@pytest.mark.parametrize("phase", ["create", "draft", "reread", "patch", "public"])
def test_upgrade_warning_is_required_at_each_github_boundary(
    tmp_path, monkeypatch, public, draft_service, phase, body
):
    expected, state, calls = draft_service
    error = "upgrade warning prefix|generated notes suffix|draft changed"
    if phase == "public":
        public[2]["body"] = body
        with pytest.raises(ValueError, match=error):
            publication.verify_public(TAG, SHA, expected, True)
        return
    if phase == "create":
        state["draft"]["body"] = body
        with pytest.raises(ValueError, match=error):
            publication.stage_draft(TAG, SHA, expected, tmp_path)
        assert not any(call[0] == "upload" for call in calls)
        assert not (tmp_path / "output").exists()
        return

    publication.stage_draft(TAG, SHA, expected, tmp_path)
    calls.clear()
    if phase == "draft":
        state["draft"]["body"] = body
    elif phase == "reread":
        monkeypatch.setattr(
            publication,
            "verify_managed",
            lambda _, **kwargs: state["draft"].update(body=body),
        )
    else:
        state["patch_response"] = {"body": body}
    with pytest.raises(ValueError, match=error):
        publication.publish_draft(TAG, SHA, expected, 42)
    assert any(call[0] == "PATCH" for call in calls) == (phase == "patch")
    if phase == "draft":
        assert not any(call[0] == "download" for call in calls)


def test_other_stable_tag_keeps_legacy_generated_notes_behavior():
    assert publication.upgrade_warning("v0.12.0", SHA) is None
    publication.require_release_notes({"body": GENERATED}, "v0.12.0", SHA)


@pytest.mark.parametrize(
    "failure",
    [
        "absent",
        "stale",
        "tag",
        "sha",
        "release_id",
        "run_id",
        "attempt",
        "bad-digest",
        "different-digest",
    ],
)
def test_wrong_local_notes_receipt_blocks_publication(
    tmp_path, monkeypatch, draft_service, failure
):
    expected, _, calls = draft_service
    publication.stage_draft(TAG, SHA, expected, tmp_path)
    receipt = tmp_path / "release-notes-123-2-42.json"
    if failure == "absent":
        receipt.unlink()
    elif failure == "stale":
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "3")
    else:
        data = json.loads(receipt.read_text())
        if failure in {"bad-digest", "different-digest"}:
            data["body_sha256"] = (
                "not a digest" if failure == "bad-digest" else "0" * 64
            )
        else:
            data[failure] = 43 if failure == "release_id" else "wrong"
        receipt.write_text(json.dumps(data))
    calls.clear()
    with pytest.raises(
        (OSError, ValueError), match="release-notes|receipt|body changed"
    ):
        publication.publish_draft(TAG, SHA, expected, 42)
    assert not any(call[0] in {"download", "PATCH"} for call in calls)


@pytest.mark.parametrize("phase", ["draft", "patch", "public"])
def test_generated_suffix_must_match_original_receipt(
    tmp_path, monkeypatch, public, draft_service, phase
):
    expected, state, calls = draft_service
    publication.stage_draft(TAG, SHA, expected, tmp_path)
    calls.clear()
    changed = NOTES.replace("A generated note", "A different note")
    if phase == "public":
        dist = tmp_path / "dist"
        dist.mkdir()
        for filename in expected:
            (dist / filename).write_bytes((tmp_path / filename).read_bytes())
        public[2].update(id=42)
        monkeypatch.syspath_prepend(str(SCRIPT.parent))
        event = tmp_path / "event.json"
        event.write_text(
            json.dumps(
                {
                    "ref": f"refs/tags/{TAG}",
                    "after": "b" * 40,
                    "created": True,
                    "deleted": False,
                    "forced": False,
                }
            )
        )
        for key, value in {
            "GITHUB_REF_NAME": TAG,
            "GITHUB_SHA": SHA,
            "GITHUB_REPOSITORY": publication.REPO,
            "GITHUB_EVENT_NAME": "push",
            "GITHUB_EVENT_PATH": str(event),
        }.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                str(SCRIPT),
                "--dist",
                str(dist),
                "--include-github",
                "--release-id",
                "42",
            ],
        )
        publication.main()
        public[2]["body"] = changed
        with pytest.raises(SystemExit, match="body changed since generation"):
            publication.main()
        return
    if phase == "draft":
        state["draft"]["body"] = changed
    else:
        state["patch_response"] = {"body": changed}
    with pytest.raises(ValueError, match="body changed since generation"):
        publication.publish_draft(TAG, SHA, expected, 42)
    assert any(call[0] == "PATCH" for call in calls) == (phase == "patch")


def test_pre_pypi_renders_exact_candidate_guide_offline(draft_service):
    assert publication.upgrade_warning(TAG, SHA) == WARNING
    guide = SCRIPT.parents[1] / "docs/cron-upgrade.md"
    assert "## Migrate an unmarked sleep job" in guide.read_text().splitlines()
    publication.prepare_pypi(TAG, SHA)


@pytest.mark.parametrize("problem", ["heading", "link"])
def test_pre_pypi_rejects_invalid_candidate_guide(
    tmp_path, monkeypatch, draft_service, problem
):
    if problem == "heading":
        monkeypatch.setattr(
            publication, "__file__", str(tmp_path / "scripts/verify.py")
        )
        (tmp_path / "docs").mkdir()
        (tmp_path / "docs/cron-upgrade.md").write_text("## Wrong heading\n")
    else:
        monkeypatch.setattr(
            publication,
            "upgrade_warning",
            lambda tag, sha: WARNING.replace(SHA, "b" * 40),
        )
    with pytest.raises(ValueError, match="exact candidate"):
        publication.prepare_pypi(TAG, SHA)


@pytest.mark.parametrize("failure", ["moved", "deleted", "revoked", "expired"])
def test_no_public_transition_after_upload_tag_or_approval_change(
    tmp_path, draft_service, failure
):
    expected, state, calls = draft_service
    if failure in {"moved", "deleted"}:
        state["tag_after_upload"] = failure
    publication.stage_draft(TAG, SHA, expected, tmp_path)
    if failure in {"revoked", "expired"}:
        state["approval"] = f"approval {failure}"
    with pytest.raises(
        (ValueError, publication.NotAvailableError), match="SHA|404|approval"
    ):
        publication.publish_draft(TAG, SHA, expected, 42)
    assert not any(call[0] == "PATCH" for call in calls)


@pytest.mark.parametrize("phase", ["pypi", "stage", "publish"])
@pytest.mark.parametrize("moved", [True, False])
def test_final_tag_check_fails_after_managed_verification(
    tmp_path,
    monkeypatch,
    draft_service,
    phase,
    moved,
):
    expected, state, calls = draft_service
    if phase == "publish":
        publication.stage_draft(TAG, SHA, expected, tmp_path)
    calls.clear()

    def change_tag(_stage, *, defer):
        state["moved" if moved else "deleted"] = True

    monkeypatch.setattr(publication, "verify_managed", change_tag)
    with pytest.raises((ValueError, publication.NotAvailableError), match="SHA|404"):
        if phase == "pypi":
            publication.prepare_pypi(TAG, SHA)
        elif phase == "stage":
            publication.stage_draft(TAG, SHA, expected, tmp_path)
        else:
            publication.publish_draft(TAG, SHA, expected, 42)
    assert not any(call[0] in {"POST", "PATCH"} for call in calls)


@pytest.mark.parametrize(
    "problem", ["id", "tag", "partial", "bytes", "ambiguous", "public"]
)
def test_wrong_or_incomplete_draft_never_becomes_public(
    tmp_path, draft_service, problem
):
    expected, state, calls = draft_service
    publication.stage_draft(TAG, SHA, expected, tmp_path)
    draft = state["draft"]
    if problem == "id":
        draft["id"] = 43
    elif problem == "tag":
        draft["tag_name"] = "v0.10.2"
    elif problem == "partial":
        draft["assets"].pop()
    elif problem == "bytes":
        state["override_bytes"] = b"unexpected"
    elif problem == "ambiguous":
        state["listing"].append({"id": 43, "tag_name": TAG, "draft": True})
    else:
        state["listing"][0]["draft"] = False
    with pytest.raises(
        (ValueError, publication.NotAvailableError), match="exact|bytes|list both"
    ):
        publication.publish_draft(TAG, SHA, expected, 42)
    assert not any(call[0] == "PATCH" for call in calls)


@pytest.mark.parametrize(
    "change", ["asset-id", "missing-asset", "notes", "id", "tag", "state"]
)
def test_reread_rejects_changes_during_live_admission(
    tmp_path, monkeypatch, draft_service, change
):
    expected, state, calls = draft_service
    publication.stage_draft(TAG, SHA, expected, tmp_path)

    def concurrent_edit(_stage, *, defer):
        draft = state["draft"]
        if change == "asset-id":
            draft["assets"][0]["id"] = 555
            draft["assets"][0]["url"] = f"{API}/releases/assets/555"
        elif change == "missing-asset":
            draft["assets"].pop()
        elif change == "notes":
            draft["body"] = NOTES.replace("A generated note", "A different note")
        elif change == "id":
            draft["id"] = 555
        elif change == "tag":
            draft["tag_name"] = "v0.10.2"
        else:
            draft["draft"] = False

    monkeypatch.setattr(publication, "verify_managed", concurrent_edit)
    with pytest.raises(ValueError, match="exact release ID|draft changed"):
        publication.publish_draft(TAG, SHA, expected, 42)
    assert not any(call[0] == "PATCH" for call in calls)


def test_reread_ignores_download_count_and_existing_tag_target_echo(
    tmp_path,
    monkeypatch,
    draft_service,
):
    expected, state, calls = draft_service
    publication.stage_draft(TAG, SHA, expected, tmp_path)

    def update_echo_and_counters(_stage, *, defer):
        state["draft"]["target_commitish"] = SHA
        state["draft"]["assets"][0]["download_count"] = 9
        state["draft"]["assets"].reverse()

    monkeypatch.setattr(publication, "verify_managed", update_echo_and_counters)
    publication.publish_draft(TAG, SHA, expected, 42)
    assert ("PATCH", f"{API}/releases/42") in calls


@pytest.mark.parametrize("phase", ["pypi", "stage", "publish"])
def test_current_default_head_is_required_before_each_promotion(
    tmp_path, draft_service, phase
):
    expected, state, calls = draft_service
    if phase == "publish":
        publication.stage_draft(TAG, SHA, expected, tmp_path)
    calls.clear()
    state["advanced_main"] = True
    with pytest.raises(ValueError, match="current default-branch head"):
        if phase == "pypi":
            publication.prepare_pypi(TAG, SHA)
        elif phase == "stage":
            publication.stage_draft(TAG, SHA, expected, tmp_path)
        else:
            publication.publish_draft(TAG, SHA, expected, 42)
    assert not any(call[0] in {"POST", "PATCH"} for call in calls)


def test_default_head_validates_the_live_default_branch_and_ref(monkeypatch):
    repository = {"default_branch": "main"}
    ref = {"ref": "refs/heads/main", "object": {"type": "commit", "sha": SHA}}
    metadata = {API: repository, f"{API}/git/ref/heads/main": ref}
    monkeypatch.setattr(publication, "public_json", lambda url, host: metadata[url])
    publication.require_default_head(SHA)
    ref["object"]["sha"] = "f" * 40
    with pytest.raises(ValueError, match="current default-branch head"):
        publication.require_default_head(SHA)
    repository["default_branch"] = "other-branch"
    with pytest.raises(ValueError, match="canonical default branch"):
        publication.require_default_head(SHA)


@pytest.mark.parametrize(
    "listing",
    [
        [{"id": 91, "draft": True, "tag_name": TAG}],
        [{"id": 91, "draft": False, "tag_name": TAG}],
        [{"id": 91, "draft": None, "tag_name": TAG}],
        {"error": "unknown response"},
    ],
)
def test_preexisting_or_ambiguous_draft_blocks_staging(
    tmp_path, draft_service, listing
):
    expected, state, calls = draft_service
    state["listing"] = listing
    with pytest.raises(ValueError, match="existing|ambiguous|listing"):
        publication.stage_draft(TAG, SHA, expected, tmp_path)
    assert not any(call[0] in {"POST", "PATCH"} for call in calls)


def test_public_comparison_rechecks_tag_after_slow_bytes(public, monkeypatch):
    expected, _, _, metadata, _, _ = public
    original = publication.fetch

    def move_during_stream(*args):
        yield from original(*args)
        metadata[f"{API}/git/tags/{'b' * 40}"]["object"]["sha"] = "f" * 40

    monkeypatch.setattr(publication, "fetch", move_during_stream)
    with pytest.raises(ValueError, match="public tag"):
        publication.verify_public(TAG, SHA, expected, False)


def test_authenticated_asset_redirect_drops_credentials(monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "fixture-token")

    class Opener:
        def open(self, request, timeout):
            assert request.get_header("Authorization") == "Bearer fixture-token"
            return io.BytesIO(b"asset")

    def make_opener(handler):
        request = Request(
            f"{API}/releases/assets/100", headers={"Authorization": "fixture"}
        )
        redirect = handler.redirect_request(
            request,
            None,
            302,
            "",
            {},
            "https://release-assets.githubusercontent.com/a?sig=test",
        )
        assert redirect.get_header("Authorization") is None
        with pytest.raises(ValueError, match="unexpected public download URL"):
            handler.redirect_request(request, None, 302, "", {}, "https://github.com/a")
        return Opener()

    monkeypatch.setattr(publication, "build_opener", make_opener)
    assert (
        b"".join(
            publication.github_request(f"{API}/releases/assets/100", 5, binary=True)
        )
        == b"asset"
    )


def test_release_cli_holds_partial_upload_without_emitting_draft_id(
    tmp_path,
    monkeypatch,
    draft_service,
):
    _, state, calls = draft_service
    for name, value in {
        "GITHUB_REF_NAME": TAG,
        "GITHUB_SHA": SHA,
        "GITHUB_REPOSITORY": publication.REPO,
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF_TYPE": "tag",
    }.items():
        monkeypatch.setenv(name, value)
    original = publication.github_request

    def fail_second(*args, **kwargs):
        if kwargs.get("upload") and state["draft"]["assets"]:
            raise publication.NotAvailableError("second upload unavailable")
        yield from original(*args, **kwargs)

    monkeypatch.setattr(publication, "github_request", fail_second)
    monkeypatch.setattr(
        sys, "argv", [str(SCRIPT), "--dist", str(tmp_path), "--stage-draft"]
    )
    with pytest.raises(SystemExit, match="HOLD: second upload unavailable"):
        publication.main()
    assert len(state["draft"]["assets"]) == 1
    assert not (tmp_path / "output").exists()
    assert not any(call[0] == "PATCH" for call in calls)


@pytest.fixture
def promotion_service(tmp_path, monkeypatch, draft_service):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import managed_admission as managed
    import release_promotion as promotion

    files, _, calls = draft_service
    source = tmp_path / "downloaded-source"
    source.mkdir()
    for name in files:
        shutil.move(tmp_path / name, source / name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(promotion, "require_checkout", lambda sha: sha == SHA)
    monkeypatch.setattr(publication, "require_promoted_files", require_promoted_files)
    monkeypatch.setattr(publication, "verify_managed", verify_managed)
    actions = f"{API}/actions"
    repo = {"id": promotion.REPOSITORY_ID, "full_name": publication.REPO}
    tag_object = "b" * 40
    owner = {"__typename": "User", "databaseId": promotion.OWNER_ID}
    record = {
        "candidate": SHA,
        "run_id": 111,
        "attempt": 3,
        "artifact_id": 444,
        "files": {
            name: {"size": value.size, "sha256": value.sha256}
            for name, value in files.items()
        },
    }
    approval_url = f"https://github.com/{publication.REPO}/issues/272#issuecomment-1"
    comments = [
        {
            "id": "IC_demo",
            "url": approval_url,
            "body": promotion.APPROVAL + json.dumps(record),
            "author": owner,
            "createdAt": "2026-12-26T00:10:00Z",
            "updatedAt": "2026-12-26T00:10:00Z",
            "lastEditedAt": None,
            "isMinimized": False,
        }
    ]
    managed_approval = {
        **comments[0],
        "id": "IC_managed",
        "url": f"https://github.com/{publication.REPO}/issues/272#issuecomment-2",
        "createdAt": "2026-12-26T00:00:00Z",
        "updatedAt": "2026-12-26T00:00:00Z",
        "body": managed.APPROVAL
        + json.dumps(
            {
                "operation": "fresh-candidate",
                "sha": SHA,
                "hermes_sha": managed.HERMES_SHA,
                "fingerprint": "f" * 64,
                "expires": "2026-12-26T01:00:00Z",
            }
        ),
    }
    comments.append(managed_approval)

    class Clock(datetime):
        current = managed.timestamp("2026-12-26T00:30:00Z")

        @classmethod
        def now(cls, tz=None):
            return cls.current

    cutoff = managed.timestamp("2026-12-26T00:01:00Z")
    admission = json.dumps(
        {
            "schema_version": 1,
            "candidate": SHA,
            "hermes_revision": managed.HERMES_SHA,
            "operations": [
                managed.qualify(
                    name,
                    rev or SHA,
                    "CAUTION" if name == "fresh-candidate" else "PASS",
                    "f" * 64,
                    comments,
                    Clock.current,
                    approved_before=cutoff,
                )
                for name, rev in managed.OPERATIONS.items()
            ],
        }
    ).encode()

    def prepared_managed(args, **kwargs):
        assert args[3].endswith("/verify-managed-release.py")
        flag, stage, defer = args[4:]
        assert flag == "--publish" and stage in {"pypi", "github"}
        assert defer == "--defer-approvals"
        assert kwargs["check"] is True and kwargs["timeout"] == 120
        calls.append(("managed", stage))
        return publication.subprocess.CompletedProcess(
            args,
            0,
            stdout=json.dumps(
                {
                    "payload": admission.decode(),
                    "cutoff": cutoff.isoformat(),
                    "verdict": "8:2:9",
                }
            ).encode(),
        )

    monkeypatch.setattr(publication, "datetime", Clock)
    monkeypatch.setenv("EXPECTED_MANAGED_VERDICT", "8:2:9")
    monkeypatch.setattr(publication.subprocess, "run", prepared_managed)
    now = {
        "workflow_id": promotion.WORKFLOW_ID,
        "path": promotion.WORKFLOW,
        "head_sha": SHA,
        "repository": repo,
        "head_repository": repo,
        "run_attempt": 2,
        "event": "push",
        "head_branch": TAG,
        "id": 123,
        "created_at": "2026-12-26T00:20:00Z",
        "run_started_at": "2026-12-26T00:25:00Z",
    }
    prior = {
        **now,
        "head_branch": "main",
        "event": "workflow_dispatch",
        "id": 111,
        "run_attempt": 3,
        "status": "completed",
        "conclusion": "success",
        "created_at": "2026-12-26T00:00:00Z",
        "run_started_at": "2026-12-26T00:02:00Z",
        "updated_at": "2026-12-26T00:08:00Z",
    }
    jobs = [
        {
            "name": name,
            "status": "completed",
            "run_id": 111,
            "conclusion": "success" if name in promotion.SUCCESS_JOBS else "skipped",
            "started_at": "2026-12-26T00:03:00Z",
            "completed_at": "2026-12-26T00:07:00Z",
            "steps": [
                {
                    "name": "Build wheel and sdist",
                    "status": "completed",
                    "conclusion": "success",
                }
            ],
        }
        for name in sorted(promotion.SUCCESS_JOBS | promotion.SKIPPED_JOBS)
    ]
    artifacts = {
        artifact_id: {
            "id": artifact_id,
            "name": f"dist-{run['run_attempt']}",
            "expired": False,
            "created_at": created,
            "workflow_run": {
                "id": run["id"],
                "head_branch": run["head_branch"],
                "head_sha": SHA,
                "repository_id": repo["id"],
                "head_repository_id": repo["id"],
            },
        }
        for artifact_id, run, created in (
            (444, prior, "2026-12-26T00:06:00Z"),
            (555, now, "2026-12-26T00:26:00Z"),
        )
    }
    endpoints = {
        f"{actions}/runs/8": {
            "id": 8,
            "run_attempt": 2,
            "head_sha": SHA,
            "head_branch": "main",
            "event": "workflow_dispatch",
            "repository": repo,
            "head_repository": repo,
            "status": "completed",
            "conclusion": "success",
        },
        f"{actions}/runs/123": now,
        f"{actions}/runs/123/attempts/2": dict(now),
        f"{actions}/runs/111": prior,
        f"{actions}/runs/111/attempts/3": dict(prior),
        f"{actions}/runs/111/attempts/3/jobs?per_page=100": {
            "total_count": len(jobs),
            "jobs": jobs,
        },
        f"{actions}/runs/111/artifacts?name=dist-3&per_page=100": {
            "total_count": 1,
            "artifacts": [dict(artifacts[444])],
        },
        f"{actions}/runs/123/artifacts?name=dist-2&per_page=100": {
            "total_count": 1,
            "artifacts": [dict(artifacts[555])],
        },
        f"{actions}/artifacts/444": artifacts[444],
        f"{actions}/artifacts/555": artifacts[555],
        f"{API}/git/ref/heads/main": {"object": {"type": "commit", "sha": SHA}},
        f"{API}/git/ref/tags/{TAG}": {
            "ref": f"refs/tags/{TAG}",
            "object": {"type": "tag", "sha": tag_object},
        },
        f"{API}/git/tags/{tag_object}": {
            "sha": tag_object,
            "tag": TAG,
            "object": {"type": "commit", "sha": SHA},
        },
    }
    original = publication.github_json

    def api(url, **kwargs):
        return endpoints[url] if url in endpoints else original(url, **kwargs)

    monkeypatch.setattr(publication, "github_json", api)
    monkeypatch.setattr(promotion, "approval_comments", lambda: comments)
    monkeypatch.setattr(managed, "approval_comments", lambda: comments)
    event_path = tmp_path / "event.json"

    def set_event(manual=False, enabled=True):
        branch = "main" if manual else TAG
        ref_type, event = ("branch", "workflow_dispatch") if manual else ("tag", "push")
        ref = f"refs/{'heads' if manual else 'tags'}/{branch}"
        now.update(head_branch=branch, event=event)
        for name, value in {
            "GITHUB_REF_NAME": branch,
            "GITHUB_REF": ref,
            "GITHUB_REF_TYPE": ref_type,
            "GITHUB_SHA": SHA,
            "GITHUB_REPOSITORY": publication.REPO,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_EVENT_PATH": str(event_path),
            "DIST_ID": "555",
        }.items():
            monkeypatch.setenv(name, value)
        event_path.write_text(
            json.dumps(
                {"inputs": {"verify_promotion": enabled}}
                if manual
                else {
                    "ref": ref,
                    "created": True,
                    "deleted": False,
                    "forced": False,
                    "after": tag_object,
                }
            )
        )

    def cli(*args):
        monkeypatch.setattr(sys, "argv", [str(SCRIPT), *args])
        publication.main()

    output = tmp_path / "output"

    def resolve():
        cli("--resolve-promotion")
        receipt = dict(line.split("=", 1) for line in output.read_text().splitlines())
        assert receipt.keys() == {"run-id", "artifact-id", "promotion"}
        assert (receipt["run-id"], receipt["artifact-id"]) == ("111", "444")
        monkeypatch.setenv("EXPECTED_PROMOTION", receipt["promotion"])
        output.unlink()

    def promote():
        resolve()
        shutil.copytree(source, tmp_path / "dist")
        cli("--verify-promoted-dist", "--dist", str(tmp_path / "dist"))
        assert (
            output.read_text().strip()
            == f"promotion={os.environ['EXPECTED_PROMOTION']}"
        )
        output.unlink()

    set_event()
    return (
        cli,
        file_api(tmp_path, source),
        endpoints,
        comments,
        calls,
        set_event,
        promote,
    )


def file_api(tmp_path, source):
    def dist():
        return ("--dist", str(tmp_path / "dist"))

    def emulate_tag_upload():
        for name in (WHEEL, SDIST):
            data = (tmp_path / "dist" / name).read_bytes()
            assert data == (source / name).read_bytes()
            (tmp_path / name).write_bytes(data)

    return dist, emulate_tag_upload


def test_exact_promotion_handoff_at_both_writer_entry_points(promotion_service):
    cli, (dist, upload), _, _, calls, _, promote = promotion_service
    promote()
    upload()
    cli("--prepare-pypi", *dist())
    cli("--stage-draft", *dist())
    cli("--publish-draft", "42", *dist())
    assert [
        action for action, *_ in calls if action in {"POST", "upload", "PATCH"}
    ] == ["POST", "upload", "upload", "PATCH"]


def test_manual_consumer_matches_bytes_but_cannot_publish(promotion_service):
    cli, (dist, _), _, _, calls, event, promote = promotion_service
    event(manual=True)
    promote()
    for flag in (("--prepare-pypi",), ("--stage-draft",), ("--publish-draft", "42")):
        with pytest.raises(SystemExit, match="stable release tag|requires a tag push"):
            cli(*flag, *dist())
    assert not calls


@pytest.mark.parametrize(
    "problem",
    [
        "foreign owner",
        "minimized",
        "edited",
        "duplicate",
        "late",
        "revoked",
        "rehearsal rerun",
        "consumer source",
        "failed verification",
        "expired artifact",
        "wrong ID",
        "wrong repo",
        "bad window",
        "moved tag",
        "advanced main",
    ],
)
def test_promotion_refuses_inexact_qualification(promotion_service, problem):
    cli, _, api, comments, calls, _, _ = promotion_service
    actions = f"{API}/actions"
    jobs = api[f"{actions}/runs/111/attempts/3/jobs?per_page=100"]["jobs"]
    artifact = api[f"{actions}/artifacts/444"]
    if problem == "foreign owner":
        comments[0]["author"] = {"__typename": "User", "databaseId": 1}
    elif problem == "minimized":
        comments[0]["isMinimized"] = True
    elif problem == "edited":
        comments[0]["lastEditedAt"] = comments[0]["createdAt"]
    elif problem == "duplicate":
        comments.append({**comments[0], "id": "other"})
    elif problem == "late":
        comments[0]["createdAt"] = comments[0]["updatedAt"] = "2026-12-26T00:21:00Z"
    elif problem == "revoked":
        comments.append(
            {
                **comments[0],
                "id": "revocation",
                "body": "CASHEW RELEASE QUALIFICATION REVOCATION v1\n"
                + json.dumps({"approval_url": comments[0]["url"]}),
            }
        )
    elif problem == "rehearsal rerun":
        api[f"{actions}/runs/111"]["run_attempt"] = 4
    elif problem == "consumer source":
        next(job for job in jobs if job["name"] == "Build distribution")["steps"][0][
            "conclusion"
        ] = "skipped"
    elif problem == "failed verification":
        next(job for job in jobs if job["name"] == "Verify built wheel and sdist")[
            "conclusion"
        ] = "failure"
    elif problem == "expired artifact":
        artifact["expired"] = True
    elif problem == "wrong ID":
        artifact["id"] = 445
    elif problem == "wrong repo":
        artifact["workflow_run"]["head_repository_id"] = 1
    elif problem == "bad window":
        artifact["created_at"] = "2026-12-26T00:09:00Z"
    elif problem == "moved tag":
        api[f"{API}/git/ref/tags/{TAG}"]["object"] = {"type": "commit", "sha": SHA}
    elif problem == "advanced main":
        api[f"{API}/git/ref/heads/main"]["object"]["sha"] = "c" * 40
    with pytest.raises(SystemExit, match="HOLD:"):
        cli("--resolve-promotion")
    assert not calls


@pytest.mark.parametrize("name", [WHEEL, SDIST])
def test_each_file_hash_is_checked_at_upload_and_writer_boundaries(
    promotion_service, tmp_path, name, public
):
    cli, (dist, _), _, _, calls, _, promote = promotion_service
    promote()
    path = tmp_path / "dist" / name
    data = path.read_bytes()
    changed = bytes([data[0] ^ 1]) + data[1:]
    path.write_bytes(changed)
    _, pypi, _, _, blobs, _ = public
    file = next(row for row in pypi["urls"] if row["filename"] == name)
    file["digests"]["sha256"] = publication.digest([changed]).sha256
    blobs[file["url"]] = changed
    with pytest.raises(SystemExit, match="downloaded distribution differs"):
        cli("--verify-promoted-dist", *dist())
    for phase in ("--prepare-pypi", "--stage-draft"):
        with pytest.raises(SystemExit, match="writer's distribution differs"):
            cli(phase, *dist())
    assert not any(action in {"POST", "PATCH", "upload"} for action, *_ in calls)


def test_writer_rechecks_live_approval_and_attempt_artifact(promotion_service):
    cli, (dist, upload), api, comments, calls, _, promote = promotion_service
    promote()
    upload()
    api[f"{API}/actions/artifacts/555"]["expired"] = True
    with pytest.raises(SystemExit, match="does not identify a live artifact"):
        cli("--prepare-pypi", *dist())
    api[f"{API}/actions/artifacts/555"]["expired"] = False
    cli("--stage-draft", *dist())
    comments[0]["isMinimized"] = True
    with pytest.raises(SystemExit, match="qualification record edited"):
        cli("--publish-draft", "42", *dist())
    assert not any(action == "PATCH" for action, *_ in calls)


def revoke_qualification(comments, change):
    if change == "managed expiry":
        publication.datetime.current = datetime.fromisoformat(
            "2026-12-26T01:00:00+00:00"
        )
    else:
        managed = change == "managed revocation"
        prefix = (
            "CASHEW MANAGED REVOCATION v1\n"
            if managed
            else ("CASHEW RELEASE QUALIFICATION REVOCATION v1\n")
        )
        comments.append(
            {
                **comments[0],
                "id": "IC_revocation",
                "body": prefix
                + json.dumps({"approval_url": comments[1 if managed else 0]["url"]}),
            }
        )


@pytest.mark.parametrize(
    "phase", [("--prepare-pypi",), ("--stage-draft",), ("--publish-draft", "42")]
)
@pytest.mark.parametrize(
    "change", ["managed revocation", "managed expiry", "promotion revocation"]
)
def test_joint_approval_snapshot_follows_slow_verification(
    promotion_service, monkeypatch, phase, change
):
    cli, (dist, upload), _, comments, calls, _, promote = promotion_service
    promote()
    upload()
    if phase[0] == "--publish-draft":
        cli("--stage-draft", *dist())
    calls.clear()
    original = publication.check_promotion_files

    def slow(*args):
        original(*args)
        revoke_qualification(comments, change)

    monkeypatch.setattr(publication, "check_promotion_files", slow)
    with pytest.raises(SystemExit, match="HOLD:.*approval|HOLD:.*qualification"):
        cli(*phase, *dist())
    assert not any(action in {"POST", "upload", "PATCH"} for action, *_ in calls)


@pytest.mark.parametrize(
    "change", ["managed revocation", "managed expiry", "promotion revocation"]
)
def test_approval_change_during_final_draft_read_stops_patch(
    promotion_service, monkeypatch, change
):
    cli, (dist, upload), _, comments, calls, _, promote = promotion_service
    promote()
    upload()
    cli("--stage-draft", *dist())
    original = publication.github_json
    draft_reads = 0

    def github_json(url, **kwargs):
        nonlocal draft_reads
        result = original(url, **kwargs)
        if url == f"{API}/releases/42" and kwargs.get("method", "GET") == "GET":
            draft_reads += 1
            if draft_reads == 2:
                revoke_qualification(comments, change)
        return result

    monkeypatch.setattr(publication, "github_json", github_json)
    with pytest.raises(
        SystemExit, match=r"HOLD:.*(approval|qualification).*already public"
    ):
        cli("--publish-draft", "42", *dist())
    assert draft_reads == 2
    assert not any(action == "PATCH" for action, *_ in calls)


@pytest.mark.parametrize(
    ("when", "phase", "writes"),
    [
        ("issued artifact", ("--prepare-pypi",), []),
        ("issued artifact", ("--stage-draft",), []),
        ("draft POST", ("--stage-draft",), ["POST"]),
        ("first upload", ("--stage-draft",), ["POST", "upload"]),
        ("final draft GET", ("--publish-draft", "42"), []),
    ],
)
@pytest.mark.parametrize(
    "new_state",
    [
        {"run_attempt": 3},
        {"status": "queued", "conclusion": None},
        {"conclusion": "failure"},
    ],
)
def test_managed_run_change_at_writer_boundary_blocks_further_writes(
    promotion_service, monkeypatch, when, phase, writes, new_state
):
    cli, (dist, upload), api, _, calls, _, promote = promotion_service
    promote()
    upload()
    if phase[0] == "--publish-draft":
        cli("--stage-draft", *dist())
    calls.clear()
    original_json = publication.github_json
    original_request = publication.github_request
    draft_reads = 0

    def change_run():
        api[f"{API}/actions/runs/8"].update(new_state)

    def github_json(url, **kwargs):
        nonlocal draft_reads
        result = original_json(url, **kwargs)
        method = kwargs.get("method", "GET")
        if url == f"{API}/releases/42" and method == "GET":
            draft_reads += 1
            if when == "final draft GET" and draft_reads == 2:
                change_run()
        if (when == "issued artifact" and url == f"{API}/actions/artifacts/555") or (
            when == "draft POST" and method == "POST"
        ):
            change_run()
        return result

    def github_request(*args, **kwargs):
        yield from original_request(*args, **kwargs)
        if when == "first upload" and kwargs.get("upload"):
            change_run()

    monkeypatch.setattr(publication, "github_json", github_json)
    monkeypatch.setattr(publication, "github_request", github_request)
    with pytest.raises(SystemExit, match="HOLD:.*managed run .* changed"):
        cli(*phase, *dist())
    assert [
        action for action, *_ in calls if action in {"POST", "upload", "PATCH"}
    ] == writes


@pytest.mark.parametrize("when", ["draft POST", "first upload"])
@pytest.mark.parametrize(
    "change", ["managed revocation", "managed expiry", "promotion revocation"]
)
def test_authority_change_after_github_write_stops_next_write(
    promotion_service, monkeypatch, when, change
):
    cli, (dist, upload), _, comments, calls, _, promote = promotion_service
    promote()
    upload()
    original_json, original_request = (
        publication.github_json,
        publication.github_request,
    )

    def github_json(url, **kwargs):
        result = original_json(url, **kwargs)
        if kwargs.get("method") == "POST" and when == "draft POST":
            revoke_qualification(comments, change)
        return result

    def github_request(*args, **kwargs):
        yield from original_request(*args, **kwargs)
        if kwargs.get("upload") and when == "first upload":
            revoke_qualification(comments, change)

    monkeypatch.setattr(publication, "github_json", github_json)
    monkeypatch.setattr(publication, "github_request", github_request)
    with pytest.raises(SystemExit, match="HOLD:.*publication may be partial"):
        cli("--stage-draft", *dist())
    assert [
        action for action, *_ in calls if action in {"POST", "upload", "PATCH"}
    ] == (["POST"] if when == "draft POST" else ["POST", "upload"])


@pytest.mark.parametrize(
    "phase",
    [
        ("--resolve-promotion",),
        ("--prepare-pypi",),
        ("--stage-draft",),
        ("--publish-draft", "42"),
    ],
)
def test_revocation_during_actions_lookup_cannot_pass(
    promotion_service, monkeypatch, phase
):
    cli, (dist, upload), _, comments, calls, _, promote = promotion_service
    args = ()
    if phase[0] != "--resolve-promotion":
        promote()
        upload()
        args = dist()
    if phase[0] == "--publish-draft":
        cli("--stage-draft", *args)
    calls.clear()
    original = publication.github_json

    def api(url, **kwargs):
        result = original(url, **kwargs)
        if url.endswith("/actions/artifacts/444"):
            revoke_qualification(comments, "promotion revocation")
        return result

    monkeypatch.setattr(publication, "github_json", api)
    with pytest.raises(SystemExit, match="HOLD: qualification record edited, revoked"):
        cli(*phase, *args)
    assert not any(action in {"POST", "upload", "PATCH"} for action, *_ in calls)


@pytest.mark.parametrize("replacement", ["none", "before readback", "while streaming"])
def test_credentialless_readback_binds_exact_tag_object(
    promotion_service, public, monkeypatch, replacement
):
    cli, (dist, upload), _, _, _, _, promote = promotion_service
    promote()
    upload()
    cli("--stage-draft", *dist())
    cli("--publish-draft", "42", *dist())
    monkeypatch.delenv("GH_TOKEN", raising=False)
    _, _, release, metadata, _, _ = public
    release["id"] = 42
    ref = metadata[f"{API}/git/ref/tags/{TAG}"]
    ref["ref"] = f"refs/tags/{TAG}"
    for tag_object in ("b" * 40, "c" * 40):
        metadata[f"{API}/git/tags/{tag_object}"] = {
            "sha": tag_object,
            "tag": TAG,
            "object": {"type": "commit", "sha": SHA},
        }
    if replacement == "before readback":
        ref["object"]["sha"] = "c" * 40
    elif replacement == "while streaming":
        original = publication.fetch

        def move(*args):
            yield from original(*args)
            ref["object"]["sha"] = "c" * 40

        monkeypatch.setattr(publication, "fetch", move)
    if replacement == "none":
        cli("--include-github", "--release-id", "42", *dist())
    else:
        with pytest.raises(
            SystemExit, match="HOLD: public release tag object changed.*already public"
        ):
            cli("--include-github", "--release-id", "42", *dist())


def test_release_workflow_reemits_under_current_attempt_without_writer_access():
    path = SCRIPT.parents[1] / ".github/workflows/release.yml"
    workflow = yaml.safe_load(path.read_text())
    setup = workflow[True]["workflow_dispatch"]["inputs"]["verify_promotion"]
    assert setup["type"] == "boolean" and setup["default"] is False
    jobs = workflow["jobs"]
    build = jobs["build"]
    assert build["permissions"] == {
        "actions": "read",
        "contents": "read",
        "issues": "read",
    }
    steps = {step.get("id", step.get("name")): step for step in build["steps"]}
    assert steps["Build wheel and sdist"]["if"] == "env.PROMOTE_REHEARSAL == 'false'"
    download = steps["Download exact qualified wheel and sdist"]
    assert download["if"] == "env.PROMOTE_REHEARSAL == 'true'"
    assert download["with"]["run-id"] == "${{ steps.rehearsal.outputs.run-id }}"
    assert (
        download["with"]["artifact-ids"] == "${{ steps.rehearsal.outputs.artifact-id }}"
    )
    assert download["with"]["digest-mismatch"] == "error"
    names = list(steps)
    assert (
        names.index("rehearsal")
        < names.index("verify-promotion")
        < names.index("upload")
    )
    assert steps["upload"]["with"]["name"] == "dist-${{ github.run_attempt }}"
    assert steps["upload"]["with"]["path"] == download["with"]["path"] == "dist/"
    assert not steps["upload"]["with"].get("overwrite", False)
    assert build["outputs"]["dist-id"] == "${{ steps.upload.outputs.artifact-id }}"
    for name in ("verify-dist", "verify-wheel-host", "publish-pypi", "github-release"):
        job = jobs[name]
        downloads = [
            step
            for step in job["steps"]
            if step.get("uses") == "actions/download-artifact@v8"
        ]
        (readback,) = downloads
        assert readback["with"]["artifact-ids"] == "${{ needs.build.outputs.dist-id }}"
        assert (
            "needs.build.outputs.built-attempt == format('{0}', github.run_attempt)"
            in job["if"]
        )
    for name in ("publish-pypi", "github-release"):
        condition = jobs[name]["if"]
        assert "github.event_name == 'push' && github.ref_type == 'tag'" in condition
        assert "needs.build.outputs.stable-tag-push == 'true'" in condition
        assert "needs.build.outputs.promotion != ''" in condition
    assert "publish-pypi" in jobs["github-release"]["needs"]
