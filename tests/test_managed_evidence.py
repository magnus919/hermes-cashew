"""Exercise exact managed producer and release consumer contracts without GitHub writes."""

import hashlib
import importlib
import io
import json
import subprocess
import sys
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from integration import managed_evidence as evidence

UTC_TIMESTAMP = "%Y-%m-%dT%H:%M:%SZ"


def receipt(
    phase: str, case: str, graph: str = "cashew/storage-migration/brain.db"
) -> str:
    return "MANAGED_STORAGE_RECEIPT " + json.dumps(
        {"schema_version": 1, "phase": phase, "case": case, "graph": graph}
    )


@pytest.mark.parametrize(
    "failure", ["no-op", "wrong-graph", "duplicate", "unexpected", "wrong-phase"]
)
def test_restore_probe_receipt_is_required_and_exact(failure: str) -> None:
    expected = receipt("verify-restored", "restored prior managed graph")
    output = {
        "no-op": "storage scenario passed: restored prior managed graph",
        "wrong-graph": receipt(
            "verify-restored", "restored prior managed graph", "cashew/brain.db"
        ),
        "duplicate": expected + "\n" + expected,
        "unexpected": expected + "\n" + receipt("verify-restored", "other case"),
        "wrong-phase": receipt("seed", "restored prior managed graph"),
    }[failure]
    with pytest.raises(ValueError, match="storage probe receipt"):
        evidence.require_storage_receipts(
            output, evidence.verifier(), "verify-restored"
        )


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "migration-skipped",
        "changed-fingerprint",
        "revoked",
        "no-op-verify",
        "audited hard-GC residue cleared on restart",
        "unmapped legacy rowid vector preserved",
        "missing-backup-member",
        "wrong-restored-graph",
    ],
)
def test_terminal_evidence_connects_producer_to_release_consumer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str | None
) -> None:
    monkeypatch.syspath_prepend(str(Path(evidence.__file__).parent))
    runner = importlib.import_module("run_managed_host")
    policy = evidence.verifier()
    candidate = "a" * 40
    for key, value in {
        "GITHUB_REPOSITORY": policy["REPOSITORY"],
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": candidate,
        "GITHUB_RUN_ID": "601",
        "GITHUB_RUN_ATTEMPT": "2",
    }.items():
        monkeypatch.setenv(key, value)
    identity = evidence.workflow_identity(candidate, policy)
    now = datetime.now(timezone.utc)
    posted = (now - timedelta(minutes=2)).strftime(UTC_TIMESTAMP)
    expiry = (now + timedelta(minutes=15)).strftime(UTC_TIMESTAMP)
    scans = {
        sha: {"classification": "PASS", "findings": []}
        for sha in (candidate, runner.TRACKING_BASE, runner.PREVIOUS)
    }
    scans[runner.TRACKING_BASE]["classification"] = "CAUTION"
    scans[runner.TRACKING_BASE]["findings"] = [
        {
            "pattern_id": "manual_review",
            "severity": "MEDIUM",
            "category": "runtime",
            "file": "README.md",
            "line": 4,
            "match": "example",
            "description": "synthetic",
        }
    ]
    comment = {
        "id": "IC_synthetic",
        "url": "https://github.com/magnus919/hermes-cashew/issues/272#issuecomment-1",
        "body": policy["APPROVAL"]
        + json.dumps(
            {
                "operation": "tracking-seed",
                "sha": runner.TRACKING_BASE,
                "hermes_sha": identity["hermes_revision"],
                "fingerprint": policy["findings_fingerprint"](
                    scans[runner.TRACKING_BASE]["findings"]
                ),
                "expires": expiry,
            }
        ),
        "createdAt": posted,
        "updatedAt": posted,
        "lastEditedAt": None,
        "isMinimized": False,
        "author": {"__typename": "User", "databaseId": policy["OWNER_ID"]},
    }
    comments = [comment]
    policy["approval_comments"] = lambda: comments
    monkeypatch.setattr(evidence, "verifier", lambda: policy)
    scans_path = tmp_path / "scans.json"
    approvals = tmp_path / "approvals.json"
    evidence.write_json(scans_path, {"identity": identity, "scans": scans})
    options = ["--candidate", candidate, "--scans", str(scans_path)]
    monkeypatch.setattr(
        sys, "argv", ["evidence", "approve", *options, "--output", str(approvals)]
    )
    evidence.main()

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    record_path = runtime / "runtime-admission.json"
    admission = runner.ManagedAdmission(approvals, identity, policy)
    for name, source in policy["OPERATIONS"].items():
        revision = source or candidate
        admission.verify(name, revision, scans[revision])
    admission.write(record_path)
    if failure == "changed-fingerprint":
        altered = json.loads(record_path.read_bytes())
        altered["operations"][0]["fingerprint"] = "b" * 64
        record_path.unlink()
        evidence.write_json(record_path, altered)

    log = runtime / "managed-hermes.log"
    rows = [
        f"PASS fresh managed install {candidate}",
        f"PASS tracking update {runner.TRACKING_BASE} -> {candidate}",
        f"PASS pinned upgrade and restore {runner.PREVIOUS} -> {candidate} -> {runner.PREVIOUS}",
    ]
    if failure != "migration-skipped":
        rows.append("PASS managed storage migration and restart matrix")
    rows.extend(
        receipt(phase, case)
        for phase, cases in evidence.STORAGE_CASES.items()
        for case in cases
        if case != failure and not (failure == "no-op-verify" and phase == "verify")
    )
    rows.extend(
        (
            "MANAGED_CUSTOM_GRAPH_BACKUP_SHA256 " + "a" * 64,
            "MANAGED_CUSTOM_GRAPH_RESTORED_SHA256 "
            + ("b" if failure == "wrong-restored-graph" else "a") * 64,
        )
    )
    log.write_text("\n".join(rows) + "\n")
    with zipfile.ZipFile(runtime / "before-upgrade.zip", "w") as archive:
        archive.writestr("config.yaml", "{}")
        if failure != "missing-backup-member":
            archive.writestr("cashew/storage-migration/brain.db", b"synthetic backup")
    (runtime / "candidate-before-restore.db").write_bytes(b"synthetic database")
    sums = "".join(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
        for path in runtime.iterdir()
    )
    (runtime / "SHA256SUMS").write_text(sums)
    if failure == "revoked":
        comments.append(
            {
                **comment,
                "id": "IC_revocation",
                "body": policy["REVOCATION"]
                + json.dumps({"approval_url": comment["url"]}),
            }
        )
    final = tmp_path / "managed-admission.json"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "evidence",
            "verdict",
            *options,
            "--approvals",
            str(approvals),
            "--runtime",
            str(runtime),
            "--output",
            str(final),
        ],
    )
    if failure is not None:
        with pytest.raises(
            ValueError,
            match={
                "migration-skipped": "incomplete managed runtime",
                "changed-fingerprint": "does not match the trusted approvals",
                "revoked": "unchanged maintainer approval",
                "no-op-verify": "missing storage probe receipts",
                "audited hard-GC residue cleared on restart": "missing storage probe receipts",
                "unmapped legacy rowid vector preserved": "missing storage probe receipts",
                "missing-backup-member": "terminal backup evidence lacks the custom migration graph",
                "wrong-restored-graph": "missing or mismatched managed custom graph",
            }[failure],
        ):
            evidence.main()
        assert not final.exists()
        return
    evidence.main()

    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as artifact:
        artifact.writestr(final.name, final.read_bytes())
    blob = data.getvalue()
    metadata = {
        "id": 5,
        "name": "managed-admission-601-2",
        "expired": False,
        "workflow_run": {"id": 601, "head_sha": candidate},
        "size_in_bytes": len(blob),
        "created_at": now.strftime(UTC_TIMESTAMP),
    }

    def github_api(args: list[str], **_kwargs: object) -> bytes:
        if args[-1].endswith("/runs/601/artifacts?name=managed-admission-601-2"):
            return json.dumps({"total_count": 1, "artifacts": [metadata]}).encode()
        assert args[-1].endswith("/artifacts/5/zip")
        return blob

    monkeypatch.setattr(subprocess, "check_output", github_api)
    monkeypatch.setitem(
        policy["verify_artifact"].__globals__, "approval_comments", lambda: comments
    )
    policy["verify_artifact"](
        policy["REPOSITORY"],
        candidate,
        601,
        2,
        now - timedelta(seconds=5),
        now + timedelta(seconds=5),
    )
