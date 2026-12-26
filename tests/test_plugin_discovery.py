# tests/test_plugin_discovery.py
# PKG-02 verification: dedicated memory-provider entry point.
# REQUIRES: `pip install -e ".[dev]"` has been run (entry points are metadata-backed).
import importlib.metadata as im


def test_entry_point_registered():
    """PKG-02: Cashew is advertised to the native memory loader only."""
    eps = im.entry_points(group="hermes_agent.memory_providers")
    assert {ep.value for ep in eps if ep.name == "cashew"} == {"hermes_cashew"}
    assert all(
        ep.name != "cashew" for ep in im.entry_points(group="hermes_agent.plugins")
    )


def test_entry_point_loads():
    """The entry-point target must be a loadable module with a callable register function."""
    eps = im.entry_points(group="hermes_agent.memory_providers")
    cashew_eps = [ep for ep in eps if ep.name == "cashew"]
    assert len(cashew_eps) == 1, f"expected 1 cashew entry point, got {len(cashew_eps)}"
    mod = cashew_eps[0].load()
    assert hasattr(mod, "register"), (
        "entry point module must expose a register function"
    )
    assert callable(mod.register), (
        f"register must be callable, got {type(mod.register)}"
    )


def test_module_importable():
    """PKG-01: plugins.memory.cashew remains importable in the editable layout."""
    import plugins.memory.cashew

    assert hasattr(plugins.memory.cashew, "CashewMemoryProvider")
    assert hasattr(plugins.memory.cashew, "register")
