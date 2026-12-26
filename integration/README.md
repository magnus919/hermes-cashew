# Pinned Hermes integration lane

After [candidate evaluation](../docs/upstream-compatibility.md#candidate-evaluation), verify the proposed pin in all three layouts, including durable cron.

This lane verifies the provider against real Hermes modules in a separate
process. It must not run through the repository `tests/conftest.py`, which
injects a local `MemoryProvider` and `MemoryManager` substitute.

The `Pinned Hermes lifecycle` CI job runs this matrix on main and pull
requests using the wheel built by `wheel-smoke` in the same workflow run.
The job logs the pinned host revision, tested checkout, wheel digest, and
scenario results. Dependencies are provisioned before the offline harness runs.

The lane is supported on Python 3.11 through 3.13, matching the pinned Hermes
source, on the POSIX platforms supported by this plugin. Install the host
dependencies before running it. The command
does not install packages, access credentials, or write the real `~/.hermes`.

Prepare the pinned host source from the public immutable archive:

```sh
set -eu
REV=990473a79c6b0396b0a648fdd85ee8f7a5c267d3
SHA256=6c8585bfcb3807b7f0c1038be080429e0465137634745b9e48e11b65a9653bda
DEST=/tmp/hermes-agent-$REV
ARCHIVE=/tmp/hermes-agent-$REV.tar.gz
mkdir -p "$(dirname "$DEST")"
curl -fL "https://github.com/NousResearch/hermes-agent/archive/$REV.tar.gz" -o "$ARCHIVE"
printf '%s  %s\n' "$SHA256" "$ARCHIVE" | shasum -a 256 -c -
rm -rf "$DEST"
mkdir -p "$DEST"
tar -xzf "$ARCHIVE" --strip-components=1 -C "$DEST"
cat > "$DEST/.hermes-source.json" <<EOF
{"revision":"$REV","archive_sha256":"$SHA256"}
EOF
```

Create a separate host environment from the pinned checkout before the
offline run. Hermes' frozen lock supplies its host dependencies; the plugin installs its ordinary runtime dependencies and bundled engine:

```sh
HERMES_TEST_ENV=/tmp/hermes-agent-$REV-venv
UV_PROJECT_ENVIRONMENT="$HERMES_TEST_ENV" uv sync --frozen --no-install-project --project "$DEST"
uv pip install --python "$HERMES_TEST_ENV/bin/python" .
"$HERMES_TEST_ENV/bin/python" scripts/verify-cashew-baseline.py --installed
```

Run the lane with the interpreter that has Hermes and Cashew installed:

```sh
HERMES_PINNED_SOURCE=/tmp/hermes-agent-990473a79c6b0396b0a648fdd85ee8f7a5c267d3 \
  "$HERMES_TEST_ENV/bin/python" integration/run_pinned_host.py
```

To exercise a built wheel at the real Hermes boundary, install the wheel into
the same clean interpreter first, then run the matrix. The older host wheel scenario
links the installed distribution's provider package into a disposable Hermes
development overlay as an older host regression (not native discovery), and
fails if it resolves the repository checkout:

```sh
"$HERMES_TEST_ENV/bin/pip" install --force-reinstall dist/*.whl
HERMES_PINNED_SOURCE=/tmp/hermes-agent-990473a79c6b0396b0a648fdd85ee8f7a5c267d3 \
  "$HERMES_TEST_ENV/bin/python" integration/run_pinned_host.py
```

Check explicit auxiliary-role admission separately with the same pinned source:

```sh
HERMES_PINNED_SOURCE=/tmp/hermes-agent-990473a79c6b0396b0a648fdd85ee8f7a5c267d3 \
  "$HERMES_TEST_ENV/bin/python" integration/check_auxiliary_role_policy.py
```

The probe accepts an explicit `provider: auto` mapping and rejects a malformed
`model: null` mapping before Hermes' client resolver can auto-route it.

The command runs both the flat `hermes plugins install` loader and the
bundled/development loader. A missing or mismatched host source is an explicit
setup failure. The test patches only the embedding model and external client
resolution; Hermes loader, `MemoryManager`, `MemoryProvider`, auxiliary task
routing, `cron.jobs`, and SQLite remain real. It proves loader and lifecycle
compatibility with the verified source pin, not native embedding-model health
or complete process-crash containment.

Cron subprocess execution is part of every scenario. The harness parses the
cron JSON, requires a non-empty result with a documented status and selected
nodes, and verifies that a synthetic eligible record was durably consolidated
in the temporary database. The current main branch includes the flat-install
import fix from issue #186, so the flat and development scenarios are expected
to pass. A cron failure remains an actionable integration failure rather than a
skipped check. The development scenario can still be run alone with
`--scenario dev` or `--scenario wheel` can be used when isolating loader
behavior; the wheel scenario requires a clean interpreter containing the built
`hermes-cashew` wheel. The default matrix runs flat, development, and wheel
scenarios.

## Native owner-managed wheel on Hermes v1.1.0

Use a disposable owner-managed virtual environment with Python 3.14 and two
Hermes checkouts at `064c0c9df2d1df27a813b5978bcd11fd757dcb2d` (v1.1.0).
Use a pristine reference checkout (`HERMES_110_SOURCE`) for the frozen lock and
verification, and a separate clean checkout (`HERMES_INSTALL_SOURCE`) for the
supported editable host install. Hermes does not support building its wheel
outside Nix. The tag's Python package metadata still reports `1.0.6`; the
runner verifies the exact revision and compares installed module bytes with it.
Cashew itself must be installed from the exact candidate wheel:

```sh
UV_PROJECT_ENVIRONMENT="$WHEEL_VENV" uv sync --frozen --no-dev --no-install-project \
  --python 3.14 --project "$HERMES_110_SOURCE"
uv pip install --python "$WHEEL_VENV/bin/python" --no-deps \
  --editable "$HERMES_INSTALL_SOURCE"
uv pip install --python "$WHEEL_VENV/bin/python" "$CANDIDATE_WHEEL"
env -u PYTHONPATH "$WHEEL_VENV/bin/python" -B integration/run_wheel_host.py \
  --hermes-source "$HERMES_110_SOURCE" --wheel "$CANDIDATE_WHEEL"
```

The runner verifies the reference checkout and each installed editable checkout
before and after the trial. Only the six generated setuptools metadata files
under `hermes_agent.egg-info/` are permitted in the editable checkouts. Local
changes, ignored `.env` or bytecode, and symlinked metadata are rejected. Keep
the disposable venvs outside the editable checkouts. The runtime uses isolated
Python without a Hermes `PYTHONPATH` or interpreter wrapper; a temporary `.pth`
in each disposable venv supplies only the offline embedding fixture.

This runner checks installed provider bytes against the supplied wheel.
Hermes' actual regular `plugins` package discovers and activates Cashew from
wheel metadata, with no Cashew checkout on the runtime import path and no
provider symlink. It proves offline turn persistence, recall across a fresh
interpreter, and one retained script-only job that writes an embedding
through the real scheduler. Adding a directory installation to the same profile
then checks that Hermes lists Cashew once, the stale wheel job does no work, and
directory initialization preserves the same job ID and resumes maintenance.
The model is a deterministic fixture, not a test of ML model availability.
It does not exercise hosted isolation or a Hermes-managed dependency rebuild.

To add a same-profile upgrade check, provision a second disposable environment
with the same host lock and its own exact editable host checkout. Install the
published 0.10.2 wheel and `cashew-brain==1.2.1` there:

```sh
UV_PROJECT_ENVIRONMENT="$PREVIOUS_VENV" uv sync --frozen --no-dev --no-install-project \
  --python 3.14 --project "$HERMES_110_SOURCE"
uv pip install --python "$PREVIOUS_VENV/bin/python" --no-deps \
  --editable "$HERMES_PREVIOUS_INSTALL_SOURCE"
uv pip install --python "$PREVIOUS_VENV/bin/python" "$PYPI_WHEEL" 'cashew-brain==1.2.1'
```

Add `--previous-python "$PREVIOUS_VENV/bin/python" --previous-wheel "$PYPI_WHEEL"`
to the runner. It checks the published wheel digest, seeds history using the
old symlink workaround, stops it cleanly, removes the disposable workaround,
and verifies that the candidate retains the graph and configuration using the
bundled engine. This checks the switch between owner-managed environments, not
the package resolver's in-place update transaction.


## Managed Hermes 1.1.0 release lane

The older lane above stays in CI. This separate lane invokes the actual
Hermes package manager, including dependency admission, against exact commits.
Dispatch **Managed Hermes qualification** on `main` with the full commit SHA
at the selected ref. The run must use that commit for both the workflow and
the tested checkout. A stock PASS needs no approval, but still records the
full findings fingerprint. Each CAUTION needs its own unedited maintainer
approval on the [canonical release tracker](https://github.com/magnus919/hermes-cashew/issues/272)
for the exact commit, Hermes revision, operation, and findings fingerprint.
The diagnostic CLI flag does not count. DANGEROUS and unknown classifications
remain blocking.

Separate ephemeral jobs scan the three exact source trees, verify the six
operation admissions, and run the managed lifecycle. Only the approval and
terminal verdict jobs receive the read-only GitHub token. The runtime job
matches a fresh stock scan and unforced preflight before each operation and
checks expiration before using an approval. The terminal **Managed release
verdict** verifies the runtime evidence and rechecks the same approvals for
edits, expiry, and revocation before uploading `managed-admission-<run>-<attempt>`.
Keep the runtime evidence and admission artifact with the release evidence.
A missing or failed verdict is a release HOLD. After a failed attempt, rerun
all jobs. Rerunning only failed jobs cannot reuse an earlier attempt's scans,
approvals or runtime evidence.

Use a disposable UNIX machine/runner, Python 3.14 and a fresh host-only
environment. Do not install Cashew into that interpreter yourself.

```sh
git clone --depth 1 --branch v1.1.0 \
  https://github.com/NousResearch/hermes-agent.git "$HOST_SOURCE"
test "$(git -C "$HOST_SOURCE" rev-parse HEAD)" = \
  064c0c9df2d1df27a813b5978bcd11fd757dcb2d
UV_PROJECT_ENVIRONMENT="$HOST_SOURCE/.venv" \
  uv sync --frozen --no-dev --no-install-project --python 3.14 --project "$HOST_SOURCE"
git fetch origin tag v0.10.3
"$HOST_SOURCE/.venv/bin/python" integration/run_managed_host.py \
  --hermes-source "$HOST_SOURCE" --plugin-source "$CANDIDATE_GIT" \
  --candidate "$CANDIDATE_SHA" --transition-seeded-legacy-cron \
  --migration-probe "$CANDIDATE_GIT/integration/storage_migration_scenarios.py"
```

Supply absolute paths and fetch the three commit objects into the candidate
repository first. Keep the tagged checkout as a pristine template: the runner
clones it locally for each scenario so Hermes' generated script and bytecode
caches do not carry over to another scenario or invocation. The template may
contain the frozen `.venv/` but not unrelated ignored or untracked files.
Runtime phases use the interpreter selected by Hermes PM
and model fixtures, not a preinstalled plugin or an injected Hermes checkout.
Lifecycle, auxiliary, and storage probe processes check Hermes imports against
the committed PM workspace before running the probe.
The package manager may access the package index to resolve requirements.
Model downloads and real credentials are not needed. Temporary profiles and
backup artifacts are discarded when the process exits unless
`--evidence-dir /absolute/new-directory` is supplied to retain the synthetic
pre-upgrade archive and the candidate database image before restore.

The default invocation fails closed on scanner warnings requiring approval.
Review the actual findings for each exact revision. After explicit approval,
repeat `--accept-reviewed-caution <full-sha>` for the reviewed revisions only.
This uses the stock command's confirmation flag and leaves scanning enabled.
A DANGEROUS result remains blocking. Do not carry approval forward to a
different SHA. A run using CAUTION consent can inform diagnosis, but cannot
pass the release verdict.

Hermes also requires `--force` to replace an already-installed pin. Before
using it for replacement, the lane verifies that the old plugin tree has
no local changes and logs a stock unforced install of the exact replacement
revision in a separate profile with no activation or dependency installation.
A replacement cannot proceed unless the unforced preflight reports stock PASS
or the exact CAUTION bound to its current operation and verified approval.

The cases are:

- **Fresh:** exact managed candidate install, memory setup, tool dispatch,
  a new durable turn, restart, script-only cron, inactive-profile no-op,
  and scoped auxiliary fallback.
- **Tracking:** unpinned install of the first index-only bundled revision
  (`602b27c75a92dcfa649a97ab34eff94d88e71c89`), then real
  `hermes plugins update cashew` via a local Git remote. The earlier
  catalog revision `d89e59e` used a direct URL dependency and is not this
  qualified baseline. This is not a Marketplace re-pin or bare-name install.
- **Recovery:** exact prior tag v0.10.3
  (`e1100f80045591046213b8ee7d4c738935f44b29`), full backup, pinned candidate
  replacement, then disable memory, reinstall the exact prior pin, and import.
  `--transition-seeded-legacy-cron` exercises the [explicit operator
  transition](../docs/cron-upgrade.md#migrate-an-unmarked-sleep-job) on the
  one known job this isolated lane created. The runner verifies the trusted
  prior script, backup, and the candidate's in-process provider and reconciler
  origins before editing that exact ID, then checks job
  identity, cadence, next run, enabled state, and script bytes across restore.
  Hermes backs up the plugin files but not their `.git/` directory. Restore the
  matching code first, with memory off, so import cannot overwrite the
  checkout with mixed-revision files. v0.10.3 is off the
  candidate's main history, so `git pull --ff-only` is not the documented
  route for that transition. Verify custom settings, recall and cron ID across
  upgrade and restore.

For release evidence supply `--migration-probe /absolute/probe.py`. The same
managed interpreter runs the script as `--phase seed --profile <home>` before
the full backup and as `--phase verify --profile <copy>` on a disposable
copy of the upgraded profile. The runner requires the seeded custom graph in
the stock backup and compares its nodes, edges, ordinary/native vectors, and
prior metadata against the seeded graph. It moves the live custom graph aside
before stock import, then checks the restored graph and runs the probe's
read-only `--phase verify-restored` on that original profile. Each phase must
emit its exact storage receipts; an exit of zero is not sufficient. The probe
owns its model fixture and migration assertions. The basic managed lane alone
cannot make the migration, upstream
sleep outcomes, concurrent profile/session isolation, or native wheel gates
green. Record those against the same exact release candidate separately.

See [host compatibility boundaries](../docs/hermes-compatibility.md) for the
supported API surface, private seams, and unqualified modes.
