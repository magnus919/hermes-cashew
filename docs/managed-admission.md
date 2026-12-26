# Managed release admission

This verifier checks admission for the managed release qualification lanes. It
does not install Cashew, authorize a release tag, or publish anything. It does
not change the normal Hermes install or update commands.

## Scan the exact source before acting

Run stock Hermes v1.1.0 `hermes_cli.plugins_install_scan.scan_plugin` on the
clean, exact source revision for each operation. Do not pass reviewed-finding
filters. A `safe` result maps to `PASS`, and `caution` maps to `CAUTION`. Hold
on a dangerous or unknown result or a scanner error.

Fingerprint every raw finding, including duplicates and nonblocking findings
in a `PASS`. Use `findings_fingerprint` with the seven fields `pattern_id`,
`severity`, `category`, `file`, `line`, `match`, and `description`. Preserve
stock root-relative paths. The helper sorts rows by that field order and
hashes compact ASCII JSON with sorted object keys and no trailing newline.

Run the verifier before the exact operation:

```bash
python scripts/managed_admission.py \
  --operation "$operation" \
  --sha "$source_sha" \
  --classification "$stock_classification" \
  --fingerprint "$findings_sha256"
```

The first three candidate operations are `fresh-candidate`, `tracking-update`,
and `pinned-replacement`. The historical operations are `tracking-seed`,
`pinned-seed`, and `pinned-restore`. The verifier accepts only their fixed
historical revisions or the exact candidate workflow SHA, as applicable. Use
a read-only GitHub token for the verifier and do not pass it to the installer,
provider, or probes. Derive these arguments from the stock scan, not from
dispatch inputs.

On GitHub Actions, run the verifier from the exact main candidate with Python
3.10 or later and the GitHub CLI. Keep `contents: read` for checkout and
`issues: read` for the canonical approval lookup. The release-side verifier
also needs `actions: read` to retrieve the qualification evidence. These jobs
do not need `id-token: write`, repository write permissions, or a personal
maintainer token.

## CAUTION requires scoped owner approval

Only the repository owner may approve a reviewed non-dangerous CAUTION.
The owner may post directly on [the canonical release tracker, #272](https://github.com/magnus919/hermes-cashew/issues/272),
or explicitly authorize [Droid to deliver the exact comments](#delegated-delivery-of-owner-decisions).
Each operation needs its own comment. It starts with
`CASHEW MANAGED APPROVAL v1` on its own line, followed by a JSON object
containing exactly `operation`, `sha`, `hermes_sha`, `fingerprint`, and
`expires`. Use full lowercase hashes and a UTC expiry in
`YYYY-MM-DDTHH:MM:SSZ` format. A workflow input or `--force` is not consent.

The owner can revoke either a direct or a delegated approval: edit or minimize
the original comment so it no longer passes, and post an audit record starting
with `CASHEW MANAGED REVOCATION v1` on its own line, followed by a JSON object
with `approval_url` set to the original comment's URL. Keep the revocation
visible. Release verification rejects edited, missing, expired, or revoked
approvals and does not transfer consent between operations.

## Delegated delivery of owner decisions

This procedure applies to Managed CAUTION approvals and the separate
[v0.11.0 package qualification](release-artifact-promotion.md). The owner
decides; Droid only delivers. Use the existing authenticated owner GitHub CLI
session, without changing credentials or settings. The validators check the
numeric GitHub account and the exact v1 receipts; they cannot tell who typed a
comment, verify the owner's chat identity or consent, or enforce the separate
disclosure. That is an operator check, not a new CI approval path.

1. In the workstream chat, show the verified evidence, exact candidate,
   exact comment bodies and destination, including the separate disclosure.
   The owner must explicitly approve the scoped records and authorize Droid
   to post those exact bodies to #272 once. A previous approval, draft,
   silence, or permission to dispatch does not count. Managed and package
   approvals require separate decisions; do not change the approved text,
   scope, or expiry after consent.
2. Before posting anything, inventory all live tracker comments, not just
   the current batch or candidate. Check for an existing disclosure for the
   same batch and overlaps using the validators' scopes:
   - Managed matches `operation`, `sha`, `hermes_sha`, and `fingerprint`;
     expiry and the admission cutoff restrict validity, not scope. For
     example, `tracking-seed` uses a fixed historical SHA and may produce the
     same fingerprint under a different release candidate. An earlier live
     approval can match that new run even though the earlier disclosure
     names a different candidate. Do not reuse it as new consent or create
     a second valid receipt for the same scope.
   - Package qualification requires one record for the exact candidate,
     not one per batch or artifact. An existing qualification record for
     that candidate can block a new one even if the original is no longer
     usable. Check package revocation markers across all candidates.

   Stop on a prior overlapping record, an existing disclosure for the
   same batch, conflicting authority, or an incomplete inventory. Reconcile
   read-only and let the owner decide separately how to resolve the conflict.
3. Immediately before **each** write, including the disclosure and every
   receipt after disclosure/readback, refresh the tracker inventory. Confirm
   the current CLI account is the canonical owner, the tracker and frozen
   candidate match, the exact authorized scopes remain valid, expiry has not
   passed, and the approved source run and artifact are still current and
   available where applicable. The inventory must contain no unexpected
   overlap, changed or revoked receipt, or duplicate disclosure. The only
   existing posts expected from this batch are its successfully read-back
   disclosure and receipts for earlier, distinct scopes. Do not repost any
   of them. Preflight and posting are not atomic; do not run concurrent
   delivery for the same scopes.
4. Post one plain-language disclosure on #272 first for each batch. Say
   **“Delivered by Droid using the repository owner's authenticated GitHub
   session at the owner's explicit direction.”** Include the full candidate
   SHA and the exact scope: for Managed, the operations, source and stock
   Hermes SHAs, fingerprints and expiries; for package qualification, the
   rehearsal run, attempt, artifact ID and both filenames, sizes and hashes.
   Do not include chat text, private provenance links, or credentials. The
   disclosure is not an approval and must not begin with any approval or
   revocation marker. Do not put it inside or edit it into a v1 receipt.
5. Read back the disclosure before posting the first receipt. Post each
   approved v1 body unchanged at most once and read it back before the next
   write. Verify the exact body, canonical owner account, permalink, unedited
   and unminimized state, timing, and absence of duplicate or revoked
   receipts. In the private workstream audit, retain the scoped owner
   decision, exact intended bodies, and verified GitHub permalinks. Stop on
   an error, partial or uncertain result, mismatch, duplicate, expiry or
   revocation. Reconcile read-only and obtain new explicit authorization
   before any corrective write. Do not automatically retry, edit, substitute,
   or accept comments.

Delivery does not authorize managed installation, a workflow dispatch,
tagging, or publication. Verify the live records and obtain each separate
authorization before moving on. The owner can revoke delivered receipts
through the same rules as direct ones.

## Evidence for the release gate

The verifier emits one JSON record for an admitted operation. After all six
stock operations and their checks succeed, the canonical managed workflow
stores those records in `managed-admission.json` as an object containing
`schema_version` (currently `1`), `candidate`, `hermes_revision`, and
`operations`. Its immutable artifact is named
`managed-admission-<run ID>-<attempt>`. The release gate must verify that the
artifact is from the successful current attempt and independently check the
same original approvals immediately before publication. The evidence file
alone is not consent.
