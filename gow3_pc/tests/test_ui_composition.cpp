// SPDX-License-Identifier: GPL-2.0-or-later
#include <cassert>
#include <cstdio>
#include "gpu/shadps4/video_core/renderer_vulkan/ui_composition.h"

int main() {
    using namespace Vulkan::UiComposition;
    // Title/loading menus have no depth/camera. UI must still go to the native target.
    assert(Choose(true, true, false, true) == Background::Copy);
    assert(Choose(true, true, false, false) == Background::Copy);
    // In-game HUD: first reconstruct the scene, then draw the native UI over it.
    assert(Choose(true, true, true, true) == Background::Temporal);
    // Runtime FSR disable/failure must not change UI resolution.
    assert(Choose(true, true, true, false) == Background::Copy);
    assert(Choose(true, false, true, true) == Background::None);
    assert(Choose(false, true, true, true) == Background::None);
    assert(NativeViewport(1920, -1080));
    assert(!NativeViewport(960, -540));
    assert(MovieShader(0x34e8a281) && MovieShader(0x24042a9b));
    assert(!MovieShader(0x0b0acf50)); // fullscreen post/tonemap also has a native viewport
    assert(!MovieShader(0x6c62a79f)); // shadow geometry
    const auto display = Scale(960, 540, 1920, 1080, false);
    assert(display[0] == 2 && display[1] == 2);
    const auto ui = Scale(960, 540, 1920, 1080, true);
    assert(ui[0] == 1 && ui[1] == 1); // don't double an already native UI viewport
    const auto larger = Scale(960, 540, 3840, 2160, true);
    assert(larger[0] == 2 && larger[1] == 2);

    static_assert(IsPostPostProcessShader(0x440ca07cu));
    static_assert(!IsPostPostProcessShader(0x15d34dcbu));
    static_assert(IsFontPixelShader(0x43ee9776u));
    static_assert(IsFontPixelShader(0xc755708du));
    static_assert(IsFontPixelShader(0x65f76b14u));
    static_assert(IsFontPixelShader(0x80dce3bbu));
    static_assert(IsFontPixelShader(0x9ee9be3eu));
    static_assert(IsFontPixelShader(0x464ca2bdu));
    static_assert(!IsFontPixelShader(0x0dfdb503u));
    static_assert(IsPreCompositeUiShader(0x08f32ca2u, 0x43ee9776u));
    static_assert(IsPreCompositeUiShader(0x08f32ca2u, 0x9ee9be3eu));
    static_assert(IsPreCompositeUiShader(0xec1070f1u, 0x0dfdb503u));
    static_assert(IsPreCompositeUiShader(0xec1070f1u, 0x4216762au));
    static_assert(IsPreCompositeUiShader(0xaa17a90cu, 0x0dfdb503u));
    static_assert(IsPreCompositeUiShader(0xcbddfaffu, 0x173e7e14u));
    static_assert(IsPreCompositeUiShader(0x2400c7afu, 0x07ad32dau));
    static_assert(IsPreCompositeSplashShader(0xf5cc405eu, 0x3e891345u));
    static_assert(IsPreCompositeUiDraw(0xf5cc405eu, 0x3e891345u, false));
    static_assert(IsPreCompositeUiDraw(0xf5cc405eu, 0x3e891345u, true));
    static_assert(!IsPreCompositeUiDraw(0x08f32ca2u, 0x43ee9776u, false));
    static_assert(!IsPreCompositeUiDraw(0x2400c7afu, 0x07ad32dau, false));
    static_assert(IsPreCompositeUiDraw(0x2400c7afu, 0x07ad32dau, true));
    static_assert(IsPreCompositeUiDraw(0x08f32ca2u, 0x43ee9776u, true));
    static_assert(!IsPreCompositeUiShader(0xf5cc405eu, 0x440ca07cu));
    static_assert(!IsPreCompositeUiShader(0xf5cc405eu, 0x5faa2f03u));
    static_assert(!IsPreCompositeUiShader(0x08f32ca2u, 0x15d34dcbu));
    static_assert(PreCompositePushFlags(false, false) == 0u);
    static_assert(PreCompositePushFlags(true, false) == PreCompositeFlagOpaque);
    static_assert(PreCompositePushFlags(false, true) == PreCompositeFlagSwapRb);
    static_assert(PreCompositePushFlags(true, true) ==
                  (PreCompositeFlagOpaque | PreCompositeFlagSwapRb));

    static_assert(ShouldSkipFrameGenForHitch(190.0f, 33.3f));
    static_assert(ShouldSkipFrameGenForHitch(135.0f, 16.6f));
    static_assert(!ShouldSkipFrameGenForHitch(90.0f, 33.3f));
    static_assert(!ShouldSkipFrameGenForHitch(60.0f, 16.6f));
    static_assert(!ShouldSkipFrameGenForHitch(45.0f, 33.3f));

    const std::array<float, 12> steady_cam{
        -1.42815f, 0.0f, 0.0f, 1.09558f,
        0.0f, 2.53893f, 0.0f, 0.30002f,
        0.0f, 0.0f, 1.0f, -0.148008f,
    };
    assert(!IsVelocityCameraCut(steady_cam));
    const std::array<float, 12> cut_cam{
        0.345264f, -0.0346695f, 1.38535f, -83.0429f,
        -0.0833087f, 2.53616f, 0.0842321f, -0.688731f,
        0.969782f, 0.0398498f, -0.240697f, -326.388f,
    };
    assert(IsVelocityCameraCut(cut_cam));
    const std::array<float, 12> jump_cam{
        1.0f, 0.0f, 1.2f, 0.0f,
        0.0f, 1.0f, 0.0f, 0.0f,
        0.0f, 0.0f, 1.0f, 0.0f,
    };
    assert(IsVelocityCameraCut(jump_cam));

    std::puts("UI composition: PASS (menu without camera, HUD, FSR off, viewport scaling, "
              "pre-UI composite, hitch & velocity cut guards)");
}
