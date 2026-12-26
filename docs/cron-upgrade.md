# Upgrade a profile with an older Cashew sleep job

Cashew v0.10.3 leaves its no-agent sleep job registered after a clean
shutdown. The job has no profile ownership tag. A name, script path, and
cadence are not proof that a job belongs to Cashew.

When an unowned job references the generated `cashew-sleep-cycle.py`, Cashew
reports `cron_ownership_conflict` and leaves the script and all jobs unchanged.
This also applies to paused jobs and to a conflict beside an already tagged
job. A `~`-relative reference is treated as ambiguous, since it depends on the
scheduler's user home. The old scheduler entry is **not** paused automatically.
Keep the profile's scheduler stopped until you can resolve the conflict safely.

## Migrate an unmarked sleep job

Use this procedure only when you can confirm that the exact job was created
by the prior Cashew installation for this profile. Do not retag an unknown
job or a job configured by a user. If there is any shared or ambiguous
reference, stop and resolve it with the job's owner; do not run the edit below.

1. Stop the gateway, any profile sessions, and any other scheduler that can
   run this job. Select the same Hermes profile for every command. Take a full
   `hermes backup` while the old code, memory, script, and scheduler state are
   still together, and check the archive's integrity before proceeding.
2. Confirm the previous install's pinned commit and clean code. The prior
   v0.10.3 Git release peels to
   `e1100f80045591046213b8ee7d4c738935f44b29`. For that exact prior revision,
   compare the backed-up script and the installed script with the trusted
   `plugins/memory/cashew/sleep_cron_script.py` from the prior checkout. Matching
   bytes are a cross-check, not proof of the job's owner.
3. Run `hermes cron list --all`. Record the exact, full job ID, script,
   cadence, next run, and enabled state. Check that exactly one job references
   the generated script, including through absolute paths, relative paths,
   aliases, and monitor scripts. Verify that the job is the expected
   `cashew-sleep-cycle` no-agent job. Do not select it by name, schedule,
   shortened ID, or timing alone.
4. With memory and the scheduler stopped, install the intended pinned
   revision using Hermes' managed plugin command. Confirm the installed
   revision and keep Hermes scanning enabled; this procedure is not approval
   to accept a security warning. Do not start the provider yet.
5. Set `HERMES_HOME` to the verified profile, `HERMES_PYTHON` to the selected
   Hermes interpreter, and `JOB_ID` to the one verified full ID. Change only
   the prompt using the stock Hermes command:

   ```sh
   prompt="$("$HERMES_PYTHON" - <<'PY'
   import hashlib
   import os
   from pathlib import Path

   home = Path(os.environ["HERMES_HOME"]).resolve()
   token = hashlib.sha256(str(home).encode("utf-8")).hexdigest()[:16]
   print(f"hermes-cashew sleep cycle [{token}]")
   PY
   )"
   hermes cron edit "$JOB_ID" --prompt "$prompt"
   ```

6. Use the same Hermes interpreter to load the managed Cashew plugin without
   starting a memory session. Set `HERMES_SOURCE` to the source checkout
   used by that Hermes installation. Check that Hermes loaded the replacement
   from the selected profile before asking Cashew to reconcile:

   ```sh
   PYTHONPATH="$HERMES_SOURCE" "$HERMES_PYTHON" -B - <<'PY'
   import json
   import os
   from importlib import import_module
   from pathlib import Path
   from plugins.memory import load_memory_provider

   home = Path(os.environ["HERMES_HOME"]).resolve()
   provider = load_memory_provider("cashew", register_skills=False)
   if provider is None:
       raise SystemExit("Hermes could not load Cashew")
   module = import_module(f"{type(provider).__module__}.cron_reconcile")
   expected = home / "plugins/cashew/plugins/memory/cashew/cron_reconcile.py"
   if Path(module.__file__).resolve() != expected:
       raise SystemExit("Hermes loaded an unexpected Cashew installation")
   result = module.reconcile_existing_sleep_cron(home)
   print(json.dumps(result))
   raise SystemExit(0 if result["status"] == "reconciled" else 1)
   PY
   ```

   Require `status: reconciled` and the same job ID. Check that the script was
   refreshed and the job's cadence, next run, and enabled state are unchanged.
   Leave the scheduler stopped if reconciliation reports a conflict or the
   checks do not match. Do not edit the scheduler's database or job files.
   After verifying the upgrade, resume the owning profile and confirm recall
   and script-only maintenance.

## Roll back

Stop the profile and scheduler again. Save the failed candidate state
separately; do not overwrite the original backup. Turn memory off, reinstall
the exact prior pin through Hermes, and then use `hermes import` to restore
the original archive. Hermes archives the plugin files, not their Git
metadata, so importing over a different checked-out revision can leave mixed
code. Only resume after confirming the exact prior install, original job
ID, cadence, next run and enabled state, legacy script bytes, and recall.
