#!/usr/bin/env python3
"""Audit PSSL/GCN OrbShdr shaders across TLOU PSARC packages and update 1.11.

Scans standalone bytecode containers (.vxo/.pxo/.cxo/.gxo) and embedded level/actor
packages (.pak), extracts exact GCN code slices via AmdGpu::BinaryInfo (OrbShdr),
checks for hash collisions, classifies stages and SRT usage, and optionally writes
a JSON manifest for offline AOT compilation.
"""

from __future__ import annotations

import argparse
import collections
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import struct
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tlou_find_shader import packages, psarc_entries  # noqa: E402

SHADER_ENTRY_EXTS = (".vxo", ".pxo", ".cxo", ".gxo", ".pak")
ORB_MAGIC = b"OrbShdr"
VCCHI_TOKEN = 0xBEEB03FF
S_ENDPGM = 0xBF810000

STAGE_NAMES = {
    0: "PS",
    1: "VS",
    2: "ES",
    3: "LS",
    4: "CS",
    5: "GS",
    6: "VS_copy",
    7: "HS",
    8: "DS",
}


@dataclass(frozen=True)
class OrbShaderRecord:
    """Parsed metadata and exact GCN code bounds for one OrbShdr entry."""

    package_name: str
    entry_name: str
    orb_offset: int
    version: int
    stage: str
    stage_id: int
    pssl_or_cg: int
    cached: int
    source_type: int
    code_offset: int
    code_length: int
    has_vcchi: bool
    chunk_usage_dw: int
    input_slots: int
    is_srt: bool
    is_srt_used_valid: bool
    is_extended_usage: bool
    shader_hash: int
    crc32: int
    code_digest: str


def resolve_code_bounds(data: bytes, orb_pos: int, length: int) -> tuple[int, bool] | None:
    """Return (code_offset, has_vcchi) for an OrbShdr block, or None if invalid."""
    if length < 4 or length % 4 != 0 or orb_pos < length:
        return None
    scan_lo = max(0, orb_pos - length - 256)
    scan_lo -= scan_lo % 4
    scan_hi = max(0, orb_pos - length + 4)
    for off in range(scan_lo, scan_hi, 4):
        if off + 8 <= orb_pos and struct.unpack_from("<I", data, off)[0] == VCCHI_TOKEN:
            w1 = struct.unpack_from("<I", data, off + 4)[0]
            if off + (w1 + 1) * 8 == orb_pos and off + length <= orb_pos:
                if struct.unpack_from("<I", data, off + length - 4)[0] == S_ENDPGM:
                    return off, True
    # Older OrbShdr binaries omit the vcchi jump token; locate trailing s_endpgm.
    tail_lo = max(length - 4, orb_pos - 512)
    for end_off in range(orb_pos, tail_lo, -4):
        if end_off >= 4 and struct.unpack_from("<I", data, end_off - 4)[0] == S_ENDPGM:
            start = end_off - length
            if start >= 0:
                return start, False
    return None


def iter_orb_shaders(
    data: bytes, package_name: str, entry_name: str
) -> tuple[list[OrbShaderRecord], list[tuple[str, str, int, int]]]:
    """Parse every OrbShdr block inside `data`, returning records and any boundary errors."""
    records: list[OrbShaderRecord] = []
    errors: list[tuple[str, str, int, int]] = []
    for match in re.finditer(ORB_MAGIC, data):
        pos = match.start()
        if pos + 28 > len(data):
            continue
        version = data[pos + 7]
        bits, chunk_dw, input_slots, srt_flags, _res3, shader_hash, crc32 = (
            struct.unpack_from("<IBBBBQI", data, pos + 8)
        )
        length = (bits >> 8) & 0xFFFFFF
        stage_id = (bits >> 2) & 0xF
        bounds = resolve_code_bounds(data, pos, length)
        if bounds is None:
            errors.append((package_name, entry_name, pos, length))
            continue
        code_offset, has_vcchi = bounds
        code_bytes = data[code_offset : code_offset + length]
        digest = hashlib.blake2b(code_bytes, digest_size=8).hexdigest()
        records.append(
            OrbShaderRecord(
                package_name=package_name,
                entry_name=entry_name,
                orb_offset=pos,
                version=version,
                stage=STAGE_NAMES.get(stage_id, f"UNK_{stage_id}"),
                stage_id=stage_id,
                pssl_or_cg=bits & 1,
                cached=(bits >> 1) & 1,
                source_type=(bits >> 6) & 0x3,
                code_offset=code_offset,
                code_length=length,
                has_vcchi=has_vcchi,
                chunk_usage_dw=chunk_dw,
                input_slots=input_slots,
                is_srt=bool(srt_flags & 1),
                is_srt_used_valid=bool((srt_flags >> 1) & 1),
                is_extended_usage=bool((srt_flags >> 2) & 1),
                shader_hash=shader_hash,
                crc32=crc32,
                code_digest=digest,
            )
        )
    return records, errors


def canonical_shader_entry(entry_name: str) -> str:
    """Normalize base vs patch paths (patch prefixes entries with build/ps4/main/)."""
    lower = entry_name.replace("\\", "/").lower()
    prefix = "build/ps4/main/"
    if lower.startswith(prefix):
        lower = lower[len(prefix) :]
    if lower.startswith("bin/shaders/"):
        lower = lower[len("bin/") :]
    return lower


def default_game_dir() -> Path:
    root = Path(__file__).resolve().parent.parent
    candidates = [root / "CUSA00552", root.parent / "CUSA00552"]
    try:
        for child in sorted(root.parent.iterdir()):
            if child.is_dir():
                candidates.append(child / "CUSA00552")
    except OSError:
        pass
    for candidate in candidates:
        try:
            if (candidate / "eboot.bin").is_file() or candidate.is_dir():
                return candidate
        except OSError:
            continue
    return root.parent / "CUSA00552"


def audit_packages(pkg_paths: list[Path], verbose: bool = False) -> dict:
    """Scan all `pkg_paths` and aggregate shader inventory statistics."""
    start_ts = time.monotonic()
    total_occurrences = 0
    total_bytes = 0
    boundary_errors: list[tuple[str, str, int, int]] = []
    by_pkg: dict[str, collections.Counter] = {}
    unique_by_key: dict[tuple[int, str], dict] = {}
    hash_code_variants: dict[tuple[int, str], set[str]] = collections.defaultdict(set)
    seen_standalone_paths: set[str] = set()
    shadowed_standalone = 0

    for pkg_path in pkg_paths:
        pkg_name = pkg_path.name
        pkg_stats = collections.Counter()
        by_pkg[pkg_name] = pkg_stats
        if verbose:
            print(f"Scanning {pkg_path}...", flush=True)
        for entry_name, read_fn in psarc_entries(pkg_path):
            lower = entry_name.lower()
            if not lower.endswith(SHADER_ENTRY_EXTS):
                continue
            is_standalone = not lower.endswith(".pak")
            canon = canonical_shader_entry(lower)
            if is_standalone:
                if canon in seen_standalone_paths:
                    shadowed_standalone += 1
                    pkg_stats["shadowed_standalone"] += 1
                    continue
                seen_standalone_paths.add(canon)

            data = read_fn()
            recs, errs = iter_orb_shaders(data, pkg_name, entry_name)
            boundary_errors.extend(errs)
            for rec in recs:
                total_occurrences += 1
                total_bytes += rec.code_length
                pkg_stats["occurrences"] += 1
                pkg_stats[f"stage:{rec.stage}"] += 1
                pkg_stats["pak" if not is_standalone else "standalone"] += 1

                key = (rec.shader_hash, rec.stage)
                hash_code_variants[key].add(rec.code_digest)
                if key not in unique_by_key:
                    unique_by_key[key] = {
                        "shader_hash": f"0x{rec.shader_hash:016x}",
                        "stage": rec.stage,
                        "code_length": rec.code_length,
                        "is_srt": rec.is_srt,
                        "has_vcchi": rec.has_vcchi,
                        "input_slots": rec.input_slots,
                        "container": "pak" if not is_standalone else "standalone",
                        "sample_package": pkg_name,
                        "sample_entry": entry_name,
                        "code_digest": rec.code_digest,
                        "occurrences": 1,
                    }
                else:
                    unique_by_key[key]["occurrences"] += 1

    collisions = {
        f"0x{h:016x}:{st}": len(digests)
        for (h, st), digests in hash_code_variants.items()
        if len(digests) > 1
    }

    stage_unique = collections.Counter()
    srt_unique = collections.Counter()
    container_unique = collections.Counter()
    unique_bytes = 0
    max_code_bytes = 0
    for item in unique_by_key.values():
        st = item["stage"]
        stage_unique[st] += 1
        srt_unique[f"{st}:{'srt' if item['is_srt'] else 'static'}"] += 1
        container_unique[item["container"]] += 1
        unique_bytes += item["code_length"]
        if item["code_length"] > max_code_bytes:
            max_code_bytes = item["code_length"]

    return {
        "elapsed_s": round(time.monotonic() - start_ts, 2),
        "packages_scanned": len(pkg_paths),
        "total_occurrences": total_occurrences,
        "total_gcn_bytes": total_bytes,
        "shadowed_standalone_entries": shadowed_standalone,
        "boundary_errors": len(boundary_errors),
        "boundary_error_samples": boundary_errors[:10],
        "unique_shaders": len(unique_by_key),
        "unique_gcn_bytes": unique_bytes,
        "max_gcn_bytes": max_code_bytes,
        "hash_code_collisions": collisions,
        "unique_by_stage": dict(sorted(stage_unique.items())),
        "unique_by_srt": dict(sorted(srt_unique.items())),
        "unique_by_container": dict(sorted(container_unique.items())),
        "by_package": {k: dict(v) for k, v in by_pkg.items() if v.get("occurrences", 0) or v.get("shadowed_standalone", 0)},
        "manifest": sorted(
            unique_by_key.values(),
            key=lambda x: (x["stage"], x["is_srt"], int(x["shader_hash"], 16)),
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", type=Path, default=default_game_dir())
    parser.add_argument("--package", type=Path, action="append")
    parser.add_argument("--json", type=Path, help="Optional JSON report/manifest path")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    pkg_paths = args.package or packages(args.game)
    report = audit_packages(pkg_paths, verbose=args.verbose)

    print(f"Scanned {report['packages_scanned']} PSARC package(s) in {report['elapsed_s']} s")
    print(f"Total OrbShdr occurrences : {report['total_occurrences']:,} ({report['total_gcn_bytes'] / (1024 * 1024):.2f} MiB GCN bytecode)")
    print(f"Shadowed base *xo entries : {report['shadowed_standalone_entries']:,}")
    print(f"Boundary resolve errors   : {report['boundary_errors']}")
    print(f"Unique (hash, stage)      : {report['unique_shaders']:,} ({report['unique_gcn_bytes'] / (1024 * 1024):.2f} MiB unique GCN, max {report['max_gcn_bytes']} B)")
    print(f"Hash->bytecode collisions : {len(report['hash_code_collisions'])}")
    print("Unique by stage           :", report["unique_by_stage"])
    print("Unique by SRT vs static   :", report["unique_by_srt"])
    print("Unique by container       :", report["unique_by_container"])
    if report["hash_code_collisions"]:
        print("COLLISIONS:", list(report["hash_code_collisions"].items())[:20])
    if report["boundary_error_samples"]:
        print("BOUNDARY ERRORS:", report["boundary_error_samples"])

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Wrote manifest to {args.json}")


if __name__ == "__main__":
    main()
