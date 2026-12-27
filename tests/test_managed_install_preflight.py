"""Verify that the mandatory Hermes replacement flag cannot skip scan admission."""

from __future__ import annotations

import importlib
import json
import shutil
import sqlite3
import subprocess
import sys
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
import sqlite_vec

REVISION = "a" * 40
CAUTION = "Security scan blocked plugin install: Requires confirmation (caution verdict, 1 findings)"
DANGEROUS = (
    "Security scan blocked plugin install: Blocked (dangerous verdict, unsafe fixture)"
)


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "integration")
    )
    return importlib.import_module("run_managed_host")


def test_parse_runtime_origins_from_merged_child_output(tmp_path: Path, runner) -> None:
    paths = [tmp_path / relative for _, relative in runner.PM_HOST_MODULES]
    for path in paths:
        path.parent.mkdir(exist_ok=True, parents=True)
        path.touch()
    record = "MANAGED_HERMES_ORIGINS " + json.dumps([str(path) for path in paths])
    output = f"dependency warning on stderr\n{record}\nadditional runtime output"
    assert runner.parse_runtime_origins(output) == [path.resolve() for path in paths]


@pytest.mark.parametrize(
    "output",
    [
        "dependency warning on stderr\n[]",
        "MANAGED_HERMES_ORIGINS [\nMANAGED_HERMES_ORIGINS []",
        "MANAGED_HERMES_ORIGINS [",
        "MANAGED_HERMES_ORIGINS [null, 1, {}]",
        'MANAGED_HERMES_ORIGINS ["relative.py", "/a.py", "/b.py"]',
    ],
)
def test_runtime_origins_reject_incomplete_or_ambiguous_evidence(
    output: str, runner
) -> None:
    with pytest.raises(RuntimeError, match="managed Hermes origin record"):
        runner.parse_runtime_origins(output)


def test_probe_executes_only_with_the_committed_workspace(
    tmp_path: Path, runner, monkeypatch: pytest.MonkeyPatch
) -> None:
    tmp_path = tmp_path.resolve()
    generations = tmp_path / "profile/installs/install-key/environments"
    generation = generations / "generation"
    venv = generation / "venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)],
        timeout=30,
        check=True,
    )
    python = venv / "bin/python"
    purelib = Path(
        subprocess.check_output(
            [
                str(python),
                "-c",
                "import sysconfig; print(sysconfig.get_path('purelib'))",
            ],
            timeout=30,
            text=True,
        ).strip()
    )
    workspace, overlay = generation / "workspace", tmp_path / "bootstrap"
    for root, tag in ((workspace, "committed"), (overlay, "overlay")):
        for _, relative in runner.PM_HOST_MODULES:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"TAG = {tag!r}\n")
    pm = overlay / "pm"
    pm.mkdir()
    (pm / "environments.py").write_text(
        "from pathlib import Path\n"
        f"def committed_venv(host): return Path({str(venv)!r})\n"
        f"def install_state_dir(host): return Path({str(generations.parent)!r})\n"
        "def venv_python(venv): return venv / 'bin/python'\n"
    )
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import os, sys\n"
        "import agent.memory_manager as manager\n"
        "assert sys.flags.isolated and 'PYTHONPATH' not in os.environ\n"
        "print(manager.TAG)\n"
    )
    profile = runner.ManagedProfile(
        tmp_path,
        tmp_path / "profile",
        overlay,
        tmp_path / "fixtures",
        tmp_path / "cashew.git",
        frozenset(),
    )
    script_path = purelib / "planned-workspace.pth"
    script_path.write_text(str(workspace) + "\n")
    assert profile.run_managed(probe).splitlines()[-1] == "committed"
    provider = profile.code / "plugins/memory/cashew"
    provider.mkdir(parents=True)
    (provider / "__init__.py").write_text("class Provider: pass\n")
    reconciler = provider / "cron_reconcile.py"
    reconciler.write_text(
        "CRON_SCRIPT_NAME = 'cashew-sleep-cycle.py'\n"
        "def is_private_script_path(script): return not script.is_symlink()\n"
        "def reconcile_existing_sleep_cron(home): return {'home': str(home)}\n"
    )
    (profile.home / "scripts").mkdir()
    script = profile.home / "scripts" / runner.SLEEP_SCRIPT
    script.write_bytes(b"prior script")
    (workspace / "plugins/memory/__init__.py").write_text(
        "import os, sys\n"
        "from pathlib import Path\n"
        "def load_memory_provider(name, *, register_skills):\n"
        "    assert sys.flags.isolated and 'PYTHONPATH' not in os.environ\n"
        "    assert name == 'cashew' and not register_skills\n"
        "    sys.path.append(str(Path(os.environ['HERMES_HOME']) / 'plugins/cashew/plugins/memory'))\n"
        "    from cashew import Provider\n"
        "    return Provider()\n"
    )
    staged = tmp_path / "migration-probe"
    (staged / "plugins/memory").mkdir(parents=True)
    (staged / "plugins/__init__.py").touch()
    for name in ("storage_migration_scenarios.py", "hermes_host.py"):
        shutil.copy2(runner.HERE / name, staged / name)
    (staged / "sqlite_vec.py").touch()
    child = staged / "retry.py"
    child.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "from plugins.memory import load_memory_provider\n"
        "assert sys.flags.isolated and sys.dont_write_bytecode\n"
        "expected = Path(sys.prefix).resolve().parent / 'workspace/plugins/memory/__init__.py'\n"
        "assert Path(load_memory_provider.__globals__['__file__']) == expected\n"
        "assert sys.argv[1:] == ['--phase', 'verify', '--profile', 'home', "
        "'--retry-profile', 'interrupted']\n"
        "print('retry used committed workspace')\n"
    )
    parent = staged / "parent.py"
    parent.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "from storage_migration_scenarios import _retry_migration\n"
        "if sys.argv[1:] == ['wrong-origin']:\n"
        f"    Path({str(script_path)!r}).write_text({(str(overlay) + chr(10))!r})\n"
        "_retry_migration(Path(__file__).with_name('retry.py'), "
        "Path('home'), Path('interrupted'))\n"
    )
    bare = subprocess.run(
        [str(python), str(child)],
        env={},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert bare.returncode != 0
    assert (
        "cannot import name 'load_memory_provider' from 'plugins.memory'" in bare.stderr
    )
    assert (
        profile.run_managed(parent).splitlines()[-1] == "retry used committed workspace"
    )
    with pytest.raises(subprocess.CalledProcessError) as wrong_origin:
        profile.run_managed(parent, "wrong-origin")
    assert "unexpected PM origin" in wrong_origin.value.output
    assert "retry used committed workspace" not in wrong_origin.value.output
    script_path.write_text(str(workspace) + "\n")

    cron_probe = runner.HERE / "managed_cron.py"
    profile.run_managed(cron_probe, "check")
    output = profile.run_managed(cron_probe, "reconcile")
    assert json.loads(output.splitlines()[-1]) == {"home": str(profile.home)}
    jobs = profile.home / "cron/jobs.json"
    jobs.parent.mkdir()
    jobs.write_bytes(b'{"jobs":[]}')
    contract = reconciler.read_text()
    for entrypoint in ("is_private_script_path", "reconcile_existing_sleep_cron"):
        reconciler.write_text(contract.replace(f"def {entrypoint}(", "def missing("))
        with monkeypatch.context() as patch:
            patch.setattr(profile, "require_clean_checkout", lambda: None)
            patch.setattr(
                profile, "cli", lambda *_: pytest.fail("stock cron edit was called")
            )
            patch.setattr(
                runner,
                "cron_snapshot",
                lambda *_: pytest.fail("stock cron read can normalize jobs"),
            )
            with pytest.raises(subprocess.CalledProcessError) as error:
                runner.transition_seeded_cron(profile, {"id": "known"})
        assert "lacks the guarded cron transition contract" in error.value.output
        assert jobs.read_bytes() == b'{"jobs":[]}'
        assert script.read_bytes() == b"prior script"
    other_workspace = generations / "other/workspace"
    other_workspace.parent.mkdir()
    workspace.rename(other_workspace)
    workspace.symlink_to(other_workspace, target_is_directory=True)
    with pytest.raises(RuntimeError, match="sibling workspace"):
        profile.run_managed(probe)
    workspace.unlink()
    other_workspace.rename(workspace)
    script_path.write_text(str(overlay) + "\n")
    with pytest.raises(
        subprocess.CalledProcessError, match="returned non-zero"
    ) as error:
        profile.run_managed(cron_probe, "check")
    assert "unexpected PM origin" in error.value.output


@pytest.mark.parametrize(
    "name",
    [
        "profiles/other/config.yaml",
        "_external/example/config",
        "../other/config",
        ".env",
        "auth.json",
    ],
)
def test_recovery_backup_refuses_files_outside_synthetic_root(
    tmp_path: Path, runner, name: str
) -> None:
    archive = tmp_path / "profile.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("config.yaml", "{}")
        zf.writestr(name, "{}")

    with pytest.raises(
        RuntimeError, match="unsafe path|outside the profile|credential"
    ):
        runner.verify_recovery_backup(archive, None)


def make_custom_graph(path: Path, model: str, *, vec: bytes = bytes(16)) -> None:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.executescript(
            "CREATE TABLE thought_nodes(id TEXT, content TEXT);"
            "CREATE TABLE derivation_edges(parent_id TEXT, child_id TEXT);"
            "CREATE TABLE embeddings(node_id TEXT, vector BLOB, model TEXT);"
            "CREATE VIRTUAL TABLE vec_embeddings USING vec0(node_id TEXT PRIMARY KEY, embedding float[4]);"
            "CREATE TABLE hermes_provider_meta(key TEXT, value TEXT);"
            "INSERT INTO thought_nodes VALUES ('alpha', 'amber'), ('beta', 'violet');"
            "INSERT INTO derivation_edges VALUES ('alpha', 'beta');"
        )
        conn.execute(
            "INSERT INTO embeddings VALUES ('alpha', zeroblob(16), ?)", (model,)
        )
        conn.execute("INSERT INTO vec_embeddings VALUES ('alpha', ?)", (vec,))
        conn.execute(
            "INSERT INTO hermes_provider_meta VALUES ('embedding_model', ?)", (model,)
        )


@pytest.mark.parametrize(
    "contents", ["correct", "default-only", "different-model", "different-vec"]
)
def test_archive_must_contain_the_exact_custom_migration_graph(
    tmp_path: Path, runner, contents: str
) -> None:
    from managed_recovery_graph import graph_fingerprint

    tmp_path = tmp_path.resolve()
    seed, wrong = (tmp_path / name for name in ("prior.db", "wrong.db"))
    make_custom_graph(seed, "prior-model")
    make_custom_graph(
        wrong,
        "different-model" if contents == "different-model" else "prior-model",
        vec=b"\x01" + bytes(15),
    )
    archive = tmp_path / "before-upgrade.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.write(seed, "cashew/brain.db")
        if contents != "default-only":
            zf.write(seed if contents == "correct" else wrong, runner.CUSTOM_GRAPH)
    identity = graph_fingerprint(seed)
    if contents == "correct":
        runner.verify_recovery_backup(archive, None, (identity, graph_fingerprint))
        runner.require_graph_identity(seed, identity, graph_fingerprint)
    else:
        with pytest.raises(
            RuntimeError, match="missing the custom migration graph|does not match"
        ):
            runner.verify_recovery_backup(archive, None, (identity, graph_fingerprint))
        with pytest.raises(RuntimeError, match="missing or non-private|does not match"):
            runner.require_graph_identity(
                tmp_path / "unrestored.db" if contents == "default-only" else wrong,
                identity,
                graph_fingerprint,
            )


def test_noop_stock_import_cannot_leave_the_custom_graph_in_place(
    tmp_path: Path, runner, monkeypatch: pytest.MonkeyPatch
) -> None:
    from managed_recovery_graph import graph_fingerprint

    tmp_path = tmp_path.resolve()
    home = tmp_path / "profile"
    graph = home / runner.CUSTOM_GRAPH
    graph.parent.mkdir(parents=True)
    make_custom_graph(graph, "prior-model")
    identity = graph_fingerprint(graph)
    backup = tmp_path / "backup.zip"
    with zipfile.ZipFile(backup, "w") as archive:
        archive.write(graph, runner.CUSTOM_GRAPH)
    config = b"{}"
    (home / "cashew.json").write_bytes(config)
    profile = runner.ManagedProfile(
        tmp_path,
        home,
        tmp_path / "host",
        tmp_path / "fixture",
        tmp_path / "cashew.git",
        frozenset(),
    )
    for method in (
        "publish_remote",
        "install",
        "verify_install",
        "require_clean_checkout",
    ):
        monkeypatch.setattr(profile, method, lambda *_args, **_kwargs: None)
    monkeypatch.setattr(profile, "migration_graph_fingerprint", graph_fingerprint)

    def no_op_import(*args: str) -> str:
        if args[0] == "import":
            assert not graph.exists()
            return "leaving the gateway service alone"
        return ""

    monkeypatch.setattr(profile, "cli", no_op_import)
    monkeypatch.setattr(
        profile,
        "migration",
        lambda *_args: pytest.fail("restore probe ran without graph"),
    )
    with pytest.raises(RuntimeError, match="missing.*custom migration graph"):
        runner.restore_prior(
            profile,
            tmp_path,
            runner.PREVIOUS,
            backup,
            runner.file_sha256(backup),
            config,
            tmp_path / "probe.py",
            identity,
        )
    assert (
        graph_fingerprint(tmp_path / "custom-storage-before-import" / graph.name)
        == identity
    )


@pytest.mark.parametrize(
    "alias", ["profile", "directory", "db-symlink", "db-hardlink", "wal-symlink"]
)
def test_custom_graph_aliases_are_rejected_before_seed_copy_or_restore(
    tmp_path: Path,
    runner,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    alias: str,
) -> None:
    tmp_path = tmp_path.resolve()
    home = tmp_path / "profile"
    live = home / runner.CUSTOM_GRAPH
    sibling = tmp_path / "sibling" / runner.CUSTOM_GRAPH
    sibling.parent.mkdir(parents=True)
    make_custom_graph(sibling, "prior-model")
    original = sibling.read_bytes()
    if alias == "profile":
        home.symlink_to(tmp_path / "sibling", target_is_directory=True)
    elif alias == "directory":
        live.parent.parent.mkdir(parents=True)
        live.parent.symlink_to(sibling.parent, target_is_directory=True)
    else:
        live.parent.mkdir(parents=True)
        if alias == "db-symlink":
            live.symlink_to(sibling)
        elif alias == "db-hardlink":
            live.hardlink_to(sibling)
        else:
            live.write_bytes(original)
            live.with_name(live.name + "-wal").symlink_to(sibling)
    profile = runner.ManagedProfile(
        tmp_path,
        home,
        tmp_path / "host",
        tmp_path / "fixture",
        tmp_path / "cashew.git",
        frozenset(),
    )
    monkeypatch.setattr(
        profile,
        "publish_remote",
        lambda *_args: pytest.fail("attempted install with alias"),
    )
    with pytest.raises(RuntimeError, match="non-private custom migration graph"):
        runner.private_custom_graph(home, required=False)
    with pytest.raises(RuntimeError, match="non-private custom migration graph"):
        runner.verify_migration_copy(profile, tmp_path / "fixture.py")
    with pytest.raises(RuntimeError, match="non-private custom migration graph"):
        runner.restore_prior(
            profile,
            tmp_path,
            runner.PREVIOUS,
            tmp_path / "backup.zip",
            "digest",
            b"{}",
            tmp_path / "fixture.py",
            "prior-fingerprint",
        )
    assert not (tmp_path / "migration-copy").exists()
    assert not (tmp_path / "custom-storage-before-import").exists()
    assert sibling.read_bytes() == original
    assert "MANAGED_STORAGE_RECEIPT" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("outcome", "approved", "dirty", "replaces"),
    [
        (None, False, False, True),
        (CAUTION, False, False, False),
        (CAUTION, True, False, True),
        (DANGEROUS, True, False, False),
        ("Network error", True, False, False),
        (None, True, True, False),
    ],
)
def test_pinned_replacement_requires_preflight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner,
    outcome: str | None,
    approved: bool,
    dirty: bool,
    replaces: bool,
) -> None:
    profile = runner.ManagedProfile(
        tmp_path,
        tmp_path / "profile",
        tmp_path / "host",
        tmp_path / "model-fixture",
        tmp_path / "cashew.git",
        frozenset({REVISION} if approved else ()),
    )
    commands = []

    def cli(self, *args):
        commands.append((self.home, args))
        if "--no-deps" in args and outcome:
            raise subprocess.CalledProcessError(1, args, output=outcome)

    monkeypatch.setattr(runner.ManagedProfile, "cli", cli)
    monkeypatch.setattr(
        runner.ManagedProfile, "verify_install", lambda *_a, **_kw: None
    )
    monkeypatch.setattr(
        profile, "run", lambda *_a: "?? locally-added.py" if dirty else ""
    )

    if replaces:
        profile.install(REVISION, pinned=True, replace=True)
    else:
        with pytest.raises(RuntimeError if dirty else subprocess.CalledProcessError):
            profile.install(REVISION, pinned=True, replace=True)

    if dirty:
        assert commands == []
        return
    scan_home, scan_args = commands[0]
    assert scan_home != profile.home and scan_home.is_relative_to(tmp_path)
    assert scan_args[-4:] == ("--ref", REVISION, "--no-deps", "--no-enable")
    assert "--force" not in scan_args
    if replaces:
        assert commands[1][0] == profile.home
        assert commands[1][1][-3:] == ("--ref", REVISION, "--force")
    else:
        assert len(commands) == 1


@pytest.fixture
def workflow_records(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner):
    from managed_evidence import (
        operation_bindings,
        verifier,
        workflow_identity,
        write_json,
    )

    for key, value in {
        "GITHUB_REPOSITORY": "magnus919/hermes-cashew",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_SHA": REVISION,
        "GITHUB_RUN_ID": "601",
        "GITHUB_RUN_ATTEMPT": "2",
    }.items():
        monkeypatch.setenv(key, value)
    policy = verifier()
    identity = workflow_identity(REVISION, policy)
    findings = {
        "pattern_id": "fixture",
        "severity": "LOW",
        "category": "fixture",
        "file": "README.md",
        "line": 3,
        "match": "example",
        "description": "example finding",
    }
    scans = {
        sha: {"classification": "PASS", "findings": [findings]}
        for sha in (REVISION, runner.TRACKING_BASE, runner.PREVIOUS)
    }
    records = [
        {
            **binding,
            "hermes_sha": identity["hermes_revision"],
            "approval": None,
        }
        for binding in operation_bindings(scans, identity, policy)
    ]
    path = tmp_path / "approvals.json"
    return policy, identity, scans, records, path, write_json


@pytest.mark.parametrize("handoff", ["scan", "approvals", "runtime"])
def test_reused_job_artifact_from_prior_attempt_is_rejected(
    tmp_path: Path, runner, workflow_records, handoff: str
) -> None:
    from managed_evidence import read_handoff, validate_runtime

    policy, identity, scans, records, path, write_json = workflow_records
    stale = {**identity, "run_attempt": "1"}
    with pytest.raises(ValueError, match="not from this exact run attempt"):
        if handoff == "scan":
            write_json(path, {"identity": stale, "scans": scans})
            read_handoff(path, identity, "scans", policy)
        elif handoff == "approvals":
            write_json(path, {"identity": stale, "operations": records})
            runner.ManagedAdmission(path, identity, policy)
        else:
            write_json(
                tmp_path / "runtime-admission.json",
                {"identity": stale, "operations": records},
            )
            validate_runtime(tmp_path, identity, records, policy)


def test_release_evidence_requires_all_six_fresh_stock_scans(
    tmp_path: Path, runner, workflow_records
) -> None:
    policy, identity, scans, records, path, write_json = workflow_records
    write_json(path, {"identity": identity, "operations": records})
    admission = runner.ManagedAdmission(path, identity, policy)
    out = tmp_path / "runtime-admission.json"
    with pytest.raises(RuntimeError, match="incomplete"):
        admission.write(out)
    assert not out.exists()
    with pytest.raises(RuntimeError, match="differs"):
        admission.verify(
            "fresh-candidate", REVISION, {"classification": "PASS", "findings": []}
        )
    with pytest.raises(RuntimeError, match="differs"):
        admission.verify("pinned-seed", runner.PREVIOUS, scans[runner.PREVIOUS])
    for record in records:
        admission.verify(record["operation"], record["sha"], scans[record["sha"]])
    admission.write(out)
    assert json.loads(out.read_bytes()) == {"identity": identity, "operations": records}


def test_caution_expiry_blocks_execution_without_admission(
    runner, workflow_records
) -> None:
    policy, identity, scans, records, path, write_json = workflow_records
    scans[REVISION]["classification"] = "CAUTION"
    records[0]["classification"] = "CAUTION"
    records[0]["approval"] = {"expires": "2020-01-01T00:00:00Z"}
    write_json(path, {"identity": identity, "operations": records})
    admission = runner.ManagedAdmission(path, identity, policy)
    with pytest.raises(RuntimeError, match="expired"):
        admission.verify("fresh-candidate", REVISION, scans[REVISION])
    assert not admission.operations


def test_rejected_approval_does_not_run_even_unforced_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner, workflow_records
) -> None:
    policy, identity, _, records, path, write_json = workflow_records
    write_json(path, {"identity": identity, "operations": records})
    profile = runner.ManagedProfile(
        tmp_path,
        tmp_path / "profile",
        tmp_path / "host",
        tmp_path / "fixture",
        tmp_path / "cashew.git",
        frozenset(),
        runner.ManagedAdmission(path, identity, policy),
    )
    monkeypatch.setattr(
        profile,
        "scan_exact_tree",
        lambda _sha: {"classification": "PASS", "findings": []},
    )
    monkeypatch.setattr(
        profile,
        "scan_preflight",
        lambda *_args, **_kwargs: pytest.fail("preflight was not authorized"),
    )
    with pytest.raises(RuntimeError, match="fresh stock scan differs"):
        profile.authorize("fresh-candidate", REVISION)
