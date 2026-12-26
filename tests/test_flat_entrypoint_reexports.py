# tests/test_flat_entrypoint_reexports.py
# Spike-mandated (A2 FLAT-REQUIRED, see .planning/phases/01-scaffolding-discovery-packaging/01-01-SPIKE-REPORT.md):
# `hermes plugins install` git-clones the repo into $HERMES_HOME/plugins/cashew/.
# The Hermes memory loader scans that directory for __init__.py DIRECTLY — it does
# NOT recurse into the nested plugins/memory/cashew/. Therefore the root __init__.py
# must re-export `register` and `CashewMemoryProvider` from the nested implementation.
import importlib.util
import inspect
import pathlib
import shutil

import pytest


def _load(root: pathlib.Path, alias: str):
    spec = importlib.util.spec_from_file_location(alias, root / "__init__.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_root_init_reexports_register_and_provider():
    """The Hermes flat loader discovers the nested registration and provider."""
    mod = _load(pathlib.Path(__file__).resolve().parents[1], "_flat_cashew")
    assert hasattr(mod, "register"), "root __init__.py must re-export register"
    assert callable(mod.register), (
        f"register must be callable, got {type(mod.register)}"
    )
    assert hasattr(mod, "CashewMemoryProvider"), (
        "root __init__.py must re-export CashewMemoryProvider"
    )
    assert mod.CashewMemoryProvider().name == "cashew"


def test_flat_loader_shares_only_the_same_physical_install(tmp_path):
    source = pathlib.Path(__file__).resolve().parents[1]
    installs = [tmp_path / profile / "plugins" / "cashew" for profile in ("a", "b")]
    for install in installs:
        shutil.copytree(
            source / "plugins",
            install / "plugins",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        shutil.copy2(source / "__init__.py", install / "__init__.py")

    a = _load(installs[0], "_flat_a")
    again = _load(installs[0], "_flat_a_alias")
    b = _load(installs[1], "_flat_b")
    assert a.CashewMemoryProvider is again.CashewMemoryProvider
    assert a.CashewMemoryProvider is not b.CashewMemoryProvider
    for module, install in zip((a, b), installs):
        assert pathlib.Path(
            inspect.getfile(module.CashewMemoryProvider)
        ).is_relative_to(install)

    symlink = tmp_path / "install-alias"
    symlink.symlink_to(installs[0], target_is_directory=True)
    assert (
        _load(symlink, "_flat_symlink").CashewMemoryProvider is a.CashewMemoryProvider
    )


def test_flat_loader_reuses_samefile_with_case_only_alias(tmp_path):
    source = pathlib.Path(__file__).resolve().parents[1]
    install = tmp_path / "Cashew"
    alias = tmp_path / "cashew"
    shutil.copytree(
        source / "plugins",
        install / "plugins",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copy2(source / "__init__.py", install / "__init__.py")
    if not alias.exists():
        pytest.skip("filesystem is case-sensitive")
    assert alias.samefile(install)
    upper = _load(install, "_flat_upper")
    lower = _load(alias, "_flat_lower")
    assert upper.CashewMemoryProvider is lower.CashewMemoryProvider
