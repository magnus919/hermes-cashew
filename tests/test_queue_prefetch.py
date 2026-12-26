"""Tests for CashewMemoryProvider.queue_prefetch and its supporting machinery."""

from __future__ import annotations

import dataclasses
import logging
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import plugins.memory.cashew as provider_module
from plugins.memory.cashew import CashewMemoryProvider
from plugins.memory.cashew.admission import current_admission
from plugins.memory.cashew.config import CashewConfig
from plugins.memory.cashew.metrics import _METRICS


def _provider_with_mock_config(tmp_path):
    """Create a provider that has _config wired with prefetch defaults."""
    provider = CashewMemoryProvider()
    cfg = MagicMock()
    cfg.recall_k = 5
    cfg.prefetch_k = 3
    cfg.prefetch_cues = 3
    cfg.sync_queue_timeout = 1.0
    provider._config = cfg
    provider._db_path = tmp_path / "brain.db"
    provider._embedding_identity_ready = True
    provider._model_fn = None  # no LLM for unit tests
    provider._session_id = "test-session"
    return provider


@pytest.mark.parametrize("same_profile", [False, True])
@pytest.mark.parametrize(
    "query", ["postcard count collection", "collection with postcard tally"]
)
def test_warm_prefetch_does_not_publish_after_reinitialize(
    tmp_path, monkeypatch, same_profile, query
):
    first_home = tmp_path / "a"
    next_home = first_home if same_profile else tmp_path / "b"
    provider = CashewMemoryProvider()
    formatting = threading.Event()
    resume = threading.Event()
    format_context = provider._format_context
    touch = MagicMock()
    monkeypatch.setattr(provider, "_update_access_metrics", touch)

    def delayed_format(nodes):
        output = format_context(nodes)
        if threading.current_thread() is not threading.main_thread():
            formatting.set()
            assert resume.wait(5)
        return output

    monkeypatch.setattr(provider, "_format_context", delayed_format)
    cue = "postcard count collection"
    try:
        provider.initialize("same-session", hermes_home=str(first_home))
        assert provider._embedding_identity_ready
        _stage_prefetch_result(
            provider, [cue], [{"id": "old", "content": "snapshot-a"}]
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            call = pool.submit(provider.prefetch, query, session_id="same-session")
            try:
                assert formatting.wait(5)
                provider.shutdown()
                provider.initialize("same-session", hermes_home=str(next_home))
                assert provider._embedding_identity_ready
                _stage_prefetch_result(
                    provider, [cue], [{"id": "new", "content": "snapshot-b"}]
                )
            finally:
                resume.set()
            assert call.result(timeout=5) == ""
        assert "snapshot-b" in provider.prefetch(query, session_id="same-session")
        touch.assert_not_called()
    finally:
        provider.shutdown()


def _half_state_provider():
    """Create a provider in half-state (_config is None)."""
    provider = CashewMemoryProvider()
    provider._config = None
    provider._db_path = None
    return provider


@pytest.mark.parametrize("same_profile", [False, True])
def test_foreground_prefetch_does_not_use_reinitialized_admission(
    tmp_path, monkeypatch, same_profile
):
    first_home = tmp_path / "a"
    next_home = first_home if same_profile else tmp_path / "b"
    provider = CashewMemoryProvider()
    reached_admission = threading.Event()
    resume = threading.Event()
    admissions = []
    reads = []
    real_admission = provider._operation_admission

    @contextmanager
    def delayed_admission(**kwargs):
        if threading.current_thread() is threading.main_thread():
            with real_admission(**kwargs) as token:
                yield token
            return
        reached_admission.set()
        assert resume.wait(5.0)
        with real_admission(**kwargs) as token:
            admissions.append(token)
            yield token

    def retrieve(**kwargs):
        reads.append((kwargs["db_path"], current_admission()))
        return []

    monkeypatch.setattr(provider_module, "_retrieve_with_embedding_wait", retrieve)
    try:
        provider.initialize("old", hermes_home=str(first_home))
        assert provider._embedding_identity_ready
        old_supervisor = provider._embedding_supervisor
        with ThreadPoolExecutor(max_workers=1) as pool:
            with monkeypatch.context() as patch:
                patch.setattr(provider, "_operation_admission", delayed_admission)
                recall = pool.submit(provider.prefetch, "synthetic recall")
                try:
                    assert reached_admission.wait(5.0)
                    provider.shutdown()
                    provider.initialize("new", hermes_home=str(next_home))
                    assert provider._embedding_identity_ready
                finally:
                    resume.set()
                assert recall.result(timeout=5.0) == ""
        assert admissions[0].graph_path == provider._db_path.resolve()
        assert admissions[0].supervisor is provider._embedding_supervisor
        assert admissions[0].supervisor is not old_supervisor
        assert reads == []
    finally:
        provider.shutdown()


def _stage_prefetch_result(
    provider: CashewMemoryProvider, cues: list[str], nodes: list[dict]
) -> None:
    """Stage synthetic nodes through the provider's production cache handoff."""
    identity = provider._prefetch_request_identity(
        session_id=provider._session_id,
        generation=provider._prefetch_generation,
        domain=None,
        tag=None,
        exclude_tags=None,
    )
    provider._stage_prefetch_result(identity, cues, nodes)


def _wait_for_prefetch_idle(
    provider: CashewMemoryProvider, timeout: float = 2.0
) -> bool:
    """Wait until neither active nor pending work remains under its condition."""
    deadline = time.monotonic() + timeout
    with provider._prefetch_condition:
        while (
            provider._prefetch_active_identity is not None
            or provider._prefetch_pending_request is not None
        ):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            provider._prefetch_condition.wait(timeout=remaining)
        return True


@pytest.fixture
def prefetch_provider(tmp_path, request):
    """Provide a worker-owning provider and prove its worker is released."""
    provider = _provider_with_mock_config(tmp_path)
    provider._sync_queue = queue.Queue()

    def _cleanup() -> None:
        provider.shutdown()
        deadline = time.monotonic() + 2.0
        while provider._prefetch_threads and time.monotonic() < deadline:
            for worker in tuple(provider._prefetch_threads):
                worker.join(timeout=0.01)
        assert provider._prefetch_threads == set()
        assert provider._prefetch_worker is None

    request.addfinalizer(_cleanup)
    return provider


# ── queue_prefetch half-state guards ──────────────────────────────────────


def test_queue_prefetch_skips_when_config_is_none():
    """queue_prefetch must be a silent no-op when _config is None."""
    provider = _half_state_provider()
    provider._prefetch_pending = "stale"
    provider.queue_prefetch("hello")
    assert provider._prefetch_pending == "stale"


def test_queue_prefetch_skips_empty_query(tmp_path):
    """queue_prefetch must return immediately for empty/trivial queries."""
    provider = _provider_with_mock_config(tmp_path)
    provider.queue_prefetch("")
    assert provider._prefetch_pending is None


# ── warm cache integration with prefetch() ───────────────────────────────


def test_prefetch_uses_warm_cache_on_exact_match(tmp_path):
    """prefetch() must return cached context when the raw query matches exactly."""
    provider = _provider_with_mock_config(tmp_path)
    _stage_prefetch_result(
        provider,
        ["leader election raft"],
        [{"id": "raft", "content": "cached raft consensus"}],
    )
    result = provider.prefetch("leader election raft")
    assert "cached raft consensus" in result
    assert provider._warm_cache == {}


def test_prefetch_uses_warm_cache_on_substring_match(tmp_path):
    """prefetch() must match when the query is a substring of the cached cue."""
    provider = _provider_with_mock_config(tmp_path)
    _stage_prefetch_result(
        provider,
        ["we discussed the Raft consensus protocol earlier"],
        [{"id": "raft", "content": "cached raft details"}],
    )
    result = provider.prefetch("Raft consensus")
    assert "cached raft details" in result


def test_prefetch_uses_warm_cache_on_word_overlap(tmp_path):
    """prefetch() must match when ≥2 significant words overlap between cue and query."""
    provider = _provider_with_mock_config(tmp_path)
    _stage_prefetch_result(
        provider,
        ["distributed database write throughput"],
        [{"id": "throughput", "content": "cached write concerns"}],
    )
    result = provider.prefetch("database write performance")
    assert "cached write concerns" in result


def test_prefetch_cache_miss_falls_through(tmp_path):
    """prefetch() must fall through on cache miss, not return cached unrelated content."""
    provider = _provider_with_mock_config(tmp_path)
    _stage_prefetch_result(
        provider,
        ["unrelated topic"],
        [{"id": "unrelated", "content": "cached unrelated"}],
    )
    # No retrieve_recursive_bfs mocked, so falls to keyword search → returns ""
    result = provider.prefetch("completely different subject xyzw")
    assert result != "cached: unrelated"
    assert provider._warm_cache == {}


# ── staging slot handoff ─────────────────────────────────────────────────


def test_prefetch_swaps_pending_into_warm_cache(tmp_path):
    """Pending context retains its cue and uses normal relevance matching."""
    provider = _provider_with_mock_config(tmp_path)
    provider._prefetch_generation = 1
    _stage_prefetch_result(
        provider,
        ["database migration"],
        [{"id": "migration", "content": "staged context"}],
    )
    result = provider.prefetch("database migration plan")
    assert "staged context" in result
    assert provider._prefetch_pending is None


def test_prefetch_does_not_relabel_unrelated_pending_context(tmp_path):
    provider = _provider_with_mock_config(tmp_path)
    provider._prefetch_generation = 1
    _stage_prefetch_result(
        provider,
        ["pizza preferences"],
        [{"id": "pizza", "content": "cached pizza context"}],
    )

    result = provider.prefetch("production database migration")

    assert result != "cached pizza context"


def test_stale_prefetch_worker_cannot_replace_newer_generation(tmp_path):
    provider = _provider_with_mock_config(tmp_path)
    provider._prefetch_generation = 2

    old_identity = provider._prefetch_request_identity(
        session_id="test-session",
        generation=1,
        domain=None,
        tag=None,
        exclude_tags=None,
    )
    provider._stage_prefetch_result(old_identity, ["old"], [{"content": "old"}])
    assert provider._prefetch_pending is None

    new_identity = provider._prefetch_request_identity(
        session_id="test-session",
        generation=2,
        domain=None,
        tag=None,
        exclude_tags=None,
    )
    provider._stage_prefetch_result(new_identity, ["new"], [{"content": "new"}])
    assert provider._prefetch_pending is not None
    assert provider._prefetch_pending.identity == new_identity


def test_prefetch_filtered_request_cold_falls_through_unfiltered_warm_result(
    tmp_path, monkeypatch
):
    """Domain and tag selectors cannot reuse an unfiltered warm result."""
    provider = _provider_with_mock_config(tmp_path)
    warm_nodes = [
        {"id": "personal", "content": "personal identity"},
        {"id": "private", "content": "private identity"},
    ]

    def cold_nodes(query, max_nodes, domain, tag, exclude_tags, db_path=None):
        assert db_path == provider._db_path
        assert query == "shared project memory"
        if domain == "work":
            return [{"id": "work", "content": "work identity"}]
        if tag == "approved":
            return [{"id": "approved", "content": "approved identity"}]
        assert exclude_tags == ["private"]
        return [{"id": "public", "content": "public identity"}]

    monkeypatch.setattr(provider, "_keyword_search", cold_nodes)
    for kwargs, expected in (
        ({"domain": "work"}, "work identity"),
        ({"tag": "approved"}, "approved identity"),
        ({"exclude_tags": ["private"]}, "public identity"),
    ):
        _stage_prefetch_result(provider, ["shared project memory"], warm_nodes)
        result = provider.prefetch("shared project memory", **kwargs)
        assert expected in result
        assert "personal identity" not in result
        assert "private identity" not in result


def test_prefetch_empty_or_whitespace_query_never_matches_cached_cue(
    tmp_path, monkeypatch
):
    provider = _provider_with_mock_config(tmp_path)
    monkeypatch.setattr(
        provider,
        "_keyword_search",
        lambda *args, **kwargs: [{"id": "cold", "content": "cold empty result"}],
    )
    for query in ("", "   "):
        _stage_prefetch_result(
            provider,
            ["specific cached cue"],
            [{"id": "cached", "content": "arbitrary cached context"}],
        )
        result = provider.prefetch(query)
        assert "cold empty result" in result
        assert "arbitrary cached context" not in result


def test_prefetch_warm_result_is_copied_and_limited_at_format_time(tmp_path):
    provider = _provider_with_mock_config(tmp_path)
    provider._config = CashewConfig(recall_k=1)
    nodes = [
        {"id": "first", "content": "first cached identity"},
        {"id": "second", "content": "second cached identity"},
    ]
    _stage_prefetch_result(provider, ["limit proof"], nodes)
    nodes[0]["content"] = "mutated caller value"

    result = provider.prefetch("limit proof")

    assert "first cached identity" in result
    assert "mutated caller value" not in result
    assert "second cached identity" not in result


@pytest.mark.parametrize(
    ("change", "value"),
    [
        ("db_path", "other-profile.db"),
        ("cashew_db_path", "other/brain.db"),
        ("embedding_model", "example/alternate-embedding-model"),
        ("embedding_device", "mps"),
        ("recall_k", 1),
        ("prefetch_k", 4),
        ("prefetch_cues", 0),
        ("user_domain", "other-user"),
        ("ai_domain", "other-ai"),
        ("_features", {"experimental_batch_sync": True}),
    ],
)
def test_late_prefetch_rejects_each_same_session_identity_change(
    tmp_path, change, value
):
    provider = _provider_with_mock_config(tmp_path)
    provider._config = CashewConfig()
    old_identity = provider._prefetch_request_identity(
        session_id="test-session",
        generation=0,
        domain=None,
        tag=None,
        exclude_tags=None,
    )

    if change == "db_path":
        provider._db_path = tmp_path / value
    else:
        provider._config = dataclasses.replace(provider._config, **{change: value})
    provider._stage_prefetch_result(
        old_identity, ["late"], [{"id": "old", "content": "old identity"}]
    )

    assert provider._prefetch_pending is None


def test_queue_prefetch_roundtrip_hits_warm_cache_without_second_retrieval(
    prefetch_provider, monkeypatch
):
    """The public queue hook stages a reusable unfiltered result asynchronously."""
    provider = prefetch_provider
    calls: list[dict] = []

    def retrieve(**kwargs):
        calls.append(kwargs)
        return [SimpleNamespace(node_id="warm")]

    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs", retrieve
    )
    monkeypatch.setattr(
        provider,
        "_enrich_results",
        lambda node_ids, **kwargs: [
            {"id": node_ids[0], "content": "queued warm identity"}
        ],
    )

    provider.queue_prefetch("queued cache proof")
    deadline = time.monotonic() + 1.0
    while provider._prefetch_pending is None and time.monotonic() < deadline:
        time.sleep(0.01)

    assert provider._prefetch_pending is not None
    assert "queued warm identity" in provider.prefetch("queued cache proof")
    assert len(calls) == 1


def test_queue_prefetch_filtered_request_cold_falls_through_staged_result(
    prefetch_provider, monkeypatch
):
    """A queued unfiltered result cannot satisfy a later domain-constrained recall."""
    provider = prefetch_provider
    calls: list[dict] = []

    def retrieve(**kwargs):
        calls.append(kwargs)
        node_id = "work" if kwargs.get("domain") == "work" else "personal"
        return [SimpleNamespace(node_id=node_id)]

    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs", retrieve
    )
    monkeypatch.setattr(
        provider,
        "_enrich_results",
        lambda node_ids, **kwargs: [
            {"id": node_ids[0], "content": f"{node_ids[0]} identity"}
        ],
    )

    provider.queue_prefetch("queued selector proof")
    deadline = time.monotonic() + 1.0
    while provider._prefetch_pending is None and time.monotonic() < deadline:
        time.sleep(0.01)

    assert provider._prefetch_pending is not None
    result = provider.prefetch("queued selector proof", domain="work")
    assert "work identity" in result
    assert "personal identity" not in result
    assert len(calls) == 2
    assert calls[1]["domain"] == "work"


def test_prefetch_half_state_skips_warm_cache():
    """prefetch() must return '' when _config is None, ignoring warm cache."""
    provider = _half_state_provider()
    provider._warm_cache["hello"] = "cached"
    result = provider.prefetch("hello")
    assert result == ""


# ── background thread mechanics ──────────────────────────────────────────


def test_queue_prefetch_dispatches_tracked_background_thread(
    prefetch_provider, monkeypatch, request
):
    """queue_prefetch tracks one persistent daemon until shutdown."""
    provider = prefetch_provider
    started = threading.Event()
    release = threading.Event()
    request.addfinalizer(release.set)

    def blocked_retrieval(**kwargs):
        started.set()
        assert release.wait(timeout=2.0)
        return []

    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs",
        blocked_retrieval,
        raising=False,
    )
    provider.queue_prefetch("test query")
    assert started.wait(timeout=1.0)
    threads = tuple(provider._prefetch_threads)
    assert len(threads) == 1
    assert threads[0].daemon

    release.set()
    assert _wait_for_prefetch_idle(provider)
    assert threads[0].is_alive()
    provider.shutdown()
    assert provider._prefetch_threads == set()


def test_queue_prefetch_burst_has_one_active_and_one_latest_pending(
    prefetch_provider, monkeypatch, request
):
    """A burst coalesces behind one active worker and one latest request."""
    provider = prefetch_provider
    started = threading.Event()
    release = threading.Event()
    request.addfinalizer(release.set)
    calls: list[str] = []
    active = 0
    max_active = 0
    state_lock = threading.Lock()

    def blocked_retrieval(**kwargs):
        nonlocal active, max_active
        with state_lock:
            active += 1
            max_active = max(max_active, active)
            calls.append(kwargs["query"])
        started.set()
        assert release.wait(timeout=2.0)
        with state_lock:
            active -= 1
        return []

    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs",
        blocked_retrieval,
        raising=False,
    )
    before = _METRICS._snapshot()["prefetch_coalesced"]
    provider.queue_prefetch("active request")
    assert started.wait(timeout=1.0)
    for index in range(100):
        provider.queue_prefetch(f"queued request {index}")

    with provider._sync_state_lock:
        assert provider._prefetch_pending_request is not None
        assert provider._prefetch_pending_request.query == "queued request 99"
        assert len(provider._prefetch_threads) == 1
    release.set()
    worker = next(iter(provider._prefetch_threads))
    assert _wait_for_prefetch_idle(provider)

    assert worker.is_alive()
    assert max_active == 1
    assert calls == ["active request", "queued request 99"]
    assert _METRICS._snapshot()["prefetch_coalesced"] - before >= 99
    provider.shutdown()


def test_superseded_active_prefetch_skips_retrieval_after_cue_extraction(
    prefetch_provider, monkeypatch, request
):
    """An active request invalidated during cue extraction does no retrieval."""
    provider = prefetch_provider
    provider._config.prefetch_cues = 1
    cue_started = threading.Event()
    release = threading.Event()
    request.addfinalizer(release.set)
    retrieval_queries: list[str] = []
    model_calls = 0
    cancelled_before = _METRICS._snapshot()["prefetch_cancelled"]

    def blocked_model(_prompt: str) -> str:
        nonlocal model_calls
        model_calls += 1
        cue_started.set()
        assert release.wait(timeout=2.0)
        return "obsolete cue" if model_calls == 1 else "current request"

    provider._model_fn = blocked_model
    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs",
        lambda **kwargs: retrieval_queries.append(kwargs["query"]) or [],
        raising=False,
    )
    provider.queue_prefetch("obsolete request")
    assert cue_started.wait(timeout=1.0)
    provider.queue_prefetch("current request")
    release.set()

    assert _wait_for_prefetch_idle(provider)

    assert retrieval_queries == ["current request"]
    assert _METRICS._snapshot()["prefetch_cancelled"] > cancelled_before
    provider.shutdown()


def test_active_prefetch_drops_result_after_runtime_identity_change(
    prefetch_provider, monkeypatch, request
):
    """A config identity change prevents late active publication."""
    provider = prefetch_provider
    provider._config = CashewConfig()
    started = threading.Event()
    release = threading.Event()
    request.addfinalizer(release.set)
    cancelled_before = _METRICS._snapshot()["prefetch_cancelled"]

    def blocked_retrieval(**kwargs):
        started.set()
        assert release.wait(timeout=2.0)
        return [SimpleNamespace(node_id="late")]

    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs",
        blocked_retrieval,
        raising=False,
    )
    monkeypatch.setattr(
        provider,
        "_enrich_results",
        lambda node_ids, **kwargs: [{"id": node_ids[0], "content": "late"}],
    )
    provider.queue_prefetch("identity request")
    assert started.wait(timeout=1.0)
    with provider._sync_state_lock:
        assert provider._config is not None
        provider._config = dataclasses.replace(provider._config, recall_k=1)
    release.set()

    assert _wait_for_prefetch_idle(provider)

    assert provider._prefetch_pending is None
    assert _METRICS._snapshot()["prefetch_cancelled"] > cancelled_before
    provider.shutdown()


def test_queue_prefetch_rejects_new_worker_after_shutdown_starts(tmp_path):
    provider = _provider_with_mock_config(tmp_path)
    provider._shutdown_started.set()

    provider.queue_prefetch("too late")

    assert provider._prefetch_threads == set()


def test_idle_prefetch_worker_is_reused_for_the_next_request(
    prefetch_provider, monkeypatch
):
    """A completed request leaves one worker ready for the next request."""
    provider = prefetch_provider
    calls: list[str] = []

    def retrieve(**kwargs):
        calls.append(kwargs["query"])
        return []

    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs", retrieve
    )

    provider.queue_prefetch("first request")
    assert _wait_for_prefetch_idle(provider)
    worker = provider._prefetch_worker
    assert worker is not None and worker.is_alive()

    provider.queue_prefetch("second request")
    assert _wait_for_prefetch_idle(provider)

    assert provider._prefetch_worker is worker
    assert calls == ["first request", "second request"]


def test_prefetch_worker_restarts_after_shutdown_and_reinitialize(
    tmp_path, monkeypatch, request
):
    """A new initialized generation owns a fresh worker after shutdown."""
    provider = CashewMemoryProvider()
    request.addfinalizer(provider.shutdown)
    calls: list[tuple[str, str]] = []

    def retrieve(**kwargs):
        calls.append((kwargs["query"], kwargs["db_path"]))
        return []

    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs", retrieve
    )

    provider.initialize("first-session", hermes_home=str(tmp_path))
    provider.queue_prefetch("first request")
    assert _wait_for_prefetch_idle(provider)
    first_worker = provider._prefetch_worker
    assert first_worker is not None and first_worker.is_alive()

    provider.shutdown()
    assert not first_worker.is_alive()
    assert provider._prefetch_threads == set()

    provider.initialize("second-session", hermes_home=str(tmp_path))
    provider.queue_prefetch("second request")
    assert _wait_for_prefetch_idle(provider)
    second_worker = provider._prefetch_worker

    assert second_worker is not None and second_worker.is_alive()
    assert second_worker is not first_worker
    assert provider._session_id == "second-session"
    assert [query for query, _ in calls] == ["first request", "second request"]

    provider.shutdown()
    assert not second_worker.is_alive()
    assert provider._prefetch_threads == set()


def test_shutdown_waits_for_accepted_prefetch_before_clearing_state(
    prefetch_provider, monkeypatch, request
):
    provider = prefetch_provider
    started = threading.Event()
    release = threading.Event()
    request.addfinalizer(release.set)

    def blocked_retrieval(**kwargs):
        started.set()
        assert release.wait(timeout=2.0)
        return []

    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs",
        blocked_retrieval,
        raising=False,
    )
    expected_db = provider._db_path
    provider.queue_prefetch("test query")
    assert started.wait(timeout=1.0)

    shutdown_thread = threading.Thread(target=provider.shutdown)
    shutdown_thread.start()
    assert provider._shutdown_started.wait(timeout=1.0)
    time.sleep(0.02)

    assert shutdown_thread.is_alive()
    assert provider._db_path == expected_db

    release.set()
    shutdown_thread.join(timeout=1.0)

    assert not shutdown_thread.is_alive()
    assert provider._db_path is None
    assert provider._config is None
    assert provider._prefetch_threads == set()


def test_shutdown_timeout_retains_state_until_prefetch_exits(
    prefetch_provider, monkeypatch, caplog, request
):
    provider = prefetch_provider
    provider._config.sync_queue_timeout = 0.05
    started = threading.Event()
    release = threading.Event()
    request.addfinalizer(release.set)

    def blocked_retrieval(**kwargs):
        started.set()
        assert release.wait(timeout=2.0)
        return []

    monkeypatch.setattr(
        "plugins.memory.cashew._vendor.core.retrieval.retrieve_recursive_bfs",
        blocked_retrieval,
        raising=False,
    )
    expected_db = provider._db_path
    provider.queue_prefetch("test query")
    assert started.wait(timeout=1.0)

    with caplog.at_level(logging.WARNING, logger="plugins.memory.cashew"):
        provider.shutdown()

    assert provider._db_path == expected_db
    assert provider._config is not None
    assert "prefetch worker(s) did not exit" in caplog.text

    release.set()
    deadline = time.monotonic() + 1.0
    while provider._db_path is not None and time.monotonic() < deadline:
        time.sleep(0.01)

    assert provider._db_path is None
    assert provider._config is None
    assert provider._prefetch_threads == set()
