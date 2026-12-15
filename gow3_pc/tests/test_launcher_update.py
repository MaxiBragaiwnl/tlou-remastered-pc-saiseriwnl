"""Update validation, uroot detection, and Intel Linux defaults in launcher/tlou_launcher.pyw and tools."""
from paths import ROOT
import importlib.machinery
import importlib.util
import os
import shutil
import struct
import sys
import tempfile
import types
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
            cmd = self.launcher.precompile_cache_cmd(tmp_path / "cache", game_dir=game)
            self.assertIn("--compile-gcn", cmd)
            self.assertIn("--all-psarcs", cmd)
            self.assertIn("--warm-cache", cmd)
            self.assertIn("--migrate-profile", cmd)
            self.assertNotIn("--retranslate-stale", cmd)
            self.assertNotIn("--resolution", cmd)
            self.assertIn("--progress", cmd)
            self.assertIn(str(game), cmd)
            with_res = self.launcher.precompile_cache_cmd(tmp_path / "cache", game_dir=game, resolution="1280x720")
            self.assertIn("--resolution", with_res)
            self.assertIn("1280x720", with_res)
            no_game = self.launcher.precompile_cache_cmd(tmp_path / "cache", game_dir=tmp_path / "missing")
            self.assertNotIn("--game", no_game)
            self.assertEqual(self.launcher._parse_precompile_progress("PROGRESS gcn 40 2304"), ("gcn", 40, 2304))
            self.assertIsNone(self.launcher._parse_precompile_progress("other output"))

    def test_run_precompile_cache_streams_progress_and_counts(self):
        events = []

        def fake_popen(cmd, **_kw):
            json_out = Path(cmd[cmd.index("--json") + 1])
            json_out.write_text(
                '{"elapsed_s": 2.5, "gcn": {"total": 2304, "compiled": 1908, "vk_pipelines_ok": 1903}, '
                '"warm": {"pipelines_warmed": 12, "pipelines_total": 15, "shaders_packed": 8, "binaries_packed": 4}}',
                encoding="utf-8",
            )
            return types.SimpleNamespace(
                stdout=iter(["PROGRESS scan 1 2\n", "PROGRESS gcn 100 2304\n", "PROGRESS pipelines 12 15\n"]),
                wait=lambda: 0,
            )

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            game = tmp_path / "game"
            game.mkdir()
            (game / "eboot.bin").write_bytes(b"ELF")
            with mock.patch.object(self.launcher.subprocess, "Popen", side_effect=fake_popen):
                ok, info = self.launcher.run_precompile_cache(
                    tmp_path / "cache", game_dir=game, progress_cb=lambda p, d, t: events.append((p, d, t))
                )
        self.assertTrue(ok)
        self.assertEqual(events, [("scan", 1, 2), ("gcn", 100, 2304), ("pipelines", 12, 15)])
        self.assertEqual(info["pipelines"], 1915)
        self.assertEqual(info["pipelines_total"], 2319)
        self.assertEqual(info["packed"], 12)
        self.assertAlmostEqual(info["secs"], 2.5)

        def fake_modules_popen(cmd, **_kw):
            json_out = Path(cmd[cmd.index("--json") + 1])
            json_out.write_text(
                '{"elapsed_s": 1.5, "gcn": {"total": 49263, "compiled": 48865, "vk_modules_ok": 48865, "vk_pipelines_ok": 50}, '
                '"warm": {"pipelines_warmed": 10, "pipelines_total": 10, "shaders_packed": 5, "binaries_packed": 5}}',
                encoding="utf-8",
            )
            return types.SimpleNamespace(stdout=iter(["PROGRESS gcn 49263 49263\n"]), wait=lambda: 0)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with mock.patch.object(self.launcher.subprocess, "Popen", side_effect=fake_modules_popen):
                ok_m, info_m = self.launcher.run_precompile_cache(tmp_path / "cache")
        self.assertTrue(ok_m)
        self.assertEqual(info_m["pipelines"], 48875)
        self.assertEqual(info_m["pipelines_total"], 49273)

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

    def test_resolve_game_folder_and_probe_boot_view(self):
        probe_tlou = self.launcher.tool("probe_tlou")
        with tempfile.TemporaryDirectory() as tmp:
            container = Path(tmp) / "TLOU"
            base = container / "CUSA00552"
            (base / "SCE_SYS").mkdir(parents=True)
            (base / "SCE_MODULE").mkdir()
            (base / "EBOOT.BIN").write_bytes(b"ELF_BASE")
            (base / "SCE_SYS" / "PARAM.SFO").write_bytes(b"SFO_BASE")
            (base / "SCE_MODULE" / "LIBSCEFIOS2.PRX").write_bytes(b"PRX")

            resolved = self.launcher.resolve_game_folder(container)
            self.assertEqual(resolved, base)
            self.assertIsNotNone(self.launcher.eboot_path(base))
            self.assertEqual(probe_tlou.resolve_game_folder(container), base)

            upd = container / "CUSA00552-patch"
            (upd / "UROOT" / "SCE_SYS").mkdir(parents=True)
            (upd / "UROOT" / "EBOOT.BIN").write_bytes(b"ELF_UPD")
            (upd / "UROOT" / "SCE_SYS" / "PARAM.SFO").write_bytes(b"SFO_UPD")
            resolved_upd = self.launcher.resolve_update_folder(upd)
            self.assertEqual(resolved_upd, upd / "UROOT")

            with mock.patch.dict(os.environ, {"GOW3_DATA_DIR": str(Path(tmp) / "data")}):
                out_view = probe_tlou.boot_view(base, upd / "UROOT")
                self.assertTrue((out_view / "eboot.bin").exists())
                self.assertEqual((out_view / "eboot.bin").read_bytes(), b"ELF_UPD")
                self.assertEqual((out_view / "sce_sys" / "param.sfo").read_bytes(), b"SFO_UPD")
                self.assertEqual((out_view / "sce_module" / "libSceFios2.prx").read_bytes(), b"PRX")

    def test_bundled_fira_sans_ui_scale_and_fork_i18n(self):
        for lang in ("es", "en", "pt"):
            for key in ("nav_options", "card_ui_options", "card_updates", "card_monitoring", "card_overview_game", "update_prompt_msg",
                        "precompile_phase_scan", "precompile_phase_gcn", "precompile_phase_retranslate",
                        "precompile_phase_pipelines", "precompile_done_counts", "precompile_empty_game"):
                self.assertIn(key, self.launcher.FORK_I18N[lang], msg=f"Missing {key} for {lang}")
        self.assertTrue((self.launcher.FONTS_DIR / "FiraSans-Regular.ttf").is_file())
        engine = self.launcher.FontEngine(scale=1.25)
        if engine.pil:
            self.assertIn("FiraSans", engine.paths["regular"])
            self.assertIn("FiraSans", engine.paths["bold"])
        self.assertEqual(engine.scaled(12), 15)
        with tempfile.TemporaryDirectory() as tmp:
            sw = Path(tmp) / "launcher.json"
            self.assertEqual(self.launcher.read_ui_font_scale(sw), 100)
            self.assertTrue(self.launcher.read_auto_update_check(sw))
            sw.write_text('{"ui_font_scale": 135, "auto_update_check": false}\n', encoding="utf-8")
            self.assertEqual(self.launcher.read_ui_font_scale(sw), 135)
            self.assertFalse(self.launcher.read_auto_update_check(sw))
            sw.write_text('{"ui_font_scale": 999}\n', encoding="utf-8")
            self.assertEqual(self.launcher.read_ui_font_scale(sw), 150)

        dummy = types.SimpleNamespace(WIDTH=1200, HEIGHT=824, ui_font_scale_val=100, winfo_exists=lambda: False)
        compute = self.launcher.Launcher._compute_ui_scale
        self.assertEqual(compute(dummy, 1200, 824), 1.0)
        self.assertGreater(compute(dummy, 1920, 1040), 1.35)
        dummy.ui_font_scale_val = 125
        self.assertGreater(compute(dummy, 1920, 1040), compute(dummy, 1200, 824))

    def test_modern_slider_tracks_full_canvas_width(self):
        import tkinter as tk
        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"no display: {exc}")
        try:
            var = tk.IntVar(value=50)
            slider = self.launcher.ModernSlider(root, self.launcher.FontEngine(1.0), "Scale", var, 0, 100, step=5)
            slider.canvas.winfo_width = lambda: 600
            w, pad, _cy, _r, _bh = slider._track_geom()
            self.assertEqual(w, 600)
            slider._drag(types.SimpleNamespace(x=pad))
            self.assertEqual(var.get(), 0)
            slider._drag(types.SimpleNamespace(x=w // 2))
            self.assertEqual(var.get(), 50)
            slider._drag(types.SimpleNamespace(x=w - pad))
            self.assertEqual(var.get(), 100)
        finally:
            root.destroy()

    def test_smooth_widgets_and_responsive_quick_combos(self):
        import tkinter as tk
        self.assertEqual(self.launcher._blend_hex("#000000", "#ffffff", 0.0), "#000000")
        self.assertEqual(self.launcher._blend_hex("#000000", "#ffffff", 1.0), "#ffffff")
        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"no display: {exc}")
        try:
            eng1 = self.launcher.FontEngine(1.0)
            eng2 = self.launcher.FontEngine(1.4)
            if eng1.pil:
                p1 = eng1.toggle_photo(True, pos=0.5)
                p2 = eng2.toggle_photo(True, pos=0.5)
                self.assertGreater(p2.width(), p1.width())
                self.assertGreater(p2.height(), p1.height())
            bar = self.launcher.ModernProgressBar(root, eng1)
            bar.set_progress(0.8)
            self.assertEqual(bar._target_fraction, 0.8)
            root.update()
        finally:
            root.destroy()

        def _collect_dropdowns(widget):
            found = []
            if isinstance(widget, self.launcher.ModernDropdown):
                found.append(widget)
            for child in widget.winfo_children():
                found.extend(_collect_dropdowns(child))
            return found

        # Verify double-buffered shell, ModernDropdown scaling & popup, and clipped-free hero badge
        try:
            app = self.launcher.Launcher(seconds=0)
            app.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"no display: {exc}")
        try:
            app.update()
            base_scale = app.fonts.scale
            dds_base = _collect_dropdowns(app._tab_frames["overview"])
            self.assertGreaterEqual(len(dds_base), 6)
            base_w = dds_base[0]._box_w
            base_h = dds_base[0]._box_h

            # Simulate maximize scale change rebuild (double-buffered swap)
            app._last_root_size = (1920, 1040)
            app.ui_font_scale_val = 140
            old_shell = app._shell
            app.build()
            app.update()
            self.assertFalse(old_shell.winfo_exists())
            self.assertIsNotNone(app._shell)
            self.assertTrue(app._shell.winfo_exists())
            self.assertGreater(app.fonts.scale, base_scale)
            dds_scaled = _collect_dropdowns(app._tab_frames["overview"])
            self.assertGreaterEqual(len(dds_scaled), 6)
            self.assertGreater(dds_scaled[0]._box_w, base_w)
            self.assertGreater(dds_scaled[0]._box_h, base_h)

            # Verify hero banner fits cleanly inside main_wrap (no right-edge badge clipping)
            shell_children = app._shell.winfo_children()
            sb_w = shell_children[0].winfo_width()
            self.assertLessEqual(app._hero_w, 1920 - sb_w)

            # Verify ModernDropdown sandwich popup opens cleanly at scaled width and closes
            dd = dds_scaled[0]
            dd._open_popup()
            app.update()
            self.assertIsNotNone(dd._popup)
            self.assertTrue(dd._popup.winfo_exists())
            self.assertGreaterEqual(dd._popup.winfo_width(), dd._box_w)
            dd._close_popup()
            self.assertIsNone(dd._popup)

            # Verify all lazy tabs build and map cleanly with ModernDropdown & scaled fonts
            for tab_id in ("graphics", "lighting", "options", "optimizations", "controls", "files"):
                app._switch_tab(tab_id)
                app.update()
                self.assertIn(tab_id, app._tab_frames)
                self.assertTrue(app._tab_frames[tab_id].winfo_exists())
        finally:
            app.destroy()


if __name__ == "__main__":
    unittest.main()
