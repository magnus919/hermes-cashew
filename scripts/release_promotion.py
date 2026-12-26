"""Bind v0.11.0 promotion to the owner's exact successful rehearsal."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from managed_admission import (
    OWNER_ID,
    REPOSITORY,
    REPOSITORY_ID,
    approval_comments,
    timestamp,
)

TAG = "v0.11.0"
WORKFLOW = ".github/workflows/release.yml"
WORKFLOW_ID = 263874528
APPROVAL = "CASHEW RELEASE QUALIFICATION v1\n"
REVOCATION = "CASHEW RELEASE QUALIFICATION REVOCATION v1\n"
FILES = ("hermes_cashew-0.11.0-py3-none-any.whl", "hermes_cashew-0.11.0.tar.gz")
MAX_FILE = 64 * 1024 * 1024
API = f"https://api.github.com/repos/{REPOSITORY}"
ACTIONS = f"{API}/actions"
BUILD = "Build distribution"
SUCCESS_JOBS = {
    "Check PyPI release policy",
    "Run tests",
    BUILD,
    "Verify built wheel and sdist",
    "Verify release wheel on Hermes v1.1.0",
    "Verify prior managed qualification",
}
SKIPPED_JOBS = {"Publish to PyPI", "Create GitHub Release"}
Json = dict[str, Any]
Lookup = Callable[[str], Json]
Confirm = Callable[[list[Json]], None]


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def positive(value: object) -> bool:
    return type(value) is int and value > 0


def env_id(name: str) -> int:
    value = os.environ[name]
    require(re.fullmatch(r"[1-9][0-9]{0,18}", value) is not None, f"invalid {name}")
    return int(value)


def sha(value: object, length: int = 40) -> bool:
    return (
        isinstance(value, str)
        and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None
    )


def unique(pairs: list[tuple[str, Any]]) -> Json:
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate release qualification fields")
    return obj


def payload(body: str, prefix: str, keys: set[str]) -> Json:
    require(len(body) <= 4096, "oversized release qualification record")
    data = json.loads(body[len(prefix) :], object_pairs_hook=unique)
    require(
        isinstance(data, dict) and set(data) == keys, "invalid qualification fields"
    )
    return cast(Json, data)


def unedited(comment: Json) -> bool:
    return (
        comment["lastEditedAt"] is None
        and comment["updatedAt"] == comment["createdAt"]
        and comment["isMinimized"] is False
    )


def approval(
    comments: list[Json], candidate: str, cutoff: datetime
) -> tuple[Json, datetime, tuple[str, str, str]]:
    matches = []
    revoked = set()
    for comment in comments:
        if comment["author"] != {"__typename": "User", "databaseId": OWNER_ID}:
            continue
        body = comment["body"]
        if body.startswith(REVOCATION):
            require(unedited(comment), "edited or minimized qualification revocation")
            record = payload(body, REVOCATION, {"approval_url"})
            revoked.add(record["approval_url"])
        elif body.startswith(APPROVAL):
            record = payload(
                body,
                APPROVAL,
                {"candidate", "run_id", "attempt", "artifact_id", "files"},
            )
            require(sha(record["candidate"]), "invalid qualification candidate")
            if record["candidate"] == candidate:
                matches.append((comment, record))
    require(len(matches) == 1, "expected one owner qualification record for candidate")
    comment, record = matches[0]
    url = comment["url"]
    created = timestamp(comment["createdAt"])
    require(
        isinstance(url, str)
        and re.fullmatch(
            rf"https://github\.com/{re.escape(REPOSITORY)}/issues/272#issuecomment-[1-9][0-9]*",
            url,
        )
        is not None
        and unedited(comment)
        and url not in revoked
        and created < cutoff,
        "qualification record edited, revoked, or not before original cutoff",
    )
    require(
        all(positive(record[key]) for key in ("run_id", "attempt", "artifact_id")),
        "invalid qualification Actions IDs",
    )
    files = record["files"]
    require(
        isinstance(files, dict) and set(files) == set(FILES),
        "invalid qualified filenames",
    )
    for item in files.values():
        require(
            isinstance(item, dict)
            and set(item) == {"size", "sha256"}
            and positive(item["size"])
            and item["size"] <= MAX_FILE
            and sha(item["sha256"], 64),
            "invalid qualification file size or digest",
        )
    body_digest = hashlib.sha256(comment["body"].encode()).hexdigest()
    return record, created, (comment["id"], url, body_digest)


def rows(data: Json, key: str) -> list[Json]:
    result = data[key]
    require(
        isinstance(result, list) and len(result) == data["total_count"],
        f"incomplete {key}",
    )
    return cast(list[Json], result)


def exact_run(
    run: Json, run_id: int, attempt: int, candidate: str, branch: str, event: str
) -> bool:
    return bool(
        run["id"] == run_id
        and run["run_attempt"] == attempt
        and run["workflow_id"] == WORKFLOW_ID
        and run["path"] == WORKFLOW
        and run["head_sha"] == candidate
        and run["head_branch"] == branch
        and run["event"] == event
        and run["repository"]["id"] == REPOSITORY_ID
        and run["head_repository"]["id"] == REPOSITORY_ID
    )


def artifact(
    api: Lookup,
    candidate: str,
    run_id: int,
    attempt: int,
    artifact_id: int,
    branch: str,
    start: datetime,
    end: datetime | None = None,
) -> None:
    path = f"{ACTIONS}/runs/{run_id}/artifacts?name=dist-{attempt}&per_page=100"
    listing = rows(api(path), "artifacts")
    require(
        len(listing) == 1
        and listing[0]["id"] == artifact_id
        and listing[0]["name"] == f"dist-{attempt}",
        "expected the unique approved attempt artifact ID",
    )
    item = api(f"{ACTIONS}/artifacts/{artifact_id}")
    origin = item["workflow_run"]
    created = timestamp(item["created_at"])
    require(
        item["id"] == artifact_id
        and item["name"] == f"dist-{attempt}"
        and item["expired"] is False
        and start <= created
        and (end is None or created <= end)
        and origin["id"] == run_id
        and origin["repository_id"] == origin["head_repository_id"] == REPOSITORY_ID
        and origin["head_branch"] == branch
        and origin["head_sha"] == candidate,
        "artifact does not identify a live artifact of the exact attempt",
    )


def rehearsal(
    api: Lookup, record: Json, candidate: str, approval_created: datetime
) -> None:
    run_id, attempt = record["run_id"], record["attempt"]
    root = f"{ACTIONS}/runs/{run_id}"
    run = api(root)
    trial = api(f"{root}/attempts/{attempt}")
    for result in (run, trial):
        require(
            exact_run(result, run_id, attempt, candidate, "main", "workflow_dispatch")
            and result["status"] == "completed"
            and result["conclusion"] == "success",
            "expected the current successful exact-main Release rehearsal attempt",
        )
    start, end = timestamp(trial["run_started_at"]), timestamp(trial["updated_at"])
    require(
        timestamp(run["created_at"]) <= start <= end < approval_created,
        "successful rehearsal must finish before owner qualification",
    )
    jobs = rows(api(f"{root}/attempts/{attempt}/jobs?per_page=100"), "jobs")
    by_name = {job["name"]: job for job in jobs}
    require(
        len(jobs) == len(by_name) and set(by_name) == SUCCESS_JOBS | SKIPPED_JOBS,
        "unexpected Release rehearsal job set",
    )
    for name, job in by_name.items():
        require(
            job["run_id"] == run_id
            and job["status"] == "completed"
            and job["conclusion"] == ("success" if name in SUCCESS_JOBS else "skipped"),
            "Release rehearsal did not pass all gates with both writers skipped",
        )
    build = by_name[BUILD]
    source = [
        step for step in build["steps"] if step["name"] == "Build wheel and sdist"
    ]
    require(
        len(source) == 1
        and source[0]["status"] == "completed"
        and source[0]["conclusion"] == "success",
        "a promotion consumer cannot be used as a source rehearsal",
    )
    built_start, built_end = (
        timestamp(build["started_at"]),
        timestamp(build["completed_at"]),
    )
    require(
        start <= built_start <= built_end <= end,
        "rehearsal build is outside attempt window",
    )
    artifact(
        api,
        candidate,
        run_id,
        attempt,
        record["artifact_id"],
        "main",
        built_start,
        built_end,
    )
    require(api(root) == run, "source rehearsal changed during qualification")


def tag_object(api: Lookup, candidate: str) -> str:
    ref = api(f"{API}/git/ref/tags/{TAG}")
    obj = ref["object"]
    require(
        ref["ref"] == f"refs/tags/{TAG}" and sha(obj["sha"]), "invalid release tag ref"
    )
    if obj["type"] == "tag":
        annotated = api(f"{API}/git/tags/{obj['sha']}")
        require(
            annotated["sha"] == obj["sha"] and annotated["tag"] == TAG,
            "wrong annotated release tag",
        )
        target = annotated["object"]
    else:
        target = obj
    require(
        target["type"] == "commit" and target["sha"] == candidate,
        "release tag does not point directly to the candidate",
    )
    return cast(str, obj["sha"])


def event_payload() -> Json:
    with Path(os.environ["GITHUB_EVENT_PATH"]).open("rb") as stream:
        raw = stream.read(2 * 1024 * 1024 + 1)
    require(len(raw) <= 2 * 1024 * 1024, "oversized promotion event")
    event = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(event, dict), "invalid promotion event")
    return cast(Json, event)


def pushed_tag_object(payload: Json) -> str:
    require(
        os.environ["GITHUB_EVENT_NAME"] == "push"
        and payload["ref"] == f"refs/tags/{TAG}"
        and payload["created"] is True
        and payload["deleted"] is False
        and payload["forced"] is False
        and sha(payload["after"]),
        "expected the original v0.11.0 tag creation event",
    )
    return cast(str, payload["after"])


def live(
    api: Lookup, candidate: str, *, issued_id: int | None = None
) -> tuple[Json, str, str | None, Confirm]:
    require(
        sha(candidate) and os.environ["GITHUB_REPOSITORY"] == REPOSITORY,
        "promotion requires the canonical repository and candidate",
    )
    event = os.environ["GITHUB_EVENT_NAME"]
    if event == "push":
        branch, ref_type = TAG, "tag"
    else:
        require(
            event == "workflow_dispatch" and issued_id is None,
            "invalid promotion event",
        )
        branch, ref_type = "main", "branch"
    ref = f"refs/{'tags' if ref_type == 'tag' else 'heads'}/{branch}"
    require(
        os.environ["GITHUB_REF"] == ref and os.environ["GITHUB_REF_TYPE"] == ref_type,
        "invalid promotion ref",
    )
    payload = event_payload()
    if event == "workflow_dispatch":
        enabled = payload["inputs"]["verify_promotion"]
        require(
            enabled is True or enabled == "true",
            "manual promotion requires explicit verification-only input",
        )
    run_id, attempt = env_id("GITHUB_RUN_ID"), env_id("GITHUB_RUN_ATTEMPT")
    run = api(f"{ACTIONS}/runs/{run_id}")
    require(
        exact_run(run, run_id, attempt, candidate, branch, event),
        "promotion run does not identify the exact Release checkout",
    )
    cutoff = timestamp(run["created_at"])
    record, created, identity = approval(approval_comments(), candidate, cutoff)
    rehearsal(api, record, candidate, created)
    if issued_id is not None:
        issued = api(f"{ACTIONS}/runs/{run_id}/attempts/{attempt}")
        require(
            exact_run(issued, run_id, attempt, candidate, branch, event),
            "issued artifact attempt does not match the live Release run",
        )
        artifact(
            api,
            candidate,
            run_id,
            attempt,
            issued_id,
            branch,
            timestamp(issued["run_started_at"]),
        )
    main = api(f"{API}/git/ref/heads/main")["object"]
    require(
        main["type"] == "commit" and main["sha"] == candidate,
        "promotion candidate is no longer canonical main",
    )
    object_id = None
    if event == "push":
        object_id = tag_object(api, candidate)
        require(
            pushed_tag_object(payload) == object_id,
            "live tag object does not match the original tag creation event",
        )
    receipt = hashlib.sha256(
        json.dumps(
            [event, run_id, attempt, object_id, identity, record],
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
    ).hexdigest()

    def confirm(comments: list[Json]) -> None:
        require(
            approval(comments, candidate, cutoff) == (record, created, identity),
            "promotion approval changed during verification",
        )

    return record, receipt, object_id, confirm


def require_checkout(candidate: str) -> None:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, timeout=10)
    require(
        head.strip() == candidate, "promotion checkout does not match the candidate"
    )
