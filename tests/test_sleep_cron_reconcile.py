"""Unit contracts for persistent sleep-cron desired-state reconciliation."""

from __future__ import annotations

import sqlite3
import sys
import types
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path

import pytest

import plugins.memory.cashew as provider_module
from plugins.memory.cashew import CashewMemoryProvider
from plugins.memory.cashew.admission import OperationAdmissionError
from plugins.memory.cashew.config import CashewConfig
from plugins.memory.cashew.cron_reconcile import (
    CRON_JOB_NAME,
    CRON_SCRIPT_NAME,
    cron_prompt,
    profile_identity,
    reconcile_existing_sleep_cron,
    stage_script,
)
from plugins.memory.cashew.locking import try_maintenance_lock
from plugins.memory.cashew.log_filter import (
    acquire_provider_scrub_filters,
    release_provider_scrub_filters,
)


def _install_fake_cron(monkeypatch, jobs: list[dict]):
    removed: list[str] = []
    created: list[dict] = []
    updated: list[tuple[str, dict]] = []
    stores: list[Path] = []
    package = types.ModuleType("cron")
    package.__path__ = []
    module = types.ModuleType("cron.jobs")
    list_calls: list[bool] = []

    def list_jobs(*, include_disabled: bool = False):
        list_calls.append(include_disabled)
        return [
            job
            for job in jobs
            if include_disabled or job.get("enabled", True) is not False
        ]

    module.list_jobs = list_jobs
    module.list_calls = list_calls

    def remove_job(job_id):
        removed.append(job_id)
        return True

    module.remove_job = remove_job
    module.parse_schedule = lambda schedule: schedule

    @contextmanager
    def use_cron_store(home):
        stores.append(Path(home))
        yield

    def update_job(job_id, updates):
        updated.append((job_id, updates))
        for job in jobs:
            if job.get("id") == job_id:
                job.update(updates)
                return job
        return None

    def create_job(**kwargs):
        created.append(kwargs)
        return {"id": "replacement"}

    module.create_job = create_job
    module.update_job = update_job
    module.use_cron_store = use_cron_store
    monkeypatch.setitem(sys.modules, "cron", package)
    monkeypatch.setitem(sys.modules, "cron.jobs", module)
    return removed, created, updated, stores


def _provider(tmp_path: Path, **changes) -> CashewMemoryProvider:
    source = Path(__file__).parents[1] / "plugins" / "memory" / "cashew"
    anchor = tmp_path / "hermes-agent" / "plugins" / "memory" / "cashew"
    if not anchor.exists():
        anchor.parent.mkdir(parents=True, exist_ok=True)
        anchor.symlink_to(source, target_is_directory=True)
    provider = CashewMemoryProvider()
    provider._hermes_home = tmp_path
    provider._config = replace(CashewConfig(), **changes)
    provider._embedding_identity_ready = True
    return provider


def _owned_job(home: Path, job_id: str, schedule: str) -> dict:
    return {
        "id": job_id,
        "name": CRON_JOB_NAME,
        "script": CRON_SCRIPT_NAME,
        "prompt": cron_prompt(profile_identity(home)),
        "schedule": schedule,
        "no_agent": True,
        "repeat": {"times": None, "completed": 0},
    }


@pytest.mark.parametrize(
    ("reference", "mixed", "enabled", "entrypoint"),
    [
        (CRON_SCRIPT_NAME, False, True, "register"),
        (f"./{CRON_SCRIPT_NAME}", True, False, "register"),
        ("absolute", True, True, "reconcile"),
        ("~/scripts/alias.py", True, False, "reconcile"),
        ("./~another-user/unknown-alias.py", False, True, "register"),
        ("alias.py", False, False, "register"),
        ("unreadable.py", True, True, "register"),
        ("monitor", True, True, "reconcile"),
        ("monitor-whitespace", True, False, "reconcile"),
        ("monitor-whitespace", True, False, "register"),
        (CRON_SCRIPT_NAME, True, False, "disable"),
        (CRON_SCRIPT_NAME, True, False, "suspend"),
    ],
)
def test_unowned_script_reference_blocks_cron_changes(
    tmp_path, monkeypatch, reference, mixed, enabled, entrypoint
):
    script = tmp_path / "scripts" / CRON_SCRIPT_NAME
    script.parent.mkdir()
    script.write_bytes(b"# unchanged prior v0.10.3 script\n")
    (script.parent / "alias.py").symlink_to(script.name)
    if reference == "unreadable.py":
        resolve = Path.resolve

        def resolve_unless_unreadable(path, *args, **kwargs):
            if path.name == reference:
                raise PermissionError(path)
            return resolve(path, *args, **kwargs)

        monkeypatch.setattr(Path, "resolve", resolve_unless_unreadable)
    unowned = _owned_job(tmp_path, "legacy", "every 17h")
    unowned.update(
        prompt="hermes-cashew sleep cycle",
        script=str(script) if reference == "absolute" else reference,
        enabled=enabled,
    )
    if reference in {"monitor", "monitor-whitespace"}:
        value = f"./{CRON_SCRIPT_NAME}"
        if reference == "monitor-whitespace":
            value = f" \t{value} \n"
        unowned.update(script=None, monitor_script=value)
    jobs = [unowned]
    if mixed:
        jobs.extend(_owned_job(tmp_path, f"owned-{n}", "every 12h") for n in range(2))
    before = [dict(job) for job in jobs]
    removed, created, updated, stores = _install_fake_cron(monkeypatch, jobs)
    provider = _provider(tmp_path, sleep_cycles=entrypoint != "disable")
    baseline = script.stat().st_ino

    if entrypoint == "reconcile":
        result = reconcile_existing_sleep_cron(
            tmp_path, implementation=Path(__file__).parents[1] / "plugins/memory/cashew"
        )
        assert result == {
            "status": "failed",
            "reason": "cron_ownership_conflict",
            "job_id": None,
            "script_updated": False,
            "jobs_removed": 0,
        }
    elif entrypoint == "suspend":
        provider._suspend_sleep_cron()
        assert provider._health_cron == "conflict"
        assert provider._sleep_cron_job_id is None
    else:
        provider._register_sleep_cron()
        assert provider._health_cron == "conflict"
        assert provider._sleep_cron_job_id is None

    assert jobs == before
    assert removed == (["owned-0", "owned-1"] if entrypoint == "suspend" else [])
    assert not (created or updated)
    assert stores == [tmp_path]
    assert sys.modules["cron.jobs"].list_calls == [True]
    assert script.read_bytes() == b"# unchanged prior v0.10.3 script\n"
    assert script.stat().st_ino == baseline


@pytest.mark.parametrize("entrypoint", ["register", "reconcile"])
def test_missing_script_with_unowned_case_alias_is_not_created(
    tmp_path, monkeypatch, entrypoint
):
    script = tmp_path / "scripts" / CRON_SCRIPT_NAME
    script.parent.mkdir()
    unowned = _owned_job(tmp_path, "unowned-alias", "every 17h")
    unowned.update(prompt="user job", script=CRON_SCRIPT_NAME.upper())
    jobs = [unowned]
    if entrypoint == "reconcile":
        jobs.append(_owned_job(tmp_path, "owned", "every 12h"))
    before = [dict(job) for job in jobs]
    removed, created, updated, _stores = _install_fake_cron(monkeypatch, jobs)
    provider = _provider(tmp_path)

    if entrypoint == "register":
        provider._register_sleep_cron()
        assert provider._health_cron == "conflict"
    else:
        result = reconcile_existing_sleep_cron(tmp_path)
        assert result["status"] == "failed"
        assert result["reason"] == "cron_ownership_conflict"

    assert jobs == before
    assert not (removed or created or updated)
    assert not script.exists()


@pytest.mark.parametrize("entrypoint", ["register", "reconcile"])
@pytest.mark.parametrize("alias", ["directory", "file", "hardlink"])
def test_cross_profile_script_alias_blocks_changes(
    tmp_path, monkeypatch, entrypoint, alias
):
    home = tmp_path / "primary"
    script = home / "scripts" / CRON_SCRIPT_NAME
    peer_script = tmp_path / "peer" / "scripts" / CRON_SCRIPT_NAME
    peer_script.parent.mkdir(parents=True)
    peer_script.write_bytes(b"# another profile's script\n")
    home.mkdir()
    if alias == "directory":
        script.parent.symlink_to(peer_script.parent, target_is_directory=True)
    else:
        script.parent.mkdir()
        if alias == "file":
            script.symlink_to(peer_script)
        else:
            script.hardlink_to(peer_script)
    provider = _provider(home)
    jobs = [_owned_job(home, "owned", "every 12h")]
    before = [dict(job) for job in jobs]
    removed, created, updated, stores = _install_fake_cron(monkeypatch, jobs)

    if entrypoint == "register":
        provider._register_sleep_cron()
        assert provider._health_cron == "conflict"
    else:
        result = reconcile_existing_sleep_cron(
            home, implementation=Path(__file__).parents[1] / "plugins/memory/cashew"
        )
        assert result["reason"] == "cron_ownership_conflict"
    assert stores == [home]
    assert jobs == before
    assert not (removed or created or updated)
    assert peer_script.read_bytes() == b"# another profile's script\n"
    assert script.samefile(peer_script)


def test_same_name_with_other_script_is_not_a_conflict(tmp_path, monkeypatch):
    job = _owned_job(tmp_path, "other", "every 17h")
    job.update(script="other-script.py", prompt="user job")
    removed, created, updated, _stores = _install_fake_cron(monkeypatch, [job])

    _provider(tmp_path)._register_sleep_cron()

    assert not (removed or updated)
    assert len(created) == 1
    assert job["script"] == "other-script.py"


def test_disabling_sleep_removes_persisted_job_before_host_uninstall(
    tmp_path, monkeypatch
):
    """Disabling the provider is the supported pre-uninstall cleanup path."""
    removed, created, _updated, stores = _install_fake_cron(
        monkeypatch,
        [
            _owned_job(tmp_path, "old", "every 12h"),
            {"id": "other", "name": CRON_JOB_NAME, "schedule": "every 12h"},
        ],
    )
    provider = _provider(tmp_path, sleep_cycles=False)

    provider._register_sleep_cron()

    assert removed == ["old"]  # unproven legacy/other-profile jobs survive
    assert created == []
    assert provider._sleep_cron_job_id is None
    assert stores == [tmp_path]
    assert sys.modules["cron.jobs"].list_calls == [True]


def test_disabled_owned_job_is_adopted_without_creating_a_duplicate(
    tmp_path, monkeypatch
):
    job = _owned_job(tmp_path, "paused", "every 12h")
    job["enabled"] = False
    removed, created, _updated, _stores = _install_fake_cron(monkeypatch, [job])
    provider = _provider(tmp_path)

    provider._register_sleep_cron()

    assert provider._sleep_cron_job_id == "paused"
    assert removed == []
    assert created == []
    assert sys.modules["cron.jobs"].list_calls == [True]


def test_suspend_removes_disabled_owned_job(tmp_path, monkeypatch):
    job = _owned_job(tmp_path, "paused", "every 12h")
    job["enabled"] = False
    removed, _created, _updated, _stores = _install_fake_cron(monkeypatch, [job])
    provider = _provider(tmp_path)

    provider._suspend_sleep_cron()

    assert removed == ["paused"]
    assert sys.modules["cron.jobs"].list_calls == [True]


@pytest.mark.parametrize("problem", ["false", "exception", "duplicate-id"])
def test_suspend_does_not_report_unconfirmed_removal_as_disabled(
    tmp_path, monkeypatch, problem
):
    owned = _owned_job(tmp_path, "owned", "every 12h")
    jobs = [owned]
    if problem == "duplicate-id":
        jobs.append({"id": owned["id"], "script": CRON_SCRIPT_NAME})
    before = list(jobs)
    _install_fake_cron(monkeypatch, jobs)
    provider = _provider(tmp_path)
    attempts = []

    def remove_job(job_id):
        attempts.append(job_id)
        if problem == "exception":
            raise OSError("test removal failure")
        return False

    monkeypatch.setattr(sys.modules["cron.jobs"], "remove_job", remove_job)
    provider._suspend_sleep_cron()
    assert provider._health_cron == "failed"
    assert jobs == before
    assert attempts == ([] if problem == "duplicate-id" else ["owned"])


def _graph_identity(provider: CashewMemoryProvider):
    with provider._operation_admission() as admission:
        return (
            admission.graph_path,
            admission.model,
            admission.embedding_dim,
            admission.epoch,
        )


@pytest.mark.parametrize("failure", ["contention", "identity", "admission-error"])
@pytest.mark.parametrize(
    "sqlite_version,cache_disabled",
    [((3, 47, 1), True), ((3, 51, 3), False)],
    ids=["cache-disabled", "cache-enabled"],
)
def test_later_session_preserves_peer_cron_only_when_bootstrap_is_contended(
    tmp_path, monkeypatch, failure, sqlite_version, cache_disabled
):
    job = _owned_job(tmp_path, "original", "every 12h")
    removed, created, _updated, _stores = _install_fake_cron(monkeypatch, [job])
    monkeypatch.setattr(provider_module, "_HAS_HERMES_CRON", True)
    monkeypatch.setattr(sqlite3, "sqlite_version_info", sqlite_version)
    first = _provider(tmp_path)
    second = CashewMemoryProvider()
    try:
        first.initialize("first", hermes_home=str(tmp_path))
        assert first._embedding_identity_ready
        assert first._cache_writes_disabled is cache_disabled
        assert first._sleep_cron_job_id == "original"
        worker = first._embedding_supervisor
        process = worker._process
        assert process.poll() is None
        baseline = _graph_identity(first)
        marker = "crimson observatory"
        with closing(sqlite3.connect(first._db_path)) as conn:
            conn.execute(
                "INSERT INTO thought_nodes (id, content, node_type, domain, timestamp) "
                "VALUES ('keyword', ?, 'fact', 'test', '2026-01-01')",
                (marker,),
            )
            conn.commit()

        if failure == "identity":
            migrations = []

            def fail_migration(path, **_kwargs):
                migrations.append(Path(path))
                raise RuntimeError("synthetic migration failure")

            monkeypatch.setattr(
                "plugins.memory.cashew._vendor.scripts.migrate_embeddings.migrate_embeddings",
                fail_migration,
            )
            with closing(sqlite3.connect(first._db_path)) as conn:
                updated_identity = conn.execute(
                    "UPDATE hermes_provider_meta SET value = '1' WHERE key = 'embedding_dim'"
                )
                assert updated_identity.rowcount == 1
                conn.commit()
            second.initialize("second", hermes_home=str(tmp_path))
            assert migrations == [first._db_path]
        elif failure == "admission-error":

            def reject_admission(**_kwargs):
                raise OperationAdmissionError(
                    "synthetic non-contention admission error"
                )

            with monkeypatch.context() as patch:
                patch.setattr(
                    provider_module.storage, "admit_operation", reject_admission
                )
                second.initialize("second", hermes_home=str(tmp_path))
        else:
            admit = provider_module.storage.admit_operation

            def admit_without_wait(**kwargs):
                return admit(**{**kwargs, "deadline": 0.0})

            with (
                monkeypatch.context() as patch,
                try_maintenance_lock(first._db_path) as lock,
            ):
                patch.setattr(
                    provider_module.storage, "admit_operation", admit_without_wait
                )
                assert lock is not None
                second.initialize("second", hermes_home=str(tmp_path))

        health = second.health_status()
        assert health["reason_code"] == "identity_unresolved"
        assert not second._embedding_identity_ready
        assert marker in second.prefetch(marker)
        assert second._sleep_cron_job_id is None
        second.sync_turn("must not write", "must not write")
        assert second._sync_queue.empty()
        assert removed == ([] if failure == "contention" else ["original"])
        assert not created
        if failure == "contention":
            second.shutdown()
            second.initialize("retry", hermes_home=str(tmp_path))
            assert (
                second._embedding_identity_ready and _graph_identity(second) == baseline
            )
            assert first._sleep_cron_job_id == second._sleep_cron_job_id == "original"
            assert not removed and not created
            assert first._embedding_supervisor is worker
            assert worker._process is process and process.poll() is None
            assert _graph_identity(first) == baseline
    finally:
        second.shutdown()
        first.shutdown()


def test_schedule_change_updates_owned_job_and_refreshes_script(tmp_path, monkeypatch):
    job = _owned_job(tmp_path, "old", "every 12h")
    job["next_run_at"] = "2030-01-01T00:00:00+00:00"
    removed, created, updated, stores = _install_fake_cron(
        monkeypatch,
        [job],
    )
    script = tmp_path / "scripts" / "cashew-sleep-cycle.py"
    script.parent.mkdir()
    script.write_text("stale plugin code")
    provider = _provider(tmp_path, sleep_schedule="every 6h")

    provider._register_sleep_cron()

    assert removed == []
    assert created == []
    assert updated == [("old", {"schedule": "every 6h"})]
    assert provider._sleep_cron_job_id == "old"
    assert job["next_run_at"] == "2030-01-01T00:00:00+00:00"
    assert stores == [tmp_path]
    assert "_INSTALLATION_MARKER = {" in script.read_text()


def test_matching_job_is_adopted_without_reset(tmp_path, monkeypatch):
    removed, created, _updated, stores = _install_fake_cron(monkeypatch, [])
    provider = _provider(tmp_path)
    # First registration supplies the real generated marker. A fresh provider
    # can then adopt only the matching profile-tagged scheduler record.
    provider._register_sleep_cron()
    job = _owned_job(tmp_path, "current", "every 12h")
    sys.modules["cron.jobs"].list_jobs = lambda *, include_disabled=False: [job]
    created.clear()
    provider = _provider(tmp_path)

    provider._register_sleep_cron()

    assert removed == []
    assert created == []
    assert provider._sleep_cron_job_id == "current"
    assert stores == [tmp_path, tmp_path]


def test_concurrent_reconciliation_adopts_one_profile_job(tmp_path, monkeypatch):
    """The profile lock turns simultaneous initialize calls into one job."""
    jobs: list[dict] = []
    removed, created, _updated, _stores = _install_fake_cron(monkeypatch, jobs)

    def create_job(**kwargs):
        created.append(kwargs)
        job = {"id": f"job-{len(jobs)}", **kwargs}
        jobs.append(job)
        return job

    sys.modules["cron.jobs"].create_job = create_job
    first = _provider(tmp_path)
    second = _provider(tmp_path)
    import threading

    threads = [
        threading.Thread(target=provider._register_sleep_cron)
        for provider in (first, second)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=2)

    assert [job["id"] for job in jobs] == ["job-0"]
    assert removed == []
    assert len(created) == 1


def test_script_staging_uses_unique_cleanup_on_replace_failure(tmp_path, monkeypatch):
    """A failed refresh cannot leave the old script or a fixed shared stage."""
    destination = tmp_path / "scripts" / CRON_SCRIPT_NAME
    destination.parent.mkdir()
    destination.write_text("old")

    def fail_replace(_source, _target):
        raise OSError("synthetic replace failure")

    monkeypatch.setattr("plugins.memory.cashew.cron_reconcile.os.replace", fail_replace)
    with pytest.raises(OSError, match="synthetic replace failure"):
        stage_script(destination, "new")

    assert destination.read_text() == "old"
    assert list(destination.parent.glob(f".{CRON_SCRIPT_NAME}.*.tmp")) == []


def test_reconciliation_uses_real_profile_cron_store(tmp_path):
    """The real Hermes API scopes, adopts, and updates even paused owned jobs."""
    cron_jobs = pytest.importorskip("cron.jobs")
    provider = _provider(tmp_path)
    other_home = tmp_path / "other-profile"

    try:
        provider._register_sleep_cron()
        job_id = provider._sleep_cron_job_id
        with cron_jobs.use_cron_store(tmp_path):
            cron_jobs.update_job(job_id, {"enabled": False})

        # Hermes omits disabled records unless callers ask for them.  Reconcile
        # must retain this owned paused job rather than create a duplicate.
        provider._config = replace(provider._config, sleep_schedule="every 6h")
        provider._register_sleep_cron()
        with cron_jobs.use_cron_store(tmp_path):
            owned = [
                job
                for job in cron_jobs.list_jobs(include_disabled=True)
                if job.get("id") == provider._sleep_cron_job_id
            ]
        with cron_jobs.use_cron_store(other_home):
            other_jobs = cron_jobs.list_jobs()

        assert len(owned) == 1
        assert provider._sleep_cron_job_id == job_id
        assert owned[0]["schedule"] == cron_jobs.parse_schedule("every 6h")
        assert owned[0]["enabled"] is False
        assert other_jobs == []
    finally:
        if provider._sleep_cron_job_id:
            with cron_jobs.use_cron_store(tmp_path):
                cron_jobs.remove_job(provider._sleep_cron_job_id)


def test_tampered_cron_template_does_not_install_script_or_job(
    tmp_path, monkeypatch, caplog
):
    _removed, created, _updated, _stores = _install_fake_cron(monkeypatch, [])
    provider = _provider(tmp_path)
    template = Path(provider_module.__file__).parent / "sleep_cron_script.py"
    original_read_text = Path.read_text

    def read_tampered_template(path, *args, **kwargs):
        if path == template:
            return "# marker removed by a damaged installation\n"
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_tampered_template)

    acquire_provider_scrub_filters()
    try:
        provider._register_sleep_cron()
    finally:
        release_provider_scrub_filters()

    assert created == []
    assert provider._sleep_cron_job_id is None
    assert not (tmp_path / "scripts" / "cashew-sleep-cycle.py").exists()
    assert "sleep: failed to register cron job" in caplog.text
    assert "error=RuntimeError" in caplog.text
    assert "cron script template is invalid" not in caplog.text


@pytest.mark.parametrize("mismatch", [False, True])
def test_reconcile_existing_sleep_cron_upgrades_inactive_profile_without_touching_others(
    tmp_path, monkeypatch, mismatch
):
    """Supported upgrade path refreshes owned script/job even when Cashew is inactive."""
    from plugins.memory.cashew.cron_reconcile import main as reconcile_cli_main
    from plugins.memory.cashew.cron_reconcile import reconcile_existing_sleep_cron

    profile_a = tmp_path / "profile-a"
    profile_b = tmp_path / "profile-b"
    profile_a.mkdir()
    profile_b.mkdir()
    (profile_a / "config.yaml").write_text(
        "memory:\n  provider: ''\n", encoding="utf-8"
    )

    # Register an initial job & script in profile_a with custom sleep_max_nodes
    jobs_a = [
        _owned_job(profile_a, "owned-1", "every 6h"),
        _owned_job(profile_a, "owned-dup", "every 6h"),
    ]
    unrelated_a = {"id": "user-job", "name": "user-daily", "schedule": "every 24h"}
    other_profile_job = _owned_job(profile_b, "other-owned", "every 12h")
    jobs_a.append(unrelated_a)
    jobs_by_home = {profile_a: jobs_a, profile_b: [other_profile_job]}

    removed_calls: list[tuple[Path, str]] = []
    active_store: list[Path] = []
    package = types.ModuleType("cron")
    package.__path__ = []
    module = types.ModuleType("cron.jobs")

    @contextmanager
    def use_cron_store(home):
        active_store.append(Path(home))
        try:
            yield
        finally:
            active_store.pop()

    def list_jobs(*, include_disabled: bool = False):
        del include_disabled
        return list(jobs_by_home.get(active_store[-1], []))

    def remove_job(job_id: str):
        home = active_store[-1]
        removed_calls.append((home, job_id))
        jobs_by_home[home] = [j for j in jobs_by_home[home] if j.get("id") != job_id]

    module.use_cron_store = use_cron_store
    module.list_jobs = list_jobs
    module.remove_job = remove_job
    module.parse_schedule = lambda schedule: schedule
    module.update_job = lambda *_args: None
    module.create_job = lambda **_kwargs: (_ for _ in ()).throw(
        AssertionError("reconcile_existing_sleep_cron must not create new jobs")
    )
    monkeypatch.setitem(sys.modules, "cron", package)
    monkeypatch.setitem(sys.modules, "cron.jobs", module)

    provider_a = _provider(profile_a, sleep_max_nodes=42, sleep_schedule="every 6h")
    # Write a pre-upgrade script carrying the valid v2 marker (snapshot sleep_max_nodes=42)
    from plugins.memory.cashew.cron_reconcile import installation_marker, render_script

    impl = Path(provider_module.__file__).parent.resolve()
    marker = installation_marker(profile_a, impl, provider_a._config)
    template = (impl / "sleep_cron_script.py").read_text(encoding="utf-8")
    legacy_template = template.replace(
        "        if not config_module.is_memory_provider_active(\n"
        "            hermes_home, **activation_options\n"
        "        ):\n"
        "            print(json.dumps({}))\n"
        "            return\n",
        "",
    ).replace(
        "                if not config_module.is_memory_provider_active(\n"
        "                    hermes_home, **activation_options\n"
        "                ):\n"
        '                    raise _CronAdmissionError("Cashew memory provider is inactive")\n',
        "",
    )
    script_a = profile_a / "scripts" / CRON_SCRIPT_NAME
    script_a.parent.mkdir(parents=True)
    if mismatch:
        marker["config"]["sleep_max_nodes"] = 43
    script_a.write_text(render_script(legacy_template, marker), encoding="utf-8")
    assert "is_memory_provider_active" not in script_a.read_text(encoding="utf-8")

    if mismatch:
        original = script_a.read_bytes()
        result = reconcile_existing_sleep_cron(profile_a, implementation=impl)
        assert result["status"] == "failed"
        assert result["reason"] == "snapshot_identity_mismatch"
        assert script_a.read_bytes() == original
        assert removed_calls == []
        assert reconcile_cli_main(["--hermes-home", str(profile_a)]) == 1
        return

    result = reconcile_existing_sleep_cron(profile_a, implementation=impl)

    assert result == {
        "status": "reconciled",
        "job_id": "owned-1",
        "script_updated": True,
        "jobs_removed": 1,
    }
    refreshed = script_a.read_text(encoding="utf-8")
    assert "is_memory_provider_active" in refreshed
    assert "'sleep_max_nodes': 42" in refreshed
    assert removed_calls == [(profile_a, "owned-dup")]
    assert [j["id"] for j in jobs_by_home[profile_a]] == ["owned-1", "user-job"]
    assert [j["id"] for j in jobs_by_home[profile_b]] == ["other-owned"]

    # Second run is idempotent and CLI entrypoint reports script_updated=False.
    assert reconcile_cli_main(["--hermes-home", str(profile_a)]) == 0


def test_reconcile_existing_sleep_cron_noop_when_no_owned_job(tmp_path, monkeypatch):
    from plugins.memory.cashew.cron_reconcile import main as reconcile_cli_main
    from plugins.memory.cashew.cron_reconcile import reconcile_existing_sleep_cron

    unrelated = {"id": "user-only", "name": "backup", "schedule": "every 24h"}
    _install_fake_cron(monkeypatch, [unrelated])
    result = reconcile_existing_sleep_cron(tmp_path)

    assert result == {
        "status": "noop",
        "reason": "no_owned_job",
        "job_id": None,
        "script_updated": False,
        "jobs_removed": 0,
    }
    assert not (tmp_path / "scripts" / CRON_SCRIPT_NAME).exists()
    monkeypatch.delenv("HERMES_HOME", raising=False)
    assert reconcile_cli_main([]) == 2
