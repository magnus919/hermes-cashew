"""Bind each managed workflow handoff to its exact run attempt and candidate."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import runpy
import stat
import zipfile
from datetime import datetime, timezone
from pathlib import Path

VERIFIER = Path(__file__).resolve().parents[1] / "scripts/managed_admission.py"
CUSTOM_GRAPH = "cashew/storage-migration/brain.db"
STORAGE_RECEIPT = "MANAGED_STORAGE_RECEIPT "
STORAGE_CASES = {
    "seed": ("seeded prior managed graph",),
    "verify": (
        "prior release, unchanged model, stable epoch",
        "same-dimension-model",
        "larger-dimension-model",
        "mixed-ordinary",
        "legacy-rowid-vec",
        "malformed-ordinary",
        "stale-canonical-vec",
        "pinned decay history and live model migration",
        "unreconstructable canonical vec preserved",
        "audited hard-GC residue cleared on restart",
        "unmapped legacy rowid vector preserved",
        "unsupported native vector extension",
        "retry in fresh process and unchanged restart",
        "child interruption, keyword fallback, backup restore, retry",
    ),
    "verify-restored": ("restored prior managed graph",),
}


def verifier(path: Path = VERIFIER) -> dict:
    return runpy.run_path(str(path))


def workflow_identity(candidate: str, policy: dict) -> dict:
    if (
        os.environ.get("GITHUB_REPOSITORY") != policy["REPOSITORY"]
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
        or os.environ.get("GITHUB_SHA") != candidate
        or not re.fullmatch(r"[0-9a-f]{40}", candidate)
    ):
        raise ValueError("managed qualification requires the exact canonical main SHA")
    identity = {
        "candidate": candidate,
        "hermes_revision": policy["HERMES_SHA"],
        "run_id": os.environ["GITHUB_RUN_ID"],
        "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
    }
    for key in ("run_id", "run_attempt"):
        if not re.fullmatch(r"[1-9][0-9]*", identity[key]):
            raise ValueError("invalid managed workflow run or attempt")
    return identity


def write_json(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8") as output:
        output.write(json.dumps(data, sort_keys=True) + "\n")


def file_sha256(path: Path) -> str:
    content = hashlib.sha256()
    with path.open("rb") as artifact:
        for block in iter(lambda: artifact.read(1024 * 1024), b""):
            content.update(block)
    return content.hexdigest()


def read_handoff(path: Path, identity: dict, key: str, policy: dict) -> object:
    data = policy["_json"](path.read_bytes())
    if (
        not isinstance(data, dict)
        or set(data) != {"identity", key}
        or data["identity"] != identity
    ):
        raise ValueError("managed handoff is not from this exact run attempt")
    return data[key]


def approval_envelope(records: list[dict], identity: dict) -> dict:
    return {
        "schema_version": 1,
        "candidate": identity["candidate"],
        "hermes_revision": identity["hermes_revision"],
        "operations": records,
    }


def operation_bindings(scans: dict, identity: dict, policy: dict) -> list[dict]:
    candidate = identity["candidate"]
    required = {sha or candidate for sha in policy["OPERATIONS"].values()}
    if not isinstance(scans, dict) or scans.keys() != required:
        raise ValueError("missing or extra exact stock scanner results")
    results = []
    for name, source in policy["OPERATIONS"].items():
        sha = source or candidate
        scan = scans[sha]
        if (
            not isinstance(scan, dict)
            or set(scan) != {"classification", "findings"}
            or scan["classification"] not in {"PASS", "CAUTION"}
            or not isinstance(scan["findings"], list)
        ):
            raise ValueError(f"HOLD {name}: dangerous, unknown or invalid stock scan")
        results.append(
            {
                "operation": name,
                "sha": sha,
                "classification": scan["classification"],
                "fingerprint": policy["findings_fingerprint"](scan["findings"]),
            }
        )
    return results


def load_approvals(path: Path, identity: dict, policy: dict) -> list[dict]:
    records = read_handoff(path, identity, "operations", policy)
    operations = policy["OPERATIONS"]
    if not isinstance(records, list) or len(records) != len(operations):
        raise ValueError("incomplete managed approval handoff")
    for (name, sha), record in zip(operations.items(), records, strict=True):
        if (
            not isinstance(record, dict)
            or set(record)
            != {
                "operation",
                "sha",
                "hermes_sha",
                "classification",
                "fingerprint",
                "approval",
            }
            or record["operation"] != name
            or record["sha"] != (sha or identity["candidate"])
            or record["hermes_sha"] != identity["hermes_revision"]
            or record["classification"] not in {"PASS", "CAUTION"}
            or not re.fullmatch(r"[0-9a-f]{64}", record["fingerprint"])
            or (record["approval"] is None) != (record["classification"] == "PASS")
        ):
            raise ValueError("unbound managed approval record")
    return records


def require_storage_receipts(output: str, policy: dict, *phases: str) -> None:
    expected = {(phase, case) for phase in phases for case in STORAGE_CASES[phase]}
    seen = set()
    for line in output.splitlines():
        if not line.startswith(STORAGE_RECEIPT):
            continue
        record = policy["_json"](line.removeprefix(STORAGE_RECEIPT))
        if (
            not isinstance(record, dict)
            or set(record) != {"schema_version", "phase", "case", "graph"}
            or type(record["schema_version"]) is not int
            or record["schema_version"] != 1
            or record["graph"] != CUSTOM_GRAPH
            or not isinstance(record["phase"], str)
            or not isinstance(record["case"], str)
        ):
            raise ValueError("invalid storage probe receipt")
        key = (record["phase"], record["case"])
        if key not in expected or key in seen:
            raise ValueError("unexpected or duplicate storage probe receipt")
        seen.add(key)
    if seen != expected:
        raise ValueError("missing storage probe receipts")


def validate_runtime(
    path: Path, identity: dict, approvals: list[dict], policy: dict
) -> None:
    records = load_approvals(path / "runtime-admission.json", identity, policy)
    if records != approvals:
        raise ValueError("runtime admission does not match the trusted approvals")
    required = {
        "runtime-admission.json",
        "managed-hermes.log",
        "before-upgrade.zip",
        "candidate-before-restore.db",
    }
    checksums = {}
    for line in (path / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        digest, separator, name = line.partition("  ")
        if not separator or name not in required or name in checksums:
            raise ValueError("invalid managed runtime digest manifest")
        checksums[name] = digest
    if checksums.keys() != required:
        raise ValueError("missing managed runtime checksums")
    for name, digest in checksums.items():
        if file_sha256(path / name) != digest:
            raise ValueError(f"invalid managed evidence digest: {name}")
    with zipfile.ZipFile(path / "before-upgrade.zip") as archive:
        graph = [
            entry for entry in archive.infolist() if entry.filename == CUSTOM_GRAPH
        ]
        if (
            len(graph) != 1
            or not graph[0].file_size
            or stat.S_ISLNK(graph[0].external_attr >> 16)
        ):
            raise ValueError(
                "terminal backup evidence lacks the custom migration graph"
            )
    log = (path / "managed-hermes.log").read_text(encoding="utf-8")
    candidate = identity["candidate"]
    baseline, pinned = policy["TRACKING_SHA"], policy["PINNED_SHA"]
    expected = (
        f"PASS fresh managed install {candidate}",
        f"PASS tracking update {baseline} -> {candidate}",
        f"PASS pinned upgrade and restore {pinned} -> {candidate} -> {pinned}",
        "PASS managed storage migration and restart matrix",
    )
    rows = log.splitlines()
    if any(rows.count(line) != 1 for line in expected) or re.search(
        r"Downloading.*(MiniLM|gte-)", log
    ):
        raise ValueError("incomplete managed runtime results")
    require_storage_receipts(log, policy, *STORAGE_CASES)
    backup = re.findall(
        r"^MANAGED_CUSTOM_GRAPH_BACKUP_SHA256 ([0-9a-f]{64})$", log, re.M
    )
    restored = re.findall(
        r"^MANAGED_CUSTOM_GRAPH_RESTORED_SHA256 ([0-9a-f]{64})$", log, re.M
    )
    if len(backup) != 1 or backup != restored:
        raise ValueError(
            "missing or mismatched managed custom graph backup and restore"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("approve", "verdict"))
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--scans", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--approvals", type=Path)
    parser.add_argument("--runtime", type=Path)
    args = parser.parse_args()
    policy = verifier()
    identity = workflow_identity(args.candidate, policy)
    bindings = operation_bindings(
        read_handoff(args.scans, identity, "scans", policy), identity, policy
    )
    instant = datetime.now(timezone.utc)
    if args.mode == "approve":
        comments = (
            policy["approval_comments"]()
            if any(record["classification"] == "CAUTION" for record in bindings)
            else []
        )
        operations = [
            policy["qualify"](**record, comments=comments, now=instant)
            for record in bindings
        ]
        write_json(args.output, {"identity": identity, "operations": operations})
        return
    if args.approvals is None or args.runtime is None:
        parser.error("verdict requires approval and runtime artifacts")
    approvals = load_approvals(args.approvals, identity, policy)
    if [
        {key: record[key] for key in binding}
        for binding, record in zip(bindings, approvals, strict=True)
    ] != bindings:
        raise ValueError("approved operations changed since the exact stock scan")
    validate_runtime(args.runtime, identity, approvals, policy)
    evidence = approval_envelope(approvals, identity)
    policy["verify_evidence"](
        json.dumps(evidence).encode("utf-8"),
        args.candidate,
        policy["approval_comments"]()
        if any(record["classification"] == "CAUTION" for record in approvals)
        else [],
        datetime.now(timezone.utc),
        instant,
    )
    write_json(args.output, evidence)


if __name__ == "__main__":
    main()
