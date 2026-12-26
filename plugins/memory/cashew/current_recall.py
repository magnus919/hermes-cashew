"""Read optional profile-owner attestations without following source paths."""

from __future__ import annotations

import inspect
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_MAX_BYTES = 64 * 1024
_MAX_RECORDS = 32
_MAX_GROUP_BYTES = 128
_TIMESTAMP = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-5][0-9])"
)


@dataclass(frozen=True)
class OwnerRecord:
    content: str
    referent_time: str
    source_file: str | None
    fact_group: str


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        key.encode("utf-8")
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def _read(home: Path) -> bytes:
    directory_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    root = os.open(home, directory_flags)
    try:
        directory = os.open("cashew", directory_flags, dir_fd=root)
        try:
            folder = os.fstat(directory)
            if folder.st_uid != os.geteuid() or folder.st_mode & 0o022:
                return b""
            flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            with os.fdopen(
                os.open("current-recall.json", flags, dir_fd=directory), "rb"
            ) as stream:
                info = os.fstat(stream.fileno())
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or info.st_mode & 0o022
                    or info.st_nlink != 1
                    or info.st_size > _MAX_BYTES
                ):
                    return b""
                raw = stream.read(_MAX_BYTES + 1)
                after = os.fstat(stream.fileno())
                if (info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                    after.st_size,
                    after.st_mtime_ns,
                    after.st_ctime_ns,
                ):
                    return b""
                return raw
        finally:
            os.close(directory)
    finally:
        os.close(root)


def _validated_record(value: Any, now: datetime) -> OwnerRecord:
    if not isinstance(value, dict) or set(value) != {
        "content",
        "referent_time",
        "source_file",
        "fact_group",
    }:
        raise ValueError("unexpected record shape")
    content = value["content"]
    date = value["referent_time"]
    source = value["source_file"]
    group = value["fact_group"]
    if (
        not isinstance(content, str)
        or not content
        or not isinstance(date, str)
        or len(date) > 40
        or not _TIMESTAMP.fullmatch(date)
        or not (source is None or isinstance(source, str))
        or not isinstance(group, str)
        or not group
        or group != group.strip()
        or not group.isprintable()
        or len(group.encode("utf-8")) > _MAX_GROUP_BYTES
    ):
        raise ValueError("invalid record fields")
    iso_date = date[:-1] + "+00:00" if date.endswith("Z") else date
    if datetime.fromisoformat(iso_date) > now:
        raise ValueError("future date")
    content.encode("utf-8")
    if source is not None:
        source.encode("utf-8")
    return OwnerRecord(content, date, source, group)


def read_owner_evidence(home: Path | None, graph: Path) -> dict[str, OwnerRecord]:
    """Return a single validated snapshot, or no attestations on any failure."""
    if home is None:
        return {}
    try:
        home = home.resolve(strict=True)
        relative = graph.resolve(strict=True).relative_to(home).as_posix()
        raw = _read(home)
        if not raw or len(raw) > _MAX_BYTES:
            return {}
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
        if (
            not isinstance(data, dict)
            or set(data) != {"version", "graph", "records"}
            or type(data["version"]) is not int
            or data["version"] != 1
            or data["graph"] != relative
        ):
            return {}
        records = data["records"]
        if (
            not isinstance(records, dict)
            or "" in records
            or len(records) > _MAX_RECORDS
        ):
            return {}
        now = datetime.now(timezone.utc)
        return {
            node_id: _validated_record(value, now) for node_id, value in records.items()
        }
    except (AttributeError, OSError, OverflowError, RuntimeError, ValueError):
        return {}


def trusted_recall_kwargs(
    home: Path | None, graph: Path, query: str, *, warm_probe: bool = False
) -> dict[str, Any]:
    """Use the engine's intent and contract; older engines keep ordinary recall."""
    from ._vendor.core import retrieval

    intent = getattr(retrieval, "current_topic", None)
    evidence_type = getattr(retrieval, "CurrentRecallEvidence", None)
    if not callable(intent) or not callable(evidence_type):
        return {}
    topic = intent(query)
    if not isinstance(topic, str) or not topic:
        return {}
    try:
        parameters = inspect.signature(retrieval.retrieve_recursive_bfs).parameters
        evidence_parameter = parameters.get("trusted_evidence")
        group_parameter = inspect.signature(evidence_type).parameters.get("fact_group")
    except (TypeError, ValueError):
        return {}
    if (
        evidence_parameter is None
        or evidence_parameter.kind is not inspect.Parameter.KEYWORD_ONLY
        or group_parameter is None
        or group_parameter.kind is inspect.Parameter.POSITIONAL_ONLY
    ):
        return {}
    if warm_probe:
        probe_parameter = parameters.get("probe_only")
        if (
            probe_parameter is None
            or probe_parameter.kind is not inspect.Parameter.KEYWORD_ONLY
        ):
            return {}
    records = read_owner_evidence(home, graph)
    if sum(record.fact_group == topic for record in records.values()) < 2:
        return {}
    kwargs: dict[str, Any] = {
        "trusted_evidence": {
            node_id: evidence_type(
                record.content,
                record.referent_time,
                record.source_file,
                fact_group=record.fact_group,
            )
            for node_id, record in records.items()
        }
    }
    if warm_probe:
        kwargs["probe_only"] = True
    return kwargs
