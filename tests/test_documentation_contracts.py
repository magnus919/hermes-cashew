"""Regression checks for release and contributor documentation contracts."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from plugins.memory.cashew.config import DEFAULTS, get_config_schema

ROOT = Path(__file__).resolve().parents[1]
PROMOTION_CHECK = (
    "(github.ref != 'refs/tags/v0.11.0' || needs.build.outputs.promotion != '')"
)


def test_release_workflow_syncs_both_manifests_from_pyproject() -> None:
    release = (ROOT / ".github/workflows/release.yml").read_text()
    assert re.search(r"VERSION=.*\^version = .*pyproject\.toml", release, re.MULTILINE)
    assert "for f in plugin.yaml plugins/memory/cashew/plugin.yaml" in release
    assert 'sed -i "s/^version: .*/version: ${VERSION}/" "$f"' in release


def test_release_workflow_blocks_direct_dependencies_before_tests() -> None:
    release_path = ROOT / ".github/workflows/release.yml"
    release_text = release_path.read_text()
    workflow = yaml.safe_load(release_text)
    jobs = workflow["jobs"]

    assert "direct URL dependencies are not accepted by PyPI" in release_text
    assert "release-policy" in jobs
    assert jobs["test"]["needs"] == "release-policy"
    assert jobs["build"]["needs"] == "test"


def test_release_publishes_only_verified_artifacts_from_a_stable_tag_push() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    jobs = workflow["jobs"]
    assert workflow["permissions"] == {"contents": "read"}
    reads = {"actions": "read", "contents": "read", "issues": "read"}
    assert jobs["build"]["permissions"] == reads
    assert jobs["publish-pypi"]["permissions"] == {**reads, "id-token": "write"}
    assert jobs["github-release"]["permissions"] == {**reads, "contents": "write"}
    dependencies = {
        "build",
        "verify-dist",
        "verify-wheel-host",
        "verify-managed",
    }
    assert set(jobs["publish-pypi"]["needs"]) == dependencies
    assert set(jobs["github-release"]["needs"]) == dependencies | {"publish-pypi"}
    assert jobs["verify-dist"]["needs"] == "build"
    assert jobs["verify-wheel-host"]["needs"] == "build"
    assert jobs["verify-managed"]["permissions"] == reads
    assert set(jobs["verify-managed"]["needs"]) == dependencies - {"verify-managed"}

    def fresh(job, output="verified-attempt"):
        return f"needs.{job}.outputs.{output} == format('{{0}}', github.run_attempt)"

    stage_checks = [
        fresh("build", "built-attempt"),
        fresh("verify-dist"),
        fresh("verify-wheel-host"),
    ]
    publisher_checks = [
        "github.event_name == 'push'",
        "github.ref_type == 'tag'",
        "needs.build.outputs.stable-tag-push == 'true'",
        PROMOTION_CHECK,
        *stage_checks,
        fresh("verify-managed"),
    ]
    assert (
        jobs["verify-dist"]["if"] == jobs["verify-wheel-host"]["if"] == stage_checks[0]
    )
    assert jobs["verify-managed"]["if"].split(" && ") == stage_checks
    assert jobs["publish-pypi"]["if"].split(" && ") == publisher_checks
    assert jobs["github-release"]["if"].split(" && ") == [
        *publisher_checks,
        fresh("publish-pypi", "published-attempt"),
    ]
    for name, output in (
        ("build", "built-attempt"),
        ("verify-dist", "verified-attempt"),
        ("verify-wheel-host", "verified-attempt"),
        ("publish-pypi", "published-attempt"),
    ):
        assert jobs[name]["outputs"][output] == "${{ steps.record.outputs.attempt }}"
        record = jobs[name]["steps"][-1]
        assert record["id"] == "record"
        assert (
            record["run"]
            == 'printf \'attempt=%s\\n\' "$GITHUB_RUN_ATTEMPT" >> "$GITHUB_OUTPUT"'
        )
        assert "if" not in record
    for name in ("publish-pypi", "github-release"):
        steps = jobs[name]["steps"]
        assert steps[0]["with"] == {
            "ref": "${{ github.sha }}",
            "path": "release-gate",
            "persist-credentials": False,
        }
    pypi = jobs["publish-pypi"]["steps"]
    assert pypi[-3]["run"] == (
        "timeout 220s python3 -E -B "
        "release-gate/scripts/verify-release-publication.py --prepare-pypi --dist dist/"
    )
    assert (
        pypi[-3]["env"]["EXPECTED_MANAGED_VERDICT"]
        == "${{ needs.verify-managed.outputs.verdict }}"
    )
    assert pypi[-2]["uses"].startswith("pypa/gh-action-pypi-publish@")
    assert "if" not in pypi[-3] and "if" not in pypi[-2]
    assert jobs["verify-managed"]["outputs"] == {
        "verified-attempt": "${{ steps.verify.outputs.release-attempt }}",
        "verdict": "${{ steps.verify.outputs.managed-verdict }}",
    }
    assert (
        jobs["build"]["outputs"]["dist-id"] == "${{ steps.upload.outputs.artifact-id }}"
    )
    assert jobs["build"]["outputs"]["stable-tag-push"] == (
        "${{ steps.publication.outputs.stable-tag-push }}"
    )
    for name in ("verify-dist", "verify-wheel-host", "publish-pypi", "github-release"):
        download = next(
            step
            for step in jobs[name]["steps"]
            if step.get("uses", "").startswith("actions/download-artifact@")
        )
        assert download["with"] == {
            "artifact-ids": "${{ needs.build.outputs.dist-id }}",
            "path": "dist/",
        }


def test_github_release_checks_public_pypi_then_attaches_exact_dist() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    steps = workflow["jobs"]["github-release"]["steps"]
    stage, publish, postcheck = steps[-3:]
    assert stage["id"] == "draft"
    assert stage["env"]["DIST_ID"] == "${{ needs.build.outputs.dist-id }}"
    command = (
        "python3 -E -B release-gate/scripts/verify-release-publication.py --dist dist/"
    )
    assert stage["run"].splitlines()[-1] == f"timeout 300s {command} --stage-draft"
    assert publish["run"] == f'timeout 240s {command} --publish-draft "$RELEASE_ID"'
    assert postcheck["run"] == (
        f'timeout 120s {command} --include-github --release-id "$RELEASE_ID"'
    )
    for step in (stage, publish):
        assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
        assert step["env"]["DIST_ID"] == "${{ needs.build.outputs.dist-id }}"
        assert (
            step["env"]["EXPECTED_PROMOTION"] == "${{ needs.build.outputs.promotion }}"
        )
        assert (
            step["env"]["EXPECTED_MANAGED_VERDICT"]
            == "${{ needs.verify-managed.outputs.verdict }}"
        )
    assert postcheck["env"] == {"RELEASE_ID": "${{ steps.draft.outputs.release-id }}"}
    assert publish["env"]["RELEASE_ID"] == postcheck["env"]["RELEASE_ID"]
    assert all("if" not in step for step in (stage, publish, postcheck))
    assert "env" not in workflow


@pytest.mark.parametrize("stale", ["", "1"])
@pytest.mark.parametrize(
    "producer,output",
    [
        ("build", "built-attempt"),
        ("verify-dist", "verified-attempt"),
        ("verify-wheel-host", "verified-attempt"),
        ("verify-managed", "verified-attempt"),
        ("publish-pypi", "published-attempt"),
    ],
)
def test_partial_rerun_blocks_each_publication_job(producer, output, stale) -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    context = {
        "github.event_name": "push",
        "github.ref_type": "tag",
        "github.ref": "refs/tags/v0.11.0",
        "needs.build.outputs.stable-tag-push": "true",
        "needs.build.outputs.promotion": "approved",
        **{
            f"needs.{name}.outputs.{key}": "2"
            for name, keys in (
                ("build", ["built-attempt"]),
                ("verify-dist", ["verified-attempt"]),
                ("verify-wheel-host", ["verified-attempt"]),
                ("verify-managed", ["verified-attempt"]),
                ("publish-pypi", ["published-attempt"]),
            )
            for key in keys
        },
    }

    def allows(job):
        for term in jobs[job]["if"].split(" && "):
            if term == PROMOTION_CHECK:
                if (
                    context["github.ref"] == "refs/tags/v0.11.0"
                    and not context["needs.build.outputs.promotion"]
                ):
                    return False
                continue
            name, expected = term.split(" == ")
            target = (
                "2"
                if expected == "format('{0}', github.run_attempt)"
                else expected.strip("'")
            )
            if context[name] != target:
                return False
        return True

    assert allows("publish-pypi") and allows("github-release")
    context["needs.build.outputs.promotion"] = ""
    assert not allows("publish-pypi") and not allows("github-release")
    context["github.ref"] = "refs/tags/v0.12.0"
    assert allows("publish-pypi") and allows("github-release")
    context["github.event_name"] = "workflow_dispatch"
    assert not allows("publish-pypi") and not allows("github-release")
    context.update(
        {
            "github.event_name": "push",
            "github.ref": "refs/tags/v0.11.0",
            "needs.build.outputs.promotion": "approved",
        }
    )
    context[f"needs.{producer}.outputs.{output}"] = stale
    assert not allows("github-release")
    assert allows("publish-pypi") == (producer == "publish-pypi")


@pytest.mark.parametrize(
    ("event", "ref_type", "ref", "stable"),
    [
        ("push", "tag", "v0.11.0", True),
        ("push", "tag", "v12.34.56", True),
        ("push", "tag", "v0.11.0-rc1", False),
        ("push", "tag", "v0.11.0rc1", False),
        ("push", "tag", "v0.11.0.dev1", False),
        ("push", "tag", "v0.11.0.post1", False),
        ("push", "tag", "v0.11.0+local", False),
        ("push", "tag", "v00.11.0", False),
        ("push", "tag", "v0.11", False),
        ("push", "branch", "v0.11.0", False),
        ("workflow_dispatch", "tag", "v0.11.0", False),
        ("workflow_dispatch", "tag", "v0.11.0rc1", False),
        ("workflow_dispatch", "branch", "v0.11.0", False),
    ],
)
def test_publication_classifier_uses_only_exact_stable_tag_pushes(
    tmp_path: Path, event: str, ref_type: str, ref: str, stable: bool
) -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    step = next(s for s in jobs["build"]["steps"] if s.get("id") == "publication")
    destination = tmp_path / "outputs"
    subprocess.run(
        ["bash", "-c", step["run"]],
        env={
            **os.environ,
            "GITHUB_EVENT_NAME": event,
            "GITHUB_REF_TYPE": ref_type,
            "GITHUB_REF_NAME": ref,
            "GITHUB_OUTPUT": str(destination),
        },
        check=True,
    )
    assert destination.read_text() == f"stable-tag-push={str(stable).lower()}\n"


def test_documented_config_surface_matches_runtime() -> None:
    readme = (ROOT / "README.md").read_text()
    plugin_readme = (ROOT / "plugins/memory/cashew/README.md").read_text()
    agents = (ROOT / "AGENTS.md").read_text()
    assert len(DEFAULTS) == 17
    assert len(get_config_schema()) == 17
    assert "all 17 persisted configuration fields" in readme
    assert "backed by current runtime behavior" in readme
    assert "17-field runtime-backed setup schema" in agents
    for documentation in (readme, plugin_readme):
        assert "Starting with v0.11.0" in documentation
        assert "removed keys are ignored and pruned" in documentation


def test_contributor_docs_match_threading_and_release_workflows() -> None:
    agents = (ROOT / "AGENTS.md").read_text()
    claude = (ROOT / "CLAUDE.md").read_text()
    contributing = (ROOT / "CONTRIBUTING.md").read_text()
    release = (ROOT / ".github/workflows/release.yml").read_text()

    assert "non-daemon" not in agents + claude + contributing
    assert "single daemon worker" in agents
    assert "single **daemon** worker" in contributing
    assert "TestPyPI" not in release
    assert "There is no TestPyPI publication job" in contributing
    assert "not committed" in agents
    assert "not committed" in contributing
    assert "single source of truth" in claude


def test_security_policy_provides_private_reporting_path() -> None:
    policy = (ROOT / "SECURITY.md").read_text()
    contributing = (ROOT / "CONTRIBUTING.md").read_text()

    assert "security/advisories/new" in policy
    assert "latest published" in policy
    assert "Older releases are not supported" in policy
    assert "five business days" in policy
    assert "[security policy](./SECURITY.md)" in contributing
    assert "See the Security section below" not in contributing


def test_ci_and_contributor_docs_use_frozen_uv_lock() -> None:
    gitignore = (ROOT / ".gitignore").read_text()
    tests_workflow = (ROOT / ".github/workflows/tests.yml").read_text()
    release_workflow = (ROOT / ".github/workflows/release.yml").read_text()
    readme = (ROOT / "README.md").read_text()
    contributing = (ROOT / "CONTRIBUTING.md").read_text()

    assert (ROOT / "uv.lock").is_file()
    ignore_check = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", "uv.lock"],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
    )
    assert ignore_check.returncode == 1, ignore_check.stderr or gitignore
    for workflow in (tests_workflow, release_workflow):
        assert 'python -m pip install "uv==0.11.18"' in workflow
        assert "uv sync --frozen --extra dev" in workflow
        assert ".venv/bin/pytest" in workflow
        assert ".venv/bin/pytest -xvs" not in workflow
        assert "uv pip install --system" not in workflow
        assert "scripts/verify-cashew-baseline.py" in workflow
        assert 'python-version: "3.11"' not in workflow
    assert "python-version: ${{ matrix.setup }}" in tests_workflow
    assert 'python-version: "3.12"' in release_workflow
    assert "uv sync --frozen --extra dev" in readme
    assert "uv sync --frozen --extra dev" in contributing
    assert (
        "uv run --frozen --extra dev python scripts/check-recursive-symlinks.py"
        in contributing
    )
    assert "--cov-fail-under=75" in tests_workflow
    tests_config = yaml.safe_load(tests_workflow)
    for job in tests_config["jobs"].values():
        assert "${{ runner.temp }}" not in " ".join(job.get("env", {}).values())
    assert 'WHEEL_SMOKE_VENV="$RUNNER_TEMP/' in tests_workflow
    assert 'FLAT_SMOKE_VENV="$RUNNER_TEMP/' in tests_workflow
    assert 'SDIST_SMOKE_VENV="$RUNNER_TEMP/' in tests_workflow
    assert "scripts/check-recursive-symlinks.py" in tests_workflow
    assert "scripts/verify-distributions.py dist/*" in tests_workflow
    assert "scripts/smoke-flat-install.py" in tests_workflow


def test_ci_uses_scoped_managed_python_for_sqlite_baseline() -> None:
    expected_install = 'uv python install --managed-python "3.12.11"'
    expected_sync = 'uv sync --frozen --extra dev --managed-python --python "3.12.11"'
    expected_env = {
        "UV_PYTHON_INSTALL_DIR": "${{ runner.temp }}/uv-python",
        "UV_PYTHON_BIN_DIR": "${{ runner.temp }}/uv-python-bin",
    }

    tests = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text())
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    test_install = next(
        step
        for step in tests["jobs"]["test-python"]["steps"]
        if step.get("name") == "Install"
    )
    assert test_install["env"] == expected_env
    assert (
        'uv python install --managed-python "${{ matrix.python }}"'
        in test_install["run"]
    )
    assert (
        'uv sync --frozen --extra dev --managed-python --python "${{ matrix.python }}"'
        in test_install["run"]
    )

    managed_steps = (
        next(
            step
            for step in tests["jobs"]["wheel-smoke"]["steps"]
            if step.get("name") == "Build wheel"
        ),
        next(
            step
            for step in release["jobs"]["test"]["steps"]
            if step.get("name") == "Install"
        ),
        next(
            step
            for step in release["jobs"]["build"]["steps"]
            if step.get("name") == "Install build dependencies"
        ),
    )
    for step in managed_steps:
        assert step["env"] == expected_env
        assert expected_install in step["run"]
        assert expected_sync in step["run"]

    tests_text = (ROOT / ".github/workflows/tests.yml").read_text()
    assert '.venv/bin/python -m venv --clear "$WHEEL_SMOKE_VENV"' in tests_text
    assert '.venv/bin/python -m venv --clear "$FLAT_SMOKE_VENV"' in tests_text
    assert '.venv/bin/python -m venv --clear "$SDIST_SMOKE_VENV"' in tests_text


def test_ci_covers_declared_minimum_and_current_python() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text())
    matrix = workflow["jobs"]["test-python"]["strategy"]["matrix"]
    assert matrix["include"] == [
        {"setup": "3.10", "python": "3.10.19"},
        {"setup": "3.12", "python": "3.12.11"},
    ]
    assert workflow["jobs"]["test-python"]["strategy"]["fail-fast"] is False
    assert (
        workflow["jobs"]["test-python"]["name"] == "Test (Python ${{ matrix.python }})"
    )
    assert workflow["jobs"]["test"]["name"] == "test"
    assert workflow["jobs"]["test"]["needs"] == "test-python"
    assert workflow["jobs"]["test"]["if"] == "always()"
    assert workflow["jobs"]["test"]["steps"][0]["env"]["MATRIX_RESULT"] == (
        "${{ needs['test-python'].result }}"
    )
    assert workflow["jobs"]["wheel-smoke"]["needs"] == "test"


def test_ci_runs_runtime_tests_on_both_versions_and_quality_once() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text())
    steps = workflow["jobs"]["test-python"]["steps"]
    names = {
        "Lint with ruff",
        "Type check with mypy",
        "Dead code detection with vulture",
        "Duplicate code detection",
        "Dead feature flag detection",
        "Unused dependency detection with deptry",
    }
    by_name = {step["name"]: step for step in steps if "name" in step}
    assert all(by_name[name]["if"] == "matrix.python == '3.12.11'" for name in names)
    assert "if" not in by_name["Verify Cashew source and SQLite migration capability"]
    assert (
        "if"
        not in by_name["AGENTS.md validation — verify install and test commands work"]
    )
    assert (
        "if"
        not in by_name[
            "Run tests with coverage (capture log for offline-download scan)"
        ]
    )
    assert "if" not in by_name["CI-03 — fail if embedding model was downloaded"]


def test_ci_matrix_coverage_artifacts_have_unique_names() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/tests.yml").read_text())
    upload = next(
        step
        for step in workflow["jobs"]["test-python"]["steps"]
        if step.get("name") == "Upload coverage report"
    )
    assert upload["with"]["name"] == "coverage-py${{ matrix.python }}"


def test_droid_nous_review_limits_permissions_and_keeps_secrets_on_separate_steps() -> (
    None
):
    source = (ROOT / ".github/workflows/droid-nous-review.yml").read_text()
    workflow = yaml.safe_load(source)
    job = workflow["jobs"]["review"]
    assert workflow["permissions"] == {}
    assert job["permissions"] == {"contents": "read", "pull-requests": "write"}
    assert "github.actor == github.repository_owner" in job["if"]
    assert "github.event.repository.default_branch" in job["if"]
    assert "DROID_AUTO_REVIEW_ENABLED == 'true'" in job["if"]
    assert job["steps"][0]["with"]["persist-credentials"] is False
    assert [set(step.get("env", {})) for step in job["steps"]] == [
        set(),
        {"GH_REVIEW_TOKEN", "PR_NUMBER", "EXPECTED_HEAD"},
        {"NOUS_API_KEY"},
        {"GH_REVIEW_TOKEN"},
    ]
    assert "FACTORY_API_KEY" not in source
    assert not (ROOT / ".github/workflows/droid.yml").exists()
    assert not (ROOT / ".github/workflows/droid-review.yml").exists()
