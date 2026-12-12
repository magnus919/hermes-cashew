#!/usr/bin/env python3
"""Reproduce the private Cashew snapshot from the approved upstream archive."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import tarfile
from pathlib import Path

from cashew_archive import VENDOR, source_contract, unpack, write_engine


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    contract = source_contract()
    data = args.archive.read_bytes()
    if hashlib.sha256(data).hexdigest() != contract.ARCHIVE_SHA256:
        raise SystemExit("upstream archive SHA-256 mismatch")
    files, license_text = unpack(data, contract.COMMIT)
    if license_text is None:
        raise SystemExit("missing upstream LICENSE")
    manifest = {
        "commit": contract.COMMIT,
        "tree": contract.TREE,
        "archive_url": f"https://github.com/magnus919/true/archive/{contract.COMMIT}.tar.gz",
        "archive_sha256": contract.ARCHIVE_SHA256,
        "relocation": "relative intra-engine imports; remove migration CLI sys.path bootstrap",
        "files": write_engine(VENDOR, files, license_text, contract),
        "license_sha256": hashlib.sha256(license_text).hexdigest(),
    }
    pristine = io.BytesIO()
    with tarfile.open(fileobj=pristine, mode="w") as archive:
        for name, original in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(original)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(original))
    snapshot = gzip.compress(pristine.getvalue(), mtime=0)
    (VENDOR / "pristine-core.tar.gz").write_bytes(snapshot)
    manifest["pristine_sha256"] = hashlib.sha256(snapshot).hexdigest()
    (VENDOR / "provenance.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    )
    print(
        f"Bundled {len(files)} upstream files at {contract.COMMIT}; imports relocated only"
    )


if __name__ == "__main__":
    main()
