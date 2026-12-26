"""Verify exact public artifact parity with synthetic destinations."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify-release-publication.py"
SPEC = importlib.util.spec_from_file_location("verify_release_publication", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
publication = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publication)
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
        f"{API}/git/ref/tags/{TAG}": {"object": {"type": "tag", "sha": "b" * 40}},
        f"{API}/git/tags/{'b' * 40}": {"object": {"type": "commit", "sha": SHA}},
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

    def managed(stage):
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
            publication, "verify_managed", lambda _: state["draft"].update(body=body)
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
        for key, value in {
            "GITHUB_REF_NAME": TAG,
            "GITHUB_SHA": SHA,
            "GITHUB_REPOSITORY": publication.REPO,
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

    def change_tag(_stage):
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

    def concurrent_edit(_stage):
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

    def update_echo_and_counters(_stage):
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
