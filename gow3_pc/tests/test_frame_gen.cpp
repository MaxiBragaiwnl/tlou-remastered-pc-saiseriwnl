// SPDX-License-Identifier: GPL-2.0-or-later
#include <array>
#include <cassert>
#include <cmath>
#include <cstdio>

#include "video_core/renderer_vulkan/dlssg_camera_math.h"
#include "video_core/renderer_vulkan/vk_frame_gen_format.h"
#include "gow3_pacing.h"
#include "ffx_vk_framegeneration_presenter.h"

int main() {
    using namespace Vulkan::FrameGenColor;
    using PixelFormat = Libraries::VideoOut::PixelFormat;

    // 1. TLOU primary format: A2R10G10B10Srgb stored as eA2B10G10R10UnormPack32, viewed as
    // eA2R10G10B10UnormPack32 (R<->B swapped) with shader degamma (UNORM view, not sRGB).
    {
        const vk::Format storage = vk::Format::eA2B10G10R10UnormPack32;
        const vk::Format real_view =
            VideoOutViewFormat(static_cast<u32>(PixelFormat::A2R10G10B10Srgb), storage);
        assert(real_view == vk::Format::eA2R10G10B10UnormPack32);
        const bool swap_rb = RequiresRedBlueSwap(storage, real_view);
        assert(swap_rb);
        const vk::Format fg_src = NormalizeFrameGenSourceFormat(storage, swap_rb, false);
        assert(fg_src == vk::Format::eR8G8B8A8Unorm);
        assert(!CanRawCopyFrameGenColor(storage, fg_src, swap_rb));
        assert(LdrUnormFormat(storage) == vk::Format::eA2B10G10R10UnormPack32);
        // Real frame uses srgb_input=1 inside post_process.frag; FG must NOT also sRGB-decode.
        assert(FrameGenPresenterViewFormat(fg_src, real_view) == vk::Format::eR8G8B8A8Unorm);
    }

    // Unknown (0) VideoOut query fallback for eA2B10G10R10UnormPack32 must still swap R<->B.
    {
        const vk::Format storage = vk::Format::eA2B10G10R10UnormPack32;
        const vk::Format fallback_view = VideoOutViewFormat(0, storage);
        assert(fallback_view == vk::Format::eA2R10G10B10UnormPack32);
        assert(RequiresRedBlueSwap(storage, fallback_view));
    }

    // 2. A8R8G8B8Srgb: stored as eR8G8B8A8Srgb, viewed as eB8G8R8A8Srgb (R<->B swap + sRGB).
    {
        const vk::Format storage = vk::Format::eR8G8B8A8Srgb;
        const vk::Format ui_storage = vk::Format::eR8G8B8A8Unorm;
        const vk::Format real_view =
            VideoOutViewFormat(static_cast<u32>(PixelFormat::A8R8G8B8Srgb), storage);
        assert(real_view == vk::Format::eB8G8R8A8Srgb);
        assert(RequiresRedBlueSwap(storage, real_view));
        assert(RequiresRedBlueSwap(ui_storage, real_view));
        const vk::Format fg_src = NormalizeFrameGenSourceFormat(storage, true, false);
        assert(fg_src == vk::Format::eR8G8B8A8Unorm);
        // Shader copy keeps raw sRGB bytes (strips Srgb on source view) while swapping R<->B.
        assert(!CanRawCopyFrameGenColor(storage, fg_src, true));
        assert(!CanRawCopyFrameGenColor(ui_storage, fg_src, true));
        assert(LdrUnormFormat(storage) == vk::Format::eR8G8B8A8Unorm);
        // Normalized FG output holds true R,G,B sRGB bytes, so FG presenter view decodes sRGB.
        assert(FrameGenPresenterViewFormat(fg_src, real_view) == vk::Format::eR8G8B8A8Srgb);
    }

    // 3. A8B8G8R8Srgb: stored as eR8G8B8A8Srgb, viewed as eR8G8B8A8Srgb (no swap, sRGB decode).
    {
        const vk::Format storage = vk::Format::eR8G8B8A8Srgb;
        const vk::Format real_view =
            VideoOutViewFormat(static_cast<u32>(PixelFormat::A8B8G8R8Srgb), storage);
        assert(real_view == vk::Format::eR8G8B8A8Srgb);
        assert(!RequiresRedBlueSwap(storage, real_view));
        const vk::Format fg_src = NormalizeFrameGenSourceFormat(storage, false, false);
        assert(fg_src == vk::Format::eR8G8B8A8Unorm);
        assert(CanRawCopyFrameGenColor(storage, fg_src, false));
        assert(FrameGenPresenterViewFormat(fg_src, real_view) == vk::Format::eR8G8B8A8Srgb);
    }

    // 4. Native extent clamping fixes sub-1080p native modes (720p, 360p) while preserving scaling.
    {
        const auto native_720 = ClampNativeSceneExtent({1920, 1080}, 1280, 720, false);
        assert((native_720 == std::array<u32, 2>{1280, 720}));
        const auto native_360 = ClampNativeSceneExtent({1920, 1080}, 640, 360, false);
        assert((native_360 == std::array<u32, 2>{640, 360}));
        const auto live_reduced = ClampNativeSceneExtent({960, 540}, 1920, 1080, false);
        assert((live_reduced == std::array<u32, 2>{960, 540}));
        const auto scaled = ClampNativeSceneExtent({640, 360}, 640, 360, true);
        assert((scaled == std::array<u32, 2>{640, 360}));
    }

    // 5. FrameGen WSI policy: FIFO even with VSync off, never present reset frames as FG.
    {
        const VkPresentModeKHR modes[] = {
            VK_PRESENT_MODE_MAILBOX_KHR,
            VK_PRESENT_MODE_FIFO_KHR,
            VK_PRESENT_MODE_IMMEDIATE_KHR,
        };
        assert(ffxVkFrameGenerationSelectPresentMode(true, false, modes, 3) ==
               VK_PRESENT_MODE_FIFO_KHR);
        assert(ffxVkFrameGenerationShouldPresentGenerated(true, true) == false);
        assert(ffxVkFrameGenerationShouldPresentGenerated(true, false) == true);

        FfxVkFrameGenerationAcquiredPair pair{};
        pair.generatedImageAcquired = true;
        pair.generatedImageIndex = 1;
        pair.realImageAcquired = true;
        pair.realImageIndex = 2;
        pair.paired = true;
        FfxVkFrameGenerationPresentPlan plan{};
        assert(ffxVkFrameGenerationBuildPresentPlan(&pair, true, false, &plan));
        assert(plan.slotCount == 2);
        assert(plan.slots[0].imageIndex == 1 && plan.slots[0].useInterpolatedScene);
        assert(plan.slots[1].imageIndex == 2 && !plan.slots[1].useInterpolatedScene);

        FfxVkFrameGenerationAcquiredPair broken{};
        broken.generatedImageAcquired = true;
        broken.generatedImageIndex = 0;
        assert(ffxVkFrameGenerationBuildPresentPlan(&broken, true, false, &plan));
        assert(plan.slotCount == 1 && !plan.slots[0].useInterpolatedScene);
    }

    // 6. Queue cap + FrameGen/VSync pacing math (Gow3Pacing): eliminates >55 FPS FIFO lag backlog.
    {
        using namespace Gow3Pacing;
        assert(AllowedInFlightPresents(1, 5) == 1);
        assert(AllowedInFlightPresents(2, 5) == 2);
        assert(AllowedInFlightPresents(0, 5) == 5);
        assert(AllowedInFlightPresents(1, 0) == 0);

        FrameGenGate gate{};
        assert(!gate.Update(true, false));
        assert(gate.Update(true, true)); // engages on first interpolated frame
        for (int i = 0; i < 7; ++i) {
            assert(gate.Update(true, false)); // brief skip must not oscillate cadence
        }
        assert(!gate.Update(true, false)); // standby after sustained 2D/menu
        assert(gate.Update(true, true));
        assert(!gate.Update(false, true)); // immediate disengage when disabled in menu

        VideoOutInputs fg60{};
        fg60.fg_enabled = true;
        fg60.fg_active_paced = true;
        fg60.menu_fps_limit = 60;
        fg60.refresh_hz = 60.0;
        const auto p60 = ComputeVideoOutPacing(fg60, 120);
        assert(p60.fg_paced && p60.real_target_fps == 30);
        assert(p60.frame_period.count() == 33333333);
        assert(p60.vblank_period.count() == 16666666);

        // Lowering limit in-game (45 FPS) scales real period down to 22.5 real / 45 output.
        VideoOutInputs fg45 = fg60;
        fg45.menu_fps_limit = 45;
        const auto p45 = ComputeVideoOutPacing(fg45, 120);
        assert(p45.fg_paced && p45.frame_period.count() == 44444444);
        assert(p45.vblank_period == fg45.base_period);

        // Raising limit above 60 Hz on a 60 Hz display stays bounded to 30 real FPS FIFO cadence.
        VideoOutInputs fg120 = fg60;
        fg120.menu_fps_limit = 120;
        const auto p120_60hz = ComputeVideoOutPacing(fg120, 120);
        assert(p120_60hz.real_target_fps == 30);
        assert(p120_60hz.frame_period.count() == 33333333);

        // On a 120 Hz display, 120 output FPS targets 60 real -> 120 FG output.
        VideoOutInputs fg120_120hz = fg120;
        fg120_120hz.refresh_hz = 120.0;
        const auto p120_120hz = ComputeVideoOutPacing(fg120_120hz, 120);
        assert(p120_120hz.real_target_fps == 60);
        assert(p120_120hz.frame_period.count() == 16666666);

        // Non-FG 55/60/120 behavior + loading uncap.
        VideoOutInputs vsync60{};
        vsync60.vsync = true;
        vsync60.menu_fps_limit = 75;
        vsync60.refresh_hz = 60.0;
        const auto pv = ComputeVideoOutPacing(vsync60, 120);
        assert(!pv.fg_paced && pv.real_target_fps == 60);
        assert(pv.vblank_period.count() == 16666666 && pv.frame_period == pv.vblank_period);

        VideoOutInputs load = fg60;
        load.loading = true;
        load.loading_limit = 0;
        const auto pl = ComputeVideoOutPacing(load, 120);
        assert(!pl.fg_paced && pl.frame_limit == 0 && pl.vblank_period == load.base_period);
    }

    // 7. FrameGen backend selection & DLSS-G fallback resolution:
    {
        // Auto chooses DLSS-G when ready, FSR 3.1 on non-RTX 40+ or runtime failure.
        assert(ResolveFrameGenBackend(0, true, true, false) == FrameGenBackend::Dlss);
        assert(ResolveFrameGenBackend(0, true, false, false) == FrameGenBackend::Fsr3);
        assert(ResolveFrameGenBackend(0, true, true, true) == FrameGenBackend::Fsr3);
        // Explicit FSR 3.1 keeps FSR 3.1 even on RTX 40+.
        assert(ResolveFrameGenBackend(1, true, true, false) == FrameGenBackend::Fsr3);
        // Explicit DLSS selects DLSS-G when ready, gracefully falls back to FSR 3.1 otherwise.
        assert(ResolveFrameGenBackend(2, true, true, false) == FrameGenBackend::Dlss);
        assert(ResolveFrameGenBackend(2, true, false, false) == FrameGenBackend::Fsr3);
        assert(ResolveFrameGenBackend(2, true, true, true) == FrameGenBackend::Fsr3);
        assert(ResolveFrameGenBackend(2, false, false, false) == FrameGenBackend::None);
    }

    // 8. DLSS-G row-major camera matrices match camera_motion.comp projection and reprojection:
    {
        using namespace Vulkan::DlssgMath;
        // Symmetric velocity camera: uv=(0.5, 0.5) -> (0, 0), uv=0..1 spans width=a, height=-b.
        const std::array<float, 4> uv_to_view{1.2f, -0.675f, -0.6f, 0.3375f};
        const std::array<float, 2> depth_to_z{0.0001f, -0.1f};
        // Previous frame shifted camera by (+0.5, 0, 0) in view space.
        const std::array<float, 12> to_prev_clip{
            1.0f / 0.6f, 0.0f, 0.0f, 0.5f / 0.6f,
            0.0f, 1.0f / 0.3375f, 0.0f, 0.0f,
            0.0f, 0.0f, 1.0f, 0.0f,
        };
        const auto vel = FromVelocityCamera(to_prev_clip, uv_to_view, depth_to_z);
        assert(vel.valid);
        const auto ident = Multiply4x4(vel.camera_view_to_clip, vel.clip_to_camera_view);
        for (int r = 0; r < 4; ++r) {
            for (int c = 0; c < 4; ++c) {
                const float expected = r == c ? 1.0f : 0.0f;
                assert(std::abs(ident[r * 4 + c] - expected) < 1e-4f);
            }
        }
        const auto roundtrip = Multiply4x4(vel.clip_to_prev_clip, vel.prev_clip_to_clip);
        for (int r = 0; r < 4; ++r) {
            for (int c = 0; c < 4; ++c) {
                const float expected = r == c ? 1.0f : 0.0f;
                assert(std::abs(roundtrip[r * 4 + c] - expected) < 1e-4f);
            }
        }

        // Verify world-space point (vx=1.2, vy=0.0, vz=10.0) projects consistently and reprojects
        // identically to camera_motion.comp: clip = dot(to_prev_clip, (vx, vy, vz, 1)).
        const float vx = 1.2f, vy = 0.0f, vz = 10.0f;
        const auto clip = TransformRowVec({vx, vy, vz, 1.0f}, vel.camera_view_to_clip);
        const float ndc_x = clip[0] / clip[3];
        const float ndc_y = clip[1] / clip[3];
        const float depth = clip[2] / clip[3];
        const auto prev_clip = TransformRowVec({ndc_x, ndc_y, depth, 1.0f}, vel.clip_to_prev_clip);
        const float expected_px = (vx + 0.5f) / 0.6f;
        const float expected_pw = vz;
        assert(std::abs(prev_clip[0] / prev_clip[3] - expected_px / expected_pw) < 1e-4f);

        // Standard camera round-trip check as well:
        const std::array<float, 4> proj{1.5f, 2.6667f, 1.0001f, -0.1f};
        const std::array<float, 12> identity_v2pv{1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0};
        const auto std_m = FromStandardCamera(proj, proj, identity_v2pv);
        assert(std_m.valid);
        const auto clip_id = Multiply4x4(std_m.camera_view_to_clip, std_m.clip_to_camera_view);
        assert(std::abs(clip_id[0] - 1.0f) < 1e-4f && std::abs(clip_id[15] - 1.0f) < 1e-4f);
    }

    std::puts("FrameGen format, backend resolution & DLSS-G math: PASS");
    return 0;
}
