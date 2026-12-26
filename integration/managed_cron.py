"""Read or reconcile the synthetic cron job from the committed PM environment."""

import argparse
import inspect
import json
import os
from importlib import import_module
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("snapshot", "check", "reconcile"))
    args = parser.parse_args()
    home = Path(os.environ["HERMES_HOME"]).resolve()
    if args.phase == "snapshot":
        jobs = import_module("cron.jobs")
        with jobs.use_cron_store(home):
            print(
                "MANAGED_CRON_JOBS " + json.dumps(jobs.list_jobs(include_disabled=True))
            )
        return

    memory = import_module("plugins.memory")
    provider = memory.load_memory_provider("cashew", register_skills=False)
    expected = home / "plugins/cashew/plugins/memory/cashew"
    assert provider is not None
    assert Path(inspect.getfile(type(provider))).resolve() == expected / "__init__.py"
    module_name = f"{type(provider).__module__}.cron_reconcile"
    missing_contract = "installed Cashew lacks the guarded cron transition contract"
    try:
        module = import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name != module_name:
            raise
        raise RuntimeError(missing_contract) from exc
    assert Path(module.__file__).resolve() == expected / "cron_reconcile.py"
    private_script = getattr(module, "is_private_script_path", None)
    reconcile = getattr(module, "reconcile_existing_sleep_cron", None)
    if not callable(private_script) or not callable(reconcile):
        raise RuntimeError(missing_contract)
    script = home / "scripts" / module.CRON_SCRIPT_NAME
    assert script.is_file() and private_script(script)
    if args.phase == "reconcile":
        print(json.dumps(reconcile(home)))


if __name__ == "__main__":
    main()
