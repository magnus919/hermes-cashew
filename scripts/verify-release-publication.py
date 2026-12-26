#!/usr/bin/env python3
"""Compare public package metadata and bytes to the verified release artifact."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPO = "magnus919/hermes-cashew"
STABLE_TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
GITHUB_API = f"https://api.github.com/repos/{REPO}"
GITHUB_UPLOADS = f"https://uploads.github.com/repos/{REPO}"
GITHUB_FILES = frozenset(
    {
        "github.com",
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
    }
)
PYPI_FILES = frozenset({"files.pythonhosted.org"})
RETRY_DELAYS = (0, 3, 6, 12, 24)
CHUNK_SIZE = 1024 * 1024
MAX_JSON = 2 * CHUNK_SIZE
UPGRADE_GUIDE = "docs/cron-upgrade.md"
UPGRADE_ANCHOR = "migrate-an-unmarked-sleep-job"
CommentCheck = Callable[[list[dict[str, Any]]], None]
PromotionCheck = tuple[str | None, CommentCheck]


class ManagedEvidence(NamedTuple):
    payload: bytes
    cutoff: datetime
    run_id: int
    attempt: int


class File(NamedTuple):
    size: int
    sha256: str


class NotAvailableError(Exception):
    """The expected public response is not yet available."""


def require(valid: bool, message: str) -> None:
    if not valid:
        raise ValueError(message)


def upgrade_warning(tag: str, sha: str) -> str | None:
    if tag != "v0.11.0":
        return None
    guide = f"https://github.com/{REPO}/blob/{sha}/{UPGRADE_GUIDE}#{UPGRADE_ANCHOR}"
    return (
        "**Managed GitHub v0.10.3 upgrades: backup and manual cron migration required.** "
        "Before replacing the plugin, stop the target profile and all writers to its "
        "scheduler store. Select the target with explicit `--profile` and verify its "
        "resolved home. Verify a restorable backup of the exact prior pin and archive, "
        "profile and memory (including any custom graph), full job ID, schedule, next "
        "run, enabled state, and original script bytes.\n\n"
        "Cashew does not adopt an unmarked sleep job automatically. Manually transition "
        "only the exact prior Cashew job when its owner and private script are verified. "
        "Stop if a job or script reference is shared, unknown, or ambiguous. Do not "
        "rewrite the shared script or create a second job. Follow the "
        f"[cron migration and rollback guide]({guide}).\n\n"
        "Do not use stock Hermes backup/import as a named-profile restore pair. Stock "
        "Hermes v1.1.0 import can install or start a gateway even when none is running. "
        "Use a verified offline restore plan. Limit any stock-import rehearsal to a "
        "disposable, isolated environment with a verified service guard. Do not use it "
        "to restore live/default homes or named profiles. If the upgrade fails, restore "
        "the exact prior code, scheduler state, script and memory, and verify the "
        "restoration before resuming. The PyPI 0.10.2 wheel upgrade is a separate path."
    )


def validate_upgrade_warning(tag: str, sha: str) -> None:
    warning = upgrade_warning(tag, sha)
    if warning is None:
        return
    guide = f"https://github.com/{REPO}/blob/{sha}/{UPGRADE_GUIDE}#{UPGRADE_ANCHOR}"
    require(
        f"[cron migration and rollback guide]({guide})" in warning,
        "upgrade warning does not link to the exact candidate guide",
    )
    source = Path(__file__).resolve().parents[1] / UPGRADE_GUIDE
    require(
        source.read_text(encoding="utf-8")
        .splitlines()
        .count("## Migrate an unmarked sleep job")
        == 1,
        "exact candidate cron migration heading is missing or ambiguous",
    )


def require_release_notes(
    release: dict, tag: str, sha: str, expected_digest: str | None = None
) -> str | None:
    warning = upgrade_warning(tag, sha)
    if warning is None:
        return None
    body = release.get("body")
    require(
        isinstance(body, str) and body.startswith(warning),
        "GitHub release notes lack the exact upgrade warning prefix",
    )
    generated = body[len(warning) :]
    require(
        generated.startswith("\n") and bool(generated.strip()),
        "GitHub release notes lack the generated notes suffix",
    )
    actual_digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    require(
        expected_digest is None or actual_digest == expected_digest,
        "GitHub release notes body changed since generation",
    )
    return actual_digest


def notes_receipt(tag: str, sha: str, release_id: int) -> tuple[Path, dict]:
    run_id, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
    require(
        all(re.fullmatch(r"[1-9][0-9]*", value) for value in (run_id, attempt)),
        "invalid release notes run or attempt",
    )
    temp = Path(os.environ["RUNNER_TEMP"])
    require(temp.is_absolute(), "release notes require the same GitHub runner temp")
    # Stage, publish and public verification are steps of the same runner job.
    return temp / f"release-notes-{run_id}-{attempt}-{exact_id(release_id)}.json", {
        "release_id": release_id,
        "tag": tag,
        "sha": sha,
        "run_id": run_id,
        "attempt": attempt,
    }


def load_notes_digest(tag: str, sha: str, release_id: int) -> str | None:
    if tag != "v0.11.0":
        return None
    path, identity = notes_receipt(tag, sha, release_id)
    with path.open("rb") as receipt:
        raw = receipt.read(1025)
    require(len(raw) <= 1024, "oversized release notes receipt")
    data = json.loads(raw)
    require(isinstance(data, dict), "invalid release notes receipt")
    body_digest = data.pop("body_sha256", None)
    require(
        data == identity
        and type(data["release_id"]) is int
        and isinstance(body_digest, str)
        and re.fullmatch(r"[0-9a-f]{64}", body_digest) is not None,
        "invalid release notes receipt identity or digest",
    )
    return body_digest


def validate_url(url: str, hosts: frozenset[str]) -> None:
    target = urlsplit(url)
    require(
        target.scheme == "https" and target.netloc in hosts and not target.fragment,
        "unexpected public download URL",
    )


def fetch(
    url: str,
    hosts: frozenset[str],
    limit: int,
    *,
    headers: dict[str, str] | None = None,
    method: str = "GET",
    data: bytes | None = None,
    redirects: frozenset[str] | None = None,
) -> Iterable[bytes]:
    class PublicRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if method != "GET" or (authenticated and redirects is None):
                raise ValueError(
                    "unexpected redirect from authenticated GitHub endpoint"
                )
            validate_url(newurl, hosts if redirects is None else redirects)
            if authenticated:
                return Request(
                    newurl, headers={"User-Agent": "hermes-cashew-release-gate"}
                )
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    validate_url(url, hosts)
    authenticated = headers is not None and "Authorization" in headers
    host = urlsplit(url).hostname
    deadline = time.monotonic() + 15
    request = Request(
        url,
        headers={
            "User-Agent": "hermes-cashew-release-gate",
            "Cache-Control": "no-cache",
            **(headers or {}),
        },
        method=method,
        data=data,
    )
    try:
        with build_opener(PublicRedirect()).open(request, timeout=5) as response:
            seen = 0
            while True:
                if time.monotonic() >= deadline:
                    raise NotAvailableError(f"{host} exceeded the download deadline")
                chunk = response.read(min(CHUNK_SIZE, limit - seen + 1))
                if not chunk:
                    return
                seen += len(chunk)
                require(seen <= limit, f"{host} exceeded the expected response size")
                yield chunk
    except HTTPError as exc:
        if exc.code in {404, 429, 500, 502, 503, 504}:
            raise NotAvailableError(f"{host} returned HTTP {exc.code}") from None
        raise ValueError(f"{host} returned HTTP {exc.code}") from None
    except (TimeoutError, URLError, http.client.HTTPException):
        raise NotAvailableError(f"{host} did not provide a usable response") from None


def public_json(url: str, host: str) -> dict:
    return json.loads(b"".join(fetch(url, frozenset({host}), MAX_JSON)))


def digest(chunks: Iterable[bytes]) -> File:
    sha256 = hashlib.sha256()
    size = 0
    for chunk in chunks:
        sha256.update(chunk)
        size += len(chunk)
    return File(size, sha256.hexdigest())


def expected_files(directory: Path, version: str) -> dict[str, File]:
    files = sorted(directory.iterdir())
    prefix = f"hermes_cashew-{version}"
    wheel = re.compile(rf"{re.escape(prefix)}-[\w.]+-[\w.]+-[\w.]+\.whl", re.ASCII)
    require(
        len(files) == 2
        and sum(wheel.fullmatch(path.name) is not None for path in files) == 1
        and any(path.name == f"{prefix}.tar.gz" for path in files),
        "expected exactly the release wheel and sdist",
    )
    result = {}
    for path in files:
        require(path.is_file() and not path.is_symlink(), "expected regular dist files")
        with path.open("rb") as stream:
            result[path.name] = digest(iter(lambda: stream.read(CHUNK_SIZE), b""))
        require(result[path.name].size > 0, f"empty release file: {path.name}")
    return result


def verify_tag(tag: str, sha: str) -> None:
    ref = public_json(f"{GITHUB_API}/git/ref/tags/{tag}", "api.github.com")["object"]
    for _ in range(4):
        if ref["type"] == "commit":
            require(ref["sha"] == sha, "public tag does not resolve to the release SHA")
            return
        require(
            ref["type"] == "tag"
            and re.fullmatch(r"[0-9a-f]{40}", ref["sha"]) is not None,
            "unexpected public tag object",
        )
        ref = public_json(f"{GITHUB_API}/git/tags/{ref['sha']}", "api.github.com")[
            "object"
        ]
    raise ValueError("public tag exceeds the supported tag depth")


def verify_files(
    rows: list[dict],
    expected: dict[str, File],
    *,
    tag: str,
    source: str,
    draft: bool = False,
) -> None:
    pypi = source == "PyPI"
    field = "filename" if pypi else "name"
    by_name = {row[field]: row for row in rows}
    require(
        len(by_name) == len(rows) and by_name.keys() <= expected.keys(),
        f"{source} returned unexpected or duplicate release files",
    )
    if by_name.keys() != expected.keys():
        raise NotAvailableError(f"{source} does not yet list both release files")
    for name, local in expected.items():
        row = by_name[name]
        if not pypi and row["state"] != "uploaded":
            raise NotAvailableError("GitHub asset upload is not complete")
        require(
            type(row["size"]) is int and row["size"] == local.size,
            f"{source} size mismatch: {name}",
        )
        if pypi:
            require(row["yanked"] is False, f"PyPI file is yanked: {name}")
            require(
                row["digests"]["sha256"] == local.sha256,
                f"PyPI digest mismatch: {name}",
            )
        else:
            declared = row.get("digest")
            if declared is not None:
                require(
                    declared == f"sha256:{local.sha256}",
                    f"GitHub digest mismatch: {name}",
                )
        if pypi:
            chunks = fetch(row["url"], PYPI_FILES, local.size)
        elif draft:
            asset_id = exact_id(row["id"])
            require(
                row["url"] == f"{GITHUB_API}/releases/assets/{asset_id}",
                "unexpected GitHub draft asset API URL",
            )
            chunks = github_request(row["url"], local.size, binary=True)
        else:
            url = row["browser_download_url"]
            require(
                url == f"https://github.com/{REPO}/releases/download/{tag}/{name}",
                "unexpected GitHub asset URL",
            )
            chunks = fetch(url, GITHUB_FILES, local.size)
        require(digest(chunks) == local, f"{source} bytes mismatch: {name}")
        print(f"{source}: {local.sha256}  {name}", flush=True)


def verify_public(
    tag: str,
    sha: str,
    expected: dict[str, File],
    github: bool,
    release_id: int | None = None,
    *,
    notes_digest: str | None = None,
    tag_object_sha: str | None = None,
) -> None:
    verify_public_tag_object(tag, sha, tag_object_sha)
    version = tag[1:]
    pypi = public_json(
        f"https://pypi.org/pypi/hermes-cashew/{version}/json", "pypi.org"
    )
    require(
        pypi["info"]["name"] == "hermes-cashew" and pypi["info"]["version"] == version,
        "PyPI did not identify the exact release version",
    )
    verify_files(pypi["urls"], expected, tag=tag, source="PyPI")
    if github:
        release = public_json(f"{GITHUB_API}/releases/tags/{tag}", "api.github.com")
        require(
            release["tag_name"] == tag
            and release["draft"] is False
            and release["prerelease"] is False
            and (release_id is None or exact_id(release["id"]) == release_id),
            "GitHub did not identify the exact published stable release",
        )
        require_release_notes(release, tag, sha, notes_digest)
        verify_files(release["assets"], expected, tag=tag, source="GitHub")
    verify_public_tag_object(tag, sha, tag_object_sha)


def verify_public_tag_object(tag: str, sha: str, expected_object: str | None) -> None:
    if expected_object is None:
        verify_tag(tag, sha)
    else:
        from release_promotion import tag_object

        require(
            tag_object(lambda url: public_json(url, "api.github.com"), sha)
            == expected_object,
            "public release tag object changed since the original push",
        )


def exact_id(value: object) -> int:
    require(
        type(value) is int and value > 0,
        "expected a positive GitHub release or asset ID",
    )
    return value


def github_request(
    url: str,
    limit: int,
    *,
    method: str = "GET",
    data: bytes | None = None,
    binary: bool = False,
    upload: bool = False,
) -> Iterable[bytes]:
    headers = {
        "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
        "Accept": "application/octet-stream"
        if binary
        else "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if data is not None:
        headers["Content-Type"] = (
            "application/octet-stream" if upload else "application/json"
        )
    return fetch(
        url,
        frozenset({"uploads.github.com" if upload else "api.github.com"}),
        limit,
        headers=headers,
        method=method,
        data=data,
        redirects=GITHUB_FILES - {"github.com"} if binary else None,
    )


def github_json(
    url: str,
    *,
    method: str = "GET",
    body: dict | None = None,
) -> dict | list:
    data = None if body is None else json.dumps(body).encode()
    return json.loads(b"".join(github_request(url, MAX_JSON, method=method, data=data)))


def require_unique_release(tag: str, allowed_id: int | None = None) -> None:
    # Drafts are visible here only with the repository's push-capable token.
    matching = []
    for page in range(1, 11):
        rows = github_json(f"{GITHUB_API}/releases?per_page=100&page={page}")
        require(
            isinstance(rows, list) and len(rows) <= 100,
            "unexpected GitHub release listing",
        )
        for row in rows:
            require(
                isinstance(row["tag_name"], str) and type(row["draft"]) is bool,
                "ambiguous GitHub release listing",
            )
            if row["tag_name"] == tag:
                matching.append((exact_id(row["id"]), row["draft"]))
        if len(rows) < 100:
            break
    else:
        raise ValueError("incomplete GitHub release listing")
    if allowed_id is None:
        require(
            not matching, "an existing GitHub release or draft requires reconciliation"
        )
    else:
        require(
            matching == [(allowed_id, True)], "ambiguous or missing exact GitHub draft"
        )


def require_release(release: dict, release_id: int, tag: str, *, draft: bool) -> None:
    require(
        exact_id(release["id"]) == release_id
        and release["tag_name"] == tag
        and release["draft"] is draft
        and release["prerelease"] is False,
        "GitHub did not identify the exact release ID, tag and state",
    )


def require_default_head(sha: str) -> None:
    repository = public_json(GITHUB_API, "api.github.com")
    require(
        repository["default_branch"] == "main", "expected canonical default branch main"
    )
    ref = public_json(f"{GITHUB_API}/git/ref/heads/main", "api.github.com")
    require(
        ref["ref"] == "refs/heads/main"
        and ref["object"]["type"] == "commit"
        and ref["object"]["sha"] == sha,
        "release SHA is not the current default-branch head",
    )


def draft_snapshot(draft: dict) -> tuple:
    # GitHub may report a default-branch target for an existing tag. Asset IDs
    # identify the streamed bytes; mutable download counts are not evidence.
    assets = {}
    for row in draft["assets"]:
        asset_id = exact_id(row["id"])
        require(asset_id not in assets, "duplicate GitHub draft asset ID")
        require(type(row["size"]) is int, "invalid GitHub draft asset size")
        assets[asset_id] = (
            row["name"],
            row["size"],
            row["state"],
            row["url"],
            row.get("digest"),
            row.get("label"),
        )
    return draft["name"], draft["body"], assets


def verify_managed(stage: str, *, defer: bool = False) -> ManagedEvidence | None:
    script = Path(__file__).with_name("verify-managed-release.py").resolve()
    args = [sys.executable, "-E", "-B", str(script), "--publish", stage]
    if defer:
        args.append("--defer-approvals")
    result = subprocess.run(
        args,
        cwd=script.parent.parent,
        check=True,
        stdout=subprocess.PIPE if defer else None,
        timeout=120,
    )
    if not defer:
        return None
    evidence = json.loads(result.stdout)
    verdict = evidence["verdict"]
    require(
        verdict == os.environ["EXPECTED_MANAGED_VERDICT"]
        and re.fullmatch(r"[1-9][0-9]{0,18}:[1-9][0-9]{0,18}:[1-9][0-9]{0,18}", verdict)
        is not None,
        "invalid prepared managed verdict identity",
    )
    run_id, attempt, _ = map(int, verdict.split(":"))
    return ManagedEvidence(
        evidence["payload"].encode(),
        datetime.fromisoformat(evidence["cutoff"]),
        run_id,
        attempt,
    )


def promotion_api(url: str) -> dict[str, Any]:
    result = github_json(url)
    if not isinstance(result, dict):
        raise ValueError("expected an Actions or Git ref response object")
    return result


def promotion_state(
    sha: str, *, issued: bool = False
) -> tuple[dict[str, Any], str, str | None, CommentCheck]:
    import release_promotion as promotion

    return promotion.live(
        promotion_api, sha, issued_id=promotion.env_id("DIST_ID") if issued else None
    )


def require_promoted_files(
    tag: str, sha: str, directory: Path | None, expected: dict[str, File] | None = None
) -> PromotionCheck | None:
    if tag != "v0.11.0":
        return None
    record, receipt, tag_object, confirm = promotion_state(sha, issued=True)
    require(
        receipt == os.environ["EXPECTED_PROMOTION"], "promotion approval or run changed"
    )
    files = promotion_files(record)
    reason = "writer's distribution differs from approved rehearsal"
    require(expected is None or expected == files, reason)
    check_promotion_files(directory, files, reason)
    return tag_object, confirm


def promotion_files(record: dict) -> dict[str, File]:
    return {
        filename: File(item["size"], item["sha256"])
        for filename, item in record["files"].items()
    }


def verify_writer_approvals(
    sha: str, managed: ManagedEvidence | None, promotion: PromotionCheck | None
) -> None:
    if promotion is None:
        return
    from managed_admission import approval_comments, verify_evidence

    if managed is None:
        raise ValueError("missing prepared managed approval evidence")
    current = promotion_api(f"{GITHUB_API}/actions/runs/{managed.run_id}")
    require(
        type(current["id"]) is int
        and current["id"] == managed.run_id
        and type(current["run_attempt"]) is int
        and current["run_attempt"] == managed.attempt
        and current["head_sha"] == sha
        and current["head_branch"] == "main"
        and current["event"] == "workflow_dispatch"
        and current["repository"]["full_name"] == REPO
        and current["head_repository"]["full_name"] == REPO
        and current["status"] == "completed"
        and current["conclusion"] == "success",
        f"managed run {managed.run_id}, attempt {managed.attempt}, changed or is no longer successful",
    )
    _, confirm = promotion
    # Check the shared tracker after artifact and current-attempt I/O.
    comments = approval_comments()
    verify_evidence(
        managed.payload, sha, comments, datetime.now(timezone.utc), managed.cutoff
    )
    confirm(comments)


def require_writer_tag(tag: str, sha: str, promotion: PromotionCheck | None) -> None:
    if promotion is None:
        verify_tag(tag, sha)
    else:
        from release_promotion import tag_object

        require(
            tag_object(promotion_api, sha) == promotion[0],
            "approved tag object changed",
        )


def check_promotion_files(
    directory: Path | None, files: dict[str, File], reason: str
) -> None:
    require(
        directory is not None
        and not directory.is_symlink()
        and set(p.name for p in directory.iterdir()) == set(files)
        and all(
            (directory / name).is_file()
            and not (directory / name).is_symlink()
            and (directory / name).stat().st_size == file.size
            for name, file in files.items()
        )
        and expected_files(directory, "0.11.0") == files,
        reason,
    )


def resolve_promotion(sha: str, directory: Path | None, *, verify: bool) -> None:
    from managed_admission import approval_comments
    from release_promotion import require_checkout

    require_checkout(sha)
    if not verify:
        require(
            not Path("dist").exists() and not Path("dist").is_symlink(),
            "promotion requires an empty dist destination",
        )
    record, receipt, _, confirm = promotion_state(sha)
    if verify:
        require(
            receipt == os.environ["EXPECTED_PROMOTION"],
            "promotion approval or run changed",
        )
        check_promotion_files(
            directory,
            promotion_files(record),
            "downloaded distribution differs from approved rehearsal",
        )
        output = f"promotion={receipt}\n"
    else:
        output = (
            f"run-id={record['run_id']}\nartifact-id={record['artifact_id']}\n"
            f"promotion={receipt}\n"
        )
    confirm(approval_comments())
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as outputs:
        outputs.write(output)


def prepare_pypi(tag: str, sha: str, directory: Path | None = None) -> None:
    verify_tag(tag, sha)
    managed = verify_managed("pypi", defer=tag == "v0.11.0")
    require_default_head(sha)
    validate_upgrade_warning(tag, sha)
    promotion = require_promoted_files(tag, sha, directory)
    verify_writer_approvals(sha, managed, promotion)
    require_writer_tag(tag, sha, promotion)


def stage_draft(tag: str, sha: str, expected: dict[str, File], directory: Path) -> None:
    wait_for_public(lambda: verify_public(tag, sha, expected, False), time.sleep)
    require_unique_release(tag)
    managed = verify_managed("github", defer=tag == "v0.11.0")
    require_default_head(sha)
    validate_upgrade_warning(tag, sha)
    promotion = require_promoted_files(tag, sha, directory, expected)
    if promotion is not None:
        require_unique_release(tag)
    verify_writer_approvals(sha, managed, promotion)
    require_writer_tag(tag, sha, promotion)
    warning = upgrade_warning(tag, sha)
    draft = github_json(
        f"{GITHUB_API}/releases",
        method="POST",
        body={
            "tag_name": tag,
            "target_commitish": sha,
            "name": tag,
            "draft": True,
            "prerelease": False,
            "generate_release_notes": True,
            **({"body": warning + "\n\n"} if warning is not None else {}),
        },
    )
    release_id = exact_id(draft["id"])
    print(
        f"Inspect GitHub draft {release_id} if staging does not complete.", flush=True
    )
    require_release(draft, release_id, tag, draft=True)
    body_digest = require_release_notes(draft, tag, sha)
    require(draft["assets"] == [], "expected a newly created empty GitHub draft")
    verify_writer_approvals(sha, managed, promotion)
    if promotion is not None:
        require_writer_tag(tag, sha, promotion)
    if body_digest is not None:
        path, identity = notes_receipt(tag, sha, release_id)
        with path.open("x", encoding="utf-8") as receipt:
            json.dump({**identity, "body_sha256": body_digest}, receipt)
    for name, local in expected.items():
        data = (directory / name).read_bytes()
        require(digest([data]) == local, f"local artifact changed: {name}")
        query = urlencode({"name": name})
        verify_writer_approvals(sha, managed, promotion)
        require_writer_tag(tag, sha, promotion)
        asset = json.loads(
            b"".join(
                github_request(
                    f"{GITHUB_UPLOADS}/releases/{release_id}/assets?{query}",
                    MAX_JSON,
                    method="POST",
                    data=data,
                    upload=True,
                )
            )
        )
        require(
            asset["name"] == name and asset["state"] == "uploaded",
            f"GitHub draft asset upload did not complete: {name}",
        )
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as outputs:
        outputs.write(f"release-id={release_id}\n")


def publish_draft(
    tag: str,
    sha: str,
    expected: dict[str, File],
    release_id: int,
    directory: Path | None = None,
) -> None:
    endpoint = f"{GITHUB_API}/releases/{release_id}"
    notes_digest = load_notes_digest(tag, sha, release_id)
    verify_public(tag, sha, expected, False)
    require_unique_release(tag, release_id)
    draft = github_json(endpoint)
    require_release(draft, release_id, tag, draft=True)
    require_release_notes(draft, tag, sha, notes_digest)
    snapshot = draft_snapshot(draft)
    verify_files(draft["assets"], expected, tag=tag, source="GitHub", draft=True)
    managed = verify_managed("github", defer=tag == "v0.11.0")
    require_default_head(sha)
    promotion = require_promoted_files(tag, sha, directory, expected)
    require_unique_release(tag, release_id)
    current = github_json(endpoint)
    require_release(current, release_id, tag, draft=True)
    require(
        draft_snapshot(current) == snapshot,
        "GitHub draft changed after asset verification",
    )
    require_release_notes(current, tag, sha, notes_digest)
    verify_writer_approvals(sha, managed, promotion)
    require_writer_tag(tag, sha, promotion)
    published = github_json(endpoint, method="PATCH", body={"draft": False})
    require_release(published, release_id, tag, draft=False)
    require_release_notes(published, tag, sha, notes_digest)


def wait_for_public(check: Callable[[], None], sleep: Callable[[int], None]) -> None:
    for delay in RETRY_DELAYS:
        if delay:
            sleep(delay)
        try:
            check()
        except NotAvailableError as exc:
            print(f"Waiting for public evidence: {exc}", flush=True)
        else:
            return
    raise ValueError("public release evidence did not become available")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path)
    parser.add_argument("--include-github", action="store_true")
    phase = parser.add_mutually_exclusive_group()
    phase.add_argument("--prepare-pypi", action="store_true")
    phase.add_argument("--stage-draft", action="store_true")
    phase.add_argument("--publish-draft", type=int)
    phase.add_argument("--resolve-promotion", action="store_true")
    phase.add_argument("--verify-promoted-dist", action="store_true")
    parser.add_argument("--release-id", type=int)
    args = parser.parse_args()
    try:
        tag, sha = os.environ["GITHUB_REF_NAME"], os.environ["GITHUB_SHA"]
        require(
            os.environ["GITHUB_REPOSITORY"] == REPO, "unexpected release repository"
        )
        require(
            re.fullmatch(r"[0-9a-f]{40}", sha) is not None,
            "expected an exact release SHA",
        )
        if args.resolve_promotion or args.verify_promoted_dist:
            resolve_promotion(sha, args.dist, verify=args.verify_promoted_dist)
            return
        require(STABLE_TAG.fullmatch(tag) is not None, "expected a stable release tag")
        if args.prepare_pypi or args.stage_draft or args.publish_draft is not None:
            require(
                os.environ["GITHUB_EVENT_NAME"] == "push"
                and os.environ["GITHUB_REF_TYPE"] == "tag",
                "publication requires a tag push",
            )
        if args.prepare_pypi:
            prepare_pypi(tag, sha, args.dist)
        else:
            require(args.dist is not None, "expected an issued dist directory")
            files = expected_files(args.dist, tag[1:])
            if args.stage_draft:
                stage_draft(tag, sha, files, args.dist)
            elif args.publish_draft is not None:
                publish_draft(tag, sha, files, exact_id(args.publish_draft), args.dist)
            else:
                if args.release_id is not None:
                    exact_id(args.release_id)
                notes_digest = None
                tag_object_sha = None
                if args.include_github and tag == "v0.11.0":
                    from release_promotion import event_payload, pushed_tag_object

                    notes_digest = load_notes_digest(
                        tag, sha, exact_id(args.release_id)
                    )
                    tag_object_sha = pushed_tag_object(event_payload())
                wait_for_public(
                    lambda: verify_public(
                        tag,
                        sha,
                        files,
                        args.include_github,
                        args.release_id,
                        notes_digest=notes_digest,
                        tag_object_sha=tag_object_sha,
                    ),
                    time.sleep,
                )
    except (
        AttributeError,
        KeyError,
        OSError,
        TypeError,
        ValueError,
        NotAvailableError,
        subprocess.SubprocessError,
    ) as exc:
        reason = f"HOLD: {exc}; reconcile both destinations before any corrective write"
        if args.stage_draft or args.publish_draft is not None or args.include_github:
            reason += " (publication may be partial or already public)"
        raise SystemExit(reason) from None


if __name__ == "__main__":
    main()
