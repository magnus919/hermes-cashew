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
    module = import_module(f"{type(provider).__module__}.cron_reconcile")
    assert Path(module.__file__).resolve() == expected / "cron_reconcile.py"
    script = home / "scripts" / module.CRON_SCRIPT_NAME
    assert script.is_file() and module.is_private_script_path(script)
    if args.phase == "reconcile":
        print(json.dumps(module.reconcile_existing_sleep_cron(home)))


if __name__ == "__main__":
    main()
