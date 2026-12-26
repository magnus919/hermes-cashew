"""Exercise the real Hermes 1.1.0 plugin manager on disposable profiles."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from hermes_host import (
    HERMES_110_REVISION,
    isolated_env,
    verify_hermes_110,
    write_embedding_fixture,
)
from managed_evidence import (
    CUSTOM_GRAPH,
    file_sha256,
    load_approvals,
    require_storage_receipts,
    verifier,
    workflow_identity,
    write_json,
)
from managed_scan import SCAN_RECORD

HERE = Path(__file__).resolve().parent
PREVIOUS = "e1100f80045591046213b8ee7d4c738935f44b29"
TRACKING_BASE = "602b27c75a92dcfa649a97ab34eff94d88e71c89"
SLEEP_SCRIPT = "cashew-sleep-cycle.py"
CRON_RECORD = "MANAGED_CRON_JOBS "
ORIGIN_RECORD = "MANAGED_HERMES_ORIGINS "
PM_HOST_MODULES = (
    ("hermes_constants", "hermes_constants.py"),
    ("hermes_cli.config", "hermes_cli/config.py"),
    ("cron.jobs", "cron/jobs.py"),
    ("cron.scheduler", "cron/scheduler.py"),
    ("agent.memory_manager", "agent/memory_manager.py"),
    ("plugins.memory", "plugins/memory/__init__.py"),
)
PM_PROBE = (
    "import importlib.util, json, runpy, sys\n"
    "from pathlib import Path\n"
    "venv = Path(sys.argv[1])\n"
    "if Path(sys.prefix).resolve(strict=True) != venv:\n"
    "    raise RuntimeError('probe did not enter the selected PM venv')\n"
    "workspace = venv.parent / 'workspace'\n"
    "origins = []\n"
    f"for module, relative in {PM_HOST_MODULES!r}:\n"
    "    origin = Path(importlib.util.find_spec(module).origin).resolve(strict=True)\n"
    "    if origin != workspace / relative:\n"
    "        raise RuntimeError(f'unexpected PM origin for {module}: {origin}')\n"
    "    origins.append(str(origin))\n"
    f"print({ORIGIN_RECORD!r} + json.dumps(origins), flush=True)\n"
    "script = Path(sys.argv[2]).resolve(strict=True)\n"
    "sys.argv = [str(script), *sys.argv[3:]]\n"
    "sys.path.append(str(script.parent))\n"
    "runpy.run_path(str(script), run_name='__main__')"
)


class ManagedAdmission:
    def __init__(self, approvals: Path, identity: dict, policy: dict) -> None:
        self.identity = identity
        self.policy = policy
        self.approved = load_approvals(approvals, identity, policy)
        self.operations: list[dict] = []

    def check(self, operation: str, revision: str, scan: dict) -> dict:
        classification = scan["classification"]
        if (
            len(self.operations) >= len(self.approved)
            or classification not in {"PASS", "CAUTION"}
            or not isinstance(scan["findings"], list)
        ):
            raise RuntimeError("unsupported or repeated managed admission")
        result = self.approved[len(self.operations)]
        binding = {
            "operation": operation,
            "sha": revision,
            "hermes_sha": HERMES_110_REVISION,
            "classification": classification,
            "fingerprint": self.policy["findings_fingerprint"](scan["findings"]),
        }
        if any(result[key] != value for key, value in binding.items()):
            raise RuntimeError("fresh stock scan differs from the approved operation")
        if classification == "CAUTION" and datetime.now(timezone.utc) >= self.policy[
            "timestamp"
        ](result["approval"]["expires"]):
            raise RuntimeError("managed admission expired before the operation")
        return result

    def verify(self, operation: str, revision: str, scan: dict) -> None:
        self.operations.append(self.check(operation, revision, scan))

    def write(self, path: Path) -> None:
        if self.operations != self.approved:
            raise RuntimeError("incomplete managed admission evidence")
        write_json(path, {"identity": self.identity, "operations": self.operations})


def parse_runtime_origins(output: str) -> list[Path]:
    records = [
        line.removeprefix(ORIGIN_RECORD)
        for line in output.splitlines()
        if line.startswith(ORIGIN_RECORD)
    ]
    if len(records) != 1:
        raise RuntimeError(f"expected one managed Hermes origin record:\n{output}")
    try:
        origins = json.loads(records[0])
        if (
            not isinstance(origins, list)
            or len(origins) != len(PM_HOST_MODULES)
            or not all(
                isinstance(item, str) and Path(item).is_absolute() for item in origins
            )
        ):
            raise ValueError("expected absolute module origins for the PM workspace")
        paths = [Path(origin).resolve(strict=True) for origin in origins]
        if len(set(paths)) != len(PM_HOST_MODULES) or not all(
            path.is_file() for path in paths
        ):
            raise ValueError("expected distinct PM module files")
        return paths
    except (ValueError, OSError) as exc:
        raise RuntimeError(
            f"invalid managed Hermes origin record: {records[0]!r}"
        ) from exc


class ManagedProfile:
    def __init__(
        self,
        root: Path,
        home: Path,
        host: Path,
        fixture: Path,
        remote: Path,
        approved_revisions: frozenset[str],
        admission: ManagedAdmission | None = None,
    ) -> None:
        self.root, self.home, self.host, self.remote = root, home, host, remote
        self.env = isolated_env(root, home, host)
        self.env["HERMES_DISABLE_LAZY_INSTALLS"] = "1"
        self.fixture = fixture
        self.approved_revisions = approved_revisions
        self.admission = admission
        self.code = home / "plugins" / "cashew"

    def run(
        self,
        *args: str,
        env: dict[str, str] | None = None,
        quiet: bool = False,
    ) -> str:
        result = subprocess.run(
            args,
            cwd=self.root,
            env=env or self.env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            timeout=300,
        )
        if not quiet or result.returncode:
            print(result.stdout, end="", flush=True)
        if result.returncode:
            raise subprocess.CalledProcessError(
                result.returncode, args, output=result.stdout
            )
        return result.stdout.strip()

    def cli(self, *args: str) -> str:
        selected = ("--profile", "default", *args)
        print(f"[{self.home.name}] hermes {' '.join(selected)}", flush=True)
        return self.run(sys.executable, "-m", "hermes_cli.main", *selected)

    def prepare_recovery(self) -> None:
        default_home = Path(self.env["HOME"]) / ".hermes"
        default_home.mkdir(exist_ok=False)
        (default_home / "config.yaml").write_text("{}\n", encoding="utf-8")
        self.run(
            sys.executable,
            "-c",
            "from pathlib import Path\n"
            "from hermes_cli.profiles import resolve_profile_env\n"
            "from hermes_constants import (\n"
            "    _get_platform_default_hermes_home, get_default_hermes_root,\n"
            "    get_hermes_home,\n"
            ")\n"
            f"expected = Path({str(self.home)!r})\n"
            f"native = Path({str(default_home)!r})\n"
            "assert expected != native\n"
            "assert get_hermes_home().resolve() == expected\n"
            "assert get_default_hermes_root().resolve() == expected\n"
            "assert Path(resolve_profile_env('default')).resolve() == expected\n"
            "assert _get_platform_default_hermes_home().resolve() == native\n"
            "assert (native / 'config.yaml').is_file()\n"
            "print('MANAGED_RECOVERY_SCOPE', expected, native)",
        )

    def publish_remote(self, source: Path, revision: str) -> None:
        self.run(
            "git",
            "-C",
            str(self.remote),
            "fetch",
            "--no-tags",
            str(source),
            f"+{revision}:refs/heads/main",
        )

    def verify_install(self, revision: str, *, pinned: bool) -> None:
        actual = self.run("git", "-C", str(self.code), "rev-parse", "HEAD")
        metadata = json.loads(
            (self.code.parent / ".install-metadata.json").read_text(encoding="utf-8")
        )["cashew"]
        assert actual == metadata["revision"] == revision, (actual, metadata)
        assert metadata["pinned"] is pinned, metadata
        assert metadata["source"] == self.remote.as_uri(), metadata

    def verify_remote_revision(self, revision: str) -> None:
        actual = self.run(
            "git", "-C", str(self.remote), "rev-parse", "refs/heads/main", quiet=True
        )
        if actual != revision:
            raise RuntimeError("managed remote tip changed before admission")

    def scan_exact_tree(self, revision: str) -> dict:
        self.verify_remote_revision(revision)
        with tempfile.TemporaryDirectory(prefix="exact-scan-", dir=self.root) as tmp:
            checkout = Path(tmp) / "source"
            self.run(
                "git",
                "clone",
                "--quiet",
                "--depth",
                "1",
                "--branch",
                "main",
                self.remote.as_uri(),
                str(checkout),
                quiet=True,
            )
            actual = self.run(
                "git", "-C", str(checkout), "rev-parse", "HEAD", quiet=True
            )
            changes = self.run(
                "git",
                "-C",
                str(checkout),
                "status",
                "--porcelain",
                "--ignored",
                quiet=True,
            )
            if actual != revision or changes:
                raise RuntimeError(
                    "scan checkout does not match the clean exact revision"
                )
            out = self.run(
                sys.executable,
                str(HERE / "managed_scan.py"),
                str(checkout),
                str(self.host),
                quiet=True,
            )
        records = [
            line.removeprefix(SCAN_RECORD)
            for line in out.splitlines()
            if line.startswith(SCAN_RECORD)
        ]
        if len(records) != 1:
            raise RuntimeError("missing or ambiguous stock Hermes scan")
        result = json.loads(records[0])
        if not isinstance(result, dict) or set(result) != {
            "classification",
            "findings",
        }:
            raise RuntimeError("invalid stock Hermes scanner output")
        return result

    def scan_preflight(self, revision: str, *, expected: dict | None = None) -> None:
        preflight = ManagedProfile(
            self.root,
            Path(tempfile.mkdtemp(prefix="preflight-", dir=self.root)),
            self.host,
            self.fixture,
            self.remote,
            frozenset(),
        )
        try:
            preflight.cli(
                "plugins",
                "install",
                self.remote.as_uri(),
                "--ref",
                revision,
                "--no-deps",
                "--no-enable",
            )
        except subprocess.CalledProcessError as exc:
            report = " ".join(exc.output.split())
            count = len(expected["findings"]) if expected is not None else None
            accepted = (
                expected["classification"] == "CAUTION"
                and f"Requires confirmation (caution verdict, {count} findings)"
                in report
                if expected is not None
                else revision in self.approved_revisions
            )
            if (
                not accepted
                or "Requires confirmation (caution verdict," not in report
                or "Blocked (dangerous verdict," in report
            ):
                raise
            print(
                f"SCANNER unforced exact install requires CAUTION consent for {revision}",
                flush=True,
            )
        else:
            if expected is not None and expected["classification"] != "PASS":
                raise RuntimeError("stock installation and structured scan disagreed")
            preflight.verify_install(revision, pinned=True)
            print(f"SCANNER unforced exact install accepted {revision}", flush=True)

    def require_clean_checkout(self) -> None:
        changes = self.run(
            "git",
            "-C",
            str(self.code),
            "status",
            "--porcelain",
            "--ignored=matching",
            "--untracked-files=all",
        )
        if changes:
            raise RuntimeError(
                "cannot apply preflight scan to a dirty replacement tree"
            )

    def authorize(self, operation: str, revision: str) -> bool:
        if self.admission is None:
            return False
        scan = self.scan_exact_tree(revision)
        if scan["classification"] not in {"PASS", "CAUTION"}:
            raise RuntimeError(f"HOLD {operation}: dangerous or unknown Hermes scan")
        self.admission.check(operation, revision, scan)
        self.verify_remote_revision(revision)
        self.scan_preflight(revision, expected=scan)
        self.verify_remote_revision(revision)
        self.admission.verify(operation, revision, scan)
        return scan["classification"] == "CAUTION"

    def install(
        self, revision: str, *, pinned: bool, replace: bool = False, operation: str = ""
    ) -> None:
        args = ["plugins", "install", self.remote.as_uri(), "--yes-deps", "--enable"]
        if pinned:
            args.extend(("--ref", revision))
        if replace:
            self.require_clean_checkout()
        if self.admission is not None:
            if self.authorize(operation, revision) or replace:
                args.append("--force")
        elif replace or revision in self.approved_revisions:
            self.scan_preflight(revision)
            args.append("--force")
        self.cli(*args)
        self.verify_install(revision, pinned=pinned)

    def python(self) -> str:
        selection = self.run(
            sys.executable,
            "-B",
            "-c",
            "from pathlib import Path\n"
            "from pm.environments import committed_venv, install_state_dir, venv_python\n"
            "import json, sys\n"
            "host = Path(sys.argv[1])\n"
            "venv = committed_venv(host)\n"
            "if venv is None:\n"
            "    raise RuntimeError('no committed PM environment')\n"
            "print(json.dumps([str(install_state_dir(host) / 'environments'), "
            "str(venv_python(venv))]))",
            str(self.host),
            quiet=True,
        )
        generations, python = map(Path, json.loads(selection))
        venv = python.parent.parent
        if (
            not generations.is_relative_to(self.root)
            or venv.parent.parent != generations
        ):
            raise RuntimeError("PM interpreter is outside the lane's generations")
        self.pm_workspace(python)
        return str(python)

    def pm_workspace(self, python: Path) -> Path:
        venv = python.parent.parent
        workspace = venv.parent / "workspace"
        if (
            not venv.is_relative_to(self.root)
            or venv.is_relative_to(self.host)
            or venv.name != "venv"
            or not python.is_file()
            or not (venv / "pyvenv.cfg").is_file()
            or python.parent.resolve() != python.parent
            or not workspace.is_dir()
            or workspace.resolve() != workspace
        ):
            raise RuntimeError("expected a private PM venv and its sibling workspace")
        return workspace

    def run_managed(
        self,
        script: Path,
        *args: str,
        env: dict[str, str] | None = None,
        python: str | None = None,
    ) -> str:
        runtime_env = dict(self.env if env is None else env)
        runtime_env.pop("PYTHONPATH", None)
        runtime_env["HERMES_DISABLE_LAZY_INSTALLS"] = "1"
        python = self.python() if python is None else python
        workspace = self.pm_workspace(Path(python))
        output = self.run(
            python,
            "-I",
            "-B",
            "-c",
            PM_PROBE,
            str(workspace.parent / "venv"),
            str(script),
            *args,
            env=runtime_env,
        )
        origins = parse_runtime_origins(output)
        if origins != [workspace / relative for _, relative in PM_HOST_MODULES]:
            raise RuntimeError(
                "managed probe used Hermes outside the committed PM workspace"
            )
        return output

    def probe(self, phase: str) -> dict:
        python = self.python()
        workspace = self.pm_workspace(Path(python))
        purelib = Path(
            self.run(
                python,
                "-I",
                "-B",
                "-c",
                "import sysconfig; print(sysconfig.get_path('purelib'))",
                quiet=True,
            )
        ).resolve(strict=True)
        assert purelib.is_relative_to(workspace.parent / "venv"), purelib
        fixture_pth = purelib / "cashew-managed-qualification.pth"
        # Hermes cron selects the committed venv directly and drops PYTHONPATH.
        # Put only the test model in that venv for the duration of the probe.
        with fixture_pth.open("x", encoding="utf-8") as handle:
            handle.write(f"import sys; sys.path.insert(0, {str(self.fixture)!r})\n")
        try:
            out = self.run_managed(HERE / "managed_lifecycle.py", phase, python=python)
        finally:
            fixture_pth.unlink()
        return json.loads(out.splitlines()[-1])

    def migration(self, probe: Path, phase: str) -> str:
        return self.run_managed(probe, "--phase", phase, "--profile", str(self.home))

    def migration_graph_fingerprint(self, path: Path) -> str:
        output = self.run(
            self.python(),
            str(HERE / "managed_recovery_graph.py"),
            str(path),
            quiet=True,
        )
        if not re.fullmatch(r"[0-9a-f]{64}", output):
            raise RuntimeError("missing custom migration graph fingerprint")
        return output


def cron_snapshot(profile: ManagedProfile) -> dict:
    script = profile.home / "scripts" / SLEEP_SCRIPT
    assert script.parent.resolve().is_relative_to(profile.home)
    assert script.is_file() and not script.is_symlink()
    output = profile.run_managed(HERE / "managed_cron.py", "snapshot")
    records = [
        row.removeprefix(CRON_RECORD)
        for row in output.splitlines()
        if row.startswith(CRON_RECORD)
    ]
    assert len(records) == 1, output
    jobs = json.loads(records[0])
    # This profile starts empty and seeds exactly one job. Any other job
    # invalidates the fixture, even if its script reference looks unrelated.
    assert len(jobs) == 1, jobs
    job = jobs[0]
    assert (
        job["name"] == "cashew-sleep-cycle"
        and job["script"] == SLEEP_SCRIPT
        and job["no_agent"] is True
        and job["monitor_script"] is None
    ), job
    return {
        **{
            key: job[key]
            for key in ("id", "schedule", "next_run_at", "enabled", "state", "prompt")
        },
        "script_sha256": file_sha256(script),
        "script": job["script"],
    }


def transition_seeded_cron(profile: ManagedProfile, before: dict) -> dict:
    profile.require_clean_checkout()
    probe = HERE / "managed_cron.py"
    profile.run_managed(probe, "check")
    assert cron_snapshot(profile) == before
    token = hashlib.sha256(str(profile.home).encode("utf-8")).hexdigest()[:16]
    prompt = f"hermes-cashew sleep cycle [{token}]"
    profile.cli("cron", "edit", before["id"], "--prompt", prompt)
    marked = {**before, "prompt": prompt}
    assert cron_snapshot(profile) == marked
    result = json.loads(profile.run_managed(probe, "reconcile").splitlines()[-1])
    assert result == {
        "status": "reconciled",
        "job_id": before["id"],
        "script_updated": True,
        "jobs_removed": 0,
    }, result
    after = cron_snapshot(profile)
    assert after["script_sha256"] != before["script_sha256"]
    assert after == {**marked, "script_sha256": after["script_sha256"]}
    print(f"CRON_TRANSITION {json.dumps(after, sort_keys=True)}", flush=True)
    return after


def verify_recovery_backup(
    backup: Path,
    before: dict | None,
    custom_graph: tuple[str, Callable[[Path], str]] | None = None,
) -> None:
    with zipfile.ZipFile(backup) as archive:
        assert archive.testzip() is None
        names = set()
        for entry in archive.infolist():
            name = entry.filename
            path = PurePosixPath(name)
            if (
                not path.parts
                or path.is_absolute()
                or ".." in path.parts
                or "\\" in name
            ):
                raise RuntimeError(f"unsafe path in synthetic backup: {name}")
            if path.parts[0] in {"profiles", "_external"}:
                raise RuntimeError(
                    f"synthetic backup contains data outside the profile: {name}"
                )
            if stat.S_ISLNK(entry.external_attr >> 16) or (
                path.parts[0] in {".env", "auth.json", "credentials", "oauth"}
            ):
                raise RuntimeError(
                    f"unexpected credential or symlink entry in synthetic backup: {name}"
                )
            if path in names:
                raise RuntimeError(
                    f"ambiguous duplicate member in synthetic backup: {name}"
                )
            names.add(path)
        if custom_graph is not None:
            expected, fingerprint = custom_graph
            members = [
                entry
                for entry in archive.infolist()
                if entry.filename == CUSTOM_GRAPH and not entry.is_dir()
            ]
            if len(members) != 1:
                raise RuntimeError(
                    f"backup is missing the custom migration graph: {CUSTOM_GRAPH}"
                )
            with tempfile.TemporaryDirectory(
                prefix="archive-graph-", dir=backup.parent
            ) as tmp:
                target = Path(tmp) / "brain.db"
                with archive.open(members[0]) as source, target.open("xb") as copy:
                    shutil.copyfileobj(source, copy)
                require_graph_identity(target, expected, fingerprint)
        if before is None:
            return
        assert (
            hashlib.sha256(archive.read(f"scripts/{SLEEP_SCRIPT}")).hexdigest()
            == before["script_sha256"]
        )
        archived = json.loads(archive.read("cron/jobs.json"))["jobs"]
    assert len(archived) == 1, archived
    assert all(
        archived[0][key] == value
        for key, value in before.items()
        if key != "script_sha256"
    ), archived


def require_graph_identity(
    path: Path, expected: str, fingerprint: Callable[[Path], str]
) -> None:
    require_private_graph_file(path, required=True)
    if fingerprint(path) != expected:
        raise RuntimeError(
            "custom migration graph does not match the seeded prior graph"
        )


def require_private_graph_file(path: Path, *, required: bool) -> None:
    try:
        entry = path.lstat()
    except FileNotFoundError:
        if not required:
            return
    else:
        if (
            stat.S_ISREG(entry.st_mode)
            and entry.st_nlink == 1
            and path.resolve() == path
        ):
            return
    raise RuntimeError(f"missing or non-private custom migration graph: {path.name}")


def private_custom_graph(home: Path, *, required: bool) -> Path:
    if home.resolve(strict=True) != home or not home.is_dir():
        raise RuntimeError("non-private custom migration graph profile")
    graph = home / CUSTOM_GRAPH
    directory = home
    for component in ("cashew", "storage-migration"):
        directory /= component
        try:
            entry = directory.lstat()
        except FileNotFoundError:
            if required:
                raise RuntimeError("missing custom migration graph directory") from None
            break
        if (
            not stat.S_ISDIR(entry.st_mode)
            or directory.resolve() != directory
            or directory.is_mount()
        ):
            raise RuntimeError(
                f"non-private custom migration graph directory: {component}"
            )
    require_private_graph_file(graph, required=required)
    cache = graph.with_name("embedding-cache.db")
    require_private_graph_file(cache, required=False)
    for database in (graph, cache):
        for suffix in ("-wal", "-shm", "-journal"):
            require_private_graph_file(
                database.with_name(database.name + suffix), required=False
            )
    return graph


def assert_schedule_preserved(before: dict, after: dict) -> None:
    for key in ("job", "schedule"):
        assert before[key] == after[key], (key, before[key], after[key])


def tracking(
    profile: ManagedProfile, source: Path, candidate: str, baseline: str
) -> None:
    profile.publish_remote(source, baseline)
    profile.install(baseline, pinned=False, operation="tracking-seed")
    profile.cli("memory", "setup", "cashew")
    before = profile.probe("seed")
    profile.publish_remote(source, candidate)
    update: tuple[str, ...] = ()
    if profile.admission is not None:
        profile.require_clean_checkout()
        if profile.authorize("tracking-update", candidate):
            update = ("--force",)
    elif candidate in profile.approved_revisions:
        profile.require_clean_checkout()
        profile.scan_preflight(candidate)
        update = ("--force",)
    profile.cli("plugins", "update", "cashew", *update)
    profile.verify_install(candidate, pinned=False)
    profile.probe("upgrade")
    assert_schedule_preserved(before, profile.probe("restart"))
    profile.cli("memory", "off")
    assert_schedule_preserved(before, profile.probe("inactive"))
    print(f"PASS tracking update {baseline} -> {candidate}", flush=True)


def verify_migration_copy(
    profile: ManagedProfile, migration_probe: Path | None
) -> Exception | None:
    if migration_probe is None:
        print(
            "HOLD release migration matrix: no --migration-probe supplied", flush=True
        )
        return None
    # The probe changes models and indexes. Rehearse rollback independently.
    private_custom_graph(profile.home, required=True)
    copy = profile.root / "migration-copy"
    for name in ("config.yaml", "cashew.json", "cashew", "cron", "scripts", "plugins"):
        original = profile.home / name
        if original.is_dir():
            shutil.copytree(original, copy / name, symlinks=True)
        elif original.is_file():
            copy.mkdir(exist_ok=True)
            shutil.copy2(original, copy / name)
    private_custom_graph(copy, required=True)
    env = isolated_env(profile.root, copy, profile.host)
    try:
        output = profile.run_managed(
            migration_probe,
            "--phase",
            "verify",
            "--profile",
            str(copy),
            env=env,
        )
        require_storage_receipts(output, verifier(), "verify")
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        ValueError,
    ) as exc:
        return exc
    return None


def restore_prior(
    profile: ManagedProfile,
    source: Path,
    previous: str,
    backup: Path,
    backup_digest: str,
    config: bytes,
    migration_probe: Path | None,
    seed_fingerprint: str | None,
) -> None:
    if seed_fingerprint is not None:
        private_custom_graph(profile.home, required=True)
    profile.publish_remote(source, previous)
    # Hermes archives plugin files but omits their Git metadata.
    profile.cli("memory", "off")
    profile.install(previous, pinned=True, replace=True, operation="pinned-restore")
    assert file_sha256(backup) == backup_digest
    if seed_fingerprint is not None:
        custom_path = private_custom_graph(profile.home, required=True)
        require_graph_identity(
            custom_path, seed_fingerprint, profile.migration_graph_fingerprint
        )
        # An import that skips the graph must not pass by leaving the old file in place.
        custom_path.parent.rename(profile.root / "custom-storage-before-import")
        private_custom_graph(profile.home, required=False)
    restored = profile.cli("import", str(backup), "--force")
    assert "leaving the gateway service alone" in restored, restored
    profile.verify_install(previous, pinned=True)
    profile.require_clean_checkout()
    assert (profile.home / "cashew.json").read_bytes() == config
    if migration_probe is not None:
        assert seed_fingerprint is not None
        custom_path = private_custom_graph(profile.home, required=True)
        require_graph_identity(
            custom_path, seed_fingerprint, profile.migration_graph_fingerprint
        )
        result = profile.migration(migration_probe, "verify-restored")
        require_storage_receipts(result, verifier(), "verify-restored")
        print(f"MANAGED_CUSTOM_GRAPH_RESTORED_SHA256 {seed_fingerprint}", flush=True)


def recovery(
    profile: ManagedProfile,
    source: Path,
    candidate: str,
    previous: str,
    migration_probe: Path | None,
    evidence_dir: Path | None,
    transition_legacy_cron: bool,
) -> None:
    profile.prepare_recovery()
    if migration_probe is not None:
        private_custom_graph(profile.home, required=False)
        directory = profile.root / "migration-probe"
        directory.mkdir()
        shutil.copy2(HERE / "hermes_host.py", directory / "hermes_host.py")
        migration_probe = shutil.copy2(migration_probe, directory / "scenario.py")
    profile.publish_remote(source, previous)
    profile.install(previous, pinned=True, operation="pinned-seed")
    profile.cli("memory", "setup", "cashew")
    before = profile.probe("seed")
    cron_before = None
    if transition_legacy_cron:
        profile.require_clean_checkout()
        cron_before = cron_snapshot(profile)
        assert cron_before["id"] == before["job"]
        assert cron_before["prompt"] == "hermes-cashew sleep cycle"
        assert re.fullmatch("[0-9a-f]{12}", cron_before["id"])
        installed_script = profile.run(
            "git",
            "-C",
            str(profile.code),
            "rev-parse",
            f"{previous}:plugins/memory/cashew/sleep_cron_script.py",
            quiet=True,
        )
        profile_script = profile.run(
            "git",
            "-C",
            str(profile.code),
            "hash-object",
            str(profile.home / "scripts" / SLEEP_SCRIPT),
            quiet=True,
        )
        assert profile_script == installed_script
        print(f"CRON_BEFORE {json.dumps(cron_before, sort_keys=True)}", flush=True)
    config = (profile.home / "cashew.json").read_bytes()
    seed_fingerprint = None
    if migration_probe is not None:
        private_custom_graph(profile.home, required=False)
        require_storage_receipts(
            profile.migration(migration_probe, "seed"), verifier(), "seed"
        )
        custom_path = private_custom_graph(profile.home, required=True)
        seed_fingerprint = profile.migration_graph_fingerprint(custom_path)
    backup = profile.root / "before-upgrade.zip"
    profile.cli("backup", "--output", str(backup), "--keep", "0")
    backup_digest = file_sha256(backup)
    print(f"PRE_UPGRADE_BACKUP_SHA256 {backup_digest}", flush=True)
    verify_recovery_backup(
        backup,
        cron_before,
        (seed_fingerprint, profile.migration_graph_fingerprint)
        if seed_fingerprint is not None
        else None,
    )
    if seed_fingerprint is not None:
        print(f"MANAGED_CUSTOM_GRAPH_BACKUP_SHA256 {seed_fingerprint}", flush=True)
    if evidence_dir:
        shutil.copy2(backup, evidence_dir / backup.name)

    profile.publish_remote(source, candidate)
    if cron_before is not None:
        profile.cli("memory", "off")
    profile.install(
        candidate, pinned=True, replace=True, operation="pinned-replacement"
    )
    assert (profile.home / "cashew.json").read_bytes() == config
    cron_candidate = None
    if cron_before is not None:
        cron_candidate = transition_seeded_cron(profile, cron_before)
        profile.cli("memory", "setup", "cashew")
        assert (profile.home / "cashew.json").read_bytes() == config
    profile.probe("upgrade")
    after = profile.probe("restart")
    assert_schedule_preserved(before, after)
    if cron_candidate is not None:
        assert cron_snapshot(profile) == cron_candidate
    migration_error = verify_migration_copy(profile, migration_probe)

    db = Path(after["db"])
    assert db.resolve().is_relative_to(profile.home)
    snapshot = profile.root / "candidate-before-restore.db"
    with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as original:
        with closing(sqlite3.connect(snapshot)) as destination:
            original.backup(destination)
    print(f"CANDIDATE_DB_SHA256 {file_sha256(snapshot)}", flush=True)
    if evidence_dir:
        shutil.copy2(snapshot, evidence_dir / snapshot.name)

    restore_prior(
        profile,
        source,
        previous,
        backup,
        backup_digest,
        config,
        migration_probe,
        seed_fingerprint,
    )
    if cron_before is not None:
        assert cron_snapshot(profile) == cron_before
    assert_schedule_preserved(before, profile.probe("restored"))
    if cron_before is not None:
        cron_restored = cron_snapshot(profile)
        assert cron_restored == cron_before, (cron_before, cron_restored)
        print(f"CRON_RESTORED {json.dumps(cron_restored, sort_keys=True)}", flush=True)
    if migration_error:
        raise RuntimeError("HOLD release migration matrix") from migration_error
    if migration_probe is not None:
        print("PASS managed storage migration and restart matrix")
    print(f"PASS pinned upgrade and restore {previous} -> {candidate} -> {previous}")


def scan_sources(host: Path, source: Path, candidate: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="cashew-managed-scan-") as temp:
        root = Path(temp).resolve()
        profile = ManagedProfile(
            root, root / "scan", host, root / "unused", root / "cashew.git", frozenset()
        )
        profile.run(
            "git", "init", "--bare", "--initial-branch=main", str(profile.remote)
        )
        scans = {}
        for revision in dict.fromkeys((candidate, TRACKING_BASE, PREVIOUS)):
            profile.publish_remote(source, revision)
            scans[revision] = profile.scan_exact_tree(revision)
    return scans


def workflow_setup(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
    host: Path,
    source: Path,
    probe: Path | None,
) -> ManagedAdmission | None:
    policy = verifier()
    identity = workflow_identity(args.candidate, policy)
    if (
        args.previous != PREVIOUS
        or args.tracking_base != TRACKING_BASE
        or args.accept_reviewed_caution
    ):
        parser.error(
            "managed workflow uses exact baseline revisions and no diagnostic consent"
        )
    if args.scan_evidence is not None:
        if args.verified_approvals or args.evidence_dir or probe:
            parser.error("scan mode never runs managed installs or provider probes")
        scans = scan_sources(host, source, args.candidate)
        write_json(args.scan_evidence, {"identity": identity, "scans": scans})
        for revision, scan in scans.items():
            fingerprint = policy["findings_fingerprint"](scan["findings"])
            print(
                f"STOCK_SCAN {revision} {scan['classification'] or 'HOLD'} "
                f"{len(scan['findings'])} {fingerprint}",
                flush=True,
            )
        return None
    if (
        args.scenario != "all"
        or probe is None
        or not args.transition_seeded_legacy_cron
        or args.evidence_dir is None
    ):
        parser.error("release admission requires the complete managed case set")
    return ManagedAdmission(args.verified_approvals, identity, policy)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes-source", type=Path, required=True)
    parser.add_argument("--plugin-source", type=Path, default=HERE.parent)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--previous", default=PREVIOUS)
    parser.add_argument("--tracking-base", default=TRACKING_BASE)
    parser.add_argument("--migration-probe", type=Path)
    parser.add_argument("--scan-evidence", type=Path)
    parser.add_argument("--verified-approvals", type=Path)
    parser.add_argument(
        "--transition-seeded-legacy-cron",
        action="store_true",
        help="use the explicit operator transition on the lane's own synthetic v0.10.3 job",
    )
    parser.add_argument(
        "--evidence-dir", type=Path, help="new directory for recovery artifacts"
    )
    parser.add_argument(
        "--accept-reviewed-caution",
        metavar="REVISION",
        action="append",
        default=[],
        help="accept Hermes CAUTION for this exact revision after human review",
    )
    parser.add_argument(
        "--scenario", choices=("fresh", "tracking", "recovery", "all"), default="all"
    )
    args = parser.parse_args()
    host, source = args.hermes_source.resolve(), args.plugin_source.resolve()
    verify_hermes_110(host)
    for sha in (args.candidate, args.previous, args.tracking_base):
        if not re.fullmatch("[0-9a-f]{40}", sha):
            parser.error("plugin revisions must be full lowercase Git commit SHAs")
    if args.transition_seeded_legacy_cron and (
        args.scenario not in {"all", "recovery"} or args.previous != PREVIOUS
    ):
        parser.error(
            "explicit cron transition only applies to the synthetic v0.10.3 recovery case"
        )
    approved_revisions = frozenset(args.accept_reviewed_caution)
    if approved_revisions - {args.candidate, args.previous, args.tracking_base}:
        parser.error("scan consent must name a revision used in this run")
    probe = args.migration_probe.resolve(strict=True) if args.migration_probe else None
    admission = None
    if args.verified_approvals is not None or args.scan_evidence is not None:
        admission = workflow_setup(parser, args, host, source, probe)
        if admission is None:
            return
    evidence_dir = args.evidence_dir.resolve() if args.evidence_dir else None
    if evidence_dir:
        if args.scenario not in {"all", "recovery"}:
            parser.error("--evidence-dir requires the recovery case")
        evidence_dir.mkdir()
    print(f"HERMES v1.1.0 {HERMES_110_REVISION} CANDIDATE {args.candidate}", flush=True)

    for scenario in ("fresh", "tracking", "recovery"):
        if args.scenario not in ("all", scenario):
            continue
        with tempfile.TemporaryDirectory(prefix=f"cashew-managed-{scenario}-") as temp:
            root = Path(temp).resolve()
            remote = root / "cashew.git"
            scenario_host = root / "hermes-source"
            profile = ManagedProfile(
                root,
                root / scenario,
                scenario_host,
                write_embedding_fixture(root),
                remote,
                approved_revisions,
                admission,
            )
            # Hermes may compile bytecode in its source tree during a real CLI
            # command. Keep the verified input pristine for subsequent runs.
            profile.run(
                "git",
                "clone",
                "--quiet",
                "--depth",
                "1",
                "--branch",
                "v1.1.0",
                host.as_uri(),
                str(scenario_host),
            )
            verify_hermes_110(scenario_host)
            profile.run("git", "init", "--bare", "--initial-branch=main", str(remote))
            profile.cli("--version")
            if scenario == "fresh":
                profile.publish_remote(source, args.candidate)
                profile.install(
                    args.candidate, pinned=True, operation="fresh-candidate"
                )
                profile.cli("memory", "setup", "cashew")
                first = profile.probe("seed")
                profile.probe("upgrade")
                assert_schedule_preserved(first, profile.probe("restart"))
                profile.run_managed(HERE / "managed_auxiliary.py")
                profile.cli("memory", "off")
                assert_schedule_preserved(first, profile.probe("inactive"))
                print(f"PASS fresh managed install {args.candidate}", flush=True)
            elif scenario == "tracking":
                tracking(profile, source, args.candidate, args.tracking_base)
            else:
                recovery(
                    profile,
                    source,
                    args.candidate,
                    args.previous,
                    probe,
                    evidence_dir,
                    args.transition_seeded_legacy_cron,
                )
    if admission is not None:
        admission.write(evidence_dir / "runtime-admission.json")


if __name__ == "__main__":
    main()
