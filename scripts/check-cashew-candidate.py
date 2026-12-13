"""Evaluate one trusted local Cashew source archive without changing the pin."""

import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
ADAPTER = Path("plugins/memory/cashew")
KEYS = (
    "schema_startup_held_writer",
    "migration_fresh",
    "migration_legacy",
    "bounded_sleep",
    "sleep_past_first_batch",
    "sleep_durable_results",
    "sleep_journal_policy",
    "integrity_caller_connection",
    "repair_caller_rollback",
)


def parameters(files, module, name):
    for node in ast.parse(files.get(f"core/{module}.py", b"")).body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return {arg.arg for arg in node.args.args + node.args.kwonlyargs}
    return set()


def _validate_scratch(scratch: Path) -> Path:
    resolved = scratch.expanduser().resolve()
    forbidden = [ROOT.resolve(), (Path.home() / ".hermes").resolve()]
    configured_home = os.environ.get("HERMES_HOME", "").strip()
    if configured_home:
        forbidden.append(Path(configured_home).expanduser().resolve())
    if any(resolved.is_relative_to(path) for path in forbidden):
        raise ValueError(
            "scratch must be outside the checkout, ~/.hermes, and HERMES_HOME"
        )
    return resolved


def evaluate(args, data, contracts):
    from cashew_archive import source_contract, unpack, write_engine

    scratch = _validate_scratch(args.scratch)
    files, license_text = unpack(data, args.commit)
    required = {
        "db_path",
        "limit",
        "model_fn",
        "background_dream",
        "max_edges",
        "cross_source_only",
        "embedding_client",
        "embedding_model",
        "expected_dimension",
        "journal_policy",
        "orphan_limit",
        "orphan_batch_size",
    }
    missing = required - parameters(files, "sleep", "run_sleep_cycle")
    if missing:
        contracts["bounded_sleep"] = {
            "status": "fail",
            "reason": "run_sleep_cycle missing " + ", ".join(sorted(missing)),
        }
    if "conn" not in parameters(files, "integrity", "repair_integrity"):
        contracts["repair_caller_rollback"] = {
            "status": "fail",
            "reason": "missing repair_integrity(conn)",
        }
    if any(item["status"] == "fail" for item in contracts.values()):
        return
    if license_text is None:
        raise ValueError("missing upstream LICENSE")

    scratch.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=scratch))
    shutil.copytree(
        ROOT / ADAPTER,
        work / ADAPTER,
        ignore=shutil.ignore_patterns("_vendor", "__pycache__"),
    )
    write_engine(
        work / ADAPTER / "_vendor",
        files,
        license_text,
        source_contract(),
    )
    profile = work / "profile"
    profile.mkdir()
    env = dict(
        PATH=os.defpath,
        HOME=str(work),
        HERMES_HOME=str(profile),
        TMPDIR=str(work),
        PYTHONPATH=os.pathsep.join((str(work), str(ROOT))),
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_DATASETS_OFFLINE="1",
    )
    result = subprocess.run(
        [sys.executable, "-B", "-m", "tests.candidate_contracts"],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"child exited {result.returncode}")
    contracts.update(json.loads((work / "results.json").read_text()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ref", "commit", "sha256"):
        parser.add_argument("--" + name, required=True)
    for name in ("archive", "scratch"):
        parser.add_argument("--" + name, required=True, type=Path)
    contracts = {
        key: {"status": "not_run", "reason": "preflight incomplete"} for key in KEYS
    }
    digest = None
    args = parser.parse_args()
    try:
        data = args.archive.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != args.sha256:
            raise ValueError("archive SHA-256 mismatch")
        evaluate(args, data, contracts)
    except Exception as exc:
        for item in contracts.values():
            item.update(status="not_run", reason=f"{type(exc).__name__}: {exc}")
    eligible = all(item["status"] == "pass" for item in contracts.values())
    print(
        json.dumps(
            dict(
                ref=args.ref,
                commit=args.commit,
                archive_sha256=digest,
                eligible=eligible,
                contracts=contracts,
            )
        )
    )
    return 0 if eligible else 1


if __name__ == "__main__":
    sys.exit(main())
