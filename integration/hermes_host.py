"""Shared disposable integration inputs for the Hermes 1.1.0 release lane."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from pathlib import Path

HERMES_110_REVISION = "064c0c9df2d1df27a813b5978bcd11fd757dcb2d"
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
    "if sys.argv[2] == 'record':\n"
    f"    print({ORIGIN_RECORD!r} + json.dumps(origins), flush=True)\n"
    "script = Path(sys.argv[3]).resolve(strict=True)\n"
    "sys.argv = [str(script), *sys.argv[4:]]\n"
    "sys.path.append(str(script.parent))\n"
    "runpy.run_path(str(script), run_name='__main__')"
)
_EDITABLE_METADATA = {
    "PKG-INFO",
    "SOURCES.txt",
    "dependency_links.txt",
    "entry_points.txt",
    "requires.txt",
    "top_level.txt",
}


def pm_probe_command(
    python: str,
    venv: Path,
    script: Path,
    *args: str,
    record_origins: bool = True,
) -> list[str]:
    return [
        python,
        "-I",
        "-B",
        "-c",
        PM_PROBE,
        str(venv),
        "record" if record_origins else "quiet",
        str(script),
        *args,
    ]


def _git_source(source: Path, *args: str) -> str:
    env = {
        "PATH": os.defpath,
        "HOME": str(source),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_OPTIONAL_LOCKS": "0",
    }
    return subprocess.check_output(
        ["git", "-C", str(source), "-c", "core.fsmonitor=false", *args],
        text=True,
        env=env,
        timeout=60,
    )


def _reject_ignored_source(source: Path, *, editable: bool = False) -> None:
    ignored = _git_source(
        source,
        "ls-files",
        "--others",
        "--ignored",
        "--exclude-standard",
        "--directory",
        "-z",
    ).split("\0")
    for entry in filter(None, ignored):
        if not editable and entry == ".venv/":
            continue
        if editable and entry == "hermes_agent.egg-info/":
            metadata = source / "hermes_agent.egg-info"
            if (
                metadata.is_dir()
                and not metadata.is_symlink()
                and all(
                    item.name in _EDITABLE_METADATA
                    and not item.is_symlink()
                    and item.is_file()
                    for item in metadata.iterdir()
                )
            ):
                continue
        raise ValueError(f"Hermes checkout contains an ignored source input: {entry}")


def _reject_masked_source(source: Path) -> None:
    for entry in _git_source(source, "ls-files", "-v", "-z").split("\0"):
        flag, _, filename = entry.partition(" ")
        if flag == "S" or flag.islower():
            raise ValueError(
                f"Hermes tracked source is masked in the Git index: {filename}"
            )


def verify_hermes_110(source: Path, *, editable: bool = False) -> None:
    """Verify exact tagged source, allowing only dependency venv or editable metadata."""
    for args, expected in (
        (["rev-parse", "--show-toplevel"], str(source.resolve())),
        (["rev-parse", "HEAD"], HERMES_110_REVISION),
        (["status", "--porcelain", "--untracked-files=all"], ""),
    ):
        actual = _git_source(source, *args).strip()
        if actual != expected:
            raise ValueError(
                f"Hermes source failed git {' '.join(args)}: {actual[:400]}"
            )
    _reject_ignored_source(source, editable=editable)
    _reject_masked_source(source)


def isolated_env(root: Path, home: Path, source: Path) -> dict[str, str]:
    """Start from an allowlist; never inherit credential or profile routing."""
    root, home, source = root.resolve(), home.resolve(), source.resolve()
    if home == root or not home.is_relative_to(root):
        raise ValueError("expected a disposable Hermes home below the lane root")
    user, runtime = (root / "user").resolve(), (root / "runtime").resolve()
    for location in (user, runtime):
        if location == root or not location.is_relative_to(root):
            raise ValueError(
                "disposable user and runtime directories must stay below the lane root"
            )
    for lhs, rhs in ((home, user), (home, runtime), (user, runtime)):
        if lhs.is_relative_to(rhs) or rhs.is_relative_to(lhs):
            raise ValueError(
                "disposable profile, user home, and runtime directories must not overlap"
            )
    user.mkdir(parents=True, exist_ok=True)
    home.mkdir(parents=True, exist_ok=True)
    return {
        "PATH": os.pathsep.join((str(Path(sys.executable).parent), os.environ["PATH"])),
        "HOME": str(user),
        "USERPROFILE": str(user),
        "HERMES_HOME": str(home),
        "HERMES_RUNTIME_DIR": str(runtime),
        "PYTHONPATH": str(source),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "HF_DATASETS_OFFLINE": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "TERM": "dumb",
        "NO_COLOR": "1",
    }


def write_embedding_fixture(root: Path) -> Path:
    """Stage an offline SentenceTransformer stand-in, including worker children."""
    fixture = root / "model-fixture"
    module = fixture / "sentence_transformers"
    module.mkdir(parents=True, exist_ok=True)
    (module / "__init__.py").write_text(
        """import hashlib
import numpy as np

class SentenceTransformer:
    def __init__(self, model, *args, **kwargs):
        short_name = model.rsplit("/", 1)[-1]
        self.dimension = {"gte-large": 1024, "gte-base": 768}.get(short_name, 384)
        self.device = "cpu"

    def get_sentence_embedding_dimension(self):
        return self.dimension

    def to(self, device):
        assert str(device) == "cpu"
        return self

    def eval(self):
        return self

    def encode(self, sentences, *args, **kwargs):
        one = isinstance(sentences, str)
        batch = [sentences] if one else sentences
        vectors = np.array([
            np.frombuffer(hashlib.shake_256(text.encode()).digest(self.dimension),
                          dtype=np.uint8).astype(np.float32) - 127.5
            for text in batch
        ])
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors[0] if one else vectors
""",
        encoding="utf-8",
    )
    return fixture


def fixture_python(root: Path, python: str, fixture: Path, source: Path) -> Path:
    """Put the existing managed interpreter behind an offline model launcher."""
    bootstrap = root / "fixture-bootstrap.py"
    launcher = root / "fixture-python"
    bootstrap.write_text(
        "import runpy, sys\n"
        f"sys.executable = {str(launcher)!r}\n"
        "sys.argv.pop(0)\n"
        "if sys.argv[0] == '-m':\n"
        "    sys.argv.pop(0)\n"
        "    runpy.run_module(sys.argv[0], run_name='__main__', alter_sys=True)\n"
        "else:\n"
        "    runpy.run_path(sys.argv[0], run_name='__main__')\n",
        encoding="utf-8",
    )
    # The real embedding worker intentionally drops PYTHONPATH. Restore only
    # the known test module and exact host when the test fixture is launched.
    roots = os.pathsep.join((str(fixture), str(source)))
    launcher.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  -m) ;;\n"
        f'  -*) exec {shlex.quote(python)} "$@" ;;\n'
        "esac\n"
        f"export PYTHONPATH={shlex.quote(roots)}\n"
        f'exec {shlex.quote(python)} {shlex.quote(str(bootstrap))} "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o700)
    return launcher
