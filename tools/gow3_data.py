"""The player data's root folder (the GOW3_DATA_DIR environment variable).

The player data (the run logs and the boot preparation in tlou/, the game's settings
tlou.ini, the launcher's launcher.json, the saves and the shader cache in tlou-user/)
lives in analysis/ in a repository checkout or an extracted package. Inside an AppImage
the package's own folder is read-only, so the AppImage's AppRun exports
GOW3_DATA_DIR (~/.local/share/tlou-remastered, or the player's own choice) and
everything follows it; the variable also relocates the data outside an AppImage (a
shared data folder, tests). The layout under the root is the same in every case:
  tlou/        the run logs, the boot preparation and the recordings (analysis/tlou)
  tlou-user/   tlou.ini, launcher.json, the saves and the shader cache (analysis/tlou-user)
RecompLauncher passes its own data folder for the game ({install}/recompdata) as
RECOMPLAUNCHER_DATA, which it moves, backs up and keeps through updates: without GOW3_DATA_DIR,
that one is used.
"""
import os
import sys
from pathlib import Path

DATA_DIR_ENV = "GOW3_DATA_DIR"
RECOMPLAUNCHER_DATA_ENV = "RECOMPLAUNCHER_DATA"


def data_root(top):
    """The data root for a checkout or package whose top folder is `top`."""
    override = os.environ.get(DATA_DIR_ENV) or os.environ.get(RECOMPLAUNCHER_DATA_ENV)
    if override:
        return Path(override).expanduser()
    return top / "analysis"


def is_intel_only_linux(drm_root=None):
    """True on Linux when DRM adapters report only Intel (0x8086) without AMD/NVIDIA."""
    if not sys.platform.startswith("linux"):
        return False
    root = Path(drm_root) if drm_root is not None else Path("/sys/class/drm")
    vendors = set()
    try:
        for vendor_file in root.glob("card*/device/vendor"):
            try:
                value = vendor_file.read_text(encoding="ascii", errors="ignore").strip().lower()
            except OSError:
                continue
            if value:
                vendors.add(value)
    except OSError:
        return False
    return "0x8086" in vendors and not (vendors & {"0x1002", "0x10de"})


def apply_intel_linux_defaults(env, drm_root=None):
    """Set safe Linux Mesa ANV/RADV, HDD single-file cache, and 4-core APU defaults without overriding user choices."""
    if sys.platform.startswith("linux"):
        if env.get("WAYLAND_DISPLAY"):
            env.setdefault("SDL_VIDEO_DRIVER", "wayland,x11")
        env.setdefault("GOW3_READBACK_WAKE", "1")
        # Single-file Mesa fossilize cache avoids random HDD seeks on both RADV (Vega 8) and ANV.
        env.setdefault("MESA_DISK_CACHE_SINGLE_FILE", "1")
        env.setdefault("MESA_SHADER_CACHE_MAX_SIZE", "10G")
        # Quad-core APUs without SMT (e.g. Ryzen 3 3200G) avoid DrawPipe thread contention.
        cpus = os.cpu_count()
        if cpus is not None and cpus <= 4:
            env.setdefault("GOW3_DRAW_PIPE", "0")
    if is_intel_only_linux(drm_root=drm_root):
        env.setdefault("GOW3_SUBGROUP_PIN", "0")
        env.setdefault("GOW3_ON_DEMAND_PIPELINES", "1")
        env.setdefault("GOW3_PRESENT_SKIP_CLEAR", "1")

