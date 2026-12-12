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
the same clean interpreter first, then run the matrix. The wheel scenario
links the installed distribution's provider package into a disposable Hermes
development overlay, matching the documented package-install workaround, and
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
