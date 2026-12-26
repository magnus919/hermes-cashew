"""Profile-scoped desired-state reconciliation for Cashew's sleep cron job.

Hermes owns the scheduler.  This module only makes one Cashew job's desired
state explicit and serializes changes that target the same Hermes profile.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import hashlib
import json
import os
import pathlib
import stat
import sys
import tempfile
from collections.abc import Iterator
from typing import Any

from .config import (
    CashewConfig,
    _validate_effective_config_snapshot,
    effective_config_snapshot,
    load_config,
)

CRON_JOB_NAME = "cashew-sleep-cycle"
CRON_SCRIPT_NAME = "cashew-sleep-cycle.py"
_MARKER_SENTINEL = "_INSTALLATION_MARKER = None"


def profile_identity(hermes_home: pathlib.Path) -> str:
    """Return an opaque stable identity for one Hermes profile."""
    return hashlib.sha256(str(hermes_home.resolve()).encode("utf-8")).hexdigest()[:16]


def config_identity(snapshot: dict[str, Any]) -> str:
    """Hash the full effective config without exposing it in scheduler metadata."""
    encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:16]


def cron_prompt(profile_id: str) -> str:
    """Scheduler-visible ownership tag; never includes the profile path."""
    return f"hermes-cashew sleep cycle [{profile_id}]"


@contextlib.contextmanager
def profile_cron_lock(hermes_home: pathlib.Path) -> Iterator[None]:
    """Serialize job/script reconciliation for one profile across processes."""
    import fcntl

    state_dir = hermes_home / "cashew"
    state_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(state_dir / ".sleep-cron.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def installation_marker(
    hermes_home: pathlib.Path, implementation: pathlib.Path, config: CashewConfig
) -> dict[str, Any]:
    """Build the generated-script marker after validating a supported layout."""
    from .sleep_cron_script import _installed_wheel_implementation

    flat_anchor = hermes_home / "plugins" / "cashew"
    dev_anchor = hermes_home / "hermes-agent" / "plugins" / "memory" / "cashew"
    if (flat_anchor / "plugins" / "memory" / "cashew").resolve() == implementation:
        kind, anchor = "flat", "plugins/cashew"
    elif dev_anchor.resolve() == implementation:
        kind, anchor = "development", "hermes-agent/plugins/memory/cashew"
    elif _installed_wheel_implementation() == implementation:
        kind, anchor = "wheel", "hermes_cashew"
    else:
        raise RuntimeError(
            "Cashew must be installed at the selected HERMES_HOME flat or "
            "development anchor, or as a wheel in the running interpreter, "
            "before its cron job can be registered"
        )
    snapshot = effective_config_snapshot(config)
    return {
        "version": 2,
        "kind": kind,
        "anchor": anchor,
        "implementation": str(implementation),
        "profile_id": profile_identity(hermes_home),
        "config_id": config_identity(snapshot),
        "config": snapshot,
    }


def render_script(template: str, marker: dict[str, Any]) -> str:
    """Render exactly one registration marker into the cron entry-point."""
    if template.count(_MARKER_SENTINEL) != 1:
        raise RuntimeError(
            "Cashew cron script template is invalid; reinstall or reinitialize "
            "Cashew before registering its cron job"
        )
    return template.replace(_MARKER_SENTINEL, f"_INSTALLATION_MARKER = {marker!r}", 1)


def stage_script(destination: pathlib.Path, content: str) -> bool:
    """Atomically replace ``destination`` using a unique same-directory stage."""
    if destination.exists() and destination.read_text(encoding="utf-8") == content:
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, staged_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    staged = pathlib.Path(staged_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(staged, 0o755)
        os.replace(staged, destination)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return True


def owns_job(job: dict[str, Any], profile_id: str) -> bool:
    """Whether scheduler metadata proves this job belongs to this profile."""
    repeat = job.get("repeat")
    repeats_forever = repeat is None or (
        isinstance(repeat, dict) and repeat.get("times") is None
    )
    return (
        job.get("name") == CRON_JOB_NAME
        and job.get("script") == CRON_SCRIPT_NAME
        and job.get("prompt") == cron_prompt(profile_id)
        and job.get("no_agent") is True
        and repeats_forever
    )


def is_private_script_path(script_dest: pathlib.Path) -> bool:
    """Reject visible aliases of this profile's generated script."""
    try:
        parent = script_dest.parent.lstat()
        if not stat.S_ISDIR(parent.st_mode) or script_dest.parent.is_mount():
            return False
        file = script_dest.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return stat.S_ISREG(file.st_mode) and file.st_nlink == 1


def has_script_ownership_conflict(
    jobs: list[dict[str, Any]], script_dest: pathlib.Path, profile_id: str
) -> bool:
    """Check the paths and known references without changing job ownership."""
    if not is_private_script_path(script_dest):
        return True
    script_dir = script_dest.parent.resolve()
    target = script_dest.resolve()
    folded_target = str(target).casefold()
    for job in jobs:
        if owns_job(job, profile_id):
            continue
        for field in ("script", "monitor_script"):
            script = job.get(field)
            if not isinstance(script, str):
                continue
            if field == "monitor_script":
                script = script.strip()
            if not script or "\x00" in script:
                continue
            try:
                raw = pathlib.Path(script)
                # The scheduler expands ~ in its own process. Cashew must not
                # assume its current user home matches that scheduler's.
                if raw.parts and raw.parts[0].startswith("~"):
                    return True
                path = script_dir / raw
                try:
                    reference = path.resolve(strict=True)
                except (FileNotFoundError, NotADirectoryError):
                    reference = path.resolve()
                # On a case-insensitive filesystem the reference can become
                # an alias once the destination is created. samefile needs
                # existing files, so treat case variants conservatively.
                if str(reference).casefold() == folded_target:
                    return True
                if reference.is_relative_to(script_dir) and reference.samefile(target):
                    return True
            except (FileNotFoundError, NotADirectoryError, ValueError):
                continue
            except (OSError, RuntimeError):
                return True
    return False


def _read_script_marker(script_path: pathlib.Path) -> dict[str, Any] | None:
    """Safely extract ``_INSTALLATION_MARKER`` from an existing script without executing it."""
    try:
        tree = ast.parse(script_path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return None
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(target, ast.Name) and target.id == "_INSTALLATION_MARKER"
            for target in node.targets
        ):
            continue
        try:
            value = ast.literal_eval(node.value)
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, dict) else None
    return None


def _config_for_reconcile(
    home: pathlib.Path, script_dest: pathlib.Path, profile_id: str
) -> CashewConfig | None:
    """Return None on identity mismatch so the scheduler state stays intact."""
    marker = _read_script_marker(script_dest)
    if (
        isinstance(marker, dict)
        and marker.get("profile_id") == profile_id
        and isinstance(marker.get("config"), dict)
    ):
        try:
            if marker.get("config_id") != config_identity(marker["config"]):
                return None
        except (TypeError, ValueError):
            return None
        try:
            return _validate_effective_config_snapshot(home, marker["config"])
        except Exception:
            pass
    return load_config(home)


def reconcile_existing_sleep_cron(
    hermes_home: str | os.PathLike[str],
    *,
    implementation: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Reconcile an existing profile-owned sleep job and generated script in place.

    Supports upgrading profiles even when Cashew is currently inactive in Hermes
    (``hermes memory off``, switched provider, or disabled plugin) without
    requiring the user to re-enable Cashew. Never creates a new job if none is
    owned by this profile, never modifies unrelated jobs, and never touches
    other Hermes profiles. Leaves the shared script intact if any unowned job
    references it.
    """
    try:
        from cron.jobs import list_jobs, remove_job, use_cron_store
    except ImportError:
        return {
            "status": "unavailable",
            "reason": "cron_module_unavailable",
            "job_id": None,
            "script_updated": False,
            "jobs_removed": 0,
        }

    home = pathlib.Path(hermes_home)
    impl = (
        pathlib.Path(implementation).resolve()
        if implementation is not None
        else pathlib.Path(__file__).parent.resolve()
    )
    profile_id = profile_identity(home)
    script_dest = home / "scripts" / CRON_SCRIPT_NAME

    with profile_cron_lock(home), use_cron_store(home):
        existing = [
            job for job in list_jobs(include_disabled=True) if isinstance(job, dict)
        ]
        if has_script_ownership_conflict(existing, script_dest, profile_id):
            return {
                "status": "failed",
                "reason": "cron_ownership_conflict",
                "job_id": None,
                "script_updated": False,
                "jobs_removed": 0,
            }
        owned = [job for job in existing if owns_job(job, profile_id)]
        if not owned:
            return {
                "status": "noop",
                "reason": "no_owned_job",
                "job_id": None,
                "script_updated": False,
                "jobs_removed": 0,
            }

        config = _config_for_reconcile(home, script_dest, profile_id)
        if config is None:
            return {
                "status": "failed",
                "reason": "snapshot_identity_mismatch",
                "job_id": None,
                "script_updated": False,
                "jobs_removed": 0,
            }
        marker = installation_marker(home, impl, config)
        template = (impl / "sleep_cron_script.py").read_text(encoding="utf-8")
        rendered = render_script(template, marker)
        script_updated = stage_script(script_dest, rendered)

        primary_id = owned[0].get("id")
        jobs_removed = 0
        for duplicate in owned[1:]:
            duplicate_id = duplicate.get("id")
            if isinstance(duplicate_id, str):
                remove_job(duplicate_id)
                jobs_removed += 1

    return {
        "status": "reconciled",
        "job_id": primary_id if isinstance(primary_id, str) else None,
        "script_updated": script_updated,
        "jobs_removed": jobs_removed,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint to reconcile an existing profile-owned sleep cron job."""
    parser = argparse.ArgumentParser(
        description=(
            "Reconcile an existing Cashew-owned sleep cron job and generated script "
            "for one Hermes profile, including profiles where Cashew is inactive."
        )
    )
    parser.add_argument(
        "--hermes-home",
        type=pathlib.Path,
        default=None,
        help="Target Hermes profile directory (defaults to $HERMES_HOME).",
    )
    args = parser.parse_args(argv)
    home = args.hermes_home or (
        pathlib.Path(os.environ["HERMES_HOME"])
        if os.environ.get("HERMES_HOME")
        else None
    )
    if home is None:
        print(
            "HERMES_HOME is not set; pass --hermes-home PATH or set HERMES_HOME.",
            file=sys.stderr,
        )
        return 2
    result = reconcile_existing_sleep_cron(home)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["status"] in {"reconciled", "noop"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
