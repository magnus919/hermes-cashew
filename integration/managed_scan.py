"""Serialize exact stock Hermes scanner findings without terminal formatting."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path

SCAN_RECORD = "MANAGED_SCAN "


def main() -> None:
    from hermes_cli import plugins_cmd, plugins_install_scan

    host = Path(sys.argv[2]).resolve(strict=True)
    for module in (plugins_cmd, plugins_install_scan):
        if Path(module.__file__).resolve() != host / "hermes_cli" / (
            module.__name__.split(".")[-1] + ".py"
        ):
            raise RuntimeError("scan did not load the exact Hermes fixture")
    if not plugins_cmd._scan_on_install_enabled():
        raise RuntimeError("stock Hermes scanning is disabled")
    checkout = Path(sys.argv[1]).resolve(strict=True)
    result = plugins_install_scan.scan_plugin(checkout)
    findings = [asdict(f) for f in result.findings]
    print(
        SCAN_RECORD
        + json.dumps(
            {
                "classification": {"safe": "PASS", "caution": "CAUTION"}.get(
                    result.verdict
                ),
                "findings": findings,
            }
        )
    )


if __name__ == "__main__":
    main()
