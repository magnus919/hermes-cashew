"""Flat Hermes loader for the provider bundled under plugins/memory/cashew."""

from __future__ import annotations

import hashlib
import importlib
import os
import sys
from pathlib import Path
from types import ModuleType

_ROOT = Path(__file__).resolve().parent
_INSTALL_NAMESPACE = (
    "_hermes_cashew_impl_" + hashlib.sha256(os.fsencode(_ROOT)).hexdigest()
)
# Different Hermes loader aliases for the same source share one normal package
# tree. Separate source trees cannot reuse its implementation or children.
_namespace = ModuleType(_INSTALL_NAMESPACE)
_namespace.__path__ = [str(_ROOT)]
sys.modules.setdefault(_INSTALL_NAMESPACE, _namespace)
_implementation = importlib.import_module(f"{_INSTALL_NAMESPACE}.plugins.memory.cashew")
CashewMemoryProvider = _implementation.CashewMemoryProvider


def register(ctx) -> None:
    """Hermes discovery entry point."""
    register_fn = getattr(ctx, "register_memory_provider", None)
    if register_fn is not None:
        register_fn(CashewMemoryProvider())
