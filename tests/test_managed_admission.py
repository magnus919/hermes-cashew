"""Validate owner-authenticated CAUTION without using actual approvals."""

from __future__ import annotations

import importlib.util
import io
import json
import zipfile
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "managed_admission",
    Path(__file__).resolve().parents[1] / "scripts/managed_admission.py",
)
assert SPEC is not None and SPEC.loader is not None
admission = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(admission)
SHA, FINGERPRINT = "a" * 40, "b" * 64
NOW = admission.timestamp("2026-12-26T12:00:00Z")
OWNER = {"__typename": "User", "databaseId": admission.OWNER_ID}


def owner_comment(body):
    return {
        "id": "IC_test",
        "url": "https://github.com/magnus919/hermes-cashew/issues/272#issuecomment-1",
        "body": body,
        "createdAt": "2026-12-26T10:00:00Z",
        "updatedAt": "2026-12-26T10:00:00Z",
        "lastEditedAt": None,
        "isMinimized": False,
        "author": OWNER,
    }


def approval(**changes):
    scope = {
        "operation": "tracking-seed",
        "sha": admission.TRACKING_SHA,
        "hermes_sha": admission.HERMES_SHA,
        "fingerprint": FINGERPRINT,
        "expires": "2026-12-26T13:00:00Z",
        **changes,
    }
    return owner_comment(admission.APPROVAL + json.dumps(scope))


def qualify(comments, **opts):
    return admission.qualify(
        "tracking-seed",
        admission.TRACKING_SHA,
        "CAUTION",
        FINGERPRINT,
        comments,
        NOW,
        **opts,
    )


def test_rechecks_the_same_record_before_publication():
    comment = approval()
    saved = qualify([comment])
    assert saved["approval"]["id"] == comment["id"]
    assert qualify([comment], previously=saved) == saved
    replacement = {**comment, "id": "IC_replacement"}
    with pytest.raises(ValueError, match="unchanged maintainer"):
        qualify([replacement], previously=saved)


@pytest.mark.parametrize(
    "change",
    [
        {"operation": "tracking-update"},
        {"sha": SHA},
        {"hermes_sha": SHA},
        {"fingerprint": "c" * 64},
        {"expires": "2026-12-26T12:00:00Z"},
    ],
)
def test_scope_and_expiration_are_not_transferable(change):
    with pytest.raises(ValueError, match="maintainer approval"):
        qualify([approval(**change)])


@pytest.mark.parametrize(
    "change",
    [
        {"author": {"__typename": "Bot"}},
        {"author": {"__typename": "User", "databaseId": 123}},
        {"lastEditedAt": "2026-12-26T10:00:00Z"},
        {"updatedAt": "2026-12-26T11:00:00Z"},
        {"isMinimized": True},
    ],
)
def test_self_issued_edited_or_hidden_approval_is_rejected(change):
    with pytest.raises(ValueError, match="maintainer approval"):
        qualify([{**approval(), **change}])


def test_removed_duplicate_and_revoked_approvals_are_rejected():
    comment = approval()
    saved = qualify([comment])
    revoke = owner_comment(
        admission.REVOCATION + json.dumps({"approval_url": comment["url"]})
    )
    for comments in ([], [comment, comment], [comment, revoke]):
        with pytest.raises(ValueError, match="maintainer approval"):
            qualify(comments)
    with pytest.raises(ValueError, match="maintainer approval"):
        qualify([comment, revoke], previously=saved)


def test_approval_after_qualification_is_not_evidence():
    comment = approval()
    with pytest.raises(ValueError, match="maintainer approval"):
        qualify([comment], approved_before=admission.timestamp(comment["createdAt"]))


@pytest.mark.parametrize("classification", ["DANGER", "UNKNOWN", "FAIL"])
def test_nonqualifying_scan_cannot_be_approved(classification):
    with pytest.raises(ValueError, match="dangerous or unknown"):
        admission.qualify(
            "tracking-seed",
            admission.TRACKING_SHA,
            classification,
            FINGERPRINT,
            [approval()],
            NOW,
        )


def test_evidence_requires_all_exact_operations():
    records = [
        admission.qualify(operation, source or SHA, "PASS", FINGERPRINT, [], NOW)
        for operation, source in admission.OPERATIONS.items()
    ]

    def artifact(operations):
        return json.dumps(
            {
                "schema_version": 1,
                "candidate": SHA,
                "hermes_revision": admission.HERMES_SHA,
                "operations": operations,
            }
        ).encode()

    admission.verify_evidence(artifact(records), SHA, [], NOW, NOW)
    for incorrect in (records[:-1], [records[0]] * len(records)):
        with pytest.raises(ValueError, match="incomplete|missing or duplicated"):
            admission.verify_evidence(artifact(incorrect), SHA, [], NOW, NOW)
    records[0]["sha"] = "f" * 40
    with pytest.raises(ValueError, match="admission evidence changed"):
        admission.verify_evidence(artifact(records), SHA, [], NOW, NOW)


def test_fingerprint_matches_independent_ascii_vectors_and_keeps_duplicates():
    one = {
        "pattern_id": "A",
        "severity": "low",
        "category": "filesystem",
        "file": "nested/a.py",
        "line": 2,
        "match": "a",
        "description": "café",
    }
    two = {
        "pattern_id": "B",
        "severity": "medium",
        "category": "runtime",
        "file": "plugin.yaml",
        "line": 0,
        "match": "z",
        "description": "sample",
    }
    for findings, expected in (
        ([], "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"),
        (
            [two, one],
            "655f74931809804ceb7436862dd32f1e5e407442fc763104192d699e423ce6a7",
        ),
        (
            [two, one, one],
            "575c3ed093fccea23889499c3785250433374f0cbf926a4c622b95e1d672c0ba",
        ),
    ):
        assert admission.findings_fingerprint(findings) == expected
    with pytest.raises(ValueError, match="not relative"):
        admission.findings_fingerprint([{**one, "file": "/tmp/a.py"}])
    fingerprint = admission.findings_fingerprint([two, one])
    record = admission.qualify(
        "pinned-seed", admission.PINNED_SHA, "PASS", fingerprint, [], NOW
    )
    assert record["fingerprint"] == fingerprint
    assert record["fingerprint"] != admission.findings_fingerprint([])
    assert record["approval"] is None


@pytest.mark.parametrize("mismatch", ["repository", "owner", "issue"])
def test_approval_tracker_rejects_wrong_identity(monkeypatch, mismatch):
    repo = {
        "databaseId": admission.REPOSITORY_ID,
        "owner": OWNER,
        "issue": {"id": admission.ISSUE_ID},
    }
    if mismatch == "repository":
        repo["databaseId"] += 1
    elif mismatch == "owner":
        repo["owner"] = {**OWNER, "databaseId": admission.OWNER_ID + 1}
    else:
        repo["issue"]["id"] = "foreign"
    monkeypatch.setattr(
        admission.subprocess,
        "check_output",
        lambda *_a, **_kw: json.dumps({"data": {"repository": repo}}).encode(),
    )
    with pytest.raises(ValueError, match="wrong repository"):
        admission.approval_comments()


def test_release_reads_only_the_named_current_attempt_artifact(monkeypatch):
    artifact_name = "managed-admission-7-3"
    envelope = {
        "schema_version": 1,
        "candidate": SHA,
        "hermes_revision": admission.HERMES_SHA,
        "operations": [
            admission.qualify(operation, source or SHA, "PASS", FINGERPRINT, [], NOW)
            for operation, source in admission.OPERATIONS.items()
        ],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("managed-admission.json", json.dumps(envelope))
    blob = buf.getvalue()
    metadata = {
        "id": 17,
        "name": artifact_name,
        "expired": False,
        "workflow_run": {"id": 7, "head_sha": SHA},
        "size_in_bytes": len(blob),
        "created_at": "2026-12-26T11:00:00Z",
    }

    def api(args, **_kwargs):
        endpoint = args[-1]
        if endpoint.endswith(f"/runs/7/artifacts?name={artifact_name}"):
            return json.dumps({"total_count": 1, "artifacts": [metadata]}).encode()
        if endpoint.endswith("/artifacts/17/zip"):
            return blob
        raise AssertionError(endpoint)

    monkeypatch.setattr(admission.subprocess, "check_output", api)
    monkeypatch.setattr(admission, "approval_comments", lambda: [])
    started = admission.timestamp("2026-12-26T10:30:00Z")
    admission.verify_artifact(admission.REPOSITORY, SHA, 7, 3, started, NOW)
    metadata["created_at"] = "2026-12-26T10:29:59Z"
    with pytest.raises(ValueError, match="invalid managed admission evidence artifact"):
        admission.verify_artifact(admission.REPOSITORY, SHA, 7, 3, started, NOW)
    metadata["created_at"] = "2026-12-26T11:00:00Z"
    metadata["name"] = "managed-admission-7-2"
    with pytest.raises(ValueError, match="invalid managed admission evidence artifact"):
        admission.verify_artifact(admission.REPOSITORY, SHA, 7, 3, started, NOW)
