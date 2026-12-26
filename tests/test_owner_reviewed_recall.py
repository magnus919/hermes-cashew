from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.memory.cashew import CashewMemoryProvider
from plugins.memory.cashew._vendor.core import retrieval
from plugins.memory.cashew.admission import current_admission
from plugins.memory.cashew.current_recall import read_owner_evidence

QUESTION = "What is the current postcard count?"
HISTORY = "What was the postcard count?"
OLD = "My postcard count is 17."
NEW = "My postcard count is 25."


def _file(home: Path) -> Path:
    return home / "cashew" / "current-recall.json"


def _records() -> dict:
    return {
        "old": {
            "content": OLD,
            "referent_time": "2026-01-01T00:00:00Z",
            "source_file": "unopened/source",
            "fact_group": "postcard count",
        },
        "new": {
            "content": NEW,
            "referent_time": "2026-02-01T00:00:00+00:00",
            "source_file": None,
            "fact_group": "postcard count",
        },
    }


def _write(home: Path, graph: str = "cashew/brain.db", records=None) -> Path:
    file = _file(home)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        json.dumps(
            {
                "version": 1,
                "graph": graph,
                "records": _records() if records is None else records,
            }
        ),
        encoding="utf-8",
    )
    return file


@pytest.mark.parametrize(
    "case",
    [
        "bad-json",
        "duplicate",
        "oversize",
        "too-many",
        "future",
        "no-zone",
        "bad-offset",
        "overflow-offset-hour",
        "bad-unicode",
        "missing-group",
        "blank-group",
        "oversize-group",
        "nonprintable-group",
        "untrimmed-group",
        "wrong-graph",
        "escapes",
        "file-symlink",
        "hardlink",
        "directory-symlink",
        "writable",
        "fifo",
    ],
)
def test_invalid_or_out_of_profile_evidence_is_never_loaded(tmp_path, case):
    import os

    home = tmp_path / "profile"
    graph = home / "custom" / "brain.sqlite"
    graph.parent.mkdir(parents=True)
    graph.touch()
    file = _write(home, "custom/brain.sqlite")
    assert set(read_owner_evidence(home, graph)) == {"old", "new"}

    records = _records()
    if case == "bad-json":
        file.write_bytes(b"{")
    elif case == "duplicate":
        file.write_bytes(
            file.read_bytes().replace(b'"version": 1', b'"version": 1, "version": 1')
        )
    elif case == "oversize":
        file.write_bytes(b" " * 65537)
    elif case == "too-many":
        _write(home, "custom/brain.sqlite", {str(i): records["old"] for i in range(33)})
    elif case in {"future", "no-zone", "bad-offset", "overflow-offset-hour"}:
        records["new"]["referent_time"] = {
            "future": "2999-01-01T00:00:00Z",
            "no-zone": "2026-01-01T00:00:00",
            "bad-offset": "2026-01-01T00:00:00+00:60",
            "overflow-offset-hour": "2026-01-01T00:00:00-24:00",
        }[case]
        _write(home, "custom/brain.sqlite", records)
    elif case == "bad-unicode":
        records["new"]["source_file"] = chr(0xD800)
        _write(home, "custom/brain.sqlite", records)
    elif case == "missing-group":
        del records["new"]["fact_group"]
        _write(home, "custom/brain.sqlite", records)
    elif case in {
        "blank-group",
        "oversize-group",
        "nonprintable-group",
        "untrimmed-group",
    }:
        records["new"]["fact_group"] = {
            "blank-group": " ",
            "oversize-group": "é" * 65,
            "nonprintable-group": "one\ntwo",
            "untrimmed-group": "postcard count ",
        }[case]
        _write(home, "custom/brain.sqlite", records)
    elif case in {"wrong-graph", "escapes"}:
        _write(home, "different.db" if case == "wrong-graph" else "../outside")
    elif case in {"file-symlink", "hardlink"}:
        target = tmp_path / "outside.json"
        file.rename(target)
        if case == "file-symlink":
            file.symlink_to(target)
        else:
            os.link(target, file)
    elif case == "directory-symlink":
        target = tmp_path / "outside"
        file.parent.rename(target)
        file.parent.symlink_to(target, target_is_directory=True)
    elif case == "writable":
        file.chmod(0o666)
    elif case == "fifo":
        file.unlink()
        os.mkfifo(file)
    assert read_owner_evidence(home, graph) == {}


def _wait_for_warm(provider: CashewMemoryProvider) -> None:
    with provider._prefetch_condition:
        assert provider._prefetch_condition.wait_for(
            lambda: (
                provider._prefetch_active_identity is None
                and provider._prefetch_pending_request is None
            ),
            timeout=5,
        )


def test_owner_file_is_used_in_admitted_recall_not_in_background_cues(
    tmp_path, monkeypatch
):
    @dataclass
    class Evidence:
        content: str
        referent_time: str
        source_file: str | None
        fact_group: str = field(kw_only=True)

    calls = []

    def backend(*, query, db_path, trusted_evidence=None, probe_only=False, **kwargs):
        assert current_admission().graph_path == Path(db_path)
        calls.append((query, trusted_evidence, probe_only))
        nodes = ["new", "old"] if trusted_evidence else ["old", "new"]
        return [
            SimpleNamespace(
                node_id=node_id,
                current_recall_verified=bool(trusted_evidence) and node_id == "new",
            )
            for node_id in nodes
        ]

    monkeypatch.setattr(retrieval, "CurrentRecallEvidence", Evidence, raising=False)
    monkeypatch.setattr(
        retrieval,
        "current_topic",
        lambda query: "postcard count" if query == QUESTION else None,
        raising=False,
    )
    monkeypatch.setattr(retrieval, "retrieve_recursive_bfs", backend)
    provider = CashewMemoryProvider()
    provider.save_config({"cashew_db_path": "custom/notes.db"}, str(tmp_path))
    provider.initialize("s", hermes_home=str(tmp_path))
    try:
        with closing(sqlite3.connect(provider._db_path)) as conn:
            conn.executemany(
                "INSERT INTO thought_nodes(id, content, node_type, domain, timestamp) "
                "VALUES (?, ?, 'fact', 'inventory', '2026-01-01')",
                [("old", OLD), ("new", NEW)],
            )
            conn.commit()
        assert not _file(tmp_path).exists()
        provider.queue_prefetch(QUESTION, session_id="s")
        _wait_for_warm(provider)
        assert calls == [(QUESTION, None, False)]

        file = _write(tmp_path, "custom/notes.db")
        recall = provider.prefetch(QUESTION, session_id="s")
        assert recall.index(NEW) < recall.index(OLD)
        assert calls[-1] == (
            QUESTION,
            {key: Evidence(**value) for key, value in _records().items()},
            True,
        )

        tool = json.loads(
            provider.handle_tool_call("cashew_query", {"query": QUESTION})
        )
        assert tool["context"].index(NEW) < tool["context"].index(OLD)
        historical = provider.prefetch(HISTORY, session_id="s")
        assert historical.index(OLD) < historical.index(NEW)
        assert calls[-1] == (HISTORY, None, False)
        with closing(sqlite3.connect(provider._db_path)) as conn:
            assert dict(conn.execute("SELECT id, access_count FROM thought_nodes")) == {
                "new": 3,
                "old": 3,
            }
        for query in (
            "What is the latest postcard count from February?",
            "Compare the current postcard count to February.",
        ):
            assert OLD in provider.prefetch(query, session_id="s")
            assert calls[-1] == (query, None, False)

        file.unlink()
        ordinary = provider.prefetch(QUESTION, session_id="s")
        assert ordinary.index(OLD) < ordinary.index(NEW)
        assert calls[-1] == (QUESTION, None, False)

        _write(tmp_path, "custom/notes.db")
        monkeypatch.delattr(retrieval, "CurrentRecallEvidence")
        ordinary = provider.prefetch(QUESTION, session_id="s")
        assert ordinary.index(OLD) < ordinary.index(NEW)
        assert calls[-1] == (QUESTION, None, False)
    finally:
        provider.shutdown()


@pytest.mark.parametrize(
    "case", ["stale", "wrong-topic", "partial", "removed", "verified"]
)
def test_warm_foreground_needs_verified_leader(tmp_path, monkeypatch, case):
    @dataclass
    class Evidence:
        content: str
        referent_time: str
        source_file: str | None
        fact_group: str = field(kw_only=True)

    calls = []

    def backend(*, query, db_path, trusted_evidence=None, probe_only=False, **kwargs):
        assert current_admission().graph_path == Path(db_path)
        calls.append((query, trusted_evidence, probe_only))
        if query == QUESTION:
            # The cold leader is already current in the verified case, even
            # though ordinary fuzzy warming latched onto the older value.
            verified = case == "verified" and bool(trusted_evidence)
            return [
                SimpleNamespace(
                    node_id="new" if case == "verified" else "old",
                    current_recall_verified=verified,
                )
            ]
        return [SimpleNamespace(node_id="old" if case == "verified" else "new")]

    monkeypatch.setattr(retrieval, "CurrentRecallEvidence", Evidence, raising=False)
    monkeypatch.setattr(
        retrieval,
        "current_topic",
        lambda query: "postcard count" if query == QUESTION else None,
        raising=False,
    )
    monkeypatch.setattr(retrieval, "retrieve_recursive_bfs", backend)
    provider = CashewMemoryProvider()
    provider.initialize("s", hermes_home=str(tmp_path))
    try:
        with closing(sqlite3.connect(provider._db_path)) as conn:
            conn.executemany(
                "INSERT INTO thought_nodes(id, content, node_type, domain, timestamp) "
                "VALUES (?, ?, 'fact', 'inventory', '2026-01-01')",
                [("old", OLD), ("new", NEW)],
            )
            conn.commit()

        def counts():
            with closing(sqlite3.connect(provider._db_path)) as conn:
                return dict(conn.execute("SELECT id, access_count FROM thought_nodes"))

        cue = "postcard count"
        baseline = counts()
        provider.queue_prefetch(cue, session_id="s")
        _wait_for_warm(provider)
        plain = provider.prefetch(QUESTION, session_id="s")
        assert (OLD if case == "verified" else NEW) in plain
        assert counts() == baseline

        records = _records()
        if case == "stale":
            for record in records.values():
                record["content"] += " (previous version)"
        elif case == "wrong-topic":
            for record in records.values():
                record["fact_group"] = "postcard postage"
        elif case == "partial":
            del records["new"]
        file = _write(tmp_path, records=records)
        provider.queue_prefetch(cue, session_id="s")
        _wait_for_warm(provider)
        if case == "removed":
            file.unlink()

        actual = provider.prefetch(QUESTION, session_id="s")
        if case == "verified":
            assert NEW in actual and OLD not in actual
            assert counts() == {**baseline, "new": baseline["new"] + 1}
        else:
            assert actual == plain
            assert counts() == baseline
        probes = [
            (evidence, probe) for query, evidence, probe in calls if query == QUESTION
        ]
        if case in {"stale", "verified"}:
            assert len(probes) == 1 and probes[0][0] and probes[0][1]
        else:
            assert not probes
    finally:
        provider.shutdown()


@pytest.mark.parametrize(
    "phase",
    [
        "first-missing",
        "second-missing",
        "probe-abstain",
        "probe-error",
        "probe-verified",
        "exit-abstain",
    ],
)
def test_owner_warm_read_cannot_publish_after_profile_replacement(
    tmp_path, monkeypatch, phase
):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager
    from unittest.mock import Mock

    from plugins.memory.cashew import current_recall

    @dataclass
    class Evidence:
        content: str
        referent_time: str
        source_file: str | None
        fact_group: str = field(kw_only=True)

    provider = CashewMemoryProvider()
    first = tmp_path / "a"
    second = tmp_path / "b"
    reached, resume = threading.Event(), threading.Event()
    read_owner_evidence = current_recall.read_owner_evidence
    real_admit = provider._operation_admission
    reads = []
    probes = []
    touch = Mock()
    monkeypatch.setattr(provider, "_update_access_metrics", touch)

    def pause():
        reached.set()
        assert resume.wait(5)

    def read(home, graph):
        reads.append(graph)
        if (phase, len(reads)) in {("first-missing", 1), ("second-missing", 2)}:
            pause()
            return {}
        return read_owner_evidence(home, graph)

    def backend(*, query, db_path, trusted_evidence=None, probe_only=False, **kwargs):
        assert query == QUESTION and probe_only
        probes.append(db_path)
        if phase != "exit-abstain":
            pause()
        if phase == "probe-error":
            raise RuntimeError("probe error after profile replacement")
        return [
            SimpleNamespace(
                node_id="fresh", current_recall_verified=phase == "probe-verified"
            )
        ]

    @contextmanager
    def admit(**kwargs):
        with real_admit(**kwargs) as token:
            yield token
        if (
            phase == "exit-abstain"
            and threading.current_thread() is not threading.main_thread()
        ):
            pause()

    monkeypatch.setattr(current_recall, "read_owner_evidence", read)
    monkeypatch.setattr(retrieval, "CurrentRecallEvidence", Evidence, raising=False)
    monkeypatch.setattr(
        retrieval, "current_topic", lambda q: "postcard count", raising=False
    )
    monkeypatch.setattr(retrieval, "retrieve_recursive_bfs", backend)
    monkeypatch.setattr(provider, "_operation_admission", admit)
    try:
        provider.initialize("same-session", hermes_home=str(first))
        assert provider._embedding_identity_ready
        _write(first)
        cue = "postcard count"
        identity = provider._prefetch_request_identity(
            session_id="same-session",
            generation=provider._prefetch_generation,
            domain=None,
            tag=None,
            exclude_tags=None,
        )
        provider._stage_prefetch_result(
            identity, [cue], [{"id": "old", "content": "snapshot-a"}]
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            recall = pool.submit(provider.prefetch, QUESTION, session_id="same-session")
            try:
                assert reached.wait(5)
                provider.shutdown()
                provider.initialize("same-session", hermes_home=str(second))
                assert provider._embedding_identity_ready
                assert provider._db_path == second / "cashew" / "brain.db"
            finally:
                resume.set()
            assert recall.result(timeout=5) == ""
        assert reads == [first / "cashew" / "brain.db"] * (
            1 if phase == "first-missing" else 2
        )
        assert probes == (
            [] if phase.endswith("missing") else [str(first / "cashew" / "brain.db")]
        )
        touch.assert_not_called()
    finally:
        provider.shutdown()
