#!/usr/bin/env python3
"""Require pre-existing managed qualification for the exact release checkout."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import subprocess
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

MANAGED_WORKFLOW = "managed-qualification.yml"
RELEASE_WORKFLOW = "release.yml"
VERDICT_JOB = "Managed release verdict"
STABLE_TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def _require(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def _time(value: str) -> datetime:
    timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    _require(
        timestamp.tzinfo is not None, "Actions supplied a timestamp without a timezone"
    )
    return timestamp


def _page(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    records = data[key]
    _require(
        isinstance(records, list) and len(records) == data["total_count"],
        f"Actions supplied incomplete {key}; cannot verify qualification",
    )
    return records


def verify(
    api: Callable[[str], dict[str, Any]],
    repo: str,
    sha: str,
    release_run_id: int,
    release_attempt: int,
    *,
    expected_verdict: str | None = None,
    check_admission: Callable[[str, str, int, int, datetime, datetime], None]
    | None = None,
) -> str:
    _require(bool(re.fullmatch(r"[\w.-]+/[\w.-]+", repo)), "invalid repository")
    _require(bool(re.fullmatch(r"[0-9a-f]{40}", sha)), "expected full checkout SHA")
    _require(
        release_run_id > 0 and release_attempt > 0, "invalid release run or attempt"
    )
    root = f"repos/{repo}/actions"
    release_workflow = api(f"{root}/workflows/{RELEASE_WORKFLOW}")
    release = api(f"{root}/runs/{release_run_id}")
    _require(
        release_workflow["path"] == f".github/workflows/{RELEASE_WORKFLOW}"
        and release["workflow_id"] == release_workflow["id"]
        and release["id"] == release_run_id
        and release["run_attempt"] == release_attempt
        and release["repository"]["full_name"] == repo
        and release["head_sha"] == sha
        and release["event"] in {"push", "workflow_dispatch"},
        "release workflow run does not identify the exact checkout",
    )
    cutoff = _time(release["created_at"])

    managed = api(f"{root}/workflows/{MANAGED_WORKFLOW}")
    _require(
        managed["path"] == f".github/workflows/{MANAGED_WORKFLOW}"
        and managed["state"] == "active",
        "canonical managed qualification workflow is not active",
    )
    query = urlencode(
        dict(branch="main", event="workflow_dispatch", head_sha=sha, per_page=100)
    )
    runs = _page(api(f"{root}/workflows/{managed['id']}/runs?{query}"), "workflow_runs")
    matching = [
        run
        for run in runs
        if run["workflow_id"] == managed["id"]
        and run["head_sha"] == sha
        and run["head_branch"] == "main"
        and run["event"] == "workflow_dispatch"
        and (run.get("head_repository") or {}).get("full_name") == repo
        and run["repository"]["full_name"] == repo
        and _time(run["created_at"]) < cutoff
    ]
    _require(bool(matching), f"no pre-existing main managed qualification for {sha}")
    # Do not fall back to older green evidence after a newer exact run fails.
    run = max(matching, key=lambda item: (_time(item["created_at"]), item["id"]))
    run_id, attempt = run["id"], run["run_attempt"]
    _require(
        run["status"] == "completed" and run["conclusion"] == "success",
        f"managed run {run_id}, attempt {attempt}, did not succeed before the release cutoff",
    )
    trial = api(f"{root}/runs/{run_id}/attempts/{attempt}")
    attempt_start = _time(trial["run_started_at"])
    attempt_end = _time(trial["updated_at"])
    _require(
        trial["id"] == run_id
        and trial["run_attempt"] == attempt
        and trial["head_sha"] == sha
        and trial["workflow_id"] == managed["id"]
        and trial["status"] == "completed"
        and trial["conclusion"] == "success"
        and _time(run["created_at"]) <= attempt_start <= attempt_end < cutoff,
        f"managed run {run_id}, attempt {attempt}, did not succeed before the release cutoff",
    )
    jobs = _page(
        api(f"{root}/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"), "jobs"
    )
    verdicts = [job for job in jobs if job["name"] == VERDICT_JOB]
    _require(
        len(verdicts) == 1, "expected exactly one managed verdict job in this attempt"
    )
    verdict = verdicts[0]
    job_id = verdict["id"]
    _require(
        all(type(value) is int and value > 0 for value in (run_id, attempt, job_id)),
        "invalid managed verdict identity",
    )
    identity = f"{run_id}:{attempt}:{job_id}"
    _require(
        expected_verdict is None or identity == expected_verdict,
        "managed verdict changed after release verification",
    )
    _require(
        verdict["run_id"] == run_id
        and verdict["status"] == "completed"
        and verdict["conclusion"] == "success"
        and attempt_start
        <= _time(verdict["started_at"])
        <= _time(verdict["completed_at"])
        <= attempt_end,
        f"managed verdict job {verdict['id']} did not succeed before the release cutoff",
    )
    if check_admission is None:
        from managed_admission import verify_artifact

        check_admission = verify_artifact
    check_admission(
        repo,
        sha,
        run_id,
        attempt,
        _time(verdict["started_at"]),
        _time(verdict["completed_at"]),
    )
    current = api(f"{root}/runs/{run_id}")
    _require(
        all(
            current[field] == run[field]
            for field in (
                "id",
                "run_attempt",
                "head_sha",
                "workflow_id",
                "status",
                "conclusion",
            )
        ),
        f"managed run {run_id} changed during verification",
    )
    return identity


def _api(endpoint: str) -> dict[str, Any]:
    output = subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", endpoint], text=True, timeout=30
    )
    return json.loads(output)


def _public_status(host: str, path: str) -> int:
    connection = http.client.HTTPSConnection(host, timeout=15)
    try:
        connection.request(
            "GET", path, headers={"User-Agent": "hermes-cashew-release-gate"}
        )
        return connection.getresponse().status
    finally:
        connection.close()


def require_unpublished(
    stage: str,
    repo: str,
    tag: str,
    status: Callable[[str, str], int],
) -> None:
    _require(repo == "magnus919/hermes-cashew", "expected canonical release repository")
    _require(STABLE_TAG.fullmatch(tag) is not None, "expected a stable release tag")
    _require(stage in {"pypi", "github"}, "invalid publication stage")
    destinations = [("api.github.com", f"/repos/{repo}/releases/tags/{tag}")]
    if stage == "pypi":
        destinations.append(("pypi.org", f"/pypi/hermes-cashew/{tag[1:]}/json"))
    for host, path in destinations:
        response = status(host, path)
        _require(
            response == 404,
            f"{host} returned HTTP {response}; stop and reconcile public destinations",
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", choices=("pypi", "github"))
    parser.add_argument("--defer-approvals", action="store_true")
    args = parser.parse_args()
    try:
        checkout = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True, timeout=10
        ).strip()
        _require(
            checkout == os.environ["GITHUB_SHA"], "checkout does not match release SHA"
        )
        repo = os.environ["GITHUB_REPOSITORY"]
        run = int(os.environ["GITHUB_RUN_ID"])
        attempt = int(os.environ["GITHUB_RUN_ATTEMPT"])
        _require(
            not args.defer_approvals
            or (
                args.publish is not None and os.environ["GITHUB_REF_NAME"] == "v0.11.0"
            ),
            "only joint v0.11.0 publication may defer final approval validation",
        )
        expected_verdict = None
        if args.publish:
            _require(
                os.environ["GITHUB_EVENT_NAME"] == "push"
                and os.environ["GITHUB_REF_TYPE"] == "tag",
                "publication requires a tag push",
            )
            expected_verdict = os.environ["EXPECTED_MANAGED_VERDICT"]
            _require(
                re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*:[1-9][0-9]*", expected_verdict)
                is not None,
                "missing verified managed verdict identity",
            )
            require_unpublished(
                args.publish, repo, os.environ["GITHUB_REF_NAME"], _public_status
            )
        evidence: dict[str, str] = {}

        def collect(
            repo: str,
            candidate: str,
            run_id: int,
            attempt: int,
            started: datetime,
            cutoff: datetime,
        ) -> None:
            from managed_admission import load_artifact

            evidence["payload"] = load_artifact(
                repo, candidate, run_id, attempt, started, cutoff
            ).decode()
            evidence["cutoff"] = cutoff.isoformat()

        verdict = verify(
            _api,
            repo,
            checkout,
            run,
            attempt,
            expected_verdict=expected_verdict,
            check_admission=collect if args.defer_approvals else None,
        )
        if args.defer_approvals:
            evidence["verdict"] = verdict
            print(json.dumps(evidence))
            return
        print(f"{checkout}: release attempt {attempt}, managed verdict {verdict}")
        if not args.publish:
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as outputs:
                outputs.write(f"release-attempt={attempt}\nmanaged-verdict={verdict}\n")
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        http.client.HTTPException,
        subprocess.SubprocessError,
    ) as exc:
        raise SystemExit(f"HOLD: {exc}") from None


if __name__ == "__main__":
    main()
