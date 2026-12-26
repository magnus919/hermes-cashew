# tests/test_handle_tool_call.py
# Phase 3 + Phase 9: handle_tool_call tests — RECALL-03 + RECALL-04 + stack-trace-leak guard.
#
# Phase 9 update: tests now seed a real SQLite DB instead of mocking ContextRetriever.
from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager

import pytest

from plugins.memory import cashew
from plugins.memory.cashew import CashewMemoryProvider
from plugins.memory.cashew.config import DEFAULTS, resolve_db_path


def _make_initialized_provider(
    tmp_path, recall_k: int | None = None
) -> CashewMemoryProvider:
    """Mirror helper from test_recall.py: initialize with real DB."""
    p = CashewMemoryProvider()
    overrides = {"recall_k": recall_k} if recall_k is not None else {}
    p.save_config(overrides, str(tmp_path))
    p.initialize("s", hermes_home=str(tmp_path))
    return p


def _seed_node(db_path, **kwargs):
    """Insert a row into thought_nodes with sensible defaults."""
    conn = sqlite3.connect(str(db_path))
    defaults = {
        "id": "n1",
        "content": "test content",
        "node_type": "thought",
        "domain": None,
        "timestamp": "2026-01-01T00:00:00",
        "access_count": 0,
        "last_accessed": None,
        "source_file": None,
        "decayed": 0,
        "metadata": "{}",
        "last_updated": None,
        "mood_state": None,
        "permanent": 0,
        "tags": None,
        "referent_time": None,
    }
    defaults.update(kwargs)
    columns = ", ".join(defaults.keys())
    placeholders = ", ".join("?" * len(defaults))
    conn.execute(
        f"INSERT INTO thought_nodes ({columns}) VALUES ({placeholders})",
        tuple(defaults.values()),
    )
    conn.commit()
    conn.close()


def test_happy_path_returns_valid_success_envelope(tmp_path):
    """RECALL-03: JSON string success envelope with full shape."""
    p = _make_initialized_provider(tmp_path)
    db = resolve_db_path(tmp_path, DEFAULTS["cashew_db_path"])
    _seed_node(db, id="n1", content="hello world")
    _seed_node(db, id="n2", content="goodbye world")
    try:
        result = p.handle_tool_call("cashew_query", {"query": "hello"})
        assert isinstance(result, str)
        d = json.loads(result)
        assert d["ok"] is True
        assert d["tool"] == "cashew_query"
        assert d["query"] == "hello"
        assert "hello world" in d["context"]
        assert d["node_count"] >= 1
    finally:
        p.shutdown()


def test_happy_path_uses_recall_k_when_max_nodes_omitted(tmp_path):
    """When args has no max_nodes, self._config.recall_k caps results."""
    p = _make_initialized_provider(tmp_path, recall_k=2)
    db = resolve_db_path(tmp_path, DEFAULTS["cashew_db_path"])
    for i in range(5):
        _seed_node(db, id=f"n{i}", content=f"shared keyword {i}")
    try:
        result = p.handle_tool_call("cashew_query", {"query": "shared keyword"})
        d = json.loads(result)
        assert d["ok"] is True
        assert d["node_count"] <= 2
    finally:
        p.shutdown()


def test_max_nodes_override_wins_over_recall_k(tmp_path):
    """When args['max_nodes'] is present, it overrides recall_k per-call."""
    p = _make_initialized_provider(tmp_path, recall_k=9)
    db = resolve_db_path(tmp_path, DEFAULTS["cashew_db_path"])
    for i in range(5):
        _seed_node(db, id=f"n{i}", content=f"shared keyword {i}")
    try:
        result = p.handle_tool_call(
            "cashew_query", {"query": "shared keyword", "max_nodes": 3}
        )
        d = json.loads(result)
        assert d["ok"] is True
        assert d["node_count"] <= 3
    finally:
        p.shutdown()


def test_integral_json_number_is_normalized_for_retrieval(tmp_path, mocker):
    provider = _make_initialized_provider(tmp_path)
    retrieve = mocker.patch(
        "plugins.memory.cashew._retrieve_with_embedding_wait", return_value=[]
    )
    try:
        args = json.loads('{"query":"hello","max_nodes":2.0}')
        assert json.loads(provider.handle_tool_call("cashew_query", args))["ok"]
        limit = retrieve.call_args.kwargs["top_k"]
        assert type(limit) is int and limit == 2
    finally:
        provider.shutdown()


@pytest.mark.parametrize("phase", ["parse", "admission"])
def test_query_does_not_cross_runtime_generation(tmp_path, mocker, phase):
    provider = _make_initialized_provider(tmp_path / "old", recall_k=1)
    provider.save_config({"recall_k": 20}, str(tmp_path / "new"))
    retrieve = mocker.patch(
        "plugins.memory.cashew._retrieve_with_embedding_wait", return_value=[]
    )
    keyword = mocker.patch.object(provider, "_keyword_search", return_value=[])
    original_parse = cashew.parse_query_options
    original_admission = provider._operation_admission
    switched = False

    def replace_runtime():
        provider.shutdown()
        provider.initialize("new", hermes_home=str(tmp_path / "new"))

    def parse(args, default_max_nodes):
        replace_runtime()
        return original_parse(args, default_max_nodes)

    @contextmanager
    def admit(**kwargs):
        nonlocal switched
        if not switched:
            switched = True
            replace_runtime()
        with original_admission(**kwargs) as token:
            yield token

    try:
        with pytest.MonkeyPatch.context() as patch:
            if phase == "parse":
                patch.setattr(cashew, "parse_query_options", parse)
            else:
                patch.setattr(provider, "_operation_admission", admit)
            assert json.loads(
                provider.handle_tool_call("cashew_query", {"query": "old"})
            ) == {
                "ok": False,
                "tool": "cashew_query",
                "error": "cashew recall failed",
                "query": "old",
            }
        retrieve.assert_not_called()
        keyword.assert_not_called()
        assert provider.health_status()["tools"]["query_failed"] == 0
        assert json.loads(provider.handle_tool_call("cashew_query", {"query": "new"}))[
            "ok"
        ]
        assert retrieve.call_args.kwargs["top_k"] == 20
    finally:
        provider.shutdown()


def test_unknown_tool_returns_error_envelope_and_logs_once(tmp_path, caplog):
    """RECALL-03: name != cashew_query -> error envelope + one WARNING (no exc_info)."""
    p = _make_initialized_provider(tmp_path)
    try:
        with caplog.at_level(logging.WARNING, logger="plugins.memory.cashew"):
            result = p.handle_tool_call("bogus_tool", {"query": "x"})
        assert isinstance(result, str)
        d = json.loads(result)
        assert d == {
            "ok": False,
            "tool": "cashew_query",
            "error": "unknown tool",
            "query": None,
        }
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert warnings[0].exc_info is None
    finally:
        p.shutdown()


def test_half_state_returns_error_envelope_no_log(tmp_path, caplog):
    """RECALL-04: pre-initialize -> error envelope, NO log (init-time WARNING is the audit trail)."""
    p = CashewMemoryProvider()  # never initialized
    with caplog.at_level(logging.WARNING, logger="plugins.memory.cashew"):
        result = p.handle_tool_call("cashew_query", {"query": "hello"})
    assert json.loads(result) == {
        "ok": False,
        "tool": "cashew_query",
        "error": "cashew recall failed",
        "query": "hello",
    }
    msgs = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert not any("cashew" in m for m in msgs)


def test_missing_query_returns_error_envelope_and_logs_once(tmp_path, caplog):
    """RECALL-04: missing query returns an error envelope and one warning."""
    p = _make_initialized_provider(tmp_path)
    try:
        with caplog.at_level(logging.WARNING, logger="plugins.memory.cashew"):
            result = p.handle_tool_call("cashew_query", {})
        d = json.loads(result)
        assert d["ok"] is False
        assert d["query"] is None
        assert d["error"] == "cashew recall failed"
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert warnings[0].exc_info is not None
    finally:
        p.shutdown()


@pytest.mark.parametrize(
    ("args", "echo"),
    [
        ({}, None),
        ({"query": None}, None),
        ({"query": 1}, None),
        ({"query": ["text"]}, None),
        *[
            ({"query": "text", "max_nodes": value}, "text")
            for value in (None, True, "2", 2.5, float("inf"), float("nan"), 0, 21)
        ],
        ({"query": "text", "domain": ""}, "text"),
        ({"query": "text", "domain": None}, "text"),
        ({"query": "text", "tag": ""}, "text"),
        ({"query": "text", "tag": 1}, "text"),
        ({"query": "text", "exclude_tags": "private"}, "text"),
        ({"query": "text", "exclude_tags": ["private", None]}, "text"),
    ],
)
def test_malformed_query_never_reaches_retrieval(tmp_path, mocker, args, echo):
    provider = _make_initialized_provider(tmp_path)
    vector = mocker.patch("plugins.memory.cashew._retrieve_with_embedding_wait")
    keyword = mocker.patch.object(provider, "_keyword_search")
    try:
        assert json.loads(provider.handle_tool_call("cashew_query", args)) == {
            "ok": False,
            "tool": "cashew_query",
            "error": "cashew recall failed",
            "query": echo,
        }
        vector.assert_not_called()
        keyword.assert_not_called()
    finally:
        provider.shutdown()


def test_malformed_query_is_not_echoed_before_initialize():
    response = CashewMemoryProvider().handle_tool_call("cashew_query", {"query": 1})
    assert json.loads(response)["query"] is None


def test_retrieval_exception_returns_error_envelope_and_logs_once(
    tmp_path, caplog, monkeypatch
):
    """RECALL-04: retrieval raises -> error envelope + one WARNING with exc_info."""
    p = _make_initialized_provider(tmp_path)
    db = resolve_db_path(tmp_path, DEFAULTS["cashew_db_path"])
    _seed_node(db, id="n1", content="test")

    def _raise(*args, **kwargs):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs", _raise
    )
    monkeypatch.setattr(p, "_keyword_search", _raise)
    try:
        with caplog.at_level(logging.WARNING, logger="plugins.memory.cashew"):
            result = p.handle_tool_call("cashew_query", {"query": "x"})
        d = json.loads(result)
        assert d["ok"] is False
        assert d["error"] == "cashew recall failed"
        assert d["query"] == "x"
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1
        assert warnings[0].exc_info is not None
    finally:
        p.shutdown()


def test_error_envelope_has_no_stack_trace_substrings(tmp_path, caplog, monkeypatch):
    """Success criterion #3: no internal stack trace leaks through the JSON envelope."""
    p = _make_initialized_provider(tmp_path)
    db = resolve_db_path(tmp_path, DEFAULTS["cashew_db_path"])
    _seed_node(db, id="n1", content="test")

    def _raise(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked /some/secret/path/brain.db")

    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs", _raise
    )
    monkeypatch.setattr(p, "_keyword_search", _raise)
    try:
        with caplog.at_level(logging.WARNING, logger="plugins.memory.cashew"):
            result = p.handle_tool_call("cashew_query", {"query": "x"})
        forbidden = [
            "Traceback",
            'File "',
            "sqlite3.OperationalError",
            "at line",
            "/some/secret/path/",
        ]
        for f in forbidden:
            assert f not in result, f"error envelope leaks {f!r}: {result!r}"
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert warnings and warnings[0].exc_info is not None
    finally:
        p.shutdown()


def test_return_type_is_always_str(tmp_path):
    """Contract: every code path returns str."""
    p = _make_initialized_provider(tmp_path)
    db = resolve_db_path(tmp_path, DEFAULTS["cashew_db_path"])
    _seed_node(db, id="n1", content="test")
    try:
        assert isinstance(p.handle_tool_call("cashew_query", {"query": "x"}), str)
        assert isinstance(p.handle_tool_call("cashew_query", {}), str)
        assert isinstance(p.handle_tool_call("bogus", {}), str)
    finally:
        p.shutdown()


def test_node_count_matches_retrieved_length(tmp_path):
    """Success envelope's node_count matches the number of returned nodes."""
    p = _make_initialized_provider(tmp_path)
    db = resolve_db_path(tmp_path, DEFAULTS["cashew_db_path"])
    for i in range(5):
        _seed_node(db, id=f"n{i}", content=f"node {i}")
    try:
        d = json.loads(p.handle_tool_call("cashew_query", {"query": "node"}))
        assert d["ok"] is True
        assert d["node_count"] == 5
    finally:
        p.shutdown()
