"""Tests for tools/precompile_shaders.py GSCN serialization and helpers."""

import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from precompile_shaders import (  # noqa: E402
    GSCN_MAGIC,
    GSCN_VERSION,
    collect_cached_shader_hashes,
    find_precompile_bin,
    main as precompile_main,
    write_gcn_batch,
)


class PrecompileShadersTest(unittest.TestCase):
    def test_write_gcn_batch_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "batch.bin"
            recs = [
                (0x1122334455667788, 4, False, b"\x00\x00\x81\xbf"),
                (0xAABBCCDDEEFF0011, 0, True, b"\x01\x02\x03\x04\x00\x00\x81\xbf"),
            ]
            count = write_gcn_batch(recs, out)
            self.assertEqual(count, 2)
            raw = out.read_bytes()
            magic, version, n = struct.unpack_from("<4sII", raw, 0)
            self.assertEqual(magic, GSCN_MAGIC)
            self.assertEqual(version, GSCN_VERSION)
            self.assertEqual(n, 2)
            off = 12
            for exp_hash, exp_stage, exp_srt, exp_code in recs:
                h, st, srt, res, sz = struct.unpack_from("<QBBHI", raw, off)
                off += 16
                self.assertEqual(h, exp_hash)
                self.assertEqual(st, exp_stage)
                self.assertEqual(bool(srt), exp_srt)
                self.assertEqual(res, 0)
                self.assertEqual(sz, len(exp_code))
                self.assertEqual(raw[off : off + sz], exp_code)
                off += sz
            self.assertEqual(off, len(raw))

    def test_collect_cached_shader_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "0x0000000015d34dcb_0.spv").write_bytes(b"x")
            (d / "0x00000000a1f94b7c_1.spv").write_bytes(b"y")
            (d / "invalid.spv").write_bytes(b"z")
            self.assertEqual(
                collect_cached_shader_hashes(d),
                {0x15D34DCB, 0xA1F94B7C},
            )

    def test_pack_only_cli_roundtrip(self) -> None:
        try:
            tool = find_precompile_bin()
        except FileNotFoundError:
            self.skipTest("gow3-shader-precompile not built")
        with tempfile.TemporaryDirectory() as tmp:
            serial_dir = Path(tmp) / "CUSA00552"
            bin_dir = serial_dir / "pipeline-binaries"
            bin_dir.mkdir(parents=True)
            (serial_dir / "0x0000000015d34dcb_0.meta").write_bytes(b"meta")
            (serial_dir / "0x0000000015d34dcb_0.spv").write_bytes(b"spv!")
            (serial_dir / "deadbeef.key").write_bytes(b"key!")
            (bin_dir / "pipe.bin").write_bytes(b"bin!")
            report = Path(tmp) / "report.json"

            rc = precompile_main(
                [
                    "--bin",
                    str(tool),
                    "--cache-dir",
                    str(serial_dir),
                    "--serial",
                    "CUSA00552",
                    "--pack-only",
                    "--json",
                    str(report),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((serial_dir / "shaders.pack").is_file())
            self.assertTrue((bin_dir / "binaries.pack").is_file())
            data = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(data["mode"], "pack-only")
            self.assertEqual(data["shaders_packed"], 3)
            self.assertEqual(data["binaries_packed"], 1)

    def test_extract_gcn_records_filters_extra_psarcs_and_reports_progress(self):
        import precompile_shaders as precompile
        from unittest import mock

        Rec = type("Rec", (), {})
        def make_rec(h, stage=0):
            r = Rec()
            r.shader_hash = h
            r.stage_id = stage
            r.is_srt = False
            r.code_offset = 0
            r.code_length = 4
            return r

        patch_pkg = Path("/fake/patch.psarc")
        extra_pkg = Path("/fake/chapter1.pak")
        fake_entries = {
            patch_pkg: [("core.pxo", lambda: b"AAAA")],
            extra_pkg: [("lvl.pak", lambda: b"BBBB")],
        }
        fake_recs = {
            b"AAAA": ([make_rec(0x1111), make_rec(0x2222)], None),
            b"BBBB": ([make_rec(0x3333), make_rec(0x9999)], None),
        }
        seen_progress = []
        with mock.patch.object(precompile, "psarc_entries", side_effect=lambda p: fake_entries[p]), \
             mock.patch.object(precompile, "iter_orb_shaders", side_effect=lambda data, *_a: fake_recs[data]):
            recs = precompile.extract_gcn_records(
                [patch_pkg, extra_pkg],
                all_psarcs=False,
                needed_hashes={0x3333},
                include_fast_all=True,
                progress_cb=lambda d, t: seen_progress.append((d, t)),
            )
        hashes = {r[0] for r in recs}
        self.assertEqual(hashes, {0x1111, 0x2222, 0x3333})
        self.assertNotIn(0x9999, hashes)
        self.assertEqual(seen_progress[0], (0, 2))
        self.assertEqual(seen_progress[-1], (2, 2))


if __name__ == "__main__":
    unittest.main()
