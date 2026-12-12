#!/usr/bin/env python3
"""Shared Cashew archive selection and import relocation."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import tarfile
from pathlib import Path, PurePosixPath

VENDOR = Path(__file__).resolve().parents[1] / "plugins/memory/cashew/_vendor"


def source_contract():
    # The verifier owns both the approved identity and the packaging transform.
    # Load its dependency-free module without importing the provider/engine.
    spec = importlib.util.spec_from_file_location(
        "_cashew_source_contract", VENDOR / "verify.py"
    )
    assert spec is not None and spec.loader is not None
    contract = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(contract)
    return contract


def unpack(data: bytes, commit: str):
    license_text = None
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        recorded = archive.pax_headers.get("comment")
        if recorded and recorded != commit:
            raise ValueError(f"archive commit mismatch: {recorded}")
        for member in archive.getmembers():
            path = PurePosixPath(member.name)
            relative = PurePosixPath(*path.parts[1:])
            if (
                member.isfile()
                and relative.parts
                and (
                    relative.parts[0] == "core"
                    or str(relative)
                    in {"scripts/__init__.py", "scripts/migrate_embeddings.py"}
                )
            ):
                if ".." in relative.parts or relative.is_absolute():
                    raise ValueError("invalid upstream path")
                source = archive.extractfile(member)
                assert source is not None
                files[str(relative)] = source.read()
            elif str(relative) == "LICENSE":
                source = archive.extractfile(member)
                assert source is not None
                license_text = source.read()
    return files, license_text


def write_engine(vendor: Path, files: dict[str, bytes], license_text: bytes, contract):
    vendor.mkdir(parents=True, exist_ok=True)
    (vendor / "__init__.py").write_text(
        '"""Private, provenance-verified upstream Cashew engine."""\n'
    )
    (vendor / "LICENSE").write_bytes(license_text)
    hashes = {}
    for name, original in sorted(files.items()):
        relocated = contract.relocate(name, original)
        destination = vendor / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(relocated)
        hashes[name] = {
            "upstream_sha256": hashlib.sha256(original).hexdigest(),
            "runtime_sha256": hashlib.sha256(relocated).hexdigest(),
        }
    return hashes
