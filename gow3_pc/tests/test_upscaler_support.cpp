// SPDX-License-Identifier: GPL-2.0-or-later
// Saved FSR 4 choices must be safe before the first rendered frame on older GPUs.
#include <cassert>
#include <cstdio>
#include <cstdlib>
#include <initializer_list>
#include <unistd.h>
#include "gow3_settings.h"
#include "gow3_graphics.h"
#include "gow3_pacing.h"
#include "../gpu/gow3gpu.h"

int main() {
    using namespace Gow3Settings;
    char path[] = "/tmp/gow3-upscaler-test-XXXXXX";
    const int fd = mkstemp(path);
    assert(fd >= 0);
    close(fd);
    setenv("GOW3_CONFIG", path, 1);
    unsetenv("GOW3_UPSCALER");
    unsetenv("GOW3_UPSCALE_PRESET");
    unsetenv("GOW3_RENDER_RES");
    auto& s = Get();
    s.upscaler = UpscalerTaa;
    s.preset = Performance;
    assert(RenderPreset() == NativeAA && s.preset == Performance);
    Save();
    s.upscaler = UpscalerOff;
    Load();
    assert(s.upscaler == UpscalerTaa && s.preset == Performance);
    assert(RenderPreset() == NativeAA && !ResolutionNeedsRestart());
    s.upscaler = UpscalerFsr3;
    assert(RenderPreset() == Performance);
    for (bool fsr4 : {false, true}) {
        for (bool fsr411 : {false, true}) {
            for (int requested = 0; requested < UpscalerCount; ++requested) {
                FILE* config = std::fopen(path, "w");
                assert(config);
                std::fprintf(config, "upscaler=%s\npreset=3\noutput_res=2560x1440\n",
                             UpscalerName(requested));
                std::fclose(config);
                s.fsr4_problem = nullptr;
                Load();
                assert(s.upscaler == requested);
                ConfigureUpscalerSupport(fsr4, fsr411);
                const bool unsupported = (requested == UpscalerFsr4 && !fsr4) ||
                    (requested == UpscalerFsr411 && !(fsr4 && fsr411));
                assert(s.upscaler == (unsupported ? UpscalerFsr3 : requested));
                assert(s.fsr4_supported == fsr4);
                assert(s.fsr411_supported == (fsr4 && fsr411));
                assert(bool(s.fsr4_problem.load()) == unsupported);
                assert(s.preset == Performance && s.output_res == 2);
                // Startup patch settings still describe the already applied guest patches.
                assert(s.startup_upscaler == requested);
                ConfigureUpscalerSupport(fsr4, fsr411);
                assert(s.upscaler == (unsupported ? UpscalerFsr3 : requested));
            }
        }
    }
    // XeSS chosen at start runs only with libxess.dll and a device created for it; otherwise
    // FSR 3.1 runs and the menu says why. Chosen later, the setting stays for the next start.
    for (bool available : {false, true}) {
        for (bool ready : {false, true}) {
            s.upscaler = UpscalerXess;
            s.xess_problem = nullptr;
            ConfigureXessSupport(available, ready, available ? "device not ready" : "no library");
            const bool runs = available && ready;
            assert(s.xess_supported == available);
            assert(s.xess_ready == runs);
            assert(s.upscaler == (runs ? UpscalerXess : UpscalerFsr3));
            assert(bool(s.xess_problem.load()) == !runs);
        }
    }
    s.upscaler = UpscalerTaa;
    ConfigureXessSupport(true, false, "applies from the next start");
    assert(s.upscaler == UpscalerTaa && s.xess_supported && !s.xess_ready && s.xess_problem.load());
    s.startup_preset = Quality;
    s.startup_upscaler = UpscalerFsr3;
    s.upscaler = UpscalerFsr3;
    s.preset = Performance;
    assert(RenderPreset() == Performance && !ResolutionNeedsRestart());
    setenv("GOW3_RENDER_RES", "1706x960", 1);
    assert(RenderPreset() == Quality && ResolutionNeedsRestart());
    s.preset = Quality;
    assert(!ResolutionNeedsRestart());
    s.upscaler = UpscalerOff;
    assert(ResolutionNeedsRestart());
    s.upscaler = UpscalerFsr4;
    assert(!ResolutionNeedsRestart()); // provider change at the same patched size is live
    s.upscaler = UpscalerTaa;          // TAA needs native guest targets
    assert(ResolutionNeedsRestart());
    s.upscaler = UpscalerFsr4;
    const int output = s.startup_output_res;
    s.output_res = (output + 1) % OutputCount;
    assert(ResolutionNeedsRestart());
    s.output_res = output;
    setenv("GOW3_RENDER_RES", "", 1);
    assert(!FixedRenderSession() && !ResolutionNeedsRestart());
    unsetenv("GOW3_RENDER_RES");

    // Frame Generation persistence, env override, and hardware support flag.
    ConfigureFrameGenSupport(true);
    assert(s.frame_gen_supported);
    s.frame_gen = true;
    Save();
    s.frame_gen = false;
    unsetenv("GOW3_FRAME_GEN");
    Load();
    assert(s.frame_gen);
    setenv("GOW3_FRAME_GEN", "0", 1);
    Load();
    assert(!s.frame_gen);
    unsetenv("GOW3_FRAME_GEN");

    // DLSS Frame Generation support flag, backend mode persistence & env override.
    ConfigureFrameGenSupport(true, false, "requires RTX 40-series");
    assert(s.frame_gen_supported && s.fsr3_fg_supported && !s.dlss_fg_supported);
    assert(s.dlss_fg_problem.load() != nullptr);
    ConfigureFrameGenSupport(true, true, nullptr);
    assert(s.frame_gen_supported && s.fsr3_fg_supported && s.dlss_fg_supported);
    assert(s.dlss_fg_problem.load() == nullptr);
    s.frame_gen_mode = FrameGenDlss;
    Save();
    s.frame_gen_mode = FrameGenAuto;
    unsetenv("GOW3_FRAME_GEN_MODE");
    Load();
    assert(s.frame_gen_mode == FrameGenDlss);
    setenv("GOW3_FRAME_GEN_MODE", "fsr3", 1);
    Load();
    assert(s.frame_gen_mode == FrameGenFsr3);
    unsetenv("GOW3_FRAME_GEN_MODE");

    // Live PC menu changes wake pacing immediately and bump PacingGeneration.
    int wake_calls = 0;
    SetPacingWakeup([](void* ctx) noexcept { ++*static_cast<int*>(ctx); }, &wake_calls);
    const uint64_t g0 = PacingGeneration();
    const int idx45 = Gow3Graphics::IndexOf(Gow3Graphics::FpsLimits, 45, 0);
    const int idx90 = Gow3Graphics::IndexOf(Gow3Graphics::FpsLimits, 90, 0);
    s.fps_limit = 60;
    s.vsync = false;
    gow3gpu_pc_setting_set(GOW3_PC_FPS_LIMIT, idx45);
    assert(s.fps_limit == 45 && PacingGeneration() == g0 + 1 && wake_calls == 1);
    gow3gpu_pc_setting_set(GOW3_PC_FPS_LIMIT, idx45); // unchanged value does not spurious-wake
    assert(wake_calls == 1);
    gow3gpu_pc_setting_set(GOW3_PC_FPS_LIMIT, idx90);
    assert(s.fps_limit == 90 && wake_calls == 2);
    gow3gpu_pc_setting_set(GOW3_PC_VSYNC, 1);
    assert(s.vsync && wake_calls == 3);
    assert(!Gow3Pacing::FormatEffectiveLimitNote(90, 480, true, false, 60.0, false).empty());
    assert(!Gow3Pacing::FormatEffectiveLimitNote(60, 480, false, true, 60.0, false).empty());
    assert(Gow3Pacing::FormatEffectiveLimitNote(55, 480, true, false, 60.0, false).empty());
    SetPacingWakeup(nullptr, nullptr);
    NotifyPacingChanged();
    assert(wake_calls == 3); // detached callback must not be invoked

    std::remove(path);
    std::puts("Upscaler support: saved choices and FSR 3.1 fallback PASS");
}
