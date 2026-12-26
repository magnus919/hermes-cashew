"""Exercise the exact-commit release decision with synthetic Actions responses."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/verify-managed-release.py"


def load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gate = load_script("verify_managed_release", SCRIPT)
admission = load_script("managed_admission", SCRIPT.with_name("managed_admission.py"))

REPO = admission.REPOSITORY
SHA = "a" * 40
FINGERPRINT = "b" * 64
ROOT = f"repos/{REPO}/actions"
MANAGED_RUNS = f"{ROOT}/workflows/12/runs?branch=main&event=workflow_dispatch&head_sha={SHA}&per_page=100"
VERDICT_JOBS = f"{ROOT}/runs/8/attempts/2/jobs?per_page=100"
ATTEMPT = f"{ROOT}/runs/8/attempts/2"


def owner_comment(body, identifier, created):
    return {
        "id": f"IC_{identifier}",
        "url": f"https://github.com/{REPO}/issues/272#issuecomment-{identifier}",
        "body": body,
        "createdAt": created,
        "updatedAt": created,
        "lastEditedAt": None,
        "isMinimized": False,
        "author": {"__typename": "User", "databaseId": admission.OWNER_ID},
    }


@pytest.fixture
def actions():
    repository = {"full_name": REPO}
    return {
        f"{ROOT}/workflows/release.yml": {
            "id": 10,
            "path": ".github/workflows/release.yml",
        },
        f"{ROOT}/runs/7": {
            "id": 7,
            "workflow_id": 10,
            "repository": repository,
            "head_sha": SHA,
            "event": "push",
            "run_attempt": 1,
            "created_at": "2026-12-24T10:00:00Z",
        },
        f"{ROOT}/workflows/managed-qualification.yml": {
            "id": 12,
            "path": ".github/workflows/managed-qualification.yml",
            "state": "active",
        },
        MANAGED_RUNS: {
            "total_count": 1,
            "workflow_runs": [
                {
                    "id": 8,
                    "workflow_id": 12,
                    "run_attempt": 2,
                    "head_sha": SHA,
                    "head_branch": "main",
                    "event": "workflow_dispatch",
                    "head_repository": repository,
                    "repository": repository,
                    "created_at": "2026-12-24T08:00:00Z",
                    "updated_at": "2026-12-24T09:55:00Z",
                    "status": "completed",
                    "conclusion": "success",
                }
            ],
        },
        ATTEMPT: {
            "id": 8,
            "workflow_id": 12,
            "run_attempt": 2,
            "head_sha": SHA,
            "run_started_at": "2026-12-24T09:00:00Z",
            "updated_at": "2026-12-24T09:55:00Z",
            "status": "completed",
            "conclusion": "success",
        },
        VERDICT_JOBS: {
            "total_count": 1,
            "jobs": [
                {
                    "id": 9,
                    "run_id": 8,
                    "name": "Managed release verdict",
                    "status": "completed",
                    "conclusion": "success",
                    "started_at": "2026-12-24T09:50:00Z",
                    "completed_at": "2026-12-24T09:54:00Z",
                }
            ],
        },
    }


def test_exact_preexisting_managed_verdict(actions):
    actions[f"{ROOT}/runs/8"] = actions[MANAGED_RUNS]["workflow_runs"][0].copy()
    evidence = []
    result = gate.verify(
        actions.__getitem__,
        REPO,
        SHA,
        7,
        1,
        check_admission=lambda *args: evidence.append(args),
    )
    assert evidence == [
        (
            REPO,
            SHA,
            8,
            2,
            gate._time("2026-12-24T09:50:00Z"),
            gate._time("2026-12-24T09:54:00Z"),
        )
    ]
    assert result == "8:2:9"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("head_sha", "b" * 40),
        ("head_branch", "untrusted"),
        ("event", "push"),
        ("workflow_id", 11),
        ("head_repository", {"full_name": "fork/plugin"}),
        ("repository", {"full_name": "fork/plugin"}),
        ("created_at", "2026-12-24T10:00:00Z"),
    ],
)
def test_unrelated_or_post_cutoff_run_is_not_accepted(actions, field, value):
    actions[MANAGED_RUNS]["workflow_runs"][0][field] = value
    with pytest.raises(ValueError, match="no pre-existing main managed qualification"):
        gate.verify(actions.__getitem__, REPO, SHA, 7, 1)


@pytest.mark.parametrize("conclusion", ["cancelled", "skipped", "failure", None])
def test_positive_run_with_nonpositive_verdict_is_rejected(actions, conclusion):
    actions[VERDICT_JOBS]["jobs"][0]["conclusion"] = conclusion
    with pytest.raises(ValueError, match="verdict job 9 did not succeed"):
        gate.verify(actions.__getitem__, REPO, SHA, 7, 1)


def test_attempt_completed_after_original_release_run_is_rejected(actions):
    actions[ATTEMPT]["updated_at"] = "2026-12-24T10:00:01Z"
    with pytest.raises(ValueError, match="attempt 2, did not succeed"):
        gate.verify(actions.__getitem__, REPO, SHA, 7, 1)


def test_mutable_top_level_updated_at_does_not_bound_actual_attempt(actions):
    actions[MANAGED_RUNS]["workflow_runs"][0]["updated_at"] = "2026-12-24T11:00:00Z"
    actions[f"{ROOT}/runs/8"] = actions[MANAGED_RUNS]["workflow_runs"][0].copy()
    assert "8:2:9" == gate.verify(
        actions.__getitem__, REPO, SHA, 7, 1, check_admission=lambda *_: None
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("started_at", "2026-12-24T08:59:59Z"),
        ("completed_at", "2026-12-24T09:55:01Z"),
        ("completed_at", "2026-12-24T09:49:59Z"),
    ],
)
def test_carried_forward_or_out_of_window_verdict_is_rejected(actions, field, value):
    actions[VERDICT_JOBS]["jobs"][0][field] = value
    with pytest.raises(ValueError, match="verdict job 9 did not succeed"):
        gate.verify(actions.__getitem__, REPO, SHA, 7, 1)


def test_newer_failing_verification_invalidates_older_success(actions):
    records = actions[MANAGED_RUNS]["workflow_runs"]
    records.append(
        dict(
            records[0],
            id=18,
            created_at="2026-12-24T09:30:00Z",
            conclusion="failure",
        )
    )
    actions[MANAGED_RUNS]["total_count"] = 2
    with pytest.raises(ValueError, match="managed run 18"):
        gate.verify(actions.__getitem__, REPO, SHA, 7, 1)


def test_current_attempt_verdict_cannot_be_missing(actions):
    actions[VERDICT_JOBS] = {"total_count": 0, "jobs": []}
    with pytest.raises(ValueError, match="expected exactly one managed verdict"):
        gate.verify(actions.__getitem__, REPO, SHA, 7, 1)


def test_rerun_starting_during_verification_invalidates_verdict(actions):
    actions[f"{ROOT}/runs/8"] = dict(
        actions[MANAGED_RUNS]["workflow_runs"][0], run_attempt=3, status="queued"
    )
    with pytest.raises(ValueError, match="managed run 8 changed during verification"):
        gate.verify(
            actions.__getitem__, REPO, SHA, 7, 1, check_admission=lambda *_: None
        )


def test_duplicate_verdicts_are_ambiguous(actions):
    actions[VERDICT_JOBS]["jobs"].append(dict(actions[VERDICT_JOBS]["jobs"][0], id=11))
    actions[VERDICT_JOBS]["total_count"] = 2
    with pytest.raises(ValueError, match="expected exactly one managed verdict"):
        gate.verify(actions.__getitem__, REPO, SHA, 7, 1)


def test_incomplete_verdict_list_is_rejected(actions):
    actions[VERDICT_JOBS]["total_count"] = 2
    with pytest.raises(ValueError, match="incomplete jobs"):
        gate.verify(actions.__getitem__, REPO, SHA, 7, 1)


@pytest.mark.parametrize(
    ("release_attempt", "expected_verdict", "error"),
    [
        (2, "8:2:9", "exact checkout"),
        (1, "8:1:9", "verdict changed"),
        (1, "8:2:10", "verdict changed"),
    ],
)
def test_publish_rejects_stale_release_attempt_or_managed_verdict(
    actions, release_attempt, expected_verdict, error
):
    def unexpected(*_):
        pytest.fail("stale identities must be rejected before reading admission")

    with pytest.raises(ValueError, match=error):
        gate.verify(
            actions.__getitem__,
            REPO,
            SHA,
            7,
            release_attempt,
            expected_verdict=expected_verdict,
            check_admission=unexpected,
        )


@pytest.fixture
def publication(actions, monkeypatch, tmp_path):
    actions[f"{ROOT}/runs/8"] = actions[MANAGED_RUNS]["workflow_runs"][0].copy()
    now = admission.timestamp("2026-12-24T11:00:00Z")
    comment = owner_comment(
        admission.APPROVAL
        + json.dumps(
            {
                "operation": "tracking-seed",
                "sha": admission.TRACKING_SHA,
                "hermes_sha": admission.HERMES_SHA,
                "fingerprint": FINGERPRINT,
                "expires": "2026-12-24T12:00:00Z",
            }
        ),
        1,
        "2026-12-24T09:00:00Z",
    )
    store = {
        "comments": [comment],
        "now": now,
        "api_calls": [],
        "availability": {"api.github.com": 404, "pypi.org": 404},
    }
    evidence = json.dumps(
        {
            "schema_version": 1,
            "candidate": SHA,
            "hermes_revision": admission.HERMES_SHA,
            "operations": [
                admission.qualify(
                    operation,
                    source or SHA,
                    "CAUTION" if operation == "tracking-seed" else "PASS",
                    FINGERPRINT,
                    store["comments"],
                    now,
                )
                for operation, source in admission.OPERATIONS.items()
            ],
        }
    ).encode()
    store["evidence"] = evidence
    monkeypatch.setitem(sys.modules, "managed_admission", admission)
    monkeypatch.setattr(
        admission,
        "verify_artifact",
        lambda _repo, sha, _run, _attempt, _start, cutoff: admission.verify_evidence(
            evidence,
            sha,
            store["comments"],
            store["now"],
            cutoff,
        ),
    )
    monkeypatch.setattr(gate, "_api", actions.__getitem__)
    monkeypatch.setattr(gate.subprocess, "check_output", lambda *_a, **_kw: SHA)

    def public_status(host, path):
        store["api_calls"].append((host, path))
        return store["availability"][host]

    monkeypatch.setattr(gate, "_public_status", public_status)
    for name, val in {
        "GITHUB_SHA": SHA,
        "GITHUB_REPOSITORY": REPO,
        "GITHUB_RUN_ID": "7",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF_TYPE": "tag",
        "GITHUB_REF_NAME": "v0.11.0",
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
        "EXPECTED_MANAGED_VERDICT": "8:2:9",
    }.items():
        monkeypatch.setenv(name, val)
    return store


@pytest.mark.parametrize("stage", ["pypi", "github"])
@pytest.mark.parametrize("change", ["none", "revoked", "expired"])
def test_each_publisher_rechecks_approvals_after_prior_success(
    publication, monkeypatch, tmp_path, stage, change
):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    gate.main()
    output = tmp_path / "outputs"
    assert output.read_text() == "release-attempt=1\nmanaged-verdict=8:2:9\n"
    assert not publication["api_calls"]
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--publish", stage])
    if change == "revoked":
        url = publication["comments"][0]["url"]
        publication["comments"].append(
            owner_comment(
                admission.REVOCATION + json.dumps({"approval_url": url}),
                2,
                "2026-12-24T10:59:00Z",
            )
        )
    elif change == "expired":
        publication["now"] = admission.timestamp("2026-12-24T12:00:00Z")
    if change == "none":
        gate.main()
    else:
        with pytest.raises(SystemExit, match="HOLD:.*maintainer approval"):
            gate.main()
    expected = [("api.github.com", f"/repos/{REPO}/releases/tags/v0.11.0")]
    if stage == "pypi":
        expected.append(("pypi.org", "/pypi/hermes-cashew/0.11.0/json"))
    assert publication["api_calls"] == expected
    assert output.read_text() == "release-attempt=1\nmanaged-verdict=8:2:9\n"


@pytest.mark.parametrize(
    ("stage", "host", "status"),
    [
        ("pypi", "pypi.org", 200),
        ("pypi", "api.github.com", 200),
        ("github", "api.github.com", 200),
        ("pypi", "pypi.org", 503),
        ("pypi", "pypi.org", 302),
        ("github", "api.github.com", 403),
    ],
)
def test_partial_publication_or_indeterminate_destination_stops_retry(
    publication, monkeypatch, stage, host, status
):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--publish", stage])
    publication["availability"][host] = status
    with pytest.raises(SystemExit, match=f"HTTP {status}; stop and reconcile"):
        gate.main()


def test_preflight_does_not_emit_attempt_when_admission_fails(
    publication, monkeypatch, tmp_path
):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT)])
    publication["comments"].clear()
    with pytest.raises(SystemExit, match="HOLD:.*maintainer approval"):
        gate.main()
    assert not (tmp_path / "outputs").exists()


def test_deferred_joint_recheck_only_hands_off_exact_evidence(
    publication, monkeypatch, capsys, tmp_path
):
    calls = []

    def load(*args):
        calls.append(args)
        return publication["evidence"]

    monkeypatch.setattr(admission, "load_artifact", load)
    monkeypatch.setattr(
        sys, "argv", [str(SCRIPT), "--publish", "github", "--defer-approvals"]
    )
    gate.main()
    ((repo, sha, run, attempt, _, cutoff),) = calls
    assert (repo, sha, run, attempt) == (REPO, SHA, 8, 2)
    assert json.loads(capsys.readouterr().out) == {
        "payload": publication["evidence"].decode(),
        "cutoff": cutoff.isoformat(),
        "verdict": "8:2:9",
    }
    assert not (tmp_path / "outputs").exists()
    assert publication["api_calls"] == [
        ("api.github.com", f"/repos/{REPO}/releases/tags/v0.11.0")
    ]


@pytest.mark.parametrize("stage", ["pypi", "github"])
@pytest.mark.parametrize(
    ("name", "value", "error"),
    [
        ("GITHUB_EVENT_NAME", "workflow_dispatch", "requires a tag push"),
        ("EXPECTED_MANAGED_VERDICT", "", "missing verified managed verdict"),
        ("GITHUB_REF_NAME", "v0.11.0-rc1", "expected a stable release tag"),
    ],
)
def test_publisher_stops_before_destination_checks(
    publication, monkeypatch, stage, name, value, error
):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--publish", stage])
    monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=error):
        gate.main()
    assert not publication["api_calls"]
