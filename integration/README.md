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
