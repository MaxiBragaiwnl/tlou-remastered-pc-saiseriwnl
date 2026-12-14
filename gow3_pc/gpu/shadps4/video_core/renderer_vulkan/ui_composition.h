// SPDX-License-Identifier: GPL-2.0-or-later
#pragma once

#include <array>
#include <cmath>
#include <cstdint>

namespace Vulkan::UiComposition {

enum class Background { None, Copy, Temporal };

// UI composition must not require scene depth/camera or an active FSR context.
constexpr Background Choose(bool scaled, bool ui_draw, bool scene_ready, bool fsr_active) {
    if (!scaled || !ui_draw) {
        return Background::None;
    }
    return scene_ready && fsr_active ? Background::Temporal : Background::Copy;
}

inline bool NativeViewport(float width, float height) {
    return std::abs(std::abs(width) - 1920.0f) < 0.5f &&
           std::abs(std::abs(height) - 1080.0f) < 0.5f;
}

// Scaleform draws, including the first stencil/movie pass. A native-size viewport
// alone also matches every fullscreen post pass when guest targets stay at 1080p.
constexpr bool MovieShader(uint64_t hash) {
    return hash == 0x34e8a281 || hash == 0x81d336ce || hash == 0x09957251 ||
           hash == 0x24042a9b || hash == 0xa400228b;
}

/// TLOU renders 3D post-processing up to PS_PostPostProcessing (0x440ca07c), then composites
/// UI, pause/title menus, and HUD fonts before CS_Fxaa (0x15d34dcb).
constexpr bool IsPostPostProcessShader(uint32_t ps_hash) {
    return ps_hash == 0x440ca07c;
}

constexpr bool IsFontPixelShader(uint32_t ps_hash) {
    return ps_hash == 0x43ee9776 || ps_hash == 0xc755708d || ps_hash == 0x65f76b14 ||
           ps_hash == 0x80dce3bb || ps_hash == 0x9ee9be3e || ps_hash == 0x464ca2bd;
}

constexpr bool IsPreCompositeSplashShader(uint32_t vs_hash, uint32_t ps_hash) {
    return vs_hash == 0xf5cc405eu && ps_hash == 0x3e891345u;
}

constexpr bool IsPreCompositeUiShader(uint32_t vs_hash, uint32_t ps_hash) {
    if (vs_hash == 0x08f32ca2 && IsFontPixelShader(ps_hash)) {
        return true;
    }
    if (vs_hash == 0xec1070f1 && (ps_hash == 0x0dfdb503 || ps_hash == 0x4216762a)) {
        return true;
    }
    if (vs_hash == 0xaa17a90c && ps_hash == 0x0dfdb503) {
        return true;
    }
    if (vs_hash == 0xcbddfaff && ps_hash == 0x173e7e14) {
        return true;
    }
    if (vs_hash == 0x2400c7af && ps_hash == 0x07ad32da) {
        return true;
    }
    return IsPreCompositeSplashShader(vs_hash, ps_hash);
}

constexpr bool IsPreCompositeUiDraw(uint32_t vs_hash, uint32_t ps_hash, bool blend_enable) {
    if (IsPreCompositeSplashShader(vs_hash, ps_hash)) {
        return true;
    }
    return blend_enable && IsPreCompositeUiShader(vs_hash, ps_hash);
}

constexpr uint32_t PreCompositeFlagOpaque = 1u << 0;
constexpr uint32_t PreCompositeFlagSwapRb = 1u << 1;

constexpr uint32_t PreCompositePushFlags(bool opaque, bool swap_rb) noexcept {
    return (opaque ? PreCompositeFlagOpaque : 0u) | (swap_rb ? PreCompositeFlagSwapRb : 0u);
}

/// Returns true when FrameGen should skip interpolation across a severe stall spike and reset.
constexpr bool ShouldSkipFrameGenForHitch(float raw_ms, float smoothed_ms) {
    if (raw_ms > 180.0f) {
        return true;
    }
    return smoothed_ms > 0.0f && raw_ms > smoothed_ms * 4.5f && raw_ms > 130.0f;
}

/// Detects camera cuts or discontinuous velocity transforms from view-to-previous-clip matrices.
inline bool IsVelocityCameraCut(const std::array<float, 12>& to_prev_clip) noexcept {
    const float cw = to_prev_clip[10] * 10.0f + to_prev_clip[11];
    if (!std::isfinite(cw) || cw <= 1e-4f) {
        return true;
    }
    const float nx = (to_prev_clip[2] * 10.0f + to_prev_clip[3]) / cw;
    const float ny = (to_prev_clip[6] * 10.0f + to_prev_clip[7]) / cw;
    return !std::isfinite(nx) || !std::isfinite(ny) || std::hypot(nx, ny) > 0.85f;
}

inline std::array<float, 2> Scale(uint32_t guest_width, uint32_t guest_height,
                                uint32_t output_width, uint32_t output_height,
                                bool native_coordinates) {
    return {float(output_width) / float(native_coordinates ? 1920 : guest_width),
            float(output_height) / float(native_coordinates ? 1080 : guest_height)};
}

} // namespace Vulkan::UiComposition
