"""Pure config + path-resolution helpers for the Cashew memory provider.

|This module has zero coupling to the Hermes ABC, the CashewMemoryProvider class,
|or the Cashew runtime. It owns:
|  - the 17-field runtime-backed config schema
  - the on-disk JSON layout under hermes_home (CONF-02, CONF-03)
  - the rule that every path derives from hermes_home (CONF-04)

CashewMemoryProvider in plugins/memory/cashew/__init__.py delegates to these
helpers; tests in tests/test_config_roundtrip.py exercise them directly.
"""

from __future__ import annotations

import builtins
import contextlib
import contextvars
import dataclasses
import errno
import json
import logging
import math
import os
import pathlib
import stat
import tempfile
import threading
from collections.abc import Iterator
from typing import Any, Callable, cast

import yaml

logger = logging.getLogger(__name__)

_AUXILIARY_PROMPT_LIMIT = 32_000
_AUXILIARY_PROMPT_PREFIX = 4_096
_AUXILIARY_MAX_TOKENS = 1_024
_AUXILIARY_DEADLINE_SECONDS = 30.0
_MAX_OUTSTANDING_AUXILIARY_CALLS = 4


@dataclasses.dataclass
class _AuxiliaryCallGate:
    """Shared admission state for every loader alias in this interpreter."""

    lock: threading.Lock = dataclasses.field(default_factory=threading.Lock)
    outstanding: int = 0


# Flat and bundled Hermes loaders can import this source under different package
# names. Keep the process-wide budget on builtins so those aliases cannot each
# admit their own set of late backend threads.
_AUXILIARY_GATE_KEY = "_hermes_cashew_auxiliary_call_gate_v1"
_auxiliary_gate = builtins.__dict__.setdefault(
    _AUXILIARY_GATE_KEY, _AuxiliaryCallGate()
)
if not (hasattr(_auxiliary_gate, "lock") and hasattr(_auxiliary_gate, "outstanding")):
    # The private key is only ever populated above. Retain a defensive repair
    # for a hostile or stale interpreter, while normal loader aliases use the
    # atomic setdefault path and therefore share one gate.
    _auxiliary_gate = _AuxiliaryCallGate()
    builtins.__dict__[_AUXILIARY_GATE_KEY] = _auxiliary_gate
_AUXILIARY_CALL_GATE = cast(_AuxiliaryCallGate, _auxiliary_gate)

_CONFIG_SAVE_LOCK = threading.RLock()
"""Serialize in-process config writes before taking the profile lock."""

CONFIG_FILENAME: str = "cashew.json"
"""The flat-layout JSON file save_config writes under hermes_home."""

DEFAULTS: dict[str, Any] = {
    # Core paths, models, and device selection
    "cashew_db_path": "cashew/brain.db",
    "embedding_model": "thenlper/gte-large",
    "embedding_device": "cpu",
    "recall_k": 5,
    "sync_queue_timeout": 30.0,
    # Domain labels
    "user_domain": "user",
    "ai_domain": "ai",
    # Runtime behavior switches
    "auto_extraction": True,
    "think_cycles": True,
    "sleep_cycles": True,
    # LLM integration — "memory" selects auxiliary.memory when that role is
    # explicitly configured in Hermes config.yaml. Cashew never writes that
    # host config, so a fresh profile stays heuristic-only.
    "llm_aux_role": "memory",
    "think_interval": 10,
    # Prefetch warmup
    "prefetch_k": 3,
    "prefetch_cues": 3,
    # Sleep cycle cron scheduling (2)
    "sleep_schedule": "every 12h",
    "sleep_max_nodes": 2000,
    # Feature flags for experimental behavior gating.
    # Agents and users can toggle these to opt into experimental features
    # without affecting stable code paths. All default to false.
    "_features": {
        "experimental_batch_sync": False,
    },
}

# Removed from the runtime surface after a full deprecation cycle. This list is
# used only to prune obsolete values from existing cashew.json files on save.
REMOVED_LEGACY_CONFIG_KEYS: frozenset[str] = frozenset(
    {
        "default_domain",
        "auto_classify",
        "domain_classifications",
        "domain_separation_enabled",
        "token_budget",
        "walk_depth",
        "similarity_threshold",
        "access_weight",
        "temporal_weight",
        "clustering_eps",
        "clustering_min_samples",
        "novelty_threshold",
        "max_think_iterations",
        "think_cycle_nodes",
        "gc_mode",
        "gc_threshold",
        "gc_grace_days",
        "gc_protect_types",
        "gc_think_cycle_penalty",
        "decay_pruning",
        "pattern_detection",
    }
)


@dataclasses.dataclass(frozen=True)
class CashewConfig:
    """Typed view over the 17 behavior-backed Cashew adapter settings."""

    cashew_db_path: str = DEFAULTS["cashew_db_path"]
    embedding_model: str = DEFAULTS["embedding_model"]
    embedding_device: str = DEFAULTS["embedding_device"]
    recall_k: int = DEFAULTS["recall_k"]
    sync_queue_timeout: float = DEFAULTS["sync_queue_timeout"]
    # Domain labels
    user_domain: str = DEFAULTS["user_domain"]
    ai_domain: str = DEFAULTS["ai_domain"]
    # Runtime behavior switches
    auto_extraction: bool = DEFAULTS["auto_extraction"]
    think_cycles: bool = DEFAULTS["think_cycles"]
    sleep_cycles: bool = DEFAULTS["sleep_cycles"]
    # LLM integration
    llm_aux_role: str | None = DEFAULTS["llm_aux_role"]
    think_interval: int = DEFAULTS["think_interval"]
    # Prefetch warmup
    prefetch_k: int = DEFAULTS["prefetch_k"]
    prefetch_cues: int = DEFAULTS["prefetch_cues"]
    # Sleep cycle cron scheduling
    sleep_schedule: str = DEFAULTS["sleep_schedule"]
    sleep_max_nodes: int = DEFAULTS["sleep_max_nodes"]
    # Feature flags
    _features: dict[str, bool] = dataclasses.field(
        default_factory=lambda: dict(DEFAULTS["_features"])
    )


def is_feature_enabled(config: CashewConfig, flag: str) -> bool:
    """Check whether an experimental feature flag is enabled.

    Feature flags are stored in the ``_features`` dict of the config.
    Unknown flags default to False. This allows agents to ship new
    behavior behind a toggle without affecting the stable code path.

    Example:
        if is_feature_enabled(config, "experimental_batch_sync"):
            _batch_drain(queue, config)

    Flags are configured in cashew.json:
        {"_features": {"experimental_batch_sync": true}}
    """
    return config._features.get(flag, False)


def _env_var_name(key: str) -> str:
    """Derive the CASHEW_* environment variable name for a config key.

    Rule: strip 'cashew_' prefix if present, uppercase, prepend 'CASHEW_'.
    Examples: 'cashew_db_path' → 'CASHEW_DB_PATH', 'user_domain' → 'CASHEW_USER_DOMAIN'.
    """
    suffix = key.removeprefix("cashew_")
    return f"CASHEW_{suffix.upper()}"


def get_user_domain(config: CashewConfig) -> str:
    """Return the configured user domain label (replaces hardcoded 'user')."""
    return config.user_domain


def get_ai_domain(config: CashewConfig) -> str:
    """Return the configured AI domain label (replaces hardcoded 'ai')."""
    return config.ai_domain


ENV_VAR_MAP: dict[str, str] = {key: _env_var_name(key) for key in DEFAULTS}
"""Mapping from config key to its CASHEW_* environment variable name."""


_COUNT_RANGES: dict[str, tuple[int, int]] = {
    "recall_k": (1, 20),
    "think_interval": (0, 10_000),
    "prefetch_k": (1, 20),
    "prefetch_cues": (0, 20),
    "sleep_max_nodes": (1, 2_000),
}
_BOOL_FIELDS = {"auto_extraction", "think_cycles", "sleep_cycles"}
_NONEMPTY_STRING_FIELDS = {
    "embedding_model",
    "embedding_device",
    "user_domain",
    "ai_domain",
}


def _invalid_value(key: str, expectation: str) -> ValueError:
    """Build concise config errors without including untrusted values."""
    return ValueError(f"{key} must be {expectation}")


def _validate_nonempty_string(key: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _invalid_value(key, "a non-empty string")
    return value


def _validate_count(key: str, value: Any) -> int:
    lower, upper = _COUNT_RANGES[key]
    if type(value) is not int or not lower <= value <= upper:
        raise _invalid_value(key, f"an integer from {lower} to {upper}")
    return value


def _validate_timeout(value: Any) -> float:
    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
        or not 0 <= value <= 300
    ):
        raise _invalid_value("sync_queue_timeout", "a finite number from 0 to 300")
    return float(value)


def _validate_features(value: Any) -> dict[str, bool]:
    if not isinstance(value, dict):
        raise _invalid_value("_features", "a JSON object of boolean feature flags")
    if any(not isinstance(name, str) or not name for name in value):
        raise _invalid_value("_features", "an object with non-empty string flag names")
    if any(type(enabled) is not bool for enabled in value.values()):
        raise _invalid_value("_features", "an object of boolean feature flags")
    # Retired experiment: accept old profiles without advertising or running
    # the unbounded retrieval race. Preserve unrelated feature flags.
    return {
        name: enabled
        for name, enabled in value.items()
        if name != "experimental_parallel_retrieval"
    }


def _validate_field(key: str, value: Any, hermes_home: pathlib.Path) -> Any:
    """Validate and normalize one persisted runtime setting."""
    if key == "cashew_db_path":
        value = _validate_nonempty_string(key, value)
        resolve_db_path(hermes_home, value)
        return value

    if key in _NONEMPTY_STRING_FIELDS:
        return _validate_nonempty_string(key, value)

    if key == "llm_aux_role":
        if value is not None and not isinstance(value, str):
            raise _invalid_value(key, "a string, empty string, or null")
        return value

    if key == "sleep_schedule":
        if not isinstance(value, str):
            raise _invalid_value(key, "a string")
        return value

    if key in _BOOL_FIELDS:
        if type(value) is not bool:
            raise _invalid_value(key, "a boolean")
        return value

    if key in _COUNT_RANGES:
        return _validate_count(key, value)

    if key == "sync_queue_timeout":
        return _validate_timeout(value)

    if key == "_features":
        return _validate_features(value)

    raise AssertionError(f"Unhandled Cashew config field: {key}")


def _validate_config_values(
    values: dict[str, Any], hermes_home: pathlib.Path
) -> dict[str, Any]:
    """Validate all known fields and return a normalized dataclass payload."""
    return {key: _validate_field(key, values[key], hermes_home) for key in DEFAULTS}


def _coerce_environment_value(key: str, value: str) -> Any:
    """Parse one CASHEW_* override before normal field validation."""
    default = DEFAULTS[key]
    if isinstance(default, bool):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
        raise ValueError("invalid boolean")
    if isinstance(default, int):
        return int(value)
    if isinstance(default, float):
        return float(value)
    if key == "_features":
        parsed = json.loads(value)
        if not isinstance(parsed, dict):
            raise ValueError("invalid feature object")
        return parsed
    return value


@contextlib.contextmanager
def _exclusive_config_lock(path: pathlib.Path) -> Iterator[None]:
    """Hold a stable profile-local advisory lock for a complete read/replace."""
    import fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f".{path.name}.lock")
    with _CONFIG_SAVE_LOCK:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def _read_existing_config(path: pathlib.Path) -> dict[str, Any]:
    """Read an existing config without turning corruption into data loss."""
    if not path.exists():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(
            f"Cannot save Cashew config because {path} is not valid JSON; "
            "correct the file before saving."
        ) from exc
    if not isinstance(loaded, dict):
        raise ValueError(
            f"Cannot save Cashew config because {path} must contain a JSON object."
        )
    return loaded


def _fsync_directory(directory: pathlib.Path) -> None:
    """Persist an atomic replacement's directory entry before reporting success."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    directory_fd = os.open(directory, flags)
    try:
        try:
            os.fsync(directory_fd)
        except OSError as exc:
            if exc.errno not in {errno.EINVAL, errno.ENOTSUP, errno.EPERM}:
                raise
            logger.warning(
                "Directory fsync is unsupported for %s; configuration replacement "
                "completed but directory-entry durability is filesystem-dependent",
                directory,
            )
    finally:
        os.close(directory_fd)


def _atomic_write_config(path: pathlib.Path, contents: str) -> None:
    """Write config through a unique same-directory temporary file and replace."""
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temp_path = pathlib.Path(temp_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_path, mode)
        os.replace(temp_path, path)
        _fsync_directory(path.parent)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise


def get_config_schema() -> list[dict[str, Any]]:
    """Return the list-of-field-descriptors Hermes uses to drive `hermes memory setup`.

    Each element is a dict with keys: `key`, `description`, `default`, `env_var`.
    All fields have defaults — no required-from-user fields.
    """
    schema = [
        {
            "key": "cashew_db_path",
            "description": (
                "Path to the Cashew SQLite brain DB, relative to hermes_home. "
                "Absolute paths are rejected to preserve profile isolation."
            ),
            "default": DEFAULTS["cashew_db_path"],
            "env_var": _env_var_name("cashew_db_path"),
        },
        {
            "key": "embedding_model",
            "description": "Sentence-transformers model identifier Cashew loads on first use.",
            "default": DEFAULTS["embedding_model"],
            "env_var": _env_var_name("embedding_model"),
        },
        {
            "key": "embedding_device",
            "description": (
                "Sentence-transformers device. Defaults to 'cpu' for process "
                "stability; use 'auto', 'mps', 'cuda', or a device index only "
                "after validating that backend in your environment."
            ),
            "default": DEFAULTS["embedding_device"],
            "env_var": _env_var_name("embedding_device"),
        },
        {
            "key": "recall_k",
            "description": "How many context fragments prefetch() requests from Cashew per turn.",
            "default": DEFAULTS["recall_k"],
            "env_var": _env_var_name("recall_k"),
        },
        {
            "key": "sync_queue_timeout",
            "description": (
                "Bounded join timeout (seconds) shutdown() applies when draining the sync queue."
            ),
            "default": DEFAULTS["sync_queue_timeout"],
            "env_var": _env_var_name("sync_queue_timeout"),
        },
        {
            "key": "user_domain",
            "description": "Domain label for user-created nodes (replaces hardcoded 'user').",
            "default": DEFAULTS["user_domain"],
            "env_var": _env_var_name("user_domain"),
        },
        {
            "key": "ai_domain",
            "description": "Domain label for AI-generated nodes (replaces hardcoded 'ai').",
            "default": DEFAULTS["ai_domain"],
            "env_var": _env_var_name("ai_domain"),
        },
        {
            "key": "auto_extraction",
            "description": "Enable automatic knowledge extraction from conversation turns.",
            "default": DEFAULTS["auto_extraction"],
            "env_var": _env_var_name("auto_extraction"),
        },
        {
            "key": "think_cycles",
            "description": "Enable autonomous think cycles for cross-domain connection discovery.",
            "default": DEFAULTS["think_cycles"],
            "env_var": _env_var_name("think_cycles"),
        },
        {
            "key": "sleep_cycles",
            "description": "Enable sleep cycles for deep graph consolidation.",
            "default": DEFAULTS["sleep_cycles"],
            "env_var": _env_var_name("sleep_cycles"),
        },
        {
            "key": "llm_aux_role",
            "description": (
                "Hermes auxiliary role for LLM-powered operations "
                "(think cycles, sleep synthesis, LLM extraction). "
                "Defaults to 'memory', which reads an explicitly configured "
                "auxiliary.memory entry in Hermes config.yaml. Set to null "
                "or empty string to disable LLM "
                "extraction and use heuristic-only mode."
            ),
            "default": DEFAULTS["llm_aux_role"],
            "env_var": _env_var_name("llm_aux_role"),
        },
        {
            "key": "think_interval",
            "description": (
                "Number of sync turns between think cycles. When an LLM is "
                "configured (via llm_aux_role), the plugin runs upstream "
                "think_cycle() every N turns to discover cross-domain "
                "connections and generate insight nodes. Set to 0 to disable."
            ),
            "default": DEFAULTS["think_interval"],
            "env_var": _env_var_name("think_interval"),
        },
        {
            "key": "prefetch_k",
            "description": (
                "Number of results to retrieve per cue during background "
                "prefetch warmup. Higher values warm more context but cost "
                "more vector searches."
            ),
            "default": DEFAULTS["prefetch_k"],
            "env_var": _env_var_name("prefetch_k"),
        },
        {
            "key": "prefetch_cues",
            "description": (
                "Number of LLM-extracted search cues for prefetch warmup "
                "(0 to disable LLM cues, using raw query only). Only applies "
                "when llm_aux_role is configured."
            ),
            "default": DEFAULTS["prefetch_cues"],
            "env_var": _env_var_name("prefetch_cues"),
        },
        {
            "key": "sleep_schedule",
            "description": (
                "Cron schedule expression or interval string for the sleep cycle. "
                "Set to empty string to disable cron-based scheduling entirely. "
                "Examples: 'every 30m', '0 */2 * * *', 'every 1h'. "
                "The sleep cycle runs as a no_agent cron script — no LLM overhead per tick."
            ),
            "default": DEFAULTS["sleep_schedule"],
            "env_var": _env_var_name("sleep_schedule"),
        },
        {
            "key": "sleep_max_nodes",
            "description": (
                "Maximum number of nodes to cross-link in a single sleep cycle. "
                "Higher values converge faster but take longer per tick. "
                "Previously hardcoded at 2000."
            ),
            "default": DEFAULTS["sleep_max_nodes"],
            "env_var": _env_var_name("sleep_max_nodes"),
        },
        {
            "key": "_features",
            "description": (
                "Experimental feature flags as a boolean key-value object. "
                "Flags are off by default; enable individually to opt into "
                "new behavior. See README Feature Flags section for available keys."
            ),
            "default": DEFAULTS["_features"],
            "env_var": "",
        },
    ]
    return schema


def _read_cashew_config(hermes_home: pathlib.Path) -> CashewConfig | None:
    """Read cashew.json and return a CashewConfig, or None if absent/unparseable."""
    cashew_path = resolve_config_path(hermes_home)
    if not cashew_path.exists():
        logger.debug(
            "cashew.json not found at %s; cannot resolve model_fn", cashew_path
        )
        return None
    try:
        return load_config(hermes_home)
    except Exception:
        logger.warning(
            "Failed to load cashew.json from %s; cannot resolve model_fn",
            cashew_path,
            exc_info=True,
        )
        return None


def _raw_role_mapping(role: str) -> bool:
    """True only when the active profile explicitly enables one auxiliary role.

    Hermes treats an absent task as an ``auto`` route. Cashew deliberately does
    not: an absent, null, or malformed role is heuristic-only and must never
    discover a provider through an implicit fallback.
    """
    try:
        from hermes_cli.config import read_raw_config_readonly

        raw = read_raw_config_readonly()
    except Exception:
        logger.debug(
            "Cashew auxiliary role check could not read the active Hermes profile; "
            "using heuristic extraction (reason=profile_config_unavailable)"
        )
        return False
    if not isinstance(raw, dict):
        return False
    auxiliary = raw.get("auxiliary")
    if not isinstance(auxiliary, dict):
        return False
    mapping = auxiliary.get(role)
    if not isinstance(mapping, dict):
        return False
    # A mapping with no explicit provider is an implicit host ``auto`` route.
    # Cashew permits ``provider: auto`` as an intentional opt-in, but rejects
    # missing/empty selectors and malformed scalar route fields before Hermes
    # has any opportunity to auto-route them.
    provider = mapping.get("provider")
    if not isinstance(provider, str) or not provider.strip():
        return False
    if "model" in mapping and (
        not isinstance(mapping["model"], str) or not mapping["model"].strip()
    ):
        return False
    for field in (
        "base_url",
        "api_key",
        "key_env",
        "api_key_env",
        "api_mode",
    ):
        if (
            field in mapping
            and mapping[field] is not None
            and not isinstance(mapping[field], str)
        ):
            return False
    return True


def _is_plugin_disabled(plugins: Any, spellings: frozenset[str]) -> bool:
    """Return True when ``plugins`` disables ``spellings`` or is malformed."""
    if not isinstance(plugins, dict):
        return True
    disabled = plugins.get("disabled")
    if disabled is not None:
        if not isinstance(disabled, list) or any(
            not isinstance(item, str) for item in disabled
        ):
            return True
        if spellings & {item.strip() for item in disabled if item.strip()}:
            return True
    entries = plugins.get("entries")
    if entries is None:
        return False
    if not isinstance(entries, dict):
        return True
    for name in spellings:
        entry = entries.get(name)
        if entry is None:
            continue
        if not isinstance(entry, dict) or entry.get("enabled") is False:
            return True
    return False


def _is_provider_config_active(
    raw: Any,
    provider_name: str = "cashew",
    plugin_spellings: frozenset[str] | None = None,
) -> bool:
    """Return True only when host config selects and activates ``provider_name``.

    Fails closed on missing, empty, or malformed host config sections so
    scheduled maintenance never writes while the provider is off, replaced by
    another provider, or explicitly disabled as a plugin.
    """
    if not isinstance(raw, dict):
        return False
    memory = raw.get("memory")
    if not isinstance(memory, dict):
        return False
    selected = memory.get("provider")
    if not isinstance(selected, str) or selected.strip() != provider_name:
        return False

    spellings = plugin_spellings or frozenset(
        {provider_name, f"plugins/{provider_name}"}
    )
    plugins = raw.get("plugins")
    if plugins is not None and _is_plugin_disabled(plugins, spellings):
        return False
    return True


def _validate_host_config_file(config_path: pathlib.Path) -> bool:
    """Fail closed if an existing host config.yaml cannot be read or parsed.

    Pinned Hermes ``load_config_readonly()`` can retain a stale last-known-good
    snapshot in-process when ``config.yaml`` becomes unparseable, and its
    ``(mtime_ns, size)`` cache can serve a cached entry if permissions change
    without altering mtime or size. Validating the current file directly
    ensures maintenance never proceeds when current configuration cannot be
    reliably validated, without creating ``.corrupt.*.bak`` side effects.
    """
    if not os.path.lexists(config_path):
        return True
    try:
        with open(config_path, encoding="utf-8") as handle:
            parsed = yaml.safe_load(handle)
    except Exception:
        return False
    return parsed is None or isinstance(parsed, dict)


def is_memory_provider_active(
    hermes_home: str | os.PathLike[str],
    provider_name: str = "cashew",
    *,
    expected_origin: pathlib.Path | None = None,
) -> bool:
    """Check Hermes profile config through the host seam for active selection.

    Returns True only when the target Hermes profile selects ``provider_name``
    as its effective ``memory.provider`` and does not park or disable the
    plugin. When supplied, ``expected_origin`` must also match the directory
    selected by host discovery for this profile. Fails closed when the host
    profile scope or config reader is unavailable, raises, cannot validate the
    current ``config.yaml``, or reports a last-known-good fallback.
    """
    try:
        from hermes_constants import (
            reset_hermes_home_override,
            set_hermes_home_override,
        )
    except Exception:
        logger.debug(
            "Cashew provider activation check could not scope the Hermes profile "
            "(reason=profile_scope_unavailable)"
        )
        return False

    home_path = pathlib.Path(hermes_home)
    token = set_hermes_home_override(home_path)
    try:
        try:
            import hermes_cli.config as host_config

            config_path_fn = getattr(host_config, "get_config_path", None)
            config_path = (
                pathlib.Path(config_path_fn())
                if callable(config_path_fn)
                else home_path / "config.yaml"
            )
            if not _validate_host_config_file(config_path):
                logger.debug(
                    "Cashew provider activation check failed on current config.yaml "
                    "(reason=profile_config_invalid)"
                )
                return False

            reader = getattr(host_config, "load_config_readonly", None) or getattr(
                host_config, "read_raw_config_readonly", None
            )
            if not callable(reader):
                logger.debug(
                    "Cashew provider activation check found no readonly host config reader "
                    "(reason=profile_config_unavailable)"
                )
                return False
            raw = reader()
            parse_failure_probe = getattr(
                host_config, "get_active_config_parse_failure", None
            )
            if callable(parse_failure_probe) and parse_failure_probe():
                logger.debug(
                    "Cashew provider activation check refused last-known-good config "
                    "(reason=profile_config_parse_failure)"
                )
                return False
        except Exception:
            logger.debug(
                "Cashew provider activation check could not read the active Hermes profile "
                "(reason=profile_config_unavailable)"
            )
            return False

        if not _is_provider_config_active(raw, provider_name=provider_name):
            return False

        try:
            import plugins.memory as host_memory_plugins

            parked_notice = getattr(host_memory_plugins, "parked_provider_notice", None)
            if callable(parked_notice) and parked_notice(provider_name):
                return False
            if expected_origin is not None:
                finder = getattr(host_memory_plugins, "find_provider_dir", None)
                selected = finder(provider_name) if callable(finder) else None
                if selected is None or selected.resolve() != expected_origin.resolve():
                    return False
        except ImportError:
            return expected_origin is None
        except Exception:
            logger.debug(
                "Cashew provider activation check failed on host plugin activation seam "
                "(reason=plugin_activation_unavailable)"
            )
            return False

        return True
    finally:
        reset_hermes_home_override(token)


def spawn_context_thread(
    target: Callable[[], None],
    *,
    name: str,
    daemon: bool = True,
) -> threading.Thread:
    """Create an unstarted thread that preserves the caller's ``contextvars``.

    Delegates to Hermes' ``agent.memory_provider.spawn_context_thread`` when
    available so background workers follow the host threading contract; falls
    back to ``contextvars.copy_context()`` on standalone or older hosts.
    """
    try:
        from agent.memory_provider import (
            spawn_context_thread as host_spawn_context_thread,
        )
    except ImportError:
        host_spawn_context_thread = None
    if callable(host_spawn_context_thread):
        return cast(
            threading.Thread,
            host_spawn_context_thread(target, name=name, daemon=daemon),
        )
    captured = contextvars.copy_context()
    return threading.Thread(
        target=lambda: captured.copy().run(target),
        name=name,
        daemon=daemon,
    )


def _trim_auxiliary_prompt(prompt: str) -> str:
    """Keep instructions and recent context within the fixed provider budget."""
    if len(prompt) <= _AUXILIARY_PROMPT_LIMIT:
        return prompt
    marker = "\n\n[Cashew truncated older prompt content.]\n\n"
    prefix = prompt[:_AUXILIARY_PROMPT_PREFIX]
    suffix_size = _AUXILIARY_PROMPT_LIMIT - len(prefix) - len(marker)
    return prefix + marker + prompt[-suffix_size:]


def _claim_auxiliary_call() -> bool:
    """Claim one process-wide late-call slot without queueing."""
    with _AUXILIARY_CALL_GATE.lock:
        if _AUXILIARY_CALL_GATE.outstanding >= _MAX_OUTSTANDING_AUXILIARY_CALLS:
            return False
        _AUXILIARY_CALL_GATE.outstanding += 1
        return True


def _release_auxiliary_call() -> None:
    """Release one process-wide late-call slot after its backend actually exits."""
    with _AUXILIARY_CALL_GATE.lock:
        _AUXILIARY_CALL_GATE.outstanding -= 1


def _message_content(response: Any, role: str) -> str:
    """Return validated response text while preserving upstream fallback semantics."""
    try:
        choices = response.choices
        message = choices[0].message
        content = message.content
    except (AttributeError, IndexError, TypeError):
        logger.warning("llm_aux_role=%r: provider returned malformed response", role)
        return ""
    if content is None:
        logger.warning("llm_aux_role=%r: provider returned null content", role)
        return ""
    if not isinstance(content, str):
        logger.warning("llm_aux_role=%r: provider returned non-text content", role)
        return ""
    if not content.strip():
        logger.info("llm_aux_role=%r: provider returned empty content", role)
        return ""
    return content


@dataclasses.dataclass
class _BoundedAuxiliaryModel:
    """One callable's gate around at most one non-cancellable host request."""

    hermes_home: pathlib.Path
    role: str
    _lock: threading.Lock = dataclasses.field(default_factory=threading.Lock)
    _active: bool = False
    _closed: bool = False

    def close(self) -> None:
        """Reject future calls; an already-running daemon owns only its local result."""
        with self._lock:
            self._closed = True

    def __call__(self, prompt: str) -> str:
        bounded_prompt = _trim_auxiliary_prompt(prompt)
        done = threading.Event()
        result: dict[str, str] = {"text": ""}
        finished = False
        with self._lock:
            if self._closed or self._active:
                logger.info(
                    "llm_aux_role=%r: request skipped while another call is active",
                    self.role,
                )
                return ""
            if not _claim_auxiliary_call():
                logger.warning(
                    "llm_aux_role=%r: global auxiliary call cap reached", self.role
                )
                return ""
            self._active = True

        def _finish() -> None:
            """Release this callable and its global permit exactly once."""
            nonlocal finished
            with self._lock:
                if finished:
                    return
                finished = True
                self._active = False
            _release_auxiliary_call()
            done.set()

        def _run() -> None:
            try:
                from hermes_constants import (
                    reset_hermes_home_override,
                    set_hermes_home_override,
                )

                token = set_hermes_home_override(self.hermes_home)
                try:
                    # The check and resolver execute inside the bounded worker so
                    # a role edited to null after initialization cannot auto-route.
                    if not _raw_role_mapping(self.role):
                        logger.info(
                            "llm_aux_role=%r: role is disabled or absent", self.role
                        )
                        return
                    from agent.auxiliary_client import get_text_auxiliary_client

                    client, model = get_text_auxiliary_client(self.role)
                    if client is None or not isinstance(model, str) or not model:
                        logger.warning(
                            "llm_aux_role=%r: Hermes could not resolve a client; "
                            "using heuristic extraction",
                            self.role,
                        )
                        return
                    response = client.chat.completions.create(
                        model=model,
                        messages=[{"role": "user", "content": bounded_prompt}],
                        max_tokens=_AUXILIARY_MAX_TOKENS,
                        timeout=_AUXILIARY_DEADLINE_SECONDS,
                    )
                    result["text"] = _message_content(response, self.role)
                finally:
                    reset_hermes_home_override(token)
            except Exception:
                logger.warning(
                    "Cashew auxiliary request failed; using heuristic extraction "
                    "(reason=request_failed)"
                )
            finally:
                _finish()

        try:
            worker = spawn_context_thread(
                _run,
                name="cashew-auxiliary-call",
                daemon=True,
            )
            worker.start()
        except Exception:
            _finish()
            logger.warning(
                "Cashew auxiliary worker could not start; using heuristic extraction "
                "(reason=worker_start_failed)"
            )
            return ""
        if not done.wait(_AUXILIARY_DEADLINE_SECONDS):
            logger.warning(
                "llm_aux_role=%r: request exceeded %.0fs; future calls wait for "
                "the active backend to finish",
                self.role,
                _AUXILIARY_DEADLINE_SECONDS,
            )
            return ""
        return result["text"]


def resolve_model_fn(
    hermes_home: pathlib.Path,
    config: CashewConfig | None = None,
) -> Callable[[str], str] | None:
    """Return a bounded, profile-scoped Hermes auxiliary callable.

    The host owns provider routing, credentials, and transports. Cashew makes
    one direct request per call through that resolved client so it can enforce
    a caller deadline without the host task retry/fallback ladder.
    """
    # Resolve llm_aux_role from config
    if config is None:
        config = _read_cashew_config(hermes_home)
    if config is None:
        return None

    role = config.llm_aux_role
    if not role:
        logger.debug("llm_aux_role not set; heuristic-only mode — no model_fn")
        return None

    try:
        from hermes_constants import (
            reset_hermes_home_override,
            set_hermes_home_override,
        )

        token = set_hermes_home_override(hermes_home)
        try:
            enabled = _raw_role_mapping(role)
        finally:
            reset_hermes_home_override(token)
    except Exception:
        logger.debug(
            "Cashew auxiliary profile scope is unavailable; using heuristic extraction "
            "(reason=profile_scope_unavailable)"
        )
        return None
    if not enabled:
        logger.info(
            "llm_aux_role=%r is not explicitly enabled; heuristic-only mode", role
        )
        return None

    bounded = _BoundedAuxiliaryModel(pathlib.Path(hermes_home), role)

    def _model_fn(prompt: str) -> str:
        return bounded(prompt)

    setattr(_model_fn, "_cashew_close", bounded.close)
    return _model_fn


def resolve_config_path(hermes_home: str | os.PathLike[str]) -> pathlib.Path:
    """Return the path Cashew's flat-layout config file lives at: $HERMES_HOME/cashew.json."""
    return pathlib.Path(hermes_home) / CONFIG_FILENAME


def resolve_db_path(
    hermes_home: str | os.PathLike[str], db_path_value: str
) -> pathlib.Path:
    """Resolve the Cashew DB path under hermes_home.

    `db_path_value` is the user-configured string from `cashew_db_path`. Absolute
    paths are REJECTED with `ValueError` to preserve profile isolation
    (CONF-04). The default `cashew/brain.db` resolves to
    `$HERMES_HOME/cashew/brain.db`.
    """
    if pathlib.PurePath(db_path_value).is_absolute():
        raise ValueError(
            f"cashew_db_path must be relative to hermes_home; got absolute path {db_path_value!r}. "
            "Configure a relative path (e.g. 'cashew/brain.db') instead."
        )

    home = pathlib.Path(hermes_home).resolve()
    candidate = (home / db_path_value).resolve()
    try:
        candidate.relative_to(home)
    except ValueError as exc:
        raise ValueError(
            "cashew_db_path must stay within hermes_home; "
            f"got path {db_path_value!r} which resolves outside {str(home)!r}."
        ) from exc
    return candidate


def load_config(hermes_home: str | os.PathLike[str]) -> CashewConfig:
    """Read $HERMES_HOME/cashew.json and return a fully-populated CashewConfig.

    Missing keys are filled from DEFAULTS. If the file does not exist, returns
    `CashewConfig(**DEFAULTS)` — callers that need to distinguish "no file" from
    "default values" should use `resolve_config_path(...).exists()` directly.

    CASHEW_* environment variables override corresponding config keys with
    validated type coercion. Invalid overrides are logged without their values
    and leave the JSON/default value in place.
    """
    home = pathlib.Path(hermes_home)
    path = resolve_config_path(home)
    if not path.exists():
        merged: dict[str, Any] = dict(DEFAULTS)
    else:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(
                f"{path} must contain a JSON object, got {type(raw).__name__}"
            )
        merged = {**DEFAULTS, **raw}

    for key in DEFAULTS:
        env_name = ENV_VAR_MAP[key]
        env_val = os.environ.get(env_name)
        if env_val is not None:
            try:
                candidate = _coerce_environment_value(key, env_val)
                merged[key] = _validate_field(key, candidate, home)
            except (TypeError, ValueError, json.JSONDecodeError):
                logger.warning(
                    "Ignoring invalid value for environment variable %s", env_name
                )

    known_values = {key: merged[key] for key in DEFAULTS}
    return CashewConfig(**_validate_config_values(known_values, home))


def effective_config_snapshot(config: CashewConfig) -> dict[str, Any]:
    """Return a JSON-safe copy of an already validated effective config.

    Cron jobs run in a separate process whose environment is not necessarily
    the one that initialized the provider.  Registration persists this complete
    snapshot in the generated script so the job cannot silently fall back to
    raw JSON defaults or a different set of ``CASHEW_*`` overrides.
    """
    return dataclasses.asdict(config)


def _validate_effective_config_snapshot(
    home: pathlib.Path, snapshot: Any
) -> CashewConfig:
    """Validate a complete effective-config snapshot without cron side effects."""
    if not isinstance(snapshot, dict) or set(snapshot) != set(DEFAULTS):
        raise ValueError("Cashew cron configuration snapshot is malformed")
    values = {key: snapshot[key] for key in DEFAULTS}
    return CashewConfig(**_validate_config_values(values, home))


def _reconcile_and_guard_legacy_cron_snapshot(
    home: pathlib.Path, config: CashewConfig
) -> CashewConfig:
    """Protect upgraded profiles whose on-disk cron script predates the active check.

    When a user upgrades Cashew while the provider is inactive in Hermes,
    ``initialize()`` is not called and the previously generated script in
    ``$HERMES_HOME/scripts/cashew-sleep-cycle.py`` may lack the host activation
    check. On its next tick (which imports this upgraded module under
    ``_hermes_cashew_cron_impl``), reconcile the existing owned job/script in
    place and fail closed before the legacy script starts an embedding worker
    or writes to the graph.
    """
    script_dest = home / "scripts" / "cashew-sleep-cycle.py"
    try:
        is_legacy_script = (
            script_dest.is_file()
            and "is_memory_provider_active"
            not in script_dest.read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError):
        is_legacy_script = False

    if is_legacy_script:
        try:
            from .cron_reconcile import reconcile_existing_sleep_cron

            reconcile_existing_sleep_cron(
                home, implementation=pathlib.Path(__file__).parent.resolve()
            )
        except Exception:
            logger.debug(
                "Cashew legacy cron script self-reconciliation skipped", exc_info=True
            )

    # The file may have been replaced after this invocation began. Its contents
    # determine whether to refresh it, never whether this process may run.
    if not is_memory_provider_active(home):
        return dataclasses.replace(config, sleep_cycles=False)
    return config


def load_effective_config_snapshot(
    hermes_home: str | os.PathLike[str], snapshot: Any
) -> CashewConfig:
    """Validate a complete effective-config snapshot embedded by registration.

    The snapshot is deliberately strict: accepting a partial or expanded
    mapping would make an old or hand-edited generated cron script silently
    acquire defaults that its registering provider did not use.
    """
    home = pathlib.Path(hermes_home)
    config = _validate_effective_config_snapshot(home, snapshot)
    if __package__ == "_hermes_cashew_cron_impl":
        return _reconcile_and_guard_legacy_cron_snapshot(home, config)
    return config


def generate_default_config(hermes_home: str | os.PathLike[str]) -> pathlib.Path:
    """Write a default cashew.json if none exists.

    Creates the config file at $HERMES_HOME/cashew.json with all DEFAULTS,
    so subsequent is_available() checks find it. Existing files are never
    overwritten — this is a one-time bootstrap on first load.

    Returns the path written, or the existing path if file already existed.
    """
    path = resolve_config_path(hermes_home)
    if path.exists():
        return path
    with _exclusive_config_lock(path):
        # Setup may have created the file while bootstrap waited for the lock.
        if path.exists():
            return path
        return _save_config_locked(dict(DEFAULTS), pathlib.Path(hermes_home), path)


def _save_config_locked(
    values: dict[str, Any], home: pathlib.Path, path: pathlib.Path
) -> pathlib.Path:
    known = set(DEFAULTS)
    existing = {
        key: value
        for key, value in _read_existing_config(path).items()
        if key not in REMOVED_LEGACY_CONFIG_KEYS
    }
    merged: dict[str, Any] = {**DEFAULTS, **existing}
    for key, value in values.items():
        if key in known:
            merged[key] = value
    validated = _validate_config_values({key: merged[key] for key in DEFAULTS}, home)
    merged.update(validated)
    contents = json.dumps(merged, indent=2, sort_keys=True) + "\n"
    _atomic_write_config(path, contents)
    logger.debug("wrote cashew config to %s", path)
    return path


def save_config(
    values: dict[str, Any], hermes_home: str | os.PathLike[str]
) -> pathlib.Path:
    """Persist the provider config to $HERMES_HOME/cashew.json (CONF-02).

    Preserves unknown keys from existing files, except for the explicitly
    removed legacy settings. Unknown keys in `values` are dropped.
    Returns the path written.

    Writes are UTF-8, 2-space indent, sorted keys, trailing newline — stable
    diff-friendly format. A profile-local stable lock serializes writers; each
    writer re-reads under that lock, so non-overlapping updates are retained and
    the last completed write wins for the same key. The replacement is atomic,
    and malformed existing JSON is left untouched for correction.
    """
    home = pathlib.Path(hermes_home)
    path = resolve_config_path(home)
    with _exclusive_config_lock(path):
        return _save_config_locked(values, home, path)
