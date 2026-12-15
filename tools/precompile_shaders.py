#!/usr/bin/env python3
"""Offline shader precompiler and cache warmer orchestrator for TLOU Remastered PC.

Reuses the PSARC / OrbShdr scanner (tools/audit_shaders.py) to export a compact GSCN
bytecode corpus, invokes the native C++ gow3-shader-precompile binary against libgow3gpu,
optionally runs Khronos spirv-val over standalone compiled SPIR-V binaries, warms
VkPipelineCache / pipeline-binaries, and builds sequential BlobPacks (shaders.pack /
binaries.pack) for low-seek HDD startup.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import gc
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

import gow3_data  # noqa: E402
from audit_shaders import (  # noqa: E402
    SHADER_ENTRY_EXTS,
    canonical_shader_entry,
    default_game_dir,
    iter_orb_shaders,
)
from tlou_find_shader import packages, psarc_entries  # noqa: E402

GSCN_MAGIC = b"GSCN"
GSCN_VERSION = 1


def find_precompile_bin(explicit: Path | None = None) -> Path:
    """Locate the newest compiled gow3-shader-precompile executable."""
    if explicit:
        return explicit
    candidates = [
        ROOT / "gow3_pc/out/gpu/gow3-shader-precompile",
        ROOT / "gow3_pc/out/gow3-shader-precompile",
        ROOT / "gow3-shader-precompile",
    ]
    if sys.platform == "win32":
        candidates = [p.with_suffix(".exe") for p in candidates]
    existing = [p for p in candidates if p.is_file()]
    if existing:
        return max(existing, key=lambda p: p.stat().st_mtime)
    raise FileNotFoundError(
        f"gow3-shader-precompile binary not found (checked {', '.join(str(c) for c in candidates)})"
    )


def default_cache_dir() -> Path:
    return gow3_data.data_root(ROOT) / "tlou-user/cache/CUSA00552"


def write_gcn_batch(
    records: list[tuple[int, int, bool, bytes]], out_path: Path
) -> int:
    """Write unique (shader_hash, stage_id, is_srt, code_bytes) tuples to GSCN batch file."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("wb") as f:
        f.write(struct.pack("<4sII", GSCN_MAGIC, GSCN_VERSION, len(records)))
        for shader_hash, stage_id, is_srt, code in records:
            f.write(
                struct.pack(
                    "<QBBHI",
                    shader_hash,
                    stage_id,
                    1 if is_srt else 0,
                    0,
                    len(code),
                )
            )
            f.write(code)
    return len(records)


def extract_gcn_records(
    pkg_paths: list[Path],
    all_psarcs: bool = False,
    needed_hashes: set[int] | None = None,
    include_fast_all: bool = True,
    progress_cb=None,
) -> list[tuple[int, int, bool, bytes]]:
    """Extract unique GCN shader bytecode slices from PSARC archives."""
    fast_names = {"patch.psarc", "bin.psarc"}
    fast_pkgs = [p for p in pkg_paths if p.name.lower() in fast_names]
    extra_pkgs = [p for p in pkg_paths if p.name.lower() not in fast_names] if (all_psarcs or needed_hashes) else []
    ordered_pkgs = fast_pkgs + extra_pkgs

    unique: dict[tuple[int, int], tuple[int, int, bool, bytes]] = {}
    seen_standalone: set[str] = set()
    remaining_needed = set(needed_hashes) if needed_hashes else set()
    total_pkgs = len(ordered_pkgs)

    def _scan_pkg(pkg: Path, extra: bool, known_standalone: frozenset[str], need_set: set[int] | None):
        pkg_unique: dict[tuple[int, int], tuple[int, int, bool, bytes]] = {}
        pkg_standalone: list[tuple[str, list[tuple[tuple[int, int], tuple[int, int, bool, bytes]]]]] = []
        local_seen = set(known_standalone)
        for entry_name, read_fn in psarc_entries(pkg):
            lower = entry_name.lower()
            if not lower.endswith(SHADER_ENTRY_EXTS):
                continue
            is_standalone = not lower.endswith(".pak")
            canon = canonical_shader_entry(lower) if is_standalone else ""
            if is_standalone:
                if canon in local_seen:
                    continue
                local_seen.add(canon)
            data = read_fn()
            recs, _ = iter_orb_shaders(data, pkg.name, entry_name)
            file_items: list[tuple[tuple[int, int], tuple[int, int, bool, bytes]]] = []
            for rec in recs:
                want = (
                    all_psarcs
                    or (not extra and include_fast_all)
                    or (need_set is not None and rec.shader_hash in need_set)
                )
                if want:
                    key = (rec.shader_hash, rec.stage_id)
                    code = data[rec.code_offset : rec.code_offset + rec.code_length]
                    item = (rec.shader_hash, rec.stage_id, rec.is_srt, code)
                    if is_standalone:
                        file_items.append((key, item))
                    elif key not in pkg_unique:
                        pkg_unique[key] = item
                if need_set is not None:
                    need_set.discard(rec.shader_hash)
            if is_standalone and file_items:
                pkg_standalone.append((canon, file_items))
            if extra and not all_psarcs and need_set is not None and not need_set:
                break
        return pkg_unique, pkg_standalone

    def _merge_pkg(res: tuple[dict, list] | None) -> None:
        if not res:
            return
        pkg_u, pkg_st = res
        for canon, file_items in pkg_st:
            if canon not in seen_standalone:
                seen_standalone.add(canon)
                for key, item in file_items:
                    unique.setdefault(key, item)
        for key, item in pkg_u.items():
            unique.setdefault(key, item)

    done_pkgs = 0
    for pkg in fast_pkgs:
        if progress_cb is not None:
            progress_cb(done_pkgs, total_pkgs)
        _merge_pkg(_scan_pkg(pkg, False, frozenset(seen_standalone), remaining_needed))
        done_pkgs += 1

    if extra_pkgs and (all_psarcs or remaining_needed):
        if all_psarcs and len(extra_pkgs) > 1:
            scan_workers = min(len(extra_pkgs), max(1, min(8, (os.cpu_count() or 2) - 1)))
            frozen_seen = frozenset(seen_standalone)
            per_pkg_res: list[tuple[dict, list] | None] = [None] * len(extra_pkgs)
            with ThreadPoolExecutor(max_workers=scan_workers) as pool:
                futs = {pool.submit(_scan_pkg, pkg, True, frozen_seen, None): i for i, pkg in enumerate(extra_pkgs)}
                for fut in as_completed(futs):
                    per_pkg_res[futs[fut]] = fut.result()
                    done_pkgs += 1
                    if progress_cb is not None:
                        progress_cb(min(done_pkgs, total_pkgs - 1), total_pkgs)
            for res in per_pkg_res:
                _merge_pkg(res)
        else:
            for pkg in extra_pkgs:
                if not all_psarcs and not remaining_needed:
                    break
                if progress_cb is not None:
                    progress_cb(done_pkgs, total_pkgs)
                _merge_pkg(_scan_pkg(pkg, True, frozenset(seen_standalone), remaining_needed))
                done_pkgs += 1

    if progress_cb is not None and total_pkgs > 0:
        progress_cb(total_pkgs, total_pkgs)
    return sorted(unique.values(), key=lambda x: (x[1], x[0]))


def collect_cached_shader_hashes(cache_dir: Path) -> set[int]:
    """Read raw pgm_hash values already referenced by cached .spv files for targeted PSARC scans."""
    hashes: set[int] = set()
    if not cache_dir.is_dir():
        return hashes
    for p in cache_dir.glob("0x*_*.spv"):
        stem = p.name.split("_", 1)[0]
        try:
            hashes.add(int(stem, 16))
        except ValueError:
            pass
    return hashes


def validate_spirv_dir(spirv_dir: Path, limit: int = 0) -> tuple[int, list[tuple[str, str]]]:
    """Run Khronos spirv-val over *.spv files in `spirv_dir` when available."""
    validator = shutil.which("spirv-val")
    if not validator:
        return 0, [("spirv-val", "spirv-val executable not found on PATH")]
    files = sorted(spirv_dir.glob("*.spv"))
    if limit > 0:
        files = files[:limit]
    failures: list[tuple[str, str]] = []
    passed = 0
    for spv in files:
        proc = subprocess.run(
            [validator, "--target-env", "vulkan1.3", str(spv)],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            passed += 1
        else:
            failures.append((spv.name, (proc.stderr or proc.stdout).strip()))
    return passed, failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--game", type=Path, default=default_game_dir())
    parser.add_argument("--cache-dir", type=Path, default=default_cache_dir())
    parser.add_argument("--serial", default="CUSA00552")
    parser.add_argument("--bin", type=Path, help="Explicit gow3-shader-precompile path")
    parser.add_argument("--compile-gcn", action="store_true", help="Compile static GCN shaders")
    parser.add_argument("--warm-cache", action="store_true", help="Warm VkPipelineCache & packs")
    parser.add_argument("--migrate-profile", action="store_true")
    parser.add_argument("--retranslate-stale", action="store_true")
    parser.add_argument("--pack-only", action="store_true")
    parser.add_argument("--all-psarcs", action="store_true", help="Export all .pak shaders too")
    parser.add_argument("--no-pack", action="store_true")
    parser.add_argument("--no-vk-module", action="store_true")
    parser.add_argument("--no-vk-pipelines", action="store_true")
    parser.add_argument("--progress", action="store_true", help="Stream live PROGRESS lines")
    parser.add_argument("--spirv-out", type=Path)
    parser.add_argument("--spirv-val", action="store_true", help="Validate emitted .spv via spirv-val")
    parser.add_argument("--resolution", help="GOW3_GAME_RESOLUTION override (e.g. 1280x720)")
    parser.add_argument("-j", "--threads", type=int, default=0)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)

    tool = find_precompile_bin(args.bin)
    env = dict(**__import__("os").environ)
    gow3_data.apply_intel_linux_defaults(env)
    env.setdefault("GOW3_DIRECT_MEMORY_ACCESS", "1")
    env.setdefault("GOW3_GPU_LOG", "off")
    env.setdefault("GOW3_PIPELINE_CACHE", "1")
    env.setdefault("GOW3_PIPELINE_BINARIES", "1")
    env.setdefault("MESA_DISK_CACHE_SINGLE_FILE", "1")
    env.setdefault("MESA_SHADER_CACHE_MAX_SIZE", "10G")
    if args.resolution:
        env["GOW3_GAME_RESOLUTION"] = args.resolution

    if args.pack_only:
        cmd = [str(tool), "--cache-dir", str(args.cache_dir), "--serial", args.serial, "--pack-only"]
        if args.json:
            cmd += ["--json", str(args.json)]
        return subprocess.run(cmd, env=env).returncode

    if not args.compile_gcn and not args.warm_cache:
        args.warm_cache = True

    with tempfile.TemporaryDirectory(prefix="tlou-precompile-") as tmp:
        tmp_dir = Path(tmp)
        gcn_batch = tmp_dir / "gcn-batch.bin"
        needed = None
        if not args.all_psarcs and (args.migrate_profile or args.retranslate_stale):
            needed = collect_cached_shader_hashes(args.cache_dir)
        need_gcn = args.compile_gcn or args.all_psarcs or bool(needed)
        if need_gcn and args.game.is_dir():
            pkgs = packages(args.game)
            scan_cb = (lambda done, total: print(f"PROGRESS scan {done} {total}", flush=True)) if args.progress else None
            records = extract_gcn_records(
                pkgs,
                all_psarcs=args.all_psarcs,
                needed_hashes=needed,
                include_fast_all=bool(args.compile_gcn or args.all_psarcs),
                progress_cb=scan_cb,
            )
            written = write_gcn_batch(records, gcn_batch)
            del records
            gc.collect()
            print(f"Exported {written} unique GCN shader(s) to {gcn_batch}", flush=True)
        else:
            gcn_batch = None

        spirv_out = args.spirv_out
        if args.spirv_val and not spirv_out:
            spirv_out = tmp_dir / "spv"

        cmd = [str(tool), "--cache-dir", str(args.cache_dir), "--serial", args.serial]
        if gcn_batch:
            cmd += ["--gcn-batch", str(gcn_batch)]
        if args.compile_gcn:
            cmd.append("--compile-gcn")
            if args.no_vk_module:
                cmd.append("--no-vk-module")
            if args.no_vk_pipelines:
                cmd.append("--no-vk-pipelines")
        if spirv_out:
            cmd += ["--spirv-out", str(spirv_out)]
        if args.warm_cache:
            cmd.append("--warm-cache")
        if args.migrate_profile:
            cmd.append("--migrate-profile")
        if args.retranslate_stale:
            cmd.append("--retranslate-stale")
        if args.no_pack:
            cmd.append("--no-pack")
        if args.progress:
            cmd.append("--progress")
        if args.threads > 0:
            cmd += ["--threads", str(args.threads)]
        if args.json:
            cmd += ["--json", str(args.json)]

        rc = subprocess.run(cmd, env=env).returncode
        if rc == 0 and args.spirv_val and spirv_out:
            passed, failures = validate_spirv_dir(spirv_out)
            print(f"spirv-val: {passed} valid module(s), {len(failures)} failure(s)", flush=True)
            for name, err in failures[:10]:
                print(f"  FAIL {name}: {err}", file=sys.stderr)
            if failures:
                return 1
        return rc


if __name__ == "__main__":
    raise SystemExit(main())
