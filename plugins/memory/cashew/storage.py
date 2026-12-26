"""Hermes profile storage, identity fencing, and backup-backed migration."""

from __future__ import annotations

import dataclasses
import logging
import os
import pathlib
import re
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any

from .admission import (
    OperationAdmission,
    OperationAdmissionError,
    admit_operation,
    current_admission,
)

logger = logging.getLogger(__name__)


@dataclasses.dataclass(frozen=True)
class ProfileIdentity:
    model: str
    dimension: int | None
    epoch: int | None
    supervisor: Any
    embedding_generation: str | int | None


@dataclasses.dataclass(frozen=True)
class StorageResult:
    identity_ready: bool
    vector_available: bool | None = None
    epoch: int | None = None


def initialize_profile_storage(
    db_path: pathlib.Path,
    cache_path: pathlib.Path | None,
    identity: ProfileIdentity,
    admission: OperationAdmission,
) -> StorageResult:
    """Prepare and persist storage identity under the caller's exclusive lease.

    The caller acquires graph then cache (when enabled) and holds both until
    this returns. Runtime readiness and worker publication are not decided here.
    """
    if (
        current_admission() is not admission
        or not admission.exclusive
        or admission.graph_lease is None
        or admission.graph_path != db_path.resolve(strict=False)
        or admission.cache_path
        != (cache_path.resolve(strict=False) if cache_path else None)
        or (
            cache_path is not None
            and (not admission.cache_exclusive or admission.cache_lease is None)
        )
        or admission.model != identity.model
        or admission.embedding_dim != identity.dimension
        or admission.vec_dim != identity.dimension
        or admission.epoch != identity.epoch
        or admission.supervisor is not identity.supervisor
        or admission.embedding_generation != identity.embedding_generation
    ):
        raise OperationAdmissionError("storage bootstrap admission identity mismatch")

    ensure_db_schema(db_path)
    recover_think_claim(db_path)
    if not repair_embedding_dimension(db_path, identity.model, identity.dimension):
        return StorageResult(identity_ready=False)

    # Do not drop or recreate a legacy vec table before backup-backed repair.
    vector_available = finalize_vec_schema(db_path, identity.dimension)
    validate_runtime_identity(
        db_path, identity, admission, allow_metadata_mismatch=True
    )
    if cache_path is not None:
        persist_cache_identity(
            cache_path, model=identity.model, embedding_dim=identity.dimension
        )
    epoch = write_runtime_identity(db_path, identity.model, identity.dimension)
    return StorageResult(True, vector_available, epoch)


def sqlite_profile_report(db_path: pathlib.Path, *, read_only: bool) -> dict[str, Any]:
    from .locking import (
        open_readonly_verified,
        sqlite_journal_report,
        verify_readonly_profile,
    )

    if not read_only:
        return sqlite_journal_report(db_path)
    conn, mode = open_readonly_verified(db_path)
    try:
        result = verify_readonly_profile(conn)
        result["journal_mode"] = mode
        result["sqlite_version"] = sqlite3.sqlite_version
        return result
    finally:
        conn.close()


def sqlite_profile_policy(
    db_path: pathlib.Path,
) -> tuple[bool, bool, str | None]:
    """Return ``(read_only, cache_disabled, reason)`` before any Cashew writes."""
    from .locking import (
        SQLiteWALUnsupportedError,
        open_readonly_verified,
        sqlite_wal_reset_vulnerable,
        verify_readonly_profile,
    )

    affected = sqlite_wal_reset_vulnerable(sqlite3.sqlite_version_info)
    if not affected:
        return False, False, None
    if not db_path.exists():
        return False, True, "wal_runtime_unsupported_fresh_cache"
    try:
        conn, mode = open_readonly_verified(db_path)
        try:
            if mode == "wal":
                verify_readonly_profile(conn)
                return True, True, "wal_runtime_unsupported"
        finally:
            conn.close()
    except Exception as exc:
        # A profile that cannot be inspected safely is not a readable keyword
        # fallback.  Keep it unavailable rather than serving an identity we
        # could not prove against the affected WAL runtime.
        raise SQLiteWALUnsupportedError(
            "read-only WAL profile verification failed"
        ) from exc
    return False, True, "wal_runtime_unsupported_fresh_cache"


def bootstrap_sqlite_profile(
    db_path: pathlib.Path,
    cache_path: pathlib.Path,
    *,
    cache_disabled: bool,
    model: str | None = None,
    embedding_dim: int | None = None,
) -> None:
    """Apply journal policy under independent exclusive graph and cache leases."""
    from .locking import (
        bootstrap_sqlite_journal,
        guard_sqlite_journal,
        sqlite_wal_reset_vulnerable,
    )

    db_path.parent.mkdir(parents=True, exist_ok=True)
    with admit_operation(graph_path=db_path, exclusive=True, deadline=5.0):
        conn = sqlite3.connect(str(db_path))
        try:
            if sqlite_wal_reset_vulnerable(sqlite3.sqlite_version_info):
                guard_sqlite_journal(conn)
            else:
                bootstrap_sqlite_journal(conn)
        finally:
            conn.close()
    if not cache_disabled:
        with admit_operation(cache_path=cache_path, exclusive=True, deadline=5.0):
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_conn = sqlite3.connect(str(cache_path))
            try:
                if sqlite_wal_reset_vulnerable(sqlite3.sqlite_version_info):
                    guard_sqlite_journal(cache_conn)
                else:
                    bootstrap_sqlite_journal(cache_conn)
                cache_conn.execute(
                    "CREATE TABLE IF NOT EXISTS hermes_cashew_cache_meta "
                    "(model TEXT PRIMARY KEY, embedding_dim INTEGER NOT NULL)"
                )
                if model and embedding_dim and embedding_dim > 0:
                    prior = cache_conn.execute(
                        "SELECT embedding_dim FROM hermes_cashew_cache_meta WHERE model=?",
                        (model,),
                    ).fetchone()
                    if prior is not None and int(prior[0]) != embedding_dim:
                        raise OperationAdmissionError(
                            "embedding cache model dimension metadata mismatch"
                        )
                    cache_conn.execute(
                        "INSERT OR IGNORE INTO hermes_cashew_cache_meta "
                        "(model, embedding_dim) VALUES (?, ?)",
                        (model, embedding_dim),
                    )
                    cache_conn.commit()
            finally:
                cache_conn.close()


def persist_cache_identity(
    cache_path: pathlib.Path | None,
    *,
    model: str | None,
    embedding_dim: int | None,
) -> None:
    """Persist a child-discovered cache dimension before publication.

    The caller owns the continuous graph-to-cache exclusive admission.  This
    helper deliberately performs no lock acquisition of its own, so publishing
    an unknown-model handshake cannot race a cache put or another initializer.
    """
    if cache_path is None or not model or embedding_dim is None or embedding_dim <= 0:
        raise OperationAdmissionError("embedding cache identity is unavailable")
    conn = sqlite3.connect(str(cache_path))
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS hermes_cashew_cache_meta "
            "(model TEXT PRIMARY KEY, embedding_dim INTEGER NOT NULL)"
        )
        prior = conn.execute(
            "SELECT embedding_dim FROM hermes_cashew_cache_meta WHERE model=?",
            (model,),
        ).fetchone()
        if prior is not None and int(prior[0]) != embedding_dim:
            raise OperationAdmissionError(
                "embedding cache model dimension metadata mismatch"
            )
        conn.execute(
            "INSERT OR IGNORE INTO hermes_cashew_cache_meta "
            "(model, embedding_dim) VALUES (?, ?)",
            (model, embedding_dim),
        )
        conn.commit()
    finally:
        conn.close()


def ensure_db_schema(db_path: pathlib.Path) -> None:
    """Delegate the engine schema, then add Hermes provider metadata."""
    from ._vendor.core.db import ensure_schema

    ensure_schema(str(db_path))
    conn = sqlite3.connect(str(db_path))
    try:
        # Vec finalization follows backup-backed repair.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS hermes_provider_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        conn.commit()
    finally:
        conn.close()


def runtime_metadata(db_path: pathlib.Path) -> dict[str, str]:
    """Read provider identity, tolerating pre-extension databases."""
    conn = sqlite3.connect(str(db_path))
    try:
        try:
            return dict(
                conn.execute("SELECT key, value FROM hermes_provider_meta").fetchall()
            )
        except sqlite3.OperationalError:
            return {}
    finally:
        conn.close()


def write_runtime_identity(db_path: pathlib.Path, model: str, dim: int | None) -> int:
    """Publish identity atomically, preserving an unchanged maintenance epoch."""
    if dim is None:
        raise OperationAdmissionError("embedding dimension is unavailable")
    vec_dim = embedding_dimensions(db_path)[1]
    values = {
        "embedding_model": model,
        "embedding_dim": str(dim),
        "vec_dim": str(vec_dim if vec_dim is not None else dim),
    }
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        previous = dict(
            conn.execute(
                "SELECT key, value FROM hermes_provider_meta WHERE key IN "
                "('embedding_model','embedding_dim','vec_dim','maintenance_epoch')"
            ).fetchall()
        )
        try:
            old_epoch = int(previous.get("maintenance_epoch", "0"))
        except ValueError:
            old_epoch = 0
        # A partial or malformed previous record is not a stable identity.
        # Only an exact complete match may retain the maintenance epoch.
        identity_changed = any(
            previous.get(key) != value for key, value in values.items()
        )
        # The first publication and a maintenance identity transition fence
        # prior owners. A same-identity concurrent provider keeps its epoch.
        epoch = old_epoch + 1 if not previous or identity_changed else old_epoch
        values["maintenance_epoch"] = str(epoch)
        conn.executemany(
            "INSERT OR REPLACE INTO hermes_provider_meta (key, value) VALUES (?, ?)",
            values.items(),
        )
        conn.commit()
        return epoch
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def recover_think_claim(db_path: pathlib.Path) -> None:
    """Mark a previous process's unfinished claim uncertain on startup."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT value FROM hermes_provider_meta WHERE key='think_claim_state'"
        ).fetchone()
        if row is not None and row[0] == "in_flight":
            conn.execute(
                "UPDATE hermes_provider_meta SET value='uncertain' "
                "WHERE key='think_claim_state'"
            )
        conn.commit()
    except sqlite3.OperationalError:
        conn.rollback()
    finally:
        conn.close()


def validate_runtime_identity(
    db_path: pathlib.Path | str,
    identity: ProfileIdentity,
    token: OperationAdmission,
    *,
    allow_metadata_mismatch: bool = False,
) -> None:
    """Reject stale graph/cache work immediately before opaque calls."""
    path = pathlib.Path(db_path)
    if token.graph_path != path.resolve(strict=False):
        raise OperationAdmissionError("graph admission path mismatch")
    if token.model != identity.model:
        raise OperationAdmissionError("graph admission model mismatch")
    expected_dim = token.embedding_dim
    if identity.supervisor is not None:
        expected_dim = identity.dimension
        if expected_dim is None or token.embedding_dim not in (None, expected_dim):
            raise OperationAdmissionError("graph admission dimension mismatch")
        if token.supervisor is not identity.supervisor:
            raise OperationAdmissionError("embedding supervisor generation mismatch")
    if identity.epoch is not None and token.epoch not in (
        None,
        identity.epoch,
    ):
        raise OperationAdmissionError("maintenance epoch mismatch")
    metadata = runtime_metadata(path)
    if not allow_metadata_mismatch and (
        token.epoch is not None or identity.epoch is not None
    ):
        try:
            persisted_epoch = int(metadata.get("maintenance_epoch", ""))
        except (TypeError, ValueError):
            raise OperationAdmissionError(
                "persisted maintenance epoch is invalid"
            ) from None
        if token.epoch != persisted_epoch or identity.epoch != persisted_epoch:
            raise OperationAdmissionError("persisted maintenance epoch is stale")
    if not allow_metadata_mismatch and metadata.get("embedding_model") not in (
        None,
        identity.model,
    ):
        raise OperationAdmissionError("persisted embedding model is stale")
    if not allow_metadata_mismatch and metadata.get("embedding_dim") not in (
        None,
        str(expected_dim),
    ):
        raise OperationAdmissionError("persisted embedding dimension is stale")
    if not allow_metadata_mismatch and metadata.get("vec_dim") not in (
        None,
        str(expected_dim),
    ):
        raise OperationAdmissionError("persisted vector dimension is stale")
    if token.vec_dim not in (None, expected_dim):
        raise OperationAdmissionError("admitted vector dimension mismatch")


def finalize_vec_schema(db_path: pathlib.Path, dim: int | None) -> bool:
    """Apply the reversible-wrapper vec schema work after repair succeeds."""
    conn = sqlite3.connect(str(db_path))
    try:
        vector_available = True
        try:
            conn.enable_load_extension(True)
            try:
                import sqlite_vec

                sqlite_vec.load(conn)
            except (ImportError, AttributeError):
                conn.load_extension("vec0")
        except Exception:
            vector_available = False
        _migrate_vec_embeddings(conn)
        _create_vec_embeddings(conn, dim)
        conn.commit()
        return vector_available
    finally:
        conn.close()


def embedding_dimensions(db_path: pathlib.Path) -> tuple[set[int], int | None]:
    """Return stored vector dimensions and the sqlite-vec table dimension."""
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA busy_timeout=5000")
    try:
        rows = conn.execute(
            "SELECT DISTINCT CASE "
            "WHEN TYPEOF(vector) = 'blob' AND LENGTH(vector) % 4 = 0 "
            "THEN LENGTH(vector) / 4 ELSE 0 END "
            "FROM embeddings WHERE vector IS NOT NULL"
        ).fetchall()
        stored_dims = {int(row[0]) for row in rows if row[0] is not None}
        vec_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='vec_embeddings'"
        ).fetchone()
    finally:
        conn.close()
    vec_match = (
        re.search(r"float\[(\d+)\]", vec_row[0], re.IGNORECASE)
        if vec_row and vec_row[0]
        else None
    )
    return stored_dims, int(vec_match.group(1)) if vec_match else None


def _restore_embedding_backup(db_path: pathlib.Path, backup_path: pathlib.Path) -> None:
    """Restore a pre-migration SQLite backup without copying live WAL files."""
    source = sqlite3.connect(str(backup_path))
    target = sqlite3.connect(str(db_path))
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def _create_embedding_backup(db_path: pathlib.Path) -> pathlib.Path:
    """Take a committed SQLite snapshot without the upstream file-copy fallback."""
    backup_dir = db_path.parent / "backups"
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=".embedding-migration-", dir=backup_dir, delete=False
    ) as handle:
        temporary = pathlib.Path(handle.name)
    try:
        with (
            closing(
                sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
            ) as source,
            closing(sqlite3.connect(temporary)) as backup,
        ):
            source.backup(backup)
            _load_vec_extension(backup)
            if backup.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise sqlite3.DatabaseError("embedding backup failed its SQLite check")
        stamp = datetime.now()
        while True:
            target = backup_dir / f"graph.db.{stamp:%Y-%m-%dT%H-%M-%S}"
            try:
                os.link(temporary, target)
                return target
            except FileExistsError:
                # Fast retries must never overwrite the earlier recovery point.
                stamp += timedelta(seconds=1)
    finally:
        temporary.unlink(missing_ok=True)


def _load_vec_extension(conn: sqlite3.Connection) -> bool:
    enabled = False
    try:
        conn.enable_load_extension(True)
        enabled = True
        import sqlite_vec

        sqlite_vec.load(conn)
        return True
    except Exception:
        return False
    finally:
        if enabled:
            conn.enable_load_extension(False)


def _has_ambiguous_embeddings(
    conn: sqlite3.Connection, table: str, *, allow_gc_residue: bool = False
) -> bool:
    missing_node = "n.id IS NULL"
    if allow_gc_residue and {"id", "node_id", "decay_reason"} <= {
        row[1] for row in conn.execute("PRAGMA table_info(decay_audit)")
    }:
        # Hard GC records its decision and commits the node and ordinary-row
        # deletes before sqlite-vec compaction runs in the pinned sleep cycle.
        missing_node += (
            " AND COALESCE((SELECT a.decay_reason FROM decay_audit a "
            "WHERE a.node_id=e.node_id ORDER BY a.id DESC LIMIT 1), '') != 'gc_fitness'"
        )
    return (
        conn.execute(
            f"SELECT 1 FROM {table} e LEFT JOIN thought_nodes n ON n.id = e.node_id "
            f"WHERE ({missing_node}) OR (n.id IS NOT NULL "
            "AND (n.decayed IS NULL OR n.decayed = 0) "
            "AND (n.content IS NULL OR TRIM(n.content) = '')) LIMIT 1"
        ).fetchone()
        is not None
    )


def _legacy_vec_rows_are_redundant(conn: sqlite3.Connection) -> bool:
    """A rowid-only index can be discarded only if all its bytes have a source."""
    return (
        conn.execute(
            "WITH legacy AS ("
            "SELECT embedding AS vector, COUNT(*) AS copies FROM vec_embeddings "
            "GROUP BY embedding), ordinary AS ("
            "SELECT vector, COUNT(*) AS copies FROM embeddings GROUP BY vector) "
            "SELECT 1 FROM legacy LEFT JOIN ordinary USING(vector) "
            "WHERE ordinary.copies IS NULL OR legacy.copies > ordinary.copies LIMIT 1"
        ).fetchone()
        is None
    )


def _vec_rows_match(conn: sqlite3.Connection, *, strict: bool = False) -> bool | None:
    """Check active embedding parity when native sqlite-vec can be inspected."""
    if not _load_vec_extension(conn):
        return None
    active = (
        "(n.decayed IS NULL OR n.decayed = 0) "
        "AND n.content IS NOT NULL AND TRIM(n.content) != ''"
    )
    ordinary_count = int(
        conn.execute(
            "SELECT COUNT(*) FROM embeddings e JOIN thought_nodes n ON n.id = e.node_id "
            f"WHERE {active}"
        ).fetchone()[0]
    )
    columns = {row[1] for row in conn.execute("PRAGMA table_info(vec_embeddings)")}
    if not columns:
        return ordinary_count == 0
    if "node_id" not in columns:
        return (
            ordinary_count == 0
            and int(conn.execute("SELECT COUNT(*) FROM vec_embeddings").fetchone()[0])
            == 0
        )
    if _has_ambiguous_embeddings(conn, "vec_embeddings"):
        return False
    vec_count, match_count = conn.execute(
        "SELECT COUNT(*), COUNT(CASE WHEN v.embedding = e.vector THEN 1 END) "
        "FROM vec_embeddings v CROSS JOIN thought_nodes n ON n.id = v.node_id "
        f"LEFT JOIN embeddings e ON e.node_id = v.node_id WHERE {active}"
    ).fetchone()
    if ordinary_count != vec_count or ordinary_count != match_count:
        return False
    return (
        not strict
        or conn.execute("SELECT COUNT(*) FROM vec_embeddings").fetchone()[0]
        == ordinary_count
    )


def _vec_repair_required(db_path: pathlib.Path) -> bool:
    with closing(sqlite3.connect(str(db_path))) as conn:
        try:
            return _vec_rows_match(conn) is False
        except sqlite3.OperationalError:
            # The extension is present but could not inspect this index.
            return True


def _active_embedding_ids(db_path: pathlib.Path) -> set[str]:
    """Return the exact upstream rows a migration is expected to re-embed."""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT id FROM thought_nodes "
            "WHERE (decayed IS NULL OR decayed = 0) "
            "AND content IS NOT NULL AND TRIM(content) != ''"
        ).fetchall()
        return {str(row[0]) for row in rows}
    finally:
        conn.close()


def _can_rebuild_embeddings(db_path: pathlib.Path) -> bool:
    """Distinguish audited inactive nodes from vectors of unknown provenance."""
    with closing(sqlite3.connect(str(db_path))) as conn:
        try:
            if _has_ambiguous_embeddings(conn, "embeddings"):
                return False
            if (
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name = 'vec_embeddings'"
                ).fetchone()
                is None
            ):
                return True
            if not _load_vec_extension(conn):
                return False
            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(vec_embeddings)")
            }
            if "node_id" not in columns:
                return _legacy_vec_rows_are_redundant(conn)
            return not _has_ambiguous_embeddings(
                conn, "vec_embeddings", allow_gc_residue=True
            )
        except sqlite3.Error:
            return False


def _active_embedding_models(db_path: pathlib.Path) -> set[str]:
    """Return model identities for the live rows a repair must replace."""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT DISTINCT e.model FROM embeddings e "
            "JOIN thought_nodes n ON n.id = e.node_id "
            "WHERE (n.decayed IS NULL OR n.decayed = 0) "
            "AND n.content IS NOT NULL AND TRIM(n.content) != ''"
        ).fetchall()
        return {str(row[0]) for row in rows if row[0] is not None}
    finally:
        conn.close()


def _migration_postconditions(
    db_path: pathlib.Path,
    *,
    expected_ids: set[str],
    expected_model: str,
    expected_dimension: int,
) -> None:
    """Validate every active embedding before retaining destructive work."""
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute(
            "SELECT e.node_id, e.model, TYPEOF(e.vector), LENGTH(e.vector) "
            "FROM embeddings e JOIN thought_nodes n ON n.id = e.node_id "
            "WHERE (n.decayed IS NULL OR n.decayed = 0) "
            "AND n.content IS NOT NULL AND TRIM(n.content) != ''"
        ).fetchall()
        actual_ids = {str(row[0]) for row in rows}
        if actual_ids != expected_ids:
            raise RuntimeError("migration postcondition active node IDs mismatch")
        if any(
            row[1] != expected_model
            or row[2] != "blob"
            or row[3] != expected_dimension * 4
            for row in rows
        ):
            raise RuntimeError("migration postcondition model or dimension mismatch")
        if _vec_rows_match(conn, strict=True) is False:
            raise RuntimeError("migration postcondition vec IDs or values mismatch")
    finally:
        conn.close()


def embedding_migration_required(
    db_path: pathlib.Path, model: str, expected_dim: int | None
) -> bool:
    """Fail closed unless a read-only inspection proves migration is unnecessary."""
    try:
        if expected_dim is None:
            return True
        stored_dims, vec_dim = embedding_dimensions(db_path)
        stored_models = _active_embedding_models(db_path)
        metadata = runtime_metadata(db_path)
    except Exception:
        logger.warning(
            "could not inspect embedding dimensions after lock acquisition failure",
            exc_info=True,
        )
        return True

    stored_mismatch = bool(stored_dims) and stored_dims != {expected_dim}
    vec_mismatch = vec_dim is not None and vec_dim != expected_dim
    model_mismatch = bool(stored_models) and stored_models != {model}
    persisted_model_mismatch = metadata.get("embedding_model") not in (
        None,
        model,
    )
    persisted_dim_mismatch = metadata.get("embedding_dim") not in (
        None,
        str(expected_dim),
    )
    return (
        stored_mismatch
        or vec_mismatch
        or model_mismatch
        or persisted_model_mismatch
        or persisted_dim_mismatch
        or _vec_repair_required(db_path)
    )


def repair_embedding_dimension(
    db_path: pathlib.Path, model: str, expected_dim: int | None
) -> bool:
    """Repair embedding identity while the cross-process Cashew lock is held."""
    try:
        if expected_dim is None:
            logger.warning(
                "embedding dimension unavailable from owned child; migration skipped"
            )
            return False
        stored_dims, vec_dim = embedding_dimensions(db_path)
        stored_models = _active_embedding_models(db_path)
        metadata = runtime_metadata(db_path)
    except Exception:
        logger.warning(
            "could not inspect embedding dimensions; migration skipped",
            exc_info=True,
        )
        return False

    stored_mismatch = bool(stored_dims) and stored_dims != {expected_dim}
    vec_mismatch = vec_dim is not None and vec_dim != expected_dim
    model_mismatch = bool(stored_models) and stored_models != {model}
    persisted_model_mismatch = metadata.get("embedding_model") not in (
        None,
        model,
    )
    persisted_dim_mismatch = metadata.get("embedding_dim") not in (
        None,
        str(expected_dim),
    )
    if not (
        stored_mismatch
        or vec_mismatch
        or model_mismatch
        or persisted_model_mismatch
        or persisted_dim_mismatch
        or _vec_repair_required(db_path)
    ):
        return True

    expected_ids = _active_embedding_ids(db_path)
    if not _can_rebuild_embeddings(db_path):
        logger.warning(
            "embedding identity mismatch with no authoritative node content; "
            "preserving existing vectors"
        )
        return False
    try:
        # The pinned rebuild excludes decayed nodes. Keep their original vectors
        # in the verified backup, not in the live index under the new identity.
        backup_path = _create_embedding_backup(db_path)
    except (OSError, sqlite3.Error):
        logger.warning(
            "embedding identity mismatch detected (stored=%s models=%s vec=%s expected=%s/%s), "
            "but backup failed; migration skipped",
            sorted(stored_dims),
            sorted(stored_models),
            vec_dim,
            model,
            expected_dim,
            exc_info=True,
        )
        return False

    expected_count = len(expected_ids)
    try:
        from ._vendor.scripts.migrate_embeddings import migrate_embeddings

        summary = migrate_embeddings(str(db_path), confirm=True, quiet=True)
        embedded_count = summary.get("nodes_embedded")
        if (
            not isinstance(embedded_count, int)
            or isinstance(embedded_count, bool)
            or embedded_count != expected_count
        ):
            raise RuntimeError(
                "migration embedded "
                f"{embedded_count!r} nodes; expected {expected_count}"
            )
        stored_after, vec_after = embedding_dimensions(db_path)
        if stored_after and stored_after != {expected_dim}:
            raise RuntimeError(
                f"stored embeddings remain at dimensions {sorted(stored_after)}"
            )
        if vec_after is not None and vec_after != expected_dim:
            raise RuntimeError(f"vec_embeddings remains at dimension {vec_after}")
        _migration_postconditions(
            db_path,
            expected_ids=expected_ids,
            expected_model=model,
            expected_dimension=expected_dim,
        )
    except Exception:
        logger.warning(
            "embedding migration failed; restoring pre-migration backup %s",
            backup_path,
            exc_info=True,
        )
        try:
            _restore_embedding_backup(db_path, backup_path)
        except Exception:
            logger.warning(
                "embedding migration rollback failed for %s",
                db_path,
                exc_info=True,
            )
        return False

    logger.info(
        "embedding migration complete: stored=%s models=%s vec=%s expected=%s/%s "
        "nodes_embedded=%s backup=%s",
        sorted(stored_dims),
        sorted(stored_models),
        vec_dim,
        model,
        expected_dim,
        summary.get("nodes_embedded", 0),
        backup_path,
    )
    return True


def _migrate_vec_embeddings(conn: sqlite3.Connection) -> None:
    """Migrate vec_embeddings from old schema (no node_id, no distance_metric)
    to the canonical schema matching upstream cashew-brain v1.1.0.

    Old schema:  USING vec0(embedding float[384])
    New schema:  USING vec0(node_id TEXT primary key, embedding float[384] distance_metric=cosine)

    The old schema caused _retrieve_with_vec to return rowid values that never
    matched thought_nodes.id (SHA hashes), making vec search always return 0.
    """
    try:
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='vec_embeddings'"
        )
        if cursor.fetchone() is None:
            return
        has_node_id = False
        try:
            conn.execute("SELECT node_id FROM vec_embeddings LIMIT 1")
            has_node_id = True
        except Exception:
            pass
        if not has_node_id:
            logger.info(
                "Migrating vec_embeddings from old schema (dropping and recreating)"
            )
            conn.execute("DROP TABLE vec_embeddings")
    except Exception:
        logger.info(
            "sqlite-vec extension failed to load; vec_embeddings migration skipped"
        )


def _create_vec_embeddings(conn: sqlite3.Connection, dim: int | None) -> None:
    try:
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='vec_embeddings'"
        )
        if cursor.fetchone() is not None:
            return
        conn.enable_load_extension(True)
        try:
            import sqlite_vec

            sqlite_vec.load(conn)
        except (ImportError, AttributeError):
            conn.load_extension("vec0")
        # sqlite-vec schema is semantic state.  It may only be created with
        # the active child-worker dimension; never load a parent LocalBackend
        # or guess a fallback dimension here.
        if dim is None:
            logger.warning(
                "embedding dimension unavailable from owned child; vec schema deferred"
            )
            return
        conn.execute(f"""
            CREATE VIRTUAL TABLE IF NOT EXISTS vec_embeddings
            USING vec0(node_id TEXT primary key, embedding float[{dim}] distance_metric=cosine)
        """)
        logger.debug(f"vec_embeddings virtual table ready (dim={dim})")
    except Exception:
        logger.info(
            "sqlite-vec extension failed to load; semantic search will use fallback"
        )
