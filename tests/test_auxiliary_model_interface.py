"""Hermes auxiliary-model boundary tests for the Cashew adapter."""

from __future__ import annotations

import builtins
import contextvars
import importlib.util
import logging
import sqlite3
import sys
import threading
import time
import types
from types import SimpleNamespace
from typing import Any

import pytest

import plugins.memory.cashew.config as config_module
from plugins.memory.cashew.config import CashewConfig, resolve_model_fn


class _FakeClient:
    def __init__(self, responder):
        self._responder = responder
        self.calls: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._responder(kwargs)


def _response(content: Any) -> SimpleNamespace:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


@pytest.fixture
def fake_host(monkeypatch):
    """Install only the public Hermes interfaces the adapter consumes."""
    active_home: contextvars.ContextVar[str | None] = contextvars.ContextVar(
        "fake_hermes_home", default=None
    )
    profiles: dict[str, dict[str, Any]] = {}
    resolved_homes: list[str | None] = []
    resets: list[object] = []
    client_holder: dict[str, Any] = {"client": None, "model": "fake-model"}

    constants = types.ModuleType("hermes_constants")

    def set_home(path):
        return active_home.set(str(path))

    def reset_home(token):
        resets.append(token)
        active_home.reset(token)

    constants.set_hermes_home_override = set_home
    constants.reset_hermes_home_override = reset_home

    hermes_cli = types.ModuleType("hermes_cli")
    hermes_cli.__path__ = []
    host_config = types.ModuleType("hermes_cli.config")
    host_config.read_raw_config_readonly = lambda: profiles.get(active_home.get(), {})

    aux = types.ModuleType("agent.auxiliary_client")

    def get_text_auxiliary_client(role):
        resolved_homes.append(active_home.get())
        return client_holder["client"], client_holder["model"]

    aux.get_text_auxiliary_client = get_text_auxiliary_client

    monkeypatch.setitem(sys.modules, "hermes_constants", constants)
    monkeypatch.setitem(sys.modules, "hermes_cli", hermes_cli)
    monkeypatch.setitem(sys.modules, "hermes_cli.config", host_config)
    monkeypatch.setitem(sys.modules, "agent.auxiliary_client", aux)
    return SimpleNamespace(
        active_home=active_home,
        profiles=profiles,
        resolved_homes=resolved_homes,
        resets=resets,
        client_holder=client_holder,
        host_config=host_config,
    )


def _enabled_model(fake_host, home, client):
    fake_host.profiles[str(home)] = {"auxiliary": {"memory": {"provider": "fake"}}}
    fake_host.client_holder["client"] = client
    model_fn = resolve_model_fn(home, CashewConfig(llm_aux_role="memory"))
    assert model_fn is not None
    return model_fn


def test_resolver_uses_profile_scoped_host_client_and_fixed_bounds(fake_host, tmp_path):
    client = _FakeClient(lambda _: _response("[]"))
    model_fn = _enabled_model(fake_host, tmp_path, client)

    assert model_fn("extract this") == "[]"
    assert fake_host.resolved_homes == [str(tmp_path)]
    assert fake_host.active_home.get() is None
    assert fake_host.resets
    assert client.calls == [
        {
            "model": "fake-model",
            "messages": [{"role": "user", "content": "extract this"}],
            "max_tokens": config_module._AUXILIARY_MAX_TOKENS,
            "timeout": config_module._AUXILIARY_DEADLINE_SECONDS,
        }
    ]


def test_prompt_budget_preserves_instructions_and_recent_context(fake_host, tmp_path):
    client = _FakeClient(lambda _: _response("[]"))
    model_fn = _enabled_model(fake_host, tmp_path, client)
    prompt = "I" * config_module._AUXILIARY_PROMPT_PREFIX + "middle" * 9_000 + "R" * 64

    assert model_fn(prompt) == "[]"
    sent_prompt = client.calls[0]["messages"][0]["content"]
    assert len(sent_prompt) == config_module._AUXILIARY_PROMPT_LIMIT
    assert sent_prompt.startswith("I" * config_module._AUXILIARY_PROMPT_PREFIX)
    assert "[Cashew truncated older prompt content.]" in sent_prompt
    assert sent_prompt.endswith("R" * 64)


def test_role_changed_to_null_after_closure_never_auto_routes(fake_host, tmp_path):
    client = _FakeClient(lambda _: _response("[]"))
    model_fn = _enabled_model(fake_host, tmp_path, client)
    fake_host.profiles[str(tmp_path)]["auxiliary"]["memory"] = None

    assert model_fn("must not call") == ""
    assert fake_host.resolved_homes == []
    assert client.calls == []


@pytest.mark.parametrize(
    "mapping",
    [
        {},
        {"model": None},
        {"provider": ""},
        {"provider": 42},
        {"provider": "auto", "model": None},
        {"provider": "fake", "api_key": 1},
    ],
)
def test_malformed_role_mapping_never_reaches_host_resolver(
    fake_host, tmp_path, mapping
):
    fake_host.profiles[str(tmp_path)] = {"auxiliary": {"memory": mapping}}
    fake_host.client_holder["client"] = _FakeClient(lambda _: _response("[]"))

    assert resolve_model_fn(tmp_path, CashewConfig(llm_aux_role="memory")) is None
    assert fake_host.resolved_homes == []


def test_explicit_auto_role_is_an_allowed_host_opt_in(fake_host, tmp_path):
    client = _FakeClient(lambda _: _response("[]"))
    fake_host.profiles[str(tmp_path)] = {"auxiliary": {"memory": {"provider": "auto"}}}
    fake_host.client_holder["client"] = client

    model_fn = resolve_model_fn(tmp_path, CashewConfig(llm_aux_role="memory"))

    assert model_fn is not None
    assert model_fn("explicit auto") == "[]"
    assert fake_host.resolved_homes == [str(tmp_path)]


def test_optional_host_route_fields_accept_null(fake_host, tmp_path):
    fake_host.profiles[str(tmp_path)] = {
        "auxiliary": {
            "memory": {
                "provider": "auto",
                "base_url": None,
                "api_key": None,
                "key_env": None,
            }
        }
    }
    fake_host.client_holder["client"] = _FakeClient(lambda _: _response("[]"))

    assert resolve_model_fn(tmp_path, CashewConfig(llm_aux_role="memory")) is not None


def test_raw_config_and_request_exceptions_do_not_log_payloads(
    fake_host, tmp_path, caplog
):
    raw_secret = "profile=/private/secret api-key=do-not-log"
    request_secret = "prompt=do-not-log-this-content api-key=also-secret"
    client = _FakeClient(lambda _: (_ for _ in ()).throw(RuntimeError(request_secret)))
    model_fn = _enabled_model(fake_host, tmp_path, client)

    assert model_fn("do-not-log-this-content") == ""
    fake_host.host_config.read_raw_config_readonly = lambda: (_ for _ in ()).throw(
        RuntimeError(raw_secret)
    )
    assert model_fn("another private prompt") == ""

    assert raw_secret not in caplog.text
    assert request_secret not in caplog.text
    assert "another private prompt" not in caplog.text


def test_failed_request_resets_profile_context_and_does_not_log_prompt(
    fake_host, tmp_path, caplog
):
    secret_prompt = "do-not-log-this-sensitive-prompt"
    model_fn = _enabled_model(
        fake_host,
        tmp_path,
        _FakeClient(lambda _: (_ for _ in ()).throw(RuntimeError("transport failed"))),
    )

    assert model_fn(secret_prompt) == ""
    assert fake_host.active_home.get() is None
    assert fake_host.resets
    assert secret_prompt not in caplog.text


def test_closing_callable_rejects_new_calls(fake_host, tmp_path):
    client = _FakeClient(lambda _: _response("[]"))
    model_fn = _enabled_model(fake_host, tmp_path, client)

    close = getattr(model_fn, "_cashew_close")
    close()

    assert model_fn("after shutdown") == ""
    assert client.calls == []


@pytest.mark.parametrize("failure", ["constructor", "start"])
def test_thread_admission_failure_releases_gate_and_allows_recovery(
    fake_host, tmp_path, monkeypatch, caplog, failure
):
    client = _FakeClient(lambda _: _response("[]"))
    model_fn = _enabled_model(fake_host, tmp_path, client)
    monkeypatch.setattr(config_module._AUXILIARY_CALL_GATE, "outstanding", 0)
    original_thread = config_module.threading.Thread

    if failure == "constructor":
        monkeypatch.setattr(
            config_module.threading,
            "Thread",
            lambda **_: (_ for _ in ()).throw(RuntimeError("secret start failure")),
        )
    else:

        class StartFails:
            def __init__(self, **_):
                pass

            def start(self):
                raise RuntimeError("secret start failure")

        monkeypatch.setattr(config_module.threading, "Thread", StartFails)

    assert model_fn("private request") == ""
    assert config_module._AUXILIARY_CALL_GATE.outstanding == 0
    assert "secret start failure" not in caplog.text

    monkeypatch.setattr(config_module.threading, "Thread", original_thread)
    assert model_fn("recovery") == "[]"
    assert config_module._AUXILIARY_CALL_GATE.outstanding == 0


def test_loader_aliases_share_the_process_wide_gate(monkeypatch):
    alias_name = "_cashew_config_loader_alias"
    spec = importlib.util.spec_from_file_location(alias_name, config_module.__file__)
    assert spec is not None and spec.loader is not None
    alias = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, alias_name, alias)
    spec.loader.exec_module(alias)

    assert alias._AUXILIARY_CALL_GATE is config_module._AUXILIARY_CALL_GATE
    monkeypatch.setattr(config_module._AUXILIARY_CALL_GATE, "outstanding", 0)
    for _ in range(config_module._MAX_OUTSTANDING_AUXILIARY_CALLS):
        assert alias._claim_auxiliary_call()
    assert not config_module._claim_auxiliary_call()
    for _ in range(config_module._MAX_OUTSTANDING_AUXILIARY_CALLS):
        config_module._release_auxiliary_call()


def test_concurrent_loader_aliases_atomically_share_new_gate(monkeypatch):
    prior = builtins.__dict__.pop(config_module._AUXILIARY_GATE_KEY, None)
    barrier = threading.Barrier(2)
    gates = []

    def load_alias(index):
        name = f"_cashew_concurrent_alias_{index}"
        spec = importlib.util.spec_from_file_location(name, config_module.__file__)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        barrier.wait(timeout=1)
        spec.loader.exec_module(module)
        gates.append(module._AUXILIARY_CALL_GATE)

    threads = [threading.Thread(target=load_alias, args=(index,)) for index in range(2)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=1)
            assert not thread.is_alive()
        assert len(gates) == 2
        assert gates[0] is gates[1]
    finally:
        if prior is not None:
            builtins.__dict__[config_module._AUXILIARY_GATE_KEY] = prior
        else:
            builtins.__dict__.pop(config_module._AUXILIARY_GATE_KEY, None)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (None, "null content"),
        ("", "empty content"),
        ("   ", "empty content"),
        (42, "non-text content"),
    ],
)
def test_non_json_content_outcomes_are_operationally_distinct(
    fake_host, tmp_path, caplog, content, reason
):
    caplog.set_level(logging.INFO)
    model_fn = _enabled_model(
        fake_host, tmp_path, _FakeClient(lambda _: _response(content))
    )

    assert model_fn("extract") == ""
    assert reason in caplog.text


def test_malformed_response_is_not_coerced_to_text(fake_host, tmp_path, caplog):
    model_fn = _enabled_model(fake_host, tmp_path, _FakeClient(lambda _: object()))

    assert model_fn("extract") == ""
    assert "malformed response" in caplog.text


def test_valid_empty_json_is_preserved_for_upstream(fake_host, tmp_path):
    model_fn = _enabled_model(
        fake_host, tmp_path, _FakeClient(lambda _: _response("[]"))
    )
    assert model_fn("extract") == "[]"


def test_process_wide_gate_caps_hung_calls_across_new_closures(
    fake_host, tmp_path, monkeypatch
):
    monkeypatch.setattr(config_module, "_AUXILIARY_DEADLINE_SECONDS", 0.02)
    monkeypatch.setattr(config_module._AUXILIARY_CALL_GATE, "outstanding", 0)
    started = threading.Event()
    release = threading.Event()
    calls = 0
    calls_lock = threading.Lock()

    def block(_):
        nonlocal calls
        with calls_lock:
            calls += 1
            if calls >= config_module._MAX_OUTSTANDING_AUXILIARY_CALLS:
                started.set()
        release.wait(timeout=2)
        return _response("[]")

    client = _FakeClient(block)
    functions = [_enabled_model(fake_host, tmp_path, client) for _ in range(100)]
    try:
        for model_fn in functions:
            assert model_fn("hung") == ""

        assert started.wait(timeout=1)
        assert calls == config_module._MAX_OUTSTANDING_AUXILIARY_CALLS
        assert (
            config_module._AUXILIARY_CALL_GATE.outstanding
            == config_module._MAX_OUTSTANDING_AUXILIARY_CALLS
        )

        release.set()
        deadline = time.monotonic() + 1
        while (
            config_module._AUXILIARY_CALL_GATE.outstanding
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        assert config_module._AUXILIARY_CALL_GATE.outstanding == 0

        assert functions[0]("recovered") == "[]"
        assert calls == config_module._MAX_OUTSTANDING_AUXILIARY_CALLS + 1
    finally:
        release.set()
        deadline = time.monotonic() + 1
        while (
            config_module._AUXILIARY_CALL_GATE.outstanding
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)


def test_empty_response_uses_upstream_heuristic_while_json_array_does_not(
    fake_host, tmp_path, monkeypatch
):
    from plugins.memory.cashew._vendor.core import session as session

    monkeypatch.setattr(session, "embed_nodes", lambda _: None)
    monkeypatch.setattr(session, "_find_similar_nodes", lambda *_: [])
    fallback_calls: list[str] = []

    def fallback(_):
        fallback_calls.append("called")
        return [{"content": "heuristic fallback fact", "type": "observation"}]

    monkeypatch.setattr(session, "_extract_with_heuristics", fallback)
    empty_model = _enabled_model(
        fake_host, tmp_path, _FakeClient(lambda _: _response(""))
    )
    empty_db = tmp_path / "empty.db"
    empty = session.end_session(
        str(empty_db), "s", "conversation long enough", empty_model
    )
    assert len(empty.new_nodes) == 1
    with sqlite3.connect(empty_db) as conn:
        assert (
            conn.execute("SELECT content FROM thought_nodes").fetchone()[0]
            == "heuristic fallback fact"
        )
    assert fallback_calls == ["called"]

    fallback_calls.clear()
    json_model = _enabled_model(
        fake_host, tmp_path, _FakeClient(lambda _: _response("[]"))
    )
    json_db = tmp_path / "json.db"
    empty = session.end_session(
        str(json_db), "s", "conversation long enough", json_model
    )
    assert empty.new_nodes == []
    assert fallback_calls == []


class _UnscopedSecretError(RuntimeError):
    """Test double matching Hermes' fail-closed UnscopedSecretError."""


@pytest.fixture
def scoped_secret_host(monkeypatch):
    """Fake Hermes host requiring a matching profile secret scope on client resolution.

    Models Hermes' single-contextvar runtime scope where ``set_hermes_home_override``
    keeps the active secret scope only when the bound profile matches the requested
    ``hermes_home`` and clears/rejects cross-profile credential inheritance.
    """
    scope_var: contextvars.ContextVar[tuple[str, dict[str, str]] | None] = (
        contextvars.ContextVar("fake_hermes_secret_scope", default=None)
    )
    active_home: contextvars.ContextVar[str | None] = contextvars.ContextVar(
        "fake_hermes_scoped_home", default=None
    )
    profiles: dict[str, dict[str, Any]] = {}
    observed_calls: list[tuple[str | None, str | None, str]] = []
    client_factory: dict[str, Any] = {
        "builder": lambda home, secret: _FakeClient(lambda _: _response(f"ok:{secret}"))
    }

    constants = types.ModuleType("hermes_constants")

    def set_home(path):
        target = str(path)
        home_token = active_home.set(target)
        current = scope_var.get()
        # Never allow a routed call for profile A to inherit profile B's secrets.
        if current is not None and current[0] != target:
            scope_token = scope_var.set(None)
        else:
            scope_token = None
        return (home_token, scope_token)

    def reset_home(token):
        home_token, scope_token = token
        if scope_token is not None:
            scope_var.reset(scope_token)
        active_home.reset(home_token)

    constants.set_hermes_home_override = set_home
    constants.reset_hermes_home_override = reset_home

    hermes_cli = types.ModuleType("hermes_cli")
    hermes_cli.__path__ = []
    host_config = types.ModuleType("hermes_cli.config")
    host_config.read_raw_config_readonly = lambda: profiles.get(active_home.get(), {})

    def get_secret(key: str) -> str:
        scope = scope_var.get()
        if scope is None:
            raise _UnscopedSecretError(f"no secret scope bound for {key}")
        bound_home, secrets = scope
        if active_home.get() not in (None, bound_home):
            raise _UnscopedSecretError(
                f"scope home {bound_home} does not match active home {active_home.get()}"
            )
        if key not in secrets:
            raise _UnscopedSecretError(f"missing secret {key}")
        return secrets[key]

    aux = types.ModuleType("agent.auxiliary_client")

    def get_text_auxiliary_client(role: str):
        secret = get_secret("SYNTHETIC_SERVICE_KEY")
        home = active_home.get()
        observed_calls.append((home, secret, role))
        return client_factory["builder"](home, secret), f"model-{secret}"

    aux.get_text_auxiliary_client = get_text_auxiliary_client

    monkeypatch.setitem(sys.modules, "hermes_constants", constants)
    monkeypatch.setitem(sys.modules, "hermes_cli", hermes_cli)
    monkeypatch.setitem(sys.modules, "hermes_cli.config", host_config)
    monkeypatch.setitem(sys.modules, "agent.auxiliary_client", aux)
    return SimpleNamespace(
        scope_var=scope_var,
        active_home=active_home,
        profiles=profiles,
        observed_calls=observed_calls,
        get_secret=get_secret,
        client_factory=client_factory,
    )


def test_auxiliary_worker_preserves_caller_secret_scope_and_fails_closed_when_unscoped(
    scoped_secret_host, tmp_path
):
    profile_home = tmp_path / "profile-a"
    scoped_secret_host.profiles[str(profile_home)] = {
        "auxiliary": {"memory": {"provider": "fake"}}
    }
    model_fn = resolve_model_fn(profile_home, CashewConfig(llm_aux_role="memory"))
    assert model_fn is not None

    # Unscoped call must fail closed (UnscopedSecretError -> heuristic fallback "").
    assert model_fn("unscoped prompt") == ""
    assert scoped_secret_host.observed_calls == []

    # Scoped call propagates the synthetic credential into the worker thread.
    token = scoped_secret_host.scope_var.set(
        (str(profile_home), {"SYNTHETIC_SERVICE_KEY": "cred-profile-a"})
    )
    try:
        assert (
            scoped_secret_host.get_secret("SYNTHETIC_SERVICE_KEY") == "cred-profile-a"
        )
        assert model_fn("scoped prompt") == "ok:cred-profile-a"
    finally:
        scoped_secret_host.scope_var.reset(token)

    assert scoped_secret_host.observed_calls == [
        (str(profile_home), "cred-profile-a", "memory")
    ]


def test_spawn_context_thread_prefers_hermes_host_helper(
    scoped_secret_host, tmp_path, monkeypatch
):
    profile_home = tmp_path / "profile-host-helper"
    scoped_secret_host.profiles[str(profile_home)] = {
        "auxiliary": {"memory": {"provider": "fake"}}
    }
    helper_names: list[str] = []

    def host_spawn_context_thread(target, *, name, daemon=True):
        helper_names.append(name)
        ctx = contextvars.copy_context()
        return threading.Thread(
            target=lambda: ctx.copy().run(target),
            name=name,
            daemon=daemon,
        )

    monkeypatch.setattr(
        sys.modules["agent.memory_provider"],
        "spawn_context_thread",
        host_spawn_context_thread,
        raising=False,
    )
    model_fn = resolve_model_fn(profile_home, CashewConfig(llm_aux_role="memory"))
    assert model_fn is not None

    token = scoped_secret_host.scope_var.set(
        (str(profile_home), {"SYNTHETIC_SERVICE_KEY": "cred-via-host-helper"})
    )
    try:
        assert model_fn("via helper") == "ok:cred-via-host-helper"
    finally:
        scoped_secret_host.scope_var.reset(token)

    assert helper_names == ["cashew-auxiliary-call"]


def test_interleaved_synthetic_profiles_never_inherit_each_others_credentials(
    scoped_secret_host, tmp_path
):
    home_a = tmp_path / "profile-a"
    home_b = tmp_path / "profile-b"
    scoped_secret_host.profiles[str(home_a)] = {
        "auxiliary": {"memory": {"provider": "fake"}}
    }
    scoped_secret_host.profiles[str(home_b)] = {
        "auxiliary": {"memory": {"provider": "fake"}}
    }
    model_a = resolve_model_fn(home_a, CashewConfig(llm_aux_role="memory"))
    model_b = resolve_model_fn(home_b, CashewConfig(llm_aux_role="memory"))
    assert model_a is not None and model_b is not None

    # Interleaved calls in each profile's own scope resolve their own secret.
    tok_a = scoped_secret_host.scope_var.set(
        (str(home_a), {"SYNTHETIC_SERVICE_KEY": "secret-a"})
    )
    try:
        assert model_a("from a") == "ok:secret-a"
        # Calling profile B's model from profile A's scope must NOT inherit secret-a.
        assert model_b("wrong scope") == ""
    finally:
        scoped_secret_host.scope_var.reset(tok_a)

    tok_b = scoped_secret_host.scope_var.set(
        (str(home_b), {"SYNTHETIC_SERVICE_KEY": "secret-b"})
    )
    try:
        assert model_b("from b") == "ok:secret-b"
        # Calling profile A's model from profile B's scope must NOT inherit secret-b.
        assert model_a("wrong scope") == ""
    finally:
        scoped_secret_host.scope_var.reset(tok_b)

    assert scoped_secret_host.observed_calls == [
        (str(home_a), "secret-a", "memory"),
        (str(home_b), "secret-b", "memory"),
    ]


@pytest.mark.parametrize(
    "auxiliary_config",
    [
        {},
        {"memory": None},
        {"memory": {}},
        {"memory": {"provider": ""}},
        {"memory": {"provider": 123}},
    ],
)
def test_scoped_missing_or_malformed_role_still_falls_back_to_heuristic(
    scoped_secret_host, tmp_path, auxiliary_config
):
    profile_home = tmp_path / "profile-bad-role"
    scoped_secret_host.profiles[str(profile_home)] = {"auxiliary": auxiliary_config}

    token = scoped_secret_host.scope_var.set(
        (str(profile_home), {"SYNTHETIC_SERVICE_KEY": "secret-unused"})
    )
    try:
        assert (
            resolve_model_fn(profile_home, CashewConfig(llm_aux_role="memory")) is None
        )
    finally:
        scoped_secret_host.scope_var.reset(token)

    assert scoped_secret_host.observed_calls == []


def test_scoped_auxiliary_worker_preserves_deadline_behavior(
    scoped_secret_host, tmp_path, monkeypatch
):
    monkeypatch.setattr(config_module, "_AUXILIARY_DEADLINE_SECONDS", 0.03)
    monkeypatch.setattr(config_module._AUXILIARY_CALL_GATE, "outstanding", 0)
    started = threading.Event()
    release = threading.Event()

    def slow_builder(home, secret):
        def _respond(_):
            started.set()
            release.wait(timeout=2)
            return _response(f"late:{secret}")

        return _FakeClient(_respond)

    scoped_secret_host.client_factory["builder"] = slow_builder
    profile_home = tmp_path / "profile-deadline"
    scoped_secret_host.profiles[str(profile_home)] = {
        "auxiliary": {"memory": {"provider": "fake"}}
    }
    model_fn = resolve_model_fn(profile_home, CashewConfig(llm_aux_role="memory"))
    assert model_fn is not None

    token = scoped_secret_host.scope_var.set(
        (str(profile_home), {"SYNTHETIC_SERVICE_KEY": "secret-deadline"})
    )
    try:
        assert model_fn("slow request") == ""
        assert started.wait(timeout=1)
        assert scoped_secret_host.observed_calls == [
            (str(profile_home), "secret-deadline", "memory")
        ]
    finally:
        scoped_secret_host.scope_var.reset(token)
        release.set()
        deadline = time.monotonic() + 1
        while (
            config_module._AUXILIARY_CALL_GATE.outstanding
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)

    assert config_module._AUXILIARY_CALL_GATE.outstanding == 0


def test_sync_and_prefetch_workers_preserve_scoped_credentials_and_isolate_turns(
    scoped_secret_host, tmp_path, monkeypatch
):
    from plugins.memory.cashew import CashewMemoryProvider
    from plugins.memory.cashew._vendor.core import session as core_session

    home_a = tmp_path / "sync-profile-a"
    home_b = tmp_path / "sync-profile-b"
    home_a.mkdir()
    home_b.mkdir()
    scoped_secret_host.profiles[str(home_a)] = {
        "auxiliary": {"memory": {"provider": "fake"}}
    }
    scoped_secret_host.profiles[str(home_b)] = {
        "auxiliary": {"memory": {"provider": "fake"}}
    }
    (home_a / "cashew.json").write_text('{"llm_aux_role": "memory"}', encoding="utf-8")
    (home_b / "cashew.json").write_text('{"llm_aux_role": "memory"}', encoding="utf-8")

    sync_outputs: list[str] = []
    prefetch_cues: list[str] = []
    sync_event = threading.Event()
    prefetch_event = threading.Event()

    def fake_end_session(db_path, session_id, conversation_text, model_fn=None):
        assert model_fn is not None
        sync_outputs.append(model_fn("sync extraction"))
        sync_event.set()
        return SimpleNamespace(new_nodes=[], new_edges=[], updated_nodes=[])

    monkeypatch.setattr(core_session, "end_session", fake_end_session)

    def _run_profile_checks(
        home: Any, session_id: str, turns: list[tuple[str | None, str, str]]
    ) -> None:
        provider = CashewMemoryProvider()
        provider.initialize(session_id, hermes_home=str(home))

        def _stub_prefetch(cue, request):
            prefetch_cues.append(cue)
            prefetch_event.set()
            return []

        monkeypatch.setattr(provider, "_prefetch_nodes_for_cue", _stub_prefetch)
        try:
            for secret, expected_sync, expected_cue in turns:
                sync_outputs.clear()
                prefetch_cues.clear()
                sync_event.clear()
                prefetch_event.clear()
                if secret is not None:
                    token = scoped_secret_host.scope_var.set(
                        (str(home), {"SYNTHETIC_SERVICE_KEY": secret})
                    )
                else:
                    token = None
                try:
                    provider.sync_turn(f"user-{secret}", f"assistant-{secret}")
                finally:
                    if token is not None:
                        scoped_secret_host.scope_var.reset(token)

                assert sync_event.wait(timeout=5)
                assert sync_outputs == [expected_sync]

                if secret is not None:
                    token = scoped_secret_host.scope_var.set(
                        (str(home), {"SYNTHETIC_SERVICE_KEY": secret})
                    )
                else:
                    token = None
                try:
                    provider.queue_prefetch(f"raw-query-{secret}")
                finally:
                    if token is not None:
                        scoped_secret_host.scope_var.reset(token)

                assert prefetch_event.wait(timeout=5)
                assert prefetch_cues == [expected_cue]
        finally:
            provider.shutdown()

    # Profile A: scoped turn -> rotated scoped turn -> unscoped fail-closed turn.
    _run_profile_checks(
        home_a,
        "sess-a",
        [
            ("worker-secret-a1", "ok:worker-secret-a1", "ok:worker-secret-a1"),
            ("worker-secret-a2", "ok:worker-secret-a2", "ok:worker-secret-a2"),
            (None, "", "raw-query-None"),
        ],
    )

    # Profile B: separate profile resolves its own scoped credentials cleanly.
    _run_profile_checks(
        home_b,
        "sess-b",
        [
            ("worker-secret-b1", "ok:worker-secret-b1", "ok:worker-secret-b1"),
        ],
    )
