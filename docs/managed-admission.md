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

## CAUTION requires personal, scoped approval

The repository owner may personally approve a reviewed non-dangerous CAUTION
in a comment on [the canonical release tracker, #272](https://github.com/magnus919/hermes-cashew/issues/272).
The comment starts with `CASHEW MANAGED APPROVAL v1` on its own line, followed
by a JSON object containing exactly `operation`, `sha`, `hermes_sha`,
`fingerprint`, and `expires`. Use full lowercase hashes and a UTC expiry in
`YYYY-MM-DDTHH:MM:SSZ` format. Each operation needs its own record. Bots and
agents must not post approvals, and a workflow input or `--force` is not
consent.

To revoke, edit or minimize the original comment so it no longer passes, and
post an audit record starting with `CASHEW MANAGED REVOCATION v1` on its own
line, followed by a JSON object with `approval_url` set to the original
comment’s URL. Release verification rejects edited, missing, expired, or
revoked approvals and does not transfer consent between operations.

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
