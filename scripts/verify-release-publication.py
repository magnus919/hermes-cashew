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
from pathlib import Path
from typing import NamedTuple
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


class File(NamedTuple):
    size: int
    sha256: str


class NotAvailableError(Exception):
    """The expected public response is not yet available."""


def require(valid: bool, message: str) -> None:
    if not valid:
        raise ValueError(message)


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
) -> None:
    verify_tag(tag, sha)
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
        verify_files(release["assets"], expected, tag=tag, source="GitHub")
    verify_tag(tag, sha)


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


def verify_managed(stage: str) -> None:
    script = Path(__file__).with_name("verify-managed-release.py").resolve()
    subprocess.run(
        [sys.executable, "-E", "-B", str(script), "--publish", stage],
        cwd=script.parent.parent,
        check=True,
        timeout=120,
    )


def prepare_pypi(tag: str, sha: str) -> None:
    verify_tag(tag, sha)
    verify_managed("pypi")
    require_default_head(sha)
    verify_tag(tag, sha)


def stage_draft(tag: str, sha: str, expected: dict[str, File], directory: Path) -> None:
    wait_for_public(lambda: verify_public(tag, sha, expected, False), time.sleep)
    require_unique_release(tag)
    verify_managed("github")
    require_default_head(sha)
    verify_tag(tag, sha)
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
        },
    )
    release_id = exact_id(draft["id"])
    print(
        f"Inspect GitHub draft {release_id} if staging does not complete.", flush=True
    )
    require_release(draft, release_id, tag, draft=True)
    require(draft["assets"] == [], "expected a newly created empty GitHub draft")
    for name, local in expected.items():
        data = (directory / name).read_bytes()
        require(digest([data]) == local, f"local artifact changed: {name}")
        query = urlencode({"name": name})
        verify_tag(tag, sha)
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
    tag: str, sha: str, expected: dict[str, File], release_id: int
) -> None:
    endpoint = f"{GITHUB_API}/releases/{release_id}"
    verify_public(tag, sha, expected, False)
    require_unique_release(tag, release_id)
    draft = github_json(endpoint)
    require_release(draft, release_id, tag, draft=True)
    snapshot = draft_snapshot(draft)
    verify_files(draft["assets"], expected, tag=tag, source="GitHub", draft=True)
    verify_managed("github")
    require_default_head(sha)
    require_unique_release(tag, release_id)
    current = github_json(endpoint)
    require_release(current, release_id, tag, draft=True)
    require(
        draft_snapshot(current) == snapshot,
        "GitHub draft changed after asset verification",
    )
    verify_tag(tag, sha)
    published = github_json(endpoint, method="PATCH", body={"draft": False})
    require_release(published, release_id, tag, draft=False)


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
    parser.add_argument("--release-id", type=int)
    args = parser.parse_args()
    try:
        tag, sha = os.environ["GITHUB_REF_NAME"], os.environ["GITHUB_SHA"]
        require(
            os.environ["GITHUB_REPOSITORY"] == REPO, "unexpected release repository"
        )
        require(STABLE_TAG.fullmatch(tag) is not None, "expected a stable release tag")
        require(
            re.fullmatch(r"[0-9a-f]{40}", sha) is not None,
            "expected an exact release SHA",
        )
        if args.prepare_pypi or args.stage_draft or args.publish_draft is not None:
            require(
                os.environ["GITHUB_EVENT_NAME"] == "push"
                and os.environ["GITHUB_REF_TYPE"] == "tag",
                "publication requires a tag push",
            )
        if args.prepare_pypi:
            prepare_pypi(tag, sha)
        else:
            require(args.dist is not None, "expected an issued dist directory")
            files = expected_files(args.dist, tag[1:])
            if args.stage_draft:
                stage_draft(tag, sha, files, args.dist)
            elif args.publish_draft is not None:
                publish_draft(tag, sha, files, exact_id(args.publish_draft))
            else:
                if args.release_id is not None:
                    exact_id(args.release_id)
                wait_for_public(
                    lambda: verify_public(
                        tag, sha, files, args.include_github, args.release_id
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
        raise SystemExit(
            f"HOLD: {exc}; reconcile both destinations before any corrective write"
        ) from None


if __name__ == "__main__":
    main()
