<div align="center">

🌐 **Language / Idioma:** **🇬🇧 English** · [**🇪🇸 Español (`README.es.md`)**](README.es.md)

# The Last of Us Remastered — PC Port *(Fork by SaiSeriwnl)*

<img src="launcher/banner.png" width="760" alt="The Last of Us Remastered PC — Fork by SaiSeriwnl" />

<br><br>

**Native Windows & Linux PC edition of *The Last of Us Remastered* (PS4), focused on Frame Generation pacing, UI/HUD clarity, hardware auto-configuration, and portable dual-OS builds.**  
*Forked from upstream [**ravencaio/tlou-remastered-pc**](https://github.com/ravencaio/tlou-remastered-pc).*

[![Release](https://img.shields.io/github/v/release/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl?style=for-the-badge&color=2e7d32&label=Release)](https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/total?style=for-the-badge&color=1565c0&label=Downloads)](https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/releases)
[![Spanish README](https://img.shields.io/badge/Docs-Espa%C3%B1ol-c62828?style=for-the-badge)](README.es.md)
[![License](https://img.shields.io/badge/License-GPLv2%2B-455a64?style=for-the-badge)](LICENSE)

</div>

> [!IMPORTANT]
> **Legal Notice — Zero Game Files Included:**  
> This repository and its compiled releases contain **only** the launcher, PS4 compatibility runtime, Vulkan renderer, and build/packaging scripts. **No copyrighted game assets are distributed here.** You must supply your own legally dumped PS4 copy of *The Last of Us Remastered* (`CUSA00552`, plus optional `1.11` update). Neither this fork nor the upstream port is affiliated with Sony Interactive Entertainment or Naughty Dog.

---

## ⚡ Tested Hardware & Measured Performance

Every adjustment in this fork was tuned and tested on everyday laptop hardware rather than high-end desktop GPUs:

| Test Component | Configuration |
|---|---|
| **Platform** | Laptop |
| **Processor** | Intel Core **i3-1215U** |
| **Memory** | **16 GB RAM Dual-Channel @ 3200 MHz** |
| **Measured Framerate** | **+45 FPS** overall gameplay framerate with **Frame Generation** enabled |

- **Design Priority:** Smooth pacing (`frames_queued=1`), responsive input latency, crisp aiming reticles/HUD at native output resolution, and automatic hardware-tuned settings upon opening the launcher.
- **Launcher Philosophy:** Neutral, cross-platform hardware detection automatically configures resolution, upscaler, Frame Generation, shadows, VRAM safety mode, and pacing presets based on the detected CPU/RAM/GPU instead of locking users into hardcoded profiles.

---

## 🚀 Quick Start (Compiled Releases)

Download the pre-built package for your operating system from the [**Latest Release (`v0.7.0`)**](https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/releases/latest) — **no Python, compiler, or MSYS2 setup required**:

| Operating System | Release Archive | Launchers Inside Package |
|---|---|---|
| **Windows 10 / 11 (x64)** | [`TLOU-Remastered-windows.zip`](https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/releases/download/v0.7.0/TLOU-Remastered-windows.zip) | `TLOU Launcher.exe` (UI + auto-config) · `TLOU Game.exe` (direct launch) |
| **Linux (x64, glibc 2.39+)** | [`TLOU-Remastered-linux.zip`](https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl/releases/download/v0.7.0/TLOU-Remastered-linux.zip) | `./TLOU-Launcher` (UI + auto-config) · `./TLOU-Game` (direct launch) |

### 3-Step Setup

1. **Prepare your game folder:** Place your dumped PS4 `CUSA00552` folder (and optionally `CUSA00552-patch` for update `1.11`) next to the extracted package folder, or anywhere accessible on an SSD.
   - If your `1.11` update is still in `.pkg` format, unpack it beside the game using `python tools/install_update.py <update.pkg> <game_folder>`.
2. **Extract and start the launcher:**
   - **Windows:** Extract the `.zip` and open `TLOU Launcher.exe`.
   - **Linux:** Extract the `.zip`, ensure execute permissions (`chmod +x TLOU-Launcher TLOU-Game`), and run `./TLOU-Launcher`.
3. **Auto-configure and play:** On first launch, the launcher inspects your hardware and applies recommended defaults automatically. Verify your game folder in **Folders** and click **Play**.

---

## ✨ What Changes in the SaiSeriwnl Fork

| Area | Upstream Baseline | This Fork (`SaiSeriwnl`) |
|---|---|---|
| **Upscaling & Frame Gen** | AMD FSR 3.1 / FSR 4 / XeSS | Adds **NVIDIA DLSS Super Resolution + DLSS-G Frame Generation** parity (`gow3_dlss.dll` / `libgow3_dlss.so`, SDK `310.9.16`) alongside FSR 3.1 *(DLSS compiled & packaged for RTX cards; GPU execution untested on non-NVIDIA hardware)* |
| **HUD, Reticle & Intros** | Standard post-process / swapchain composition | **Pre-UI composition isolation** + 3D-only RCAS sharpening so weapon reticles, HUD overlays, and Sony / Naughty Dog / title splashes stay native-resolution crisp without FrameGen artifacts |
| **Motion & Pacing** | Base FrameGen presenter | Camera-motion projection math (`dlssg_camera_math.h`), depth-aware object motion vectors, velocity-cut & hitch guards, and `frames_queued=1` low-latency pacing |
| **Launcher UX** | Legacy multi-window Tkinter UI with manual presets | **Modern single-window dark Pillow UI** with custom cover banner (`launcher/banner.png`), 6 structured tabs, live controller feedback, and automatic CPU/RAM/GPU configuration (`Fork by SaiSeriwnl` title signature) |
| **Shader Pipeline** | Runtime compilation / per-run caching | Includes **`gow3-shader-precompile`** + [`tools/precompile_shaders.py`](tools/precompile_shaders.py) for offline shader warming and sequential BlobPack generation (`shaders.pack` / `binaries.pack`) |
| **Release Parity** | Windows manual publish + Linux CI | Unified GitHub Actions workflows for **both** Windows (`TLOU-Remastered-windows.zip`) and Linux (`TLOU-Remastered-linux.zip`), checked by [`tools/package_check.py`](tools/package_check.py) |

---

## 💻 Hardware Compatibility & Controls

### Minimum & Recommended Environment

- **OS:** Windows 10 / 11 (64-bit) or 64-bit Linux (Ubuntu 24.04+, Fedora, Arch, SteamOS — packaged builds require glibc `2.39+`).
- **CPU:** x86-64 with AVX, SSE4.2, and POPCNT (Intel 2nd-gen Sandy Bridge+ or AMD Ryzen). On CPUs lacking F16C/BMI1/MOVBE/LZCNT (Sandy / Ivy Bridge), `gow3_pc/scripts/isa_emulation.py` (`TLOU_ISA_REWRITE=auto`) patches instructions dynamically at boot.
- **GPU & Driver:** Vulkan 1.3 capable GPU with up-to-date vendor drivers (Intel iGPUs from 6th-gen Skylake onward require Intel's upstream driver rather than older OEM laptop packages).
- **Memory & VRAM:** ~6 GB free system RAM (`16 GB` Dual-Channel recommended as in our tested laptop); GPUs with 2–3 GB VRAM automatically activate low-VRAM saving mode (`GOW3_LOW_VRAM`).
- **Storage:** Keep `analysis/tlou-user/cache` (~250 MB across ~12,000 files) on an **SSD**; HDD reads stall shader pipeline loading during the first seconds in each area.

### Quick Controls & Display Reference

- **Keyboard & Mouse:** `WASD` / Arrows move · Mouse rotates camera (emulates right stick without the console speed cap) · `Right/Left Click` aim & fire · `Space`/`Enter` (Cross) · `C` (Circle) · `F` (Square) · `E` (Triangle) · `Shift`/`Tab` (L1/R1) · `V`/`T` (L3/R3) · `Ctrl` (Walk toggle/hold) · `1-4` / Mouse Wheel (D-Pad) · `Caps Lock` (Touchpad) · `G` (Flashlight shake) · `Esc`/`Backspace` (Options) · `Insert` (In-game overlay menu).
- **DirectInput & Generic USB Controllers:** Auto-mapped when SDL lacks native definitions; customizable via the **Controls** section (`GOW3_DINPUT_AXES`, `GOW3_DINPUT_BUTTONS`).
- **Resolution & Ultrawide:** Supports arbitrary `<width>x<height>` (`1280x720` up to `3840x2160` or `5120x1440`; width rounded down to multiple of 16) with non-stretched ultrawide viewport patches and 16:9 UI framing (`TLOU_ASPECT=0` restores stretch).
- **Languages:** Unlocks all 21 UI/subtitle localizations natively; optional region audio packs (`<lang>-sp.psarc`) load dynamically if present in `build/ps4/main/sound1/streams/speech`.

---

## 🛠️ Troubleshooting & Engine Behavior Notes

<details>
<summary><b>Click to expand technical workarounds and driver behavior notes</b></summary>

| Topic | Behavior / Environment Toggle |
|---|---|
| **Shader Stutter / Watchdog** | First visits compile pipelines once; the frame watchdog is extended from `2s` to `20s` (`TLOU_FIXES=none` disables). Running [`tools/precompile_shaders.py`](tools/precompile_shaders.py) warms caches ahead of gameplay. |
| **Intel Graphics (Arc / UHD)** | Disables strict RTZ float rounding in menu shaders (`GOW3_RTZ`), forces uniform workgroup barriers (`GOW3_UNIFORM_BARRIERS`), splits oversized texture dispatches, and tunes subgroup/dynamic vertex state automatically for Intel Windows drivers. |
| **GTX 900 / 10 Series Cloth Solver** | `Cs_ClothSimulate512` crashes in Pittsburgh on pre-Turing NVIDIA GPUs; resolved by default via 256-thread lane coarsening (`GOW3_PASCAL_CLOTH512=1` restores original, `skip` bypasses). |
| **Volumetric Lighting & Contact Shadows** | Uniform barriers + fixed compute register allocation resolve RTX/NVIDIA sun-ray streaks (`#55`), while quarter/half-resolution edge-aligned depth blending fixes contact shadow halos (`TLOU_AMBIENT_SHADOWS`, `GOW3_QUARTER_DEPTH`). |
| **NPC Jumps & Bullet Occlusion** | Forces synchronous readback of `Cs_MemCpy` results (`GOW3_TLOU_MEMCPY_READBACK=0` disables) and uses real Vulkan occlusion queries (`GOW3_OCCLUSION_QUERIES=0` disables) so pistol/rifle bullets register on walls and pendants properly. |
| **Session Logs & Replays** | User data lives in `analysis/tlou-user/`; logs write to `analysis/tlou/boot.log` alongside rolling input captures `pad-record-*.txt` (`TLOU_RECORD_PAD=0` disables). |

</details>

---

## 🧑‍💻 Building from Source

Clone with submodules and **preserve LF line endings** (`core.autocrlf=false`) so FSR-Vulkan patches apply cleanly on Windows:

```bash
git clone --recursive -c core.autocrlf=false -c core.longpaths=true https://github.com/MaxiBragaiwnl/tlou-remastered-pc-saiseriwnl.git
cd tlou-remastered-pc-saiseriwnl
```

### Windows (MSYS2 CLANG64)

```bash
pacman -S --needed git patch \
  mingw-w64-clang-x86_64-{toolchain,cmake,ninja,pkgconf,python} \
  mingw-w64-clang-x86_64-{vulkan-headers,vulkan-loader,vulkan-memory-allocator,glslang} \
  mingw-w64-clang-x86_64-{sdl3,fmt,boost,robin-map,xxhash,ffmpeg,zydis} \
  mingw-w64-clang-x86_64-{spirv-tools,spirv-headers,spirv-cross}

bash gow3_pc/build.sh
# Optional portable zip (requires Visual Studio 2022/Build Tools + Windows CPython with Pillow & iced-x86):
bash tools/package_windows.sh --no-build
```

### Linux (Arch / Base Devel)

```bash
sudo pacman -S --needed git base-devel cmake ninja pkgconf \
  vulkan-headers vulkan-icd-loader vulkan-memory-allocator \
  sdl3 ffmpeg fmt boost robin-map xxhash libx11 zydis glslang

bash gow3_pc/build.sh
# Install iced-x86 once per checkout if running on Sandy/Ivy Bridge CPUs:
python3 -m pip install --no-cache-dir --target gow3_pc/out/pydeps iced-x86
# Launch UI from source checkout:
python3 launcher/tlou_launcher.pyw
```

### Repository Map

| Directory / File | Purpose |
|---|---|
| [`launcher/`](launcher/) | Modern Tkinter/Pillow launcher (`tlou_launcher.pyw`), cover banner (`banner.png`), self-updater (`updater.py`), native Win32 starters |
| [`gow3_pc/`](gow3_pc/) | PS4 HLE C runtime (`src/`), modified shadPS4 Vulkan core + FrameGen/DLSS/FSR shims (`gpu/`), precompiler (`gpu/tools/shader_precompile.cpp`), ISA scripts (`scripts/`), unit tests (`tests/`) |
| [`tools/`](tools/) | Boot wrapper (`probe_tlou.py`, `run_game.py`), offline shader tools (`precompile_shaders.py`, `audit_shaders.py`), AA fetcher (`fetch_aa_files.sh`), release packers (`package_windows.sh`, `package_linux.sh`, `package_check.py`) |
| [`.github/workflows/`](.github/workflows/) | Automated Windows (`windows-package.yml`) and Linux (`linux-package.yml`) build, verification, and release CI pipelines |

---

## 🙏 Credits & Upstream Attribution

This repository is a community fork (`Fork by SaiSeriwnl`) built strictly on top of the immense engineering of the original port and ecosystem contributors:

- **Original Port Author:** **[ravencaio/tlou-remastered-pc](https://github.com/ravencaio/tlou-remastered-pc)** — all foundational PS4 emulation, Vulkan rendering fixes, game patches, and port architecture come from Caio Magalhães's original project. Consider supporting the upstream creator:
  - [Patreon (`ravencaio`)](https://patreon.com/ravencaio) · [Ko-fi (`ravencaio`)](https://ko-fi.com/ravencaio)
- **Upstream Runtime, GPU & Patch Contributors:**
  - **[BilalReloaded](https://github.com/bc160201983):** PS4 port runtime, 1 ms timer, power-throttling & scheduler optimizations (`Uncharted` PC port)
  - **[FelipePrado0/SpartanPort](https://github.com/FelipePrado0/SpartanPort)** & **[shadPS4](https://github.com/shadps4-emu/shadPS4):** Underlying PS4 video core (`gow3_pc` internal naming heritage)
  - **[IFreemz/shadPS4-Bloodborne-DLSS-FSR](https://github.com/IFreemz/shadPS4-Bloodborne-DLSS-FSR):** DLSS bridge pattern (MIT)
  - **[SuperMedo](https://github.com/Supermedo):** Camera motion estimation for temporal AA (`GPL v2`)
  - **[HayatoG/tlou_pc](https://github.com/HayatoG/tlou_pc):** Windows red-zone & reader-preferring memory locks (`GPL-2.0-or-later`)
  - **[SanyaGames227/tlou_r_shadps4_ultrawide](https://github.com/SanyaGames227/tlou_r_shadps4_ultrawide)**, **[vitolasanha](https://github.com/vitolasanha/tlou-remastered-pc-sandy-bridge-fix)**, **[VHXXIII](https://github.com/FelipePrado0/SpartanPort/pull/1276)**, **[Q2RTX](https://github.com/FireBurn/Q2RTX)**, **Celogamez**, and **KyrieFrost**.
- **Third-Party Libraries & SDKs:** AMD FidelityFX FSR, NVIDIA DLSS SDK v310.9.16 *(redistributed under NVIDIA's license in `licenses/nvidia-dlss`; `NVIDIA`, `RTX`, and `DLSS` are trademarks of NVIDIA Corporation)*, Intel XeSS *(Intel Simplified Software License in `licenses/xess`)*, Dear ImGui, magic_enum, miniz, xbyak, LibAtrac9, FFmpeg, SDL3, PkgTool (LibOrbisPkg, LGPL-3.0).
- **License:** Distributed under **GNU GPL v2.0 or later** — see [`LICENSE`](LICENSE).
