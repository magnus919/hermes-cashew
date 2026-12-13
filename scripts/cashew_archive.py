#!/usr/bin/env python3
"""Shared Cashew archive selection and import relocation."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import struct
import tarfile
import zlib
from pathlib import Path, PurePosixPath

VENDOR = Path(__file__).resolve().parents[1] / "plugins/memory/cashew/_vendor"
# Deterministic RFC 1952 gzip header matching the pinned pristine-core.tar.gz:
# magic 1f 8b, deflate (08), FLG=0, mtime=0, XFL=2 (level 9), OS=19 (macOS).
# Emitting the header explicitly avoids Python 3.10 (OS=255) vs 3.12+ (host OS)
# drift from gzip.compress(..., mtime=0).
PRISTINE_GZIP_HEADER = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\x13"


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


def pack_pristine(files: dict[str, bytes]) -> bytes:
    """Build deterministic pristine-core.tar.gz bytes for *files*."""
    pristine = io.BytesIO()
    with tarfile.open(fileobj=pristine, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name, original in sorted(files.items()):
            info = tarfile.TarInfo(name)
            info.size = len(original)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(original))
    raw_tar = pristine.getvalue()
    compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = compressor.compress(raw_tar) + compressor.flush()
    trailer = struct.pack(
        "<LL", zlib.crc32(raw_tar) & 0xFFFFFFFF, len(raw_tar) & 0xFFFFFFFF
    )
    return PRISTINE_GZIP_HEADER + body + trailer
