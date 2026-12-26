# Upstream compatibility and workaround ownership

This document records the compatibility baseline for hermes-cashew and the
retirement boundary for safeguards that exist because Cashew or Hermes did not
provide a tested contract. It is an inventory and decision record for issue
[#187](https://github.com/magnus919/hermes-cashew/issues/187). Issue
[#188](https://github.com/magnus919/hermes-cashew/issues/188) selected and
tested an immutable upstream source baseline while retaining the workarounds
owned by later issues.

## Baseline and release policy

Audit date: **2026-09-12 UTC**.

The historical #187 inventory used these references:

| Component | Exact reference | Availability and provenance |
| --- | --- | --- |
| hermes-cashew | `b14d7b013ac0e95314f78cca6cacfef202a30654` | This repository's `origin/main` at the issue audit baseline. |
| cashew-brain | `1.2.1`, PyPI | The released artifact inspected during the inventory. It does not contain the schema-contention fix selected by #188. |
| Hermes Agent | `990473a79c6b0396b0a648fdd85ee8f7a5c267d3` | The [immutable upstream commit](https://github.com/NousResearch/hermes-agent/commit/990473a79c6b0396b0a648fdd85ee8f7a5c267d3) statically inspected during #187. |

Issue #188 tested this candidate baseline:

| Component | Exact reference | Availability and provenance |
| --- | --- | --- |
| hermes-cashew | `cc1e31c66b1f0cf72079d91497e21c7347c47c99` plus the issue #188 dependency, test, workflow, and documentation change | This was `origin/main` when the final candidate was refreshed and tested. It includes the merged #199 real-Hermes integration lane. |
| cashew-brain | `fcb4919ac37144bfbeb822eaafc668a4bdceb791` | Immutable [composite fork archive](https://github.com/magnus919/true/archive/fcb4919ac37144bfbeb822eaafc668a4bdceb791.tar.gz), locked with archive SHA-256 `23765a473ab550db86856fd4b8f0a011d6046196f2e87ebb263a752e8d114db3`. Tree `29d97fb93c7998c97be0da8f19b90c6523f9d1e9` combines PR 136 (`ac090ce75ffd2e97dac257cee9430628c68aa241`) and PR 137 (`cb940f34c15460b87831748b2e702334c1c5fbd0`). The installed `core/session.py` SHA-256 is `0ce60cc63adf4fb7136581aee722bb10e9a344e556b6fb98f4d46855d53c36cd`. |
| Hermes Agent loader/lifecycle evidence | `990473a79c6b0396b0a648fdd85ee8f7a5c267d3` | The #199 lane merged in wrapper commit `cc1e31c66b1f0cf72079d91497e21c7347c47c99`. Its flat and development loader, auxiliary routing, lifecycle, and cron contracts also passed in a fresh environment containing the exact #188 source pin. The embedding model and external client were deterministic fakes; Hermes, SQLite 3.47.1, and the Cashew package boundary were real. This is bounded compatibility evidence, not a published Hermes minimum-version promise or native embedding-crash proof. |

The selected source is the approved composite at
`544cff507137eb69193b45689a5ba1f40f7a853d`, tree
`94f632e252bf4a9cbbc553e366861cbdfe124ff2`. It applies upstream PRs
[#137](https://github.com/rajkripal/cashew/pull/137),
[#149](https://github.com/rajkripal/cashew/pull/149),
[#150](https://github.com/rajkripal/cashew/pull/150),
[#151](https://github.com/rajkripal/cashew/pull/151), and
[#152](https://github.com/rajkripal/cashew/pull/152), in that order, to Cashew main
`1bb7ae6549a9814e58c866ca18f70d760e9bf493`. It excludes #148's process-wide
no-touch option. The final merge's ordered parents are
`f6ce686a33dffc7a099b903bea486a8f85e77b68` and
`aef854b28ffbd35f60f585c8decc936de1dd7ff4`.
This exception is specific to that immutable source; it is not an upstream
release or permission to follow a moving branch. Prefer a canonical revision
when it meets the same contracts and passes qualification.

```text
https://github.com/magnus919/true/archive/544cff507137eb69193b45689a5ba1f40f7a853d.tar.gz
sha256=e51caf207ed1feeddd4c8d4162d2246830e45d3ec3d893abe83206b57191f8c5
```

Discussion [#261](https://github.com/magnus919/hermes-cashew/discussions/261)
exposed that Hermes rejects direct URL dependencies during managed updates.
The engine now ships under `plugins/memory/cashew/_vendor/core`, with no separate
`cashew-brain` requirement. All external requirements are ordinary index packages.
Existing separately installed Cashew packages cannot override the private engine.

`_vendor/LICENSE` preserves the upstream MIT notice. `pristine-core.tar.gz` retains
the unmodified core files; `provenance.json` records upstream and runtime hashes.
`scripts/vendor-cashew.py` verifies the full upstream archive SHA-256 and reproduces
the bundle. The transformations replace absolute `from core.X` imports with relative
imports (`from .X` in core, `from ..core.X` in the migration script), and remove
the standalone migration script's `sys.path` bootstrap. The offline verifier compares every runtime file with
that exact transformation of the pristine snapshot, and rejects extra or missing
files. Neither algorithms nor database formats are changed by bundling.

The package metadata no longer contains the direct URL rejected by Hermes and
PyPI. The release workflow retains its guard against reintroducing URL requirements.
This change does not itself publish a new release or advance the external catalog.
Older published plugin artifacts retain their original dependency behavior.

The selected source includes the schema fast path and the PR 136 pending-batch
fix. It still has no supported device-injection contract, and several wrapper
calls still target private upstream functions. The adapter delegates
consolidation to that selected upstream pipeline.

The selected source requires SQLite 3.35 or newer for legacy v1 migrations
because upstream uses `ALTER TABLE ... DROP COLUMN`. The published PyPI
`1.2.1` artifact contains the same migration and the same undeclared SQLite
minimum; #188 exposed this compatibility requirement but did not introduce it.
The provenance verifier prints SQLite's version and source ID and rejects older
runtimes before migration. This is separate from the WAL-reset safety versions
tracked by #191: satisfying 3.35 alone does not establish WAL safety.

## Ownership boundary

Hermes integration belongs here: provider lifecycle, profile-scoped paths,
tool envelopes, queueing, cron registration, auxiliary-model resolution,
loader compatibility, and failure isolation. Cashew engine algorithms, schema
ownership, embedding service behavior, and consolidation semantics belong
upstream once a released and tested contract exists. Every retirement below
requires a regression test at the real boundary and a rollback path before the
local safeguard changes.

The module split makes that ownership concrete:

| Module | Owner and reason |
| --- | --- |
| [`storage.py`](../plugins/memory/cashew/storage.py) | Hermes profile journal policy, stored graph and cache identity, backup-backed embedding migration, and legacy vec compatibility. The provider acquires the exclusive graph-before-cache admission through persisted identity publication, then decides runtime readiness and starts workers. Cashew owns the engine schema and re-embedding algorithms. |
| [`sleep_adapter.py`](../plugins/memory/cashew/sleep_adapter.py) | Hermes coordination: profile admission, maintenance lease, journal policy, and embedding-worker handoff around upstream `core.sleep`. |
| [`embedding_compat.py`](../plugins/memory/cashew/embedding_compat.py) | Pinned compatibility boundary: generation-scoped service/cache facades and the explicit upstream singleton assignments listed below. |
| [`config.py`](../plugins/memory/cashew/config.py) and [`tools.py`](../plugins/memory/cashew/tools.py) | Hermes configuration, auxiliary-role resolution, and tool envelopes. |
| [`__init__.py`](../plugins/memory/cashew/__init__.py) | Provider lifecycle and delegation orchestration; retrieval, schema, extraction, and consolidation algorithms remain upstream-owned. |

## Private upstream seam inventory

A repository-wide census of private upstream attribute access and private
imports found the following retained seams. `embedding_compat.py` exports
`UPSTREAM_COMPATIBILITY_SHIMS`, covering
`core.config.get_embedding_model`,
`core.embedding_service._default_service`, and
`core.embedding_service._KNOWN_DIMS`. Pre-compression uses the public
`core.db.set_node_tags` writer and isolates the remaining
`core.session._create_node` call in `_insert_pre_compression_insight`. The
pinned source has no public insert for already-extracted insight nodes.
The matrix below links their provenance, regression coverage, and retirement
conditions.

The packaged, opt-in [`sleep_benchmark.py`](../plugins/memory/cashew/sleep_benchmark.py)
temporarily instruments upstream `_find_pairs`, `_batch_cross_links`,
`_run_dedup`, `_compute_metrics`, `_garbage_collect`, `_evaluate_permanence`,
`_promote_core_memories`, and `_embed_orphans` to report phase timing. Those
private seams are diagnostic-only: the runtime
[`sleep_adapter.py`](../plugins/memory/cashew/sleep_adapter.py) calls the public
`core.sleep.run_sleep_cycle` API. The benchmark contract is covered by
[`test_sleep_benchmark.py`](../tests/test_sleep_benchmark.py); retire or revise
its instrumentation when a pinned upstream change renames those phases or
provides a public timing hook.

### Embedding model binding

Hermes keeps the configured model identifier; it does not adopt upstream's
ambient configuration or silently replace an unsupported model. The bundled
upstream defaults to `thenlper/gte-large` and has measured similarity
calibration for that model and MiniLM (including its alias).
`model_profiles.get_profile()` rejects uncalibrated models; that API is
distinct from `EmbeddingService`, which can encode other models. Its
known-dimension map is not a list of models supported by every graph
operation. The Hermes adapter preserves existing configured choices, checks
dimensions in the profile's encoder child, and does not use an in-process
model to probe them. An unverified graph identity stays keyword-only. Model
identity and dimension are separate migration checks: matching dimensions
alone do not make two models' vectors compatible.

The upstream public `EmbeddingService(model, cache, daemon, local)`
constructor accepts all four injected dependencies. That covers encoding and
the cache, but does not make ordinary graph operations take an explicit
service. The provider starts the child, verifies its response and opens the
profile cache before calling `publish_embedding_binding()`. Failed child or
cache startup and rejected owners publish nothing. The adapter installs a
stable router in each bundled runtime, not a last-started-session singleton.
Graph bootstrap and ordinary graph operations use the service identified by
the current graph/cache admission token. The token must match the worker
generation, model, dimension, and cache identity. Closed or stale tokens
cannot reach another session's worker even when both use the same model and
SQLite policy has disabled the cache. Resetting the singleton to `None` on
shutdown would let upstream construct its normal in-process fallback.

| Retained write | Readers in the bundled engine | Remove only when |
| --- | --- | --- |
| `config.get_embedding_model` | The adapter routes the accessor rather than mutating `config.embedding_model`. The accessor feeds model calibration (`model_profiles.get_active_profile`, including session link/think thresholds and sleep defaults), and `embedding_service._resolve_default_model()` feeds the vector dimension and migration helpers. | Those consumers use the owning operation's explicit model, with retrieval, write/think and migration tests against the exact pin. |
| `embedding_service._default_service` | The convenience `embed` and `embed_np` wrappers, `embeddings.embed_nodes` and `expected_embedding_dim`, and `permanence._expected_embedding_dim` read it. Retrieval and session writes ultimately go through these helpers. | The engine accepts the profile-owned service or vectors on every route, including cache hits, child failure, and stale descendants after closing. |
| `embedding_service._KNOWN_DIMS` | `resolve_embedding_dim` reads the map for `embeddings._current_embedding_dim` (vec schema and mismatch checks) and `scripts.migrate_embeddings` (detection and rebuilding). The router returns the admitted child's negotiated dimension; without it an unknown model falls through to a local model probe. | The engine takes the negotiated dimension explicitly for all those paths and does not probe a model in the Hermes process. |

The Hermes sleep adapter passes its embedding client, model and dimension
explicitly. The pinned upstream sleep module still reads the active model
profile at import time and in no-client calls. The canonical source review at
`1bb7ae654` found no
embedding service, cache, database, or model configuration changes relative to
this bundle; the candidate's sleep `auto_embed` default is a separate change
that requires an explicit no-client check. Unmerged upstream calibration and
retrieval proposals are not part of this contract.

## Workaround and compatibility inventory

The status is deliberately conservative. “Retain” means the current behavior
stays in place while a replacement is proved. “Replace” means an upstream
replacement is the intended destination, not that this issue implements it.
“Remove” is reserved for duplicate behavior with a verified owner.

Current ownership: consolidation runs through
the pinned upstream `core.sleep` pipeline via
[sleep_adapter.py](../plugins/memory/cashew/sleep_adapter.py). A full tracked-file
and import census found no supported caller of the historical `sleep_refactor`
path, so the transition shim was removed. Read-only integrity inspection does
not mutate the database; the separate repair action is opt-in, backup-backed,
and delegates to upstream only after explicit confirmation.
Rows below are updated where that changes their status; historical evidence
references are unchanged.

The current [profile storage boundary](../plugins/memory/cashew/storage.py)
retains Hermes' migration safeguards. A present model or dimension match
does not prove a legacy index is usable: check exact ordinary float32 lengths
and compare active ordinary and vec rows by ID and bytes when sqlite-vec is
loadable. If the original node text can authorize re-embedding, prefer the
pinned engine's migration under the exclusive graph/cache admission. Otherwise
keep the original rows and expose keyword-only recall, including when the only
surviving vector is an indexed row with no usable source. Already-decayed
nodes are not candidates for re-embedding. The rebuild keeps their graph and
decay audit history, while a unique SQLite snapshot of committed pages retains
their original vectors and any committed WAL data. The latest pinned GC audit
can explain a canonical vec row left behind after hard GC, but an unowned
canonical row is otherwise ambiguous. A rowid-only index may be rebuilt only
when all its vectors have byte-identical copies in the ordinary store. Failed
postconditions restore the verified snapshot.

The [storage parity tests](../tests/test_storage_migration_parity.py) cover
malformed ordinary blobs, stale and legacy vec rows, unavailable source text,
pinned decay history, restart idempotency, and repeated backup creation.
The managed Hermes [migration probe](../integration/storage_migration_scenarios.py)
seeds a separate synthetic graph under the previous release, then tests the
installed candidate on disposable copies. It checks the actual restored custom
graph read-only, independently of the candidate's profile and default graph.

| Surface and evidence in `b14d7b0` | Original symptom / current responsibility | Upstream replacement and status | Decision, retirement prerequisite, and required regression |
| --- | --- | --- | --- |
| [`embedding_compat.py`](../plugins/memory/cashew/embedding_compat.py) and provider binding | The adapter must select the configured model, retain safe CPU fallback, and prevent one Hermes profile/session from inheriting another's backend state. | The selected source accepts injected service dependencies but does not expose that service to ordinary graph operations. Commit `394d6cffe308ba106df8db750248f1ff272bb814` only guards daemon dimension mismatch. | **Retain.** See [embedding model binding](#embedding-model-binding) for the readers, ordering, and individual removal criteria. |
| Embedding-dimension and `vec_embeddings` migration/create in [`__init__.py`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L821-L1080) | Older brains can contain the rowid-shaped vec schema or vectors from a previous model dimension. The adapter detects/rebuilds the incompatible virtual table, derives the configured dimension, and falls back when sqlite-vec is unavailable. The original host-crash history is unknown; the old schema failure is documented in the code and commit `43eea9e`. | The selected source creates the current `node_id` vec table and contains dimension/daemon guards (`233b75684025656cde46bf4a2af9bca416ef5145`, `394d6cffe308ba106df8db750248f1ff272bb814`). It does not prove migration of every legacy adapter-created table. | **Retain.** Current migration tests cover old/new schema, mixed dimensions, persistence, and rollback. The provider's profile path guard and neutral fallback remain Hermes responsibilities until a tested upstream migration contract replaces them. |
| Local consolidation engine [`sleep_refactor.py`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/sleep_refactor.py) (candidate discovery, cross-links, connected-component dedup, rewiring, GC, permanence, orphan embedding) | The adapter needed a scheduled, bounded sleep path with edge caps, source filtering, advisory locking, and profile-scoped persistence. The history records the implementation and fixes but does not establish a single original upstream failure for every phase. | An earlier candidate added the shorter upstream `core/sleep.py` and later permanence, timestamp, embedding, and vector fixes (`c7ddfc6`, `550ae97`, `3fe1436`, `15a28a9`). Upstream PR 136 fixed the capped pending-batch defect; the prior composite selected `ac090ce7` from that PR. | **Removed.** [sleep_adapter.py](../plugins/memory/cashew/sleep_adapter.py) remains the Hermes coordination boundary and delegates to `core.sleep.run_sleep_cycle`. The repository-wide census found only the transition module, its compatibility test, documentation, and stale tooling entries; supported cron, benchmark, package, and flat-loader paths already import `sleep_adapter`. Consolidation safety contracts continue to regress the repaired upstream behavior. |
| Keyword fallback [`_keyword_search`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L1900-L1950) and neutral retrieval fallback around [`retrieve_recursive_bfs`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L1580-L1810) | Recall must remain usable when sqlite-vec, an embedding model, or an upstream retrieval call is unavailable. The fallback is an availability safeguard, not a second ranking engine. | Upstream retrieval remains the engine owner; upstream does not provide this Hermes failure-isolation contract. | **Retain as adapter responsibility.** Current retrieval and tool-boundary tests cover truthful status, context correctness, bounded work, and deterministic fallback. |
| Hermes-specific result enrichment and access accounting [`_enrich_results` / `_update_access_metrics`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L1081-L1157) | Cashew retrieval returns engine-shaped rows; Hermes needs stable context formatting and profile/session access updates. | No upstream replacement is implied: this is integration behavior. | **Retain.** Keep tests at the provider boundary; do not move it into Cashew engine code. |
| Pre-compression node insert in [`_insert_pre_compression_insight`](../plugins/memory/cashew/__init__.py) | The hook persists already-extracted insights without another model call or new edges. | Tags use the public `core.db.set_node_tags` API with an explicit commit under the profile admission. Its separate transaction preserves the already-committed node if tags fail: that item does not count as a successful write, and later items still run. | **Retain private insert.** Only replace it with a public insert that preserves node identity and does not run extraction or linking. [Hook tests](../tests/test_on_pre_compress.py) cover durable tags, rollback, and embedding invocation. |
| `core.context.ContextRetriever` initialization and availability probe ([`__init__.py#L49-L55`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L49-L55), [`#L500-L535`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L500-L535)) | Provider startup must degrade cleanly when Cashew is absent while creating the upstream context retriever only after profile-scoped paths exist. The constructor and availability behavior are upstream-owned. | `core.context.ContextRetriever` is present in the released package, but no Hermes-specific lifecycle adapter is supplied upstream. | **Retain and pin.** Real provider initialization and availability are covered against the exact Hermes and Cashew references; replacement still requires an upstream lifecycle API and failure-path regression. |
| Direct session/retrieval/embedding/backup calls: `core.session.end_session` and `think_cycle` ([`__init__.py#L1159-L1240`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L1159-L1240)), `core.retrieval.retrieve_recursive_bfs` ([`#L1580-L1810`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L1580-L1810)), `core.embeddings.embed_nodes` ([`#L1388-L1435`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L1388-L1435)), `core.db.ensure_schema` and `core.backup.create_backup` ([`#L821-L980`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L821-L980)) | These calls cross the package boundary directly. The underscored helpers above are private; the others are public-looking functions whose signatures and result shapes are still upstream-owned. | `cashew-brain` owns these engine operations. The selected source adds schema fast-path and resource/dimension fixes, but no released stable adapter API. | **Retain and pin.** Exercise schema, writes, backups, locking, commit uncertainty, and result shapes against the exact dependency. Replace private calls when upstream publishes a stable contract; do not reimplement engine algorithms here. |
| `core.embedding_service.resolve_embedding_dim` ([`__init__.py#L947-L950`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L947-L950), [`#L1061-L1070`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L1061-L1070)) and `core.permanence.promote_permanent_nodes` ([`sleep_refactor.py#L447-L460`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/sleep_refactor.py#L447-L460)) | The adapter needed the configured vector dimension before creating sqlite-vec and delegated permanence promotion during the local sleep pipeline. Both functions are upstream implementation details at the integration boundary. | The selected source improves dimension and permanence safety (`394d6cf`, `550ae97`), but those functions still lack a stable adapter API. | **Replaced with the engine.** Upstream `core.sleep` now calls `promote_permanent_nodes` and resolves dimensions internally; the adapter no longer invokes either function. Replace again only when upstream publishes a stable public API for them. |
| Provider lock and profile isolation (`fcntl`, temporary backup, and Hermes-home-derived paths) in [`__init__.py`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L930-L980) and [`config.py`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/config.py#L502-L570) | Concurrent provider processes must not corrupt a shared brain, and user-configured paths must remain below the active Hermes profile. This is the adapter's trust and data-safety boundary. | Cashew schema and engine locks do not establish Hermes profile isolation. | **Retain.** Current tests cover multi-process contention, lock release, crash recovery, and path traversal rejection. Never retire these protections as “upstream cleanup.” |
| Sleep cron registration/deduplication and standalone script import fallback ([`__init__.py#L87-L98`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L87-L98), [`#L355-L376`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L355-L376), [`sleep_cron_script.py#L64-L86`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/sleep_cron_script.py#L64-L86)) | Hermes cron jobs persist across restarts and the plugin must avoid duplicate sleep jobs while working from both bundled and flat installs. The script has two import paths because the loader and installed package expose different module layouts. | Hermes `cron.jobs` and the shared directory loader are the platform contracts; Cashew does not own them. | **Retain.** Current tests cover one owned job per profile, correct `HERMES_HOME`, no-agent execution, both loaders, and shutdown/restart reconciliation. |
| Dual loader and manifest contract: root [`__init__.py`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/__init__.py#L1-L90), nested provider [`register`](https://github.com/magnus919/hermes-cashew/blob/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew/__init__.py#L2160-L2172), and root/nested [`plugin.yaml`](https://github.com/magnus919/hermes-cashew/tree/b14d7b013ac0e95314f78cca6cacfef202a30654/plugins/memory/cashew) manifests | Hermes bundled discovery and `hermes plugins install` do not use the same import path. The root shim must stay dependency-light and namespace packages must not be shadowed. | Hermes plugin loader supports directory modules and entry points; no single-path guarantee is assumed. | **Retain.** Test both loader paths against the exact Hermes revision; remove duplication only after a platform contract and rollback are documented. |
| Standalone config schema and auxiliary LLM resolution [`config.py`](../plugins/memory/cashew/config.py) | Hermes owns `config.yaml` and auxiliary roles; the plugin persists its own 17-field `cashew.json`, translates environment overrides, constrains paths, and resolves the configured `auxiliary.<role>` callable. This persistence remains necessary for setup and cron subprocesses. | The adapter calls Hermes's supported `agent.auxiliary_client.get_text_auxiliary_client(role)` inside a bounded worker after confirming the explicit role mapping. It retains prompt/response bounds and heuristic fallback at the provider boundary. | **Retain current split.** Hermes owns client/model routing; the adapter owns Cashew configuration persistence, bounded invocation, and failure isolation. Auxiliary-interface, config-roundtrip, profile-isolation, and loader tests cover the current contract. |

## Platform scope and follow-on ownership

The baseline is intended for Python `>=3.10` on POSIX hosts (Linux and macOS)
with SQLite `>=3.35`, the standard `sqlite-vec` dependency, and a locally
available or otherwise configured SentenceTransformer model. The Python minor
version does not guarantee its linked SQLite version, so installation
verification checks the actual runtime. The current provider imports `fcntl`
at module load, so Windows is outside the supported scope until a platform-safe
lock implementation is delivered. sqlite-vec failure is intentionally a
degraded semantic-search mode; it does not authorize dropping keyword/BFS
fallbacks.

The source pin remains interim until a suitable upstream release is tested.
Locking, persistence, consolidation safety, crash boundaries, loader contracts,
auxiliary models, embedding isolation, and cron reconciliation remain explicit
adapter contracts in this inventory rather than inferred completion from issue
state.

No other workaround in this inventory is declared retired. A future
retirement PR must update this matrix with the replacement release/ref,
regression command, exact verified head, and rollback trigger.

## Executable verification coverage

The inventory was produced by checking the baseline tree and the exact upstream
refs, not by relying on issue prose. A contributor can repeat the static audit
with these commands from a clean checkout:

```bash
git grep -nE 'core\.|from core|import core|from cron|_patch_upstream_embedding|sys\.path|plugin.yaml' -- \
  plugins/memory/cashew __init__.py plugin.yaml
git grep -nE 'sqlite|vec_embeddings|retrieve_recursive_bfs|sleep|keyword|auxiliary|loader' -- \
  plugins/memory/cashew tests
git show b14d7b013ac0e95314f78cca6cacfef202a30654:pyproject.toml | \
  grep -E 'cashew-brain|requires-python'
```

The existing regression suites exercise the current protections and are the
starting point for retirement tests:

| Contract | Existing executable coverage | Replacement gate |
| --- | --- | --- |
| CPU/model selection and embedding dimensions | `uv run --frozen --extra dev pytest tests/test_embedding_device.py tests/test_migration.py -q` | Keep green for any source-pin or embedding replacement. |
| Upstream session calls, private pre-compress writes, and neutral failures | `uv run --frozen --extra dev pytest tests/test_sync_worker.py tests/test_cashew_extract.py tests/test_on_pre_compress.py -q` | Require real multi-process persistence evidence before private calls change. |
| Vector/keyword/BFS retrieval fallback | `uv run --frozen --extra dev pytest tests/test_retrieval.py tests/test_recall.py tests/test_handle_tool_call.py -q` | Preserve truthful status, context correctness, and deterministic fallback. |
| Sleep phases and cron import/reconciliation paths | `uv run --frozen --extra dev pytest tests/test_sleep_cron_script.py tests/test_sleep_cron_reconcile.py tests/test_consolidation_safety_contracts.py -q` | Preserve upstream delegation plus both loader and reconciliation paths. |
| Config, profile isolation, manifests, and lifecycle | `uv run --frozen --extra dev pytest tests/test_config_roundtrip.py tests/test_no_home_leak.py tests/test_initialize_lifecycle.py tests/test_documentation_contracts.py -q` | Keep both loader paths, profile isolation, and manifest contracts green. |

The final #187 verification target is the full offline suite:

```bash
uv run --frozen --extra dev pytest
```

For a managed upgrade from an unmarked sleep job, see the
[explicit cron migration and rollback procedure](cron-upgrade.md).

### Integrity repair delegation

The selected composite includes the connection-aware `core.integrity` contract
from upstream PR #137. The adapter delegates `inspect_integrity(conn, ...)`
and explicitly confirmed `apply_integrity_repairs(conn=conn, ...)` to that
module. The caller supplies an open connection inside its outer transaction and
retains ownership of locking, backup, commit, rollback, post-repair inspection,
and close. The path-based operator CLI wraps the same delegation with the
Hermes-owned maintenance admission, persisted model-identity check, verified
SQLite backup, `BEGIN IMMEDIATE` writer exclusion, rollback on pre-commit
failure, and before/after inspection. It does not implement repair algorithms
or change journal mode. Repairs preserve model identity and the maintenance
epoch, so the profile-scoped content-to-embedding cache remains valid and does
not require its own exclusive lease; model-changing work must continue to use
the graph-to-cache migration admission. Older installations without
`core.integrity` remain fail-closed.

The subprocess fixture in `tests/fixtures/cashew-pr137/` is test evidence only.
Its `core/integrity.py` bytes and SHA-256 are checked against upstream PR #137;
the installed composite is checked separately by the selected-source baseline
tests. No production code is copied from the fixture and no upstream maintainer
merge is required for this baseline.

This document does not claim that a local source build, a static import, or a
passing component test proves production compatibility. A future baseline must
record the exact dependency artifact, Hermes revision, CI result, and boundary
test at the same head.

## Deterministic consolidation measurements

Issue [#205](https://github.com/magnus919/hermes-cashew/issues/205) has an
opt-in benchmark for comparing the pinned upstream sleep adapter with future
revisions. It creates a temporary SQLite database, seeds
deterministic vectors and orphan rows, delays a fake embedding client, and
records per-phase wall time, selected work, edge rows committed, orphan rows
repaired, a competing SQLite commit, and whether a participating shared-lock
writer was admitted during the maintenance lease:

```bash
python3 scripts/benchmark-sleep-contention.py --nodes 32 128 --orphans 4 --delay-ms 50
```

The default orthogonal fixture isolates phase cost. To exercise the edge cap,
use `--pair-similarity 0.92 --max-edges 1`; the pinned upstream adapter is
expected to report truthful directed-row accounting when the cap is reached.
That is measurement evidence for
[#193](https://github.com/magnus919/hermes-cashew/issues/193), not a production
claim. The harness never opens `~/.hermes` and does not alter the production
sleep implementation.

## Candidate evaluation

Evaluate one trusted Cashew source archive before proposing a pin change.
Prefer canonical upstream; a composite needs an explicit source exception.
Supply the independently verified digest and full commit ID. The
checker never fetches an archive. It executes candidate Python after checking
the digest, any Git archive commit header, and the sleep and repair signatures.
Use a disposable directory outside this checkout, `~/.hermes`, and `HERMES_HOME`.
The subprocess uses a private profile and offline embedding settings. This
isolation does not sandbox untrusted code.

```bash
uv run --frozen --extra dev python scripts/check-cashew-candidate.py \
  --ref "$REF" --commit "$COMMIT" --archive "$ARCHIVE" \
  --sha256 "$SHA256" --scratch "$(mktemp -d)"
```

Read the JSON on stdout. Exit zero and `eligible: true` require all nine
contracts to pass. A missing bounded sleep or caller-owned repair API stops
evaluation before import. Inspect each contract's reason for failures and
skipped checks. The checker leaves the production pin and release tags alone.

For an eligible candidate, make the pin change separately. Require both
`scripts/verify-cashew-baseline.py` and `scripts/verify-distributions.py` to
pass on that change, then run the [flat, dev and wheel lifecycle](../integration/README.md)
including durable cron. Installed-host CI belongs to #267 and
`integration/run_pinned_host.py`.

To rebuild the current composite, use the recorded full archive for
`544cff507137eb69193b45689a5ba1f40f7a853d` with the matching production
verifier and run both commands from the checkout.

```bash
uv run --frozen --extra dev python scripts/vendor-cashew.py "$COMPOSITE_ARCHIVE"
uv run --frozen --extra dev python scripts/verify-cashew-baseline.py
```

`scripts/vendor-cashew.py` writes `pristine-core.tar.gz` as a sorted PAX tar
(`mode=0644`, `mtime=0`) compressed with raw deflate level 9 and the fixed
RFC 1952 gzip header (`1f 8b 08 00 00 00 00 00 02 13`: `FLG=0`, `MTIME=0`,
`XFL=2`, `OS=19`), avoiding `gzip.compress(..., mtime=0)` header drift across
Python versions (`OS=255` on Python 3.10 vs host OS on Python 3.12+).

The selected archive produces 26 bundled source files and a pristine snapshot
with SHA-256 `aae9294bdf5786a40baf3e50a7648a60714e815c7de5ad067ec33d97795d29f1`.

Historical rebuild evidence for the prior composite archive
`fcb4919ac37144bfbeb822eaafc668a4bdceb791.tar.gz`
(`sha256=23765a473ab550db86856fd4b8f0a011d6046196f2e87ebb263a752e8d114db3`):

- **Host**: `macOS-27.2-arm64-arm-64bit` (`arm64`), `uv 0.13.9`
- **Interpreters**: CPython `3.12.11` and `3.10.20`, both with `zlib 1.2.12`
  (runtime `1.2.12`) and SQLite `3.50.4`
  (`2025-07-30 19:33:53 4d8adfb30e03f9cf27f800a2c1ba3c48fb4ca1b08b0f5ed59a4d5ecbf45e20a3`)
- **Result**: Both interpreters reproduced all 25 bundled files,
  `provenance.json`, and `pristine-core.tar.gz`
  (`pristine_sha256=017a81f3a23c6d3195c3d6b1096d35bb2e83f2ebc069a7853d49a465cf0f568c`)
  with zero diff under `plugins/memory/cashew/_vendor/` and passed
  `scripts/verify-cashew-baseline.py`.
- **Scope**: Byte-for-byte `pristine_sha256` reproduction assumes a standard
  `zlib` level-9 deflate stream matching `zlib 1.2.12`; Linux hosts and
  alternate deflate implementations (such as `zlib-ng`) were not executed in
  this verification pass.

Restoring source leaves profile data unchanged. Stop competing Hermes and
Cashew writers before migration. Retain a verified SQLite backup under the
profile's `cashew/backups/` and check both stored embedding dimensions and
the vector table after migration. If migration or postcondition checks fail,
restore the verified backup and confirm the original data and dimensions
before resuming writes.
