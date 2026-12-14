"""Update validation, uroot detection, and Intel Linux defaults in launcher/tlou_launcher.pyw and tools."""
from paths import ROOT
import importlib.machinery
import importlib.util
import shutil
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = ROOT.parent


def _load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _build_sfo(entries):
    """Build a minimal valid PS4 param.sfo binary from {key: str | int}."""
    key_blob = bytearray()
    val_blob = bytearray()
    index = bytearray()
    keys_offset = 20 + len(entries) * 16
    for key, value in sorted(entries.items()):
        key_at = len(key_blob)
        key_blob.extend(key.encode("ascii") + b"\x00")
        val_at = len(val_blob)
        if isinstance(value, int):
            kind = 0x0404
            raw = struct.pack("<I", value)
            length = max_len = 4
        else:
            kind = 0x0204
            raw = value.encode("utf-8") + b"\x00"
            length = len(raw)
            max_len = (length + 3) & ~3
            raw = raw.ljust(max_len, b"\x00")
        val_blob.extend(raw)
        index.extend(struct.pack("<HHIII", key_at, kind, length, max_len, val_at))
    while len(key_blob) % 4:
        key_blob.append(0)
    values_offset = keys_offset + len(key_blob)
    header = struct.pack("<IIIII", 0x46535000, 0x00000101, keys_offset, values_offset, len(entries))
    return bytes(header + index + key_blob + val_blob)


def _write_dump(folder, sfo_entries, eboot_bytes=b"ELF-1.11"):
    (folder / "sce_sys").mkdir(parents=True, exist_ok=True)
    (folder / "eboot.bin").write_bytes(eboot_bytes)
    (folder / "sce_sys/param.sfo").write_bytes(_build_sfo(sfo_entries))


class LauncherUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.launcher = _load_module("tlou_launcher_update_test", REPO / "launcher/tlou_launcher.pyw")
        cls.probe = _load_module("probe_tlou_update_test", REPO / "tools/probe_tlou.py")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tlou-update-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.game = self.tmp / "CUSA00552"
        _write_dump(self.game, {"CATEGORY": "gd", "TITLE_ID": "CUSA00552", "APP_VER": "01.00", "ATTRIBUTE": 0},
                    eboot_bytes=b"\x00" * 16 + b"g3PNjYKWqnQ")

    def test_native_sfo_reader_parses_strings_and_ints(self):
        parsed = self.launcher.sfo_values(self.game / "sce_sys/param.sfo")
        self.assertEqual(parsed["CATEGORY"], "gd")
        self.assertEqual(parsed["TITLE_ID"], "CUSA00552")
        self.assertEqual(parsed["APP_VER"], "01.00")
        self.assertEqual(parsed["ATTRIBUTE"], 0)

    def test_uroot_subfolder_supported_by_check_found_and_probe(self):
        patch_outer = self.tmp / "CUSA00552-patch"
        patch_uroot = patch_outer / "uroot"
        _write_dump(patch_uroot, {"CATEGORY": "gp", "TITLE_ID": "CUSA00552", "APP_VER": "01.11"})
        self.assertEqual(self.launcher.found_update(self.game), patch_uroot)
        self.assertEqual(self.launcher.check_update_folder(patch_outer, self.game), (patch_uroot, None))
        self.assertTrue(self.launcher.game_has_update({"game": str(self.game)}))
        self.assertEqual(self.probe.find_update(self.game), patch_uroot.resolve())

    def test_corrupt_sfo_is_not_masked_as_update_no_files(self):
        patch = self.tmp / "CUSA00552-patch"
        _write_dump(patch, {"CATEGORY": "gp", "TITLE_ID": "CUSA00552", "APP_VER": "01.11"})
        (patch / "sce_sys/param.sfo").write_bytes(b"CORRUPT_DATA_1234567890")
        root, problem = self.launcher.check_update_folder(patch, self.game)
        self.assertIsNone(root)
        self.assertEqual(problem[0], "update_sfo_error")

    def test_merged_with_base_executable_fallback_when_probe_missing(self):
        (self.game / "patch.psarc").write_bytes(b"PSAR")
        with mock.patch.object(self.launcher, "tool", side_effect=ModuleNotFoundError("No module named 'probe_tlou'")):
            self.assertTrue(self.launcher.merged_with_base_executable(self.game))


class IntelLinuxDefaultsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gow3_data = _load_module("gow3_data_intel_test", REPO / "tools/gow3_data.py")
        cls.launcher = _load_module("tlou_launcher_intel_test", REPO / "launcher/tlou_launcher.pyw")

    def _make_drm(self, cards):
        tmp = Path(tempfile.mkdtemp(prefix="tlou-drm-test-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        for name, vendor in cards.items():
            dev = tmp / name / "device"
            dev.mkdir(parents=True)
            (dev / "vendor").write_text(vendor + "\n", encoding="ascii")
        return tmp

    def test_intel_only_linux_detection(self):
        intel_only = self._make_drm({"card0": "0x8086"})
        hybrid = self._make_drm({"card0": "0x8086", "card1": "0x10de"})
        amd = self._make_drm({"card0": "0x1002"})
        empty = self._make_drm({})
        with mock.patch.object(self.gow3_data.sys, "platform", "linux"):
            self.assertTrue(self.gow3_data.is_intel_only_linux(intel_only))
            self.assertFalse(self.gow3_data.is_intel_only_linux(hybrid))
            self.assertFalse(self.gow3_data.is_intel_only_linux(amd))
            self.assertFalse(self.gow3_data.is_intel_only_linux(empty))
        with mock.patch.object(self.gow3_data.sys, "platform", "win32"):
            self.assertFalse(self.gow3_data.is_intel_only_linux(intel_only))

    def test_apply_intel_defaults_respects_user_override(self):
        intel_only = self._make_drm({"card0": "0x8086"})
        with mock.patch.object(self.gow3_data.sys, "platform", "linux"):
            env = {}
            self.gow3_data.apply_intel_linux_defaults(env, drm_root=intel_only)
            self.assertEqual(env["GOW3_SUBGROUP_PIN"], "0")
            self.assertEqual(env["MESA_DISK_CACHE_SINGLE_FILE"], "1")
            self.assertEqual(env["MESA_SHADER_CACHE_MAX_SIZE"], "10G")

            custom = {"GOW3_SUBGROUP_PIN": "1", "WAYLAND_DISPLAY": "wayland-1", "SDL_VIDEO_DRIVER": "x11"}
            self.gow3_data.apply_intel_linux_defaults(custom, drm_root=intel_only)
            self.assertEqual(custom["GOW3_SUBGROUP_PIN"], "1")
            self.assertEqual(custom["SDL_VIDEO_DRIVER"], "x11")

            wayland = {"WAYLAND_DISPLAY": "wayland-1"}
            self.gow3_data.apply_intel_linux_defaults(wayland, drm_root=intel_only)
            self.assertEqual(wayland["SDL_VIDEO_DRIVER"], "wayland,x11")

    def test_apply_linux_defaults_amd_low_core(self):
        amd_only = self._make_drm({"card0": "0x1002"})
        with mock.patch.object(self.gow3_data.sys, "platform", "linux"), \
             mock.patch.object(self.gow3_data.os, "cpu_count", lambda: 4):
            env = {}
            self.gow3_data.apply_intel_linux_defaults(env, drm_root=amd_only)
            self.assertEqual(env["MESA_DISK_CACHE_SINGLE_FILE"], "1")
            self.assertEqual(env["MESA_SHADER_CACHE_MAX_SIZE"], "10G")
            self.assertEqual(env["GOW3_READBACK_WAKE"], "1")
            self.assertEqual(env["GOW3_DRAW_PIPE"], "0")
            self.assertNotIn("GOW3_SUBGROUP_PIN", env)
            custom = {"GOW3_DRAW_PIPE": "1"}
            self.gow3_data.apply_intel_linux_defaults(custom, drm_root=amd_only)
            self.assertEqual(custom["GOW3_DRAW_PIPE"], "1")

    def test_precompile_cache_cmd_and_i18n(self):
        for lang, table in self.launcher.TEXTS.items():
            for key in self.launcher.PRECOMPILE_KEYS:
                self.assertIn(key, table, msg=f"Missing {key} for language {lang}")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game = tmp_path / "game"
            game.mkdir()
            (game / "eboot.bin").write_bytes(b"ELF")
            cmd = self.launcher.precompile_cache_cmd(tmp_path / "cache", game_dir=game, resolution="1280x720")
            self.assertIn("--warm-cache", cmd)
            self.assertIn("--migrate-profile", cmd)
            self.assertIn("1280x720", cmd)
            self.assertIn(str(game), cmd)
            no_game = self.launcher.precompile_cache_cmd(tmp_path / "cache", game_dir=tmp_path / "missing")
            self.assertNotIn("--game", no_game)

    def test_game_env_applies_intel_defaults_and_respects_override(self):
        switches = {
            "motion_blur": False, "job_sleep": True, "profile": False,
            "background_shaders": False, "pro_shadows": False,
            "ambient_half": True, "quarter_depth": True,
            "low_vram": "on", "volumetric_rays": False,
        }
        intel_only = self._make_drm({"card0": "0x8086"})
        orig_fn = self.launcher.gow3_data.is_intel_only_linux
        with mock.patch.object(self.launcher.gow3_data, "is_intel_only_linux", lambda drm_root=None: orig_fn(intel_only)), \
             mock.patch.object(self.gow3_data.sys, "platform", "linux"):
            env = self.launcher.game_env(switches, base={})
            self.assertEqual(env["GOW3_SUBGROUP_PIN"], "0")
            self.assertEqual(env["GOW3_ON_DEMAND_PIPELINES"], "1")
            self.assertEqual(env["GOW3_PRESENT_SKIP_CLEAR"], "1")
            self.assertEqual(env["GOW3_READBACK_WAKE"], "1")
            overridden = self.launcher.game_env(switches, base={}, overrides={"GOW3_SUBGROUP_PIN": "1"})
            self.assertEqual(overridden["GOW3_SUBGROUP_PIN"], "1")

    def test_wrap_lines_handles_non_string_and_packaged_version(self):
        engine = object.__new__(self.launcher.FontEngine)
        class _Probe:
            def textlength(self, s, font=None):
                return len(s) * 8
        self.assertEqual(engine.wrap_lines(_Probe(), None, None, 0), [""])
        self.assertEqual(engine.wrap_lines(_Probe(), (0, 7, 0), None, 0), ["(0, 7, 0)"])
        self.assertEqual(engine.wrap_lines(_Probe(), "v0.7.0\nline2", None, 200), ["v0.7.0", "line2"])
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "VERSION").write_text("0.7.0\n", encoding="ascii")
            ver_tup = self.launcher.updater.installed_version(Path(tmp))
            self.assertEqual(ver_tup, (0, 7, 0))
            self.assertEqual(f"v{self.launcher.updater.version_text(ver_tup)}", "v0.7.0")


if __name__ == "__main__":
    unittest.main()
