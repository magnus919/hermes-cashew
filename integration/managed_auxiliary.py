"""Prove that Cashew's auxiliary worker honors real Hermes profile scopes."""

from __future__ import annotations

import importlib
import inspect
import os
from pathlib import Path
from threading import current_thread
from types import SimpleNamespace
from unittest.mock import patch


def check_scoped_auxiliary(home: Path) -> None:
    from agent import auxiliary_client
    from agent.runtime_scope import bind_profile_scope
    from agent.secret_scope import (
        UnscopedSecretError,
        get_secret,
        reset_multiplex_context,
        reset_secret_scope,
        set_multiplex_context,
        set_secret_scope,
    )
    from hermes_constants import get_hermes_home

    from plugins.memory import load_memory_provider

    provider = load_memory_provider("cashew", register_skills=False)
    assert provider is not None
    origin = Path(inspect.getfile(type(provider))).resolve()
    assert origin.is_relative_to(home / "plugins" / "cashew"), origin
    config = importlib.import_module(f"{type(provider).__module__}.config")
    a, b = (home / "profiles" / profile for profile in ("aux-a", "aux-b"))
    for profile in (a, b):
        profile.mkdir(parents=True)
        (profile / "config.yaml").write_text(
            "auxiliary:\n  memory:\n    provider: custom\n    model: managed-fixture\n",
            encoding="utf-8",
        )

    key = "CASHEW_INTEGRATION_SERVICE_TOKEN"
    credentials = {a: "fixture-a", b: "fixture-b"}
    driver = current_thread()
    resolved: list[Path] = []
    sent: list[Path] = []
    mismatched_scope: list[Path] = []

    class FakeCompletions:
        def create(self, **kwargs):
            assert kwargs["model"] == "managed-fixture"
            sent.append(Path(get_hermes_home()).resolve())
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(message=SimpleNamespace(content="fixture response"))
                ]
            )

    def resolve(task: str):
        assert task == "memory"
        assert current_thread() is not driver
        scoped_home = Path(get_hermes_home()).resolve()
        resolved.append(scoped_home)
        try:
            credential = get_secret(key)
        except UnscopedSecretError:
            return None, None
        if credential is None:
            return None, None
        if credential != credentials.get(scoped_home):
            mismatched_scope.append(scoped_home)
            return None, None
        return (
            SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions())),
            "managed-fixture",
        )

    multiplex = set_multiplex_context(True)
    try:
        with patch.object(
            auxiliary_client, "get_text_auxiliary_client", side_effect=resolve
        ):
            models = {
                profile: config.resolve_model_fn(
                    profile, config.CashewConfig(llm_aux_role="memory")
                )
                for profile in (a, b)
            }
            assert all(models.values())
            assert models[a]("without a scope") == ""
            for profile in (a, b, a):
                with bind_profile_scope(profile):
                    scope = set_secret_scope(
                        {key: credentials[profile]}, profile_home=str(profile)
                    )
                    try:
                        assert get_secret(key) == credentials[profile]
                        other = b if profile == a else a
                        assert models[profile]("scoped turn") == "fixture response"
                        assert models[other]("wrong profile") == ""
                    finally:
                        reset_secret_scope(scope)
            assert sent == [a, b, a], sent
            assert not mismatched_scope, mismatched_scope
            (a / "config.yaml").write_text(
                "auxiliary:\n  memory: null\n", encoding="utf-8"
            )
            before = len(resolved)
            with bind_profile_scope(a):
                scope = set_secret_scope({key: credentials[a]}, profile_home=str(a))
                try:
                    assert models[a]("role removed") == ""
                finally:
                    reset_secret_scope(scope)
            assert len(resolved) == before
    finally:
        reset_multiplex_context(multiplex)
    print(
        "PASS Hermes scoped auxiliary worker: interleaved profiles and fail-closed fallback"
    )


if __name__ == "__main__":
    check_scoped_auxiliary(Path(os.environ["HERMES_HOME"]).resolve())
