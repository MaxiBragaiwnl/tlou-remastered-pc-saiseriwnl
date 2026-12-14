"""Tests for tools/audit_shaders.py OrbShdr extraction and path canonicalization."""

import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from audit_shaders import (  # noqa: E402
    ORB_MAGIC,
    S_ENDPGM,
    VCCHI_TOKEN,
    canonical_shader_entry,
    iter_orb_shaders,
    resolve_code_bounds,
)


def make_orb_shdr(
    stage_id: int, length: int, shader_hash: int, is_srt: bool = False
) -> bytes:
    bits = (1) | (stage_id << 2) | (1 << 6) | (length << 8)
    srt_flags = 1 if is_srt else 0
    return struct.pack(
        "<7sBIBBBBQI",
        ORB_MAGIC,
        7,
        bits,
        2,
        4,
        srt_flags,
        0,
        shader_hash,
        0x12345678,
    )


class AuditShadersTest(unittest.TestCase):
    def test_vcchi_code_bounds(self) -> None:
        # header + vcchi(8B) + 1 insn(4B) + s_endpgm(4B) = 16B code + 16B trailer -> orb@128
        prefix = b"\x00" * 96
        orb_rel_qwords = (16 + 16) // 8 - 1  # (w1 + 1) * 8 == 32
        code = struct.pack("<IIII", VCCHI_TOKEN, orb_rel_qwords, 0xBF800000, S_ENDPGM)
        trailer = b"\xAA" * 16
        blob = prefix + code + trailer + make_orb_shdr(4, 16, 0xDEADBEEFCAFEBABE, is_srt=True)
        recs, errs = iter_orb_shaders(blob, "patch.psarc", "CS_Test.cxo")
        self.assertEqual(errs, [])
        self.assertEqual(len(recs), 1)
        self.assertTrue(recs[0].has_vcchi)
        self.assertEqual(recs[0].code_offset, 96)
        self.assertEqual(recs[0].code_length, 16)
        self.assertEqual(recs[0].stage, "CS")
        self.assertTrue(recs[0].is_srt)
        self.assertEqual(recs[0].shader_hash, 0xDEADBEEFCAFEBABE)

    def test_legacy_endpgm_code_bounds(self) -> None:
        prefix = b"\x11" * 40
        code = struct.pack("<III", 0x7E000280, 0x7E020280, S_ENDPGM)
        trailer = b"\x22" * 24
        blob = prefix + code + trailer + make_orb_shdr(0, 12, 0x11223344, is_srt=False)
        recs, errs = iter_orb_shaders(blob, "common.psarc", "actor.pak")
        self.assertEqual(errs, [])
        self.assertEqual(len(recs), 1)
        self.assertFalse(recs[0].has_vcchi)
        self.assertEqual(recs[0].code_offset, 40)
        self.assertEqual(recs[0].code_length, 12)
        self.assertEqual(recs[0].stage, "PS")
        self.assertFalse(recs[0].is_srt)

    def test_rejects_unbounded_orb(self) -> None:
        self.assertIsNone(resolve_code_bounds(b"\x00" * 64 + make_orb_shdr(1, 0, 1), 64, 0))

    def test_canonical_paths(self) -> None:
        self.assertEqual(
            canonical_shader_entry("build/ps4/main/bin/shaders/bytecode/CS_Fxaa.cxo"),
            "shaders/bytecode/cs_fxaa.cxo",
        )
        self.assertEqual(
            canonical_shader_entry("shaders/bytecode/CS_Fxaa.cxo"),
            "shaders/bytecode/cs_fxaa.cxo",
        )


if __name__ == "__main__":
    unittest.main()
