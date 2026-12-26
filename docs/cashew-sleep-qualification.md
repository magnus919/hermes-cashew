# Historical Cashew engine qualification: rejected September-to-November refresh

Do not use this historical run to replace the bundled engine or close
[#290](https://github.com/magnus919/hermes-cashew/issues/290) or
[#291](https://github.com/magnus919/hermes-cashew/issues/291).
The [current source selection](upstream-compatibility.md#baseline-and-release-policy)
uses a different, separately approved composition.
The proposed composite passes the nine existing candidate contracts, but fails
the consolidation outcome gates on synthetic SQLite brains. Retaining the
then-current pin avoided introducing those failures; it did not satisfy #291
or fix existing manual-pin behavior.

## Candidate identities

These are results from the adapter at `f9208a9` on macOS arm64, CPython 3.14.9
and SQLite 3.53.1. No user profile or model service was used.

| Input | Full source commit | Git tree | Full archive SHA-256 | Existing candidate checker |
| --- | --- | --- | --- | --- |
| Canonical v1.2.1 | `5d190f9b8a3fcc6cd7f7a3e4ebe39f3e0d5c8545` | `beb184085af8cd57436899412d8307364d400303` | `38253209c20f68a4fe4b8680226736285ecce07c84a444308234afa07948ab07` | Rejects missing bounded/injected-worker sleep parameters and `repair_integrity(conn)`; other contracts not run. |
| Canonical main, checked 2026-12-25 | `1bb7ae6549a9814e58c866ca18f70d760e9bf493` | `da5e5a0c41819861a22b371c6b63cea1ee0dc58a` | `baea6d376f3f3fd405660b381f0506a1ae163ab3a91f8f98d59a35843c3c48f0` | Rejects missing `repair_integrity(conn)`; runtime contracts not run. |
| Installed source control | `fcb4919ac37144bfbeb822eaafc668a4bdceb791` | `29d97fb93c7998c97be0da8f19b90c6523f9d1e9` | `23765a473ab550db86856fd4b8f0a011d6046196f2e87ebb263a752e8d114db3` | 9/9 pass; the checked-in private bundle also passes its provenance verifier. |
| Proposed scratch composite, not published | `e78533c70f90f9394186278d0b8b6dceb812696b` | `1567eb07690098d6eb19aba08afda88870fd7c2c` | `a4e1d6b0f9de7d4022a595102adadc1014ec93f153541f15e34bd3fdf6458a04` | 9/9 pass, **HOLD** on the additional outcomes below. |

The canonical archive digests are for GitHub's `repos/rajkripal/cashew/tarball/<commit>`
API representation, not every possible archive of those commits. The pinned
control uses the exact codeload archive documented in
[upstream compatibility](upstream-compatibility.md#baseline-and-release-policy).
The scratch composite was a clean `git merge-tree --write-tree` of the stated
canonical main as parent one and
[PR #137](https://github.com/rajkripal/cashew/pull/137) head
`cb940f34c15460b87831748b2e702334c1c5fbd0` as parent two. Relative to canonical
main, only `core/integrity.py` and the PR's README, documentation and test
changes were added. The archive was generated with `git archive --format=tar
--prefix=cashew-task6/` and `gzip -n -9`. This was an evaluation artifact, not
maintainer approval. PR #137 remains open and had no submitted reviews when
checked. No runtime file, dependency or package identity was changed.

## Outcome comparison

| Outcome | Prior pin at time of trial | Rejected scratch composite |
| --- | --- | --- |
| [#142](https://github.com/rajkripal/cashew/pull/142): closure | No closure phase. | Genuine completion works and repeats are idempotent. Later contextual IDs, blocked work and the pinned commitment remain live. **Hold:** `Completed: may have fixed …, needs verification` also decays its referenced commitment. |
| [#143](https://github.com/rajkripal/cashew/pull/143): historical audit | Scheduled pipeline deletes a 15-day-old row. | The row survives two cycles and reopening the database. Explicit `gc_decay_audit(..., retention_days=7)` removes it. Audit storage grows with events unless the owner chooses to prune it; no production growth rate was measured. |
| [#144](https://github.com/rajkripal/cashew/pull/144): core ranking and access | Former core retains automatic permanence. Manual core pin survives demotion; the upstream access tracker touches both synthetic profiles. | Former core sheds automatic permanence. **Hold:** demotion clears explicit pin `2` to `0`. The no-touch environment flag also suppresses a legitimate access in a second profile in the same process. Hermes' own recall accounting is separate; this flag is not a safe Hermes routing mechanism. |
| [#145](https://github.com/rajkripal/cashew/pull/145): incoming link fitness | Incoming-only node scores `0`, outgoing control `1`. | The same incoming-only node scores `7`, outgoing control `1`. The probe measures upstream fitness, not stochastic garbage collection. |
| [#146](https://github.com/rajkripal/cashew/pull/146): dedup and model | Older fact wins equal-rank dedup. No optional dedup merge. Two explicitly pinned duplicates collapse, and core ranking converts the survivor to automatic permanence. | Newer fact wins with no model, empty output, or model timeout. Successful model merge refreshes ordinary and sqlite-vec bytes via the worker. The dream case does not blend speculation; pinned keeper text is unchanged. **Hold:** the pin itself becomes automatic, two pins still collapse, and a natural-language model refusal is stored as a fact. |
| Worker availability and failure | Adapter does not construct a local backend when no worker is supplied. | **Hold:** current adapter allows candidate `LocalBackend` construction. A sentinel blocked it before any model loaded. Explicit opt-out without a worker or model is safe on the fixture. Opt-out alone with a model still rewrites text while leaving both old vectors in place. With a worker that fails, the cycle reports `partial` / `orphan_write_failed`; injected interruption leaves both vector rows absent, not mixed. |

A 27-component fixture made exactly 25 model calls and accepted 25 merged
results. It used a deterministic callable, not a billed service, so the measured
cost is zero and does not predict a production bill. The JSON output records
elapsed time, input size, call counts and outcomes. The backup fixture used
SQLite's backup API and reopened the restored database with `integrity_check`;
that is not a managed Hermes upgrade/restore rehearsal.

## Promotion gates

1. Require upstream behavior that keeps ambiguous completions live, preserves
   explicit manual pins through dedup and core ranking/demotion, and keeps model
   refusals out of persisted facts. A structured accept/refuse contract is one
   possible upstream fix. Do not implement competing graph rules in Hermes or
   assume missing tests imply approval.
2. Require explicit `auto_embed=False` at the refreshed adapter boundary,
   together with no model-based text mutation if the profile cannot supply a
   matching worker. Graph maintenance without a model is an acceptable fallback;
   stale ordinary or sqlite-vec embeddings after a rewrite are not.
3. Require an explicit caller/profile-scoped no-touch path that leaves concurrent
   ordinary recall accounting intact. Never toggle `CASHEW_NO_TOUCH` in the
   Hermes process to implement per-call behavior.
4. Re-run the archive checker and outcomes on the corrected candidate. Prefer
   a canonical immutable snapshot; obtain explicit, reviewed maintainer approval
   before promoting any composite. Build the private bundle with the existing
   import-only relocation, MIT license, pristine archive and provenance, then
   verify the bundle and distributions. Complete the pinned and [#277](https://github.com/magnus919/hermes-cashew/issues/277)
   managed real-Hermes lanes, including an active-profile worker/model,
   inactive-profile no-write behavior, maintenance admission, foreground
   latency, warm restart, and exact prior-revision restore. Those are still
   release gates, not outcomes established by this probe. The release owner
   records the combined decision under [#272](https://github.com/magnus919/hermes-cashew/issues/272).

Rebuilding the prior pin uses the cited control archive and the existing
`scripts/vendor-cashew.py` and `scripts/verify-cashew-baseline.py` commands in
[Candidate evaluation](upstream-compatibility.md#candidate-evaluation).
Reinstalling that source does not undo candidate writes. Before testing an
upgrade, stop competing writers and retain a verified pre-upgrade SQLite
backup. If maintenance changed a brain, restore the verified pre-upgrade
backup under the exact prior revision and re-check model identity, table
integrity and ordinary/vector parity before resuming. Do not retire embedding
worker or private-call safeguards here; reevaluate them separately under
[#270](https://github.com/magnus919/hermes-cashew/issues/270) and
[#268](https://github.com/magnus919/hermes-cashew/issues/268).

## Reproducing the comparison

The scratch commit and exact archive in the provenance table are not published
upstream. To rebuild the same tree from public inputs, use a disposable
Cashew clone. Verify both parents and the resulting tree before running any
of the archive's Python code:

```bash
git clone https://github.com/rajkripal/cashew.git "$UPSTREAM_SCRATCH"
git -C "$UPSTREAM_SCRATCH" fetch origin refs/pull/137/head
canonical=1bb7ae6549a9814e58c866ca18f70d760e9bf493
repair=cb940f34c15460b87831748b2e702334c1c5fbd0
tree=$(git -C "$UPSTREAM_SCRATCH" merge-tree --write-tree "$canonical" "$repair")
test "$tree" = 1567eb07690098d6eb19aba08afda88870fd7c2c || exit 1
candidate=$(git -C "$UPSTREAM_SCRATCH" commit-tree "$tree" \
  -p "$canonical" -p "$repair" -m 'Scratch Cashew qualification')
git -C "$UPSTREAM_SCRATCH" archive --format=tar --prefix=cashew-task6/ \
  "$candidate" | gzip -n -9 > "$SCRATCH_ARCHIVE"
```

The new local commit and compressed archive digests will differ from the
historical artifact. Use the new commit and its archive digest as the checker
arguments; do not label that archive with the historical commit or digest.

Run the existing [archive checker](upstream-compatibility.md#candidate-evaluation)
on both references, with separate disposable scratch roots. For each whose
checker passed, use the generated directory containing `plugins/memory/cashew`
as the plugin root:

```bash
uv run --frozen --extra dev python integration/check_sleep_candidate.py \
  --plugin-root "$CHECKER_GENERATED_PLUGIN_ROOT"
```

This probe intentionally exits nonzero for either historical source above.
It records the hashes of the modules loaded from the requested root. Its
`checks` exercise only the listed synthetic outcomes, including the adapter's
actual no-worker path with a configured model. `historical_diagnostics`
record direct upstream behavior when bypassing the adapter or toggling the
legacy process environment. They do not control exit status, and cannot
qualify a corrected caller-scoped access path or replace real-host release
gates. The probe opens new disposable SQLite brains and uses deterministic
embedding/model callbacks. It does not install code, open real profiles,
fetch weights, or run the Hermes scheduler.
