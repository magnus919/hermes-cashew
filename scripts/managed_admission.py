"""Verify manually posted, operation-specific managed-install admission."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import zipfile
from datetime import datetime, timezone
from typing import Any

REPOSITORY = "magnus919/hermes-cashew"
REPOSITORY_ID = 1215464508
OWNER_ID = 942000
ISSUE_ID = "I_kwDOSHKEPM8AAAABjdHLaw"
HERMES_SHA = "064c0c9df2d1df27a813b5978bcd11fd757dcb2d"
TRACKING_SHA = "602b27c75a92dcfa649a97ab34eff94d88e71c89"
PINNED_SHA = "e1100f80045591046213b8ee7d4c738935f44b29"
OPERATIONS = {
    "fresh-candidate": None,
    "tracking-seed": TRACKING_SHA,
    "tracking-update": None,
    "pinned-seed": PINNED_SHA,
    "pinned-replacement": None,
    "pinned-restore": PINNED_SHA,
}
FINDING_FIELDS = (
    "pattern_id",
    "severity",
    "category",
    "file",
    "line",
    "match",
    "description",
)
APPROVAL = "CASHEW MANAGED APPROVAL v1\n"
REVOCATION = "CASHEW MANAGED REVOCATION v1\n"
QUERY = """
query($cursor: String) {
  repository(owner: "magnus919", name: "hermes-cashew") {
    databaseId
    owner { __typename ... on User { databaseId } }
    issue(number: 272) {
      id
      comments(first: 100, after: $cursor) {
        totalCount
        pageInfo { hasNextPage endCursor }
        nodes {
          id url body createdAt updatedAt lastEditedAt isMinimized
          author { __typename ... on User { databaseId } }
        }
      }
    }
  }
}
"""


def timestamp(value: str) -> datetime:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        raise ValueError("expected a UTC Actions timestamp")
    return datetime.fromisoformat(f"{value[:-1]}+00:00")


def approval_comments() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    cursors: set[str] = set()
    cursor = None
    expected_count = None
    while True:
        args = [
            "gh",
            "api",
            "graphql",
            "--hostname",
            "github.com",
            "-f",
            f"query={QUERY}",
        ]
        if cursor is not None:
            args.extend(("-f", f"cursor={cursor}"))
        data = json.loads(subprocess.check_output(args, timeout=20))
        if data.get("errors"):
            raise ValueError("GitHub could not verify the approval tracker")
        repo = data["data"]["repository"]
        if (
            repo["databaseId"] != REPOSITORY_ID
            or repo["owner"]
            != {
                "__typename": "User",
                "databaseId": OWNER_ID,
            }
            or repo["issue"]["id"] != ISSUE_ID
        ):
            raise ValueError("wrong repository, owner, or approval tracker")
        comments = repo["issue"]["comments"]
        if expected_count is None:
            expected_count = comments["totalCount"]
        if comments["totalCount"] != expected_count:
            raise ValueError("approval tracker changed while reading")
        records.extend(comments["nodes"])
        if not comments["pageInfo"]["hasNextPage"]:
            if (
                len(records) != expected_count
                or len({r["id"] for r in records}) != expected_count
            ):
                raise ValueError("incomplete approval tracker")
            return records
        cursor = comments["pageInfo"]["endCursor"]
        if not cursor or cursor in cursors or len(cursors) >= 9:
            raise ValueError("approval tracker pagination did not complete")
        cursors.add(cursor)


def _owner(comment: dict[str, Any]) -> bool:
    return comment["author"] == {"__typename": "User", "databaseId": OWNER_ID}


def _unedited(comment: dict[str, Any]) -> bool:
    return (
        comment["lastEditedAt"] is None
        and comment["createdAt"] == comment["updatedAt"]
        and not comment["isMinimized"]
    )


def _payload(body: str, prefix: str) -> dict[str, Any]:
    payload = _json(body.removeprefix(prefix))
    if not isinstance(payload, dict):
        raise ValueError("invalid approval record")
    return payload


def _json(raw: bytes | str) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("duplicate admission fields")
        return value

    return json.loads(raw, object_pairs_hook=unique)


def findings_fingerprint(findings: list[dict[str, Any]]) -> str:
    for finding in findings:
        if set(finding) != set(FINDING_FIELDS) or any(
            type(finding[key]) is not (int if key == "line" else str)
            for key in FINDING_FIELDS
        ):
            raise ValueError("invalid stock scanner finding")
        file = finding["file"]
        if file.startswith("/") or "\\" in file or ".." in file.split("/"):
            raise ValueError("scanner finding path is not relative to the plugin")
    ordered = sorted(
        findings, key=lambda finding: tuple(finding[key] for key in FINDING_FIELDS)
    )
    data = json.dumps(ordered, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def qualify(
    operation: str,
    sha: str,
    classification: str,
    fingerprint: str,
    comments: list[dict[str, Any]],
    now: datetime,
    *,
    previously: dict[str, Any] | None = None,
    approved_before: datetime | None = None,
) -> dict[str, Any]:
    if operation not in OPERATIONS:
        raise ValueError("unknown managed operation")
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or OPERATIONS[operation] not in (
        None,
        sha,
    ):
        raise ValueError("wrong managed source SHA")
    if classification not in {"PASS", "CAUTION"}:
        raise ValueError("dangerous or unknown scan classification")
    if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
        raise ValueError("expected full scanner findings SHA-256")
    scope = {
        "operation": operation,
        "sha": sha,
        "hermes_sha": HERMES_SHA,
        "fingerprint": fingerprint,
    }
    record: dict[str, Any] = {
        **scope,
        "classification": classification,
        "approval": None,
    }
    if classification == "CAUTION":
        revoked: set[str] = set()
        approved = []
        for comment in filter(_owner, comments):
            body = comment["body"]
            if body.startswith(REVOCATION):
                data = _payload(body, REVOCATION)
                if set(data) != {"approval_url"} or not isinstance(
                    data["approval_url"], str
                ):
                    raise ValueError("invalid maintainer revocation")
                revoked.add(data["approval_url"])
            if not body.startswith(APPROVAL) or not _unedited(comment):
                continue
            data = _payload(body, APPROVAL)
            if set(data) != {*scope, "expires"} or any(
                data[key] != value for key, value in scope.items()
            ):
                continue
            created = timestamp(comment["createdAt"])
            expires = timestamp(data["expires"])
            if created <= now < expires and (
                approved_before is None or created < approved_before
            ):
                approved.append(
                    {
                        "id": comment["id"],
                        "url": comment["url"],
                        "body_sha256": hashlib.sha256(body.encode()).hexdigest(),
                        "created_at": comment["createdAt"],
                        "expires": data["expires"],
                    }
                )
        valid = [item for item in approved if item["url"] not in revoked]
        if previously is not None:
            valid = [item for item in valid if item == previously["approval"]]
        if len(valid) != 1:
            raise ValueError(
                f"{operation}: no unique valid, unchanged maintainer approval"
            )
        record["approval"] = valid[0]
    if previously is not None and previously != record:
        raise ValueError(f"{operation}: admission evidence changed")
    return record


def verify_evidence(
    payload: bytes,
    candidate: str,
    comments: list[dict[str, Any]],
    now: datetime,
    cutoff: datetime,
) -> None:
    envelope = _json(payload)
    if (
        not isinstance(envelope, dict)
        or set(envelope)
        != {"schema_version", "candidate", "hermes_revision", "operations"}
        or type(envelope["schema_version"]) is not int
        or envelope["schema_version"] != 1
        or envelope["candidate"] != candidate
        or envelope["hermes_revision"] != HERMES_SHA
    ):
        raise ValueError("invalid managed admission evidence envelope")
    records = envelope["operations"]
    if not isinstance(records, list) or len(records) != len(OPERATIONS):
        raise ValueError("managed admission evidence is incomplete")
    operations = {record["operation"]: record for record in records}
    if operations.keys() != OPERATIONS.keys():
        raise ValueError("managed admission operations are missing or duplicated")
    for operation, source in OPERATIONS.items():
        record = operations[operation]
        qualify(
            operation,
            source or candidate,
            record["classification"],
            record["fingerprint"],
            comments,
            now,
            previously=record,
            approved_before=cutoff,
        )


def load_artifact(
    repo: str,
    candidate: str,
    run_id: int,
    attempt: int,
    started: datetime,
    cutoff: datetime,
) -> bytes:
    if repo != REPOSITORY or type(run_id) is not int or type(attempt) is not int:
        raise ValueError(
            "admission evidence must be from the canonical managed attempt"
        )
    root = f"repos/{REPOSITORY}/actions"
    name = f"managed-admission-{run_id}-{attempt}"
    listing = json.loads(
        subprocess.check_output(
            [
                "gh",
                "api",
                "--hostname",
                "github.com",
                f"{root}/runs/{run_id}/artifacts?name={name}",
            ],
            timeout=20,
        )
    )
    artifacts = listing["artifacts"]
    if listing["total_count"] != 1 or len(artifacts) != 1:
        raise ValueError("expected one immutable managed admission evidence artifact")
    artifact = artifacts[0]
    if not (
        artifact["name"] == name
        and not artifact["expired"]
        and artifact["workflow_run"]["id"] == run_id
        and artifact["workflow_run"]["head_sha"] == candidate
        and started <= timestamp(artifact["created_at"]) <= cutoff
        and 0 < artifact["size_in_bytes"] < 65536
        and type(artifact["id"]) is int
    ):
        raise ValueError("invalid managed admission evidence artifact")
    blob = subprocess.check_output(
        [
            "gh",
            "api",
            "--hostname",
            "github.com",
            f"{root}/artifacts/{artifact['id']}/zip",
        ],
        timeout=20,
    )
    if len(blob) >= 65536:
        raise ValueError("managed admission archive is too large")
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as zipped:
            (item,) = zipped.infolist()
            if item.filename != "managed-admission.json" or item.file_size >= 65536:
                raise ValueError("invalid managed admission archive member")
            payload = zipped.read(item)
    except zipfile.BadZipFile as exc:
        raise ValueError("invalid managed admission archive") from exc
    return payload


def verify_artifact(
    repo: str,
    candidate: str,
    run_id: int,
    attempt: int,
    started: datetime,
    cutoff: datetime,
) -> None:
    payload = load_artifact(repo, candidate, run_id, attempt, started, cutoff)
    comments = approval_comments()
    verify_evidence(payload, candidate, comments, datetime.now(timezone.utc), cutoff)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operation", required=True, choices=OPERATIONS)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--classification", required=True, choices=("PASS", "CAUTION"))
    parser.add_argument("--fingerprint", required=True)
    args = parser.parse_args()
    try:
        if os.environ["GITHUB_REPOSITORY"] != REPOSITORY:
            raise ValueError("approval is only valid in the canonical repository")
        if OPERATIONS[args.operation] is None and args.sha != os.environ["GITHUB_SHA"]:
            raise ValueError("operation must target the workflow commit")
        comments = approval_comments() if args.classification == "CAUTION" else []
        result = qualify(
            args.operation,
            args.sha,
            args.classification,
            args.fingerprint,
            comments,
            datetime.now(timezone.utc),
        )
        print(json.dumps(result, sort_keys=True))
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        raise SystemExit(f"HOLD: {exc}") from None


if __name__ == "__main__":
    main()
