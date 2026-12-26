# Upgrade a profile with an older Cashew sleep job

Cashew v0.10.3 leaves its no-agent sleep job registered after a clean
shutdown. The job has no profile ownership tag. A name, script path, and
cadence are not proof that a job belongs to Cashew.

When Hermes' cron inventory shows an unowned reference to the generated
`cashew-sleep-cycle.py`, Cashew reports a cron ownership conflict and normal
reconciliation does not rewrite the script or change any job. This includes paused jobs and
conflicts beside an already tagged job. A `~`-relative reference is ambiguous
because it depends on the scheduler's user home. The old scheduler entry
is **not** paused automatically. Keep the profile's scheduler stopped until
you can resolve the conflict safely.

If Cashew cannot establish a valid embedding identity, it separately
attempts to remove only its own tagged jobs so they cannot run against stale
settings. It leaves unowned entries and script bytes alone, even then. If
the conflict remains or suspension cannot be confirmed, stop the scheduler
before resuming any work on that profile.

## Migrate an unmarked sleep job

Use this procedure only when you can confirm that the exact job was created
by the prior Cashew installation for this profile. Do not retag an unknown
job or a job configured by a user. If there is any shared or ambiguous
reference, stop and resolve it with the job's owner; do not run the edit below.
The selected profile must have a private scripts directory and generated
script. Do not proceed with symlinks, shared mounts, or hardlinked scripts.
Cashew rejects visible aliases at the selected path; it cannot discover
another profile or host pointing in from outside the selected tree.
Do not create, edit, or remove cron jobs from another CLI, the dashboard,
or automation during this procedure. This guard checks a snapshot during
normal startup too: Cashew serializes its own reconcilers, not Hermes job
edits after the inventory call. Hermes may also normalize older scheduler
records when reading the inventory. The guard does not provide an atomic
transaction or promise that the scheduler's files will stay byte-identical.

1. Stop the gateway, any profile sessions, and any other scheduler that can
   run this job. Plan and verify the backup and restore scope before changing
   anything (see [Rollback limits](#rollback-limits)). Preserve the old code,
   memory, script, and scheduler state together and check the backup's
   integrity before proceeding. If you cannot safely restore that backup
   without activating the scheduler, stop here.
2. Confirm the previous install's pinned commit and clean code. The prior
   v0.10.3 Git release peels to
   `e1100f80045591046213b8ee7d4c738935f44b29`. For that exact prior revision,
   compare the backed-up script and the installed script with the trusted
   `plugins/memory/cashew/sleep_cron_script.py` from the prior checkout. Matching
   bytes are a cross-check, not proof of the job's owner.
3. Use the same explicit `hermes --profile "$PROFILE"` selector for every
   Hermes CLI command, including for `PROFILE=default`. A sticky named
   profile can override a bare invocation. Set `HERMES_PYTHON` and
   `HERMES_SOURCE` to the selected installation's interpreter and source, and
   export `HERMES_HOME` as the independently verified absolute profile path.
   Confirm the explicit profile resolves to that Python home:

   ```sh
   PYTHONPATH="$HERMES_SOURCE" "$HERMES_PYTHON" -B - "$PROFILE" <<'PY'
   import os
   import sys
   from pathlib import Path
   from hermes_cli.profiles import resolve_profile_env

   expected = Path(os.environ["HERMES_HOME"]).resolve(strict=True)
   actual = Path(resolve_profile_env(sys.argv[1])).resolve(strict=True)
   if expected != actual:
       raise SystemExit(f"Profile resolves to {actual}, expected {expected}")
   PY
   ```

   Run `hermes --profile "$PROFILE" cron list --all`. Record the exact, full
   job ID, script, cadence, next run, and enabled state. Check that exactly one
   job references the generated script, including through absolute paths,
   relative paths, aliases, and monitor scripts. Verify that no other profile
   uses the selected scripts tree or script, and that the job is the expected
   `cashew-sleep-cycle` no-agent job. Do not select it by name, schedule,
   shortened ID, or timing alone.
4. In a separate disposable Hermes installation, run an unforced managed
   `hermes plugins install <source> --ref <full-sha> --no-deps --no-enable`
   for the exact candidate with scanning enabled. Verify the source and full
   SHA. A dangerous, unknown, or unapproved finding is a stop. A pinned
   replacement needs `--force --ref`, which also accepts CAUTION; do not use
   it without an accepted exact preflight or separate maintainer approval
   for the findings and operation. This procedure is not approval.
   Before replacing the pin, verify that the selected profile uses Hermes'
   in-process loading, not hosted plugin isolation. With memory and the
   scheduler stopped, install the reviewed pin and check its exact SHA and
   clean checkout. Do not start a memory session.
5. Set `CANDIDATE_SHA` to the full reviewed commit. Define the check below
   and run `check_cashew_cron check` **before** editing the prompt. This
   verifies the installed provider and reconciler origins without invoking
   reconciliation. A hosted proxy, unexpected origin, or failed check is a
   stop: keep scheduling paused and use the verified offline recovery path
   if replacement already happened. Do not retag the job as a fallback.

   ```sh
   check_cashew_cron() {
     PYTHONPATH="$HERMES_SOURCE" "$HERMES_PYTHON" -B - "$1" "$CANDIDATE_SHA" <<'PY'
   import inspect
   import json
   import os
   import subprocess
   import sys
   from importlib import import_module
   from pathlib import Path
   from plugins.memory import load_memory_provider

   mode, revision = sys.argv[1:]
   home = Path(os.environ["HERMES_HOME"]).resolve()
   checkout = home / "plugins/cashew"
   if subprocess.check_output(["git", "-C", str(checkout), "rev-parse", "HEAD"],
                              text=True).strip() != revision:
       raise SystemExit("Managed checkout does not match the reviewed commit")
   if subprocess.check_output(["git", "-C", str(checkout), "status", "--porcelain",
                               "--ignored=matching"], text=True).strip():
       raise SystemExit("Managed checkout is not clean")
   implementation = checkout / "plugins/memory/cashew"
   provider = load_memory_provider("cashew", register_skills=False)
   if provider is None or Path(inspect.getfile(type(provider))).resolve() != (
       implementation / "__init__.py"
   ):
       raise SystemExit("Hermes did not load the selected in-process provider")
   module = import_module(f"{type(provider).__module__}.cron_reconcile")
   if Path(module.__file__).resolve() != implementation / "cron_reconcile.py":
       raise SystemExit("Hermes loaded an unexpected Cashew reconciler")
   script = home / "scripts" / module.CRON_SCRIPT_NAME
   if not script.is_file() or not module.is_private_script_path(script):
       raise SystemExit("Cashew's generated script is missing or not private")
   if mode == "check":
       raise SystemExit(0)
   if mode != "reconcile":
       raise SystemExit("Expected check or reconcile")
   result = module.reconcile_existing_sleep_cron(home)
   print(json.dumps(result))
   raise SystemExit(0 if result["status"] == "reconciled" else 1)
   PY
   }
   check_cashew_cron check
   ```

6. Set `JOB_ID` to the one verified full ID. Change only the prompt and
   reconcile using the same verified installation:

   ```sh
   prompt="$("$HERMES_PYTHON" - <<'PY'
   import hashlib
   import os
   from pathlib import Path

   home = Path(os.environ["HERMES_HOME"]).resolve()
   token = hashlib.sha256(str(home).encode("utf-8")).hexdigest()[:16]
   print(f"hermes-cashew sleep cycle [{token}]")
   PY
   )" &&
   hermes --profile "$PROFILE" cron edit "$JOB_ID" --prompt "$prompt" &&
   check_cashew_cron reconcile
   ```

   Require `status: reconciled` and the same job ID. Check that the script was
   refreshed and the job's cadence, next run, and enabled state are unchanged.
   Leave the scheduler stopped if reconciliation reports a conflict or the
   checks do not match. Do not edit the scheduler's database or job files.
   After verifying the upgrade, resume the owning profile and confirm recall
   and script-only maintenance.

## Rollback limits

Stop the profile and scheduler again. Save the failed candidate state
separately; do not overwrite the original backup. Turn memory off, reinstall
the exact prior pin through Hermes, then restore the original profile data
with a verified offline restore. Hermes archives plugin files without their
Git metadata, so restoring data before reinstalling the matching code can
leave a mixed checkout. Only resume after confirming the exact prior install,
original job ID, cadence, next run and enabled state, legacy script bytes,
and recall.

Do not use stock `hermes backup` and `hermes import` as a profile-scoped
backup/restore pair. In Hermes 1.1.0, `backup` archives the default root,
which can include other named profiles, while `import` writes to the
selected home. Do not import a root archive into a named profile. Plain
`import` can also start an installed gateway before the operator can verify
the restored state, even if the gateway was stopped beforehand. This
procedure does not qualify a live named-profile or default-home import.

The stock import rehearsal is limited to a disposable system-user home
with a separate, configured default Hermes home and a single synthetic
Hermes root outside the entire default Hermes home. In that layout the backup and
restore roots match, and Hermes reports that it leaves the gateway service
alone. This is not a recipe for restoring a production profile.
