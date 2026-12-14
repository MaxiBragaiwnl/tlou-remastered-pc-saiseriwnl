// SPDX-FileCopyrightText: Copyright 2026 shadPS4 Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <algorithm>
#include <array>

#include "common/types.h"
#include "core/libraries/videoout/buffer.h"
#include "video_core/renderer_vulkan/vk_common.h"

namespace Vulkan::FrameGenColor {

[[nodiscard]] constexpr bool IsSrgbFormat(vk::Format format) noexcept {
    return format == vk::Format::eR8G8B8A8Srgb || format == vk::Format::eB8G8R8A8Srgb;
}

/// Strips sRGB hardware transfer decoding so copy/compute normalization keeps raw sRGB bytes.
[[nodiscard]] constexpr vk::Format LdrUnormFormat(vk::Format format) noexcept {
    switch (format) {
    case vk::Format::eR8G8B8A8Srgb:
        return vk::Format::eR8G8B8A8Unorm;
    case vk::Format::eB8G8R8A8Srgb:
        return vk::Format::eB8G8R8A8Unorm;
    default:
        return format;
    }
}

[[nodiscard]] constexpr bool IsRgba8(vk::Format format) noexcept {
    return format == vk::Format::eR8G8B8A8Unorm || format == vk::Format::eR8G8B8A8Srgb;
}

[[nodiscard]] constexpr bool IsBgra8(vk::Format format) noexcept {
    return format == vk::Format::eB8G8R8A8Unorm || format == vk::Format::eB8G8R8A8Srgb;
}

/// Mirrors vk_presenter GetFrameViewFormat without asserting on unknown (0) runtime queries.
[[nodiscard]] constexpr vk::Format VideoOutViewFormat(u32 raw_pixel_format,
                                                        vk::Format fallback_storage) noexcept {
    using VideoOutFormat = Libraries::VideoOut::PixelFormat;
    switch (static_cast<VideoOutFormat>(raw_pixel_format)) {
    case VideoOutFormat::A8B8G8R8Srgb:
        return vk::Format::eR8G8B8A8Srgb;
    case VideoOutFormat::A8R8G8B8Srgb:
        return vk::Format::eB8G8R8A8Srgb;
    case VideoOutFormat::A2R10G10B10:
    case VideoOutFormat::A2R10G10B10Srgb:
    case VideoOutFormat::A2R10G10B10Bt2020Pq:
        return vk::Format::eA2R10G10B10UnormPack32;
    case VideoOutFormat::A16R16G16B16Float:
        return vk::Format::eR16G16B16A16Sfloat;
    default:
        // PS4 A2R10* buffers are always stored as eA2B10G10R10UnormPack32 in TextureCache and
        // swizzled via eA2R10G10B10UnormPack32 when presented.
        if (fallback_storage == vk::Format::eA2B10G10R10UnormPack32) {
            return vk::Format::eA2R10G10B10UnormPack32;
        }
        return fallback_storage;
    }
}

/// True when sampling `storage_fmt` as a regular Vulkan format would have R and B swapped relative
/// to `view_fmt` (PS4 VideoOut A2R10G10B10* / A8R8G8B8Srgb display views).
[[nodiscard]] constexpr bool RequiresRedBlueSwap(vk::Format storage_fmt,
                                                 vk::Format view_fmt) noexcept {
    if (storage_fmt == vk::Format::eA2B10G10R10UnormPack32 &&
        view_fmt == vk::Format::eA2R10G10B10UnormPack32) {
        return true;
    }
    if (storage_fmt == vk::Format::eA2R10G10B10UnormPack32 &&
        view_fmt == vk::Format::eA2B10G10R10UnormPack32) {
        return true;
    }
    if (IsRgba8(storage_fmt) && IsBgra8(view_fmt)) {
        return true;
    }
    if (IsBgra8(storage_fmt) && IsRgba8(view_fmt)) {
        return true;
    }
    return false;
}

/// Chooses the normalized true-RGB format passed to FSR 3.1 Optical Flow and Frame Interpolation.
/// Using R8G8B8A8Unorm (SDR) and R16G16B16A16Sfloat (HDR) guarantees compute storage support
/// everywhere while preserving exact R,G,B order and sRGB/UNORM encoding through the copy shader.
[[nodiscard]] constexpr vk::Format NormalizeFrameGenSourceFormat(vk::Format raw_fmt, bool swap_rb,
                                                                 bool is_hdr = false) noexcept {
    (void)swap_rb;
    if (is_hdr || raw_fmt == vk::Format::eR16G16B16A16Sfloat ||
        raw_fmt == vk::Format::eB10G11R11UfloatPack32) {
        return vk::Format::eR16G16B16A16Sfloat;
    }
    switch (raw_fmt) {
    case vk::Format::eR8G8B8A8Unorm:
    case vk::Format::eR8G8B8A8Srgb:
    case vk::Format::eB8G8R8A8Unorm:
    case vk::Format::eB8G8R8A8Srgb:
    case vk::Format::eA2B10G10R10UnormPack32:
    case vk::Format::eA2R10G10B10UnormPack32:
        return vk::Format::eR8G8B8A8Unorm;
    default:
        return vk::Format::eUndefined;
    }
}

/// True when `src_format -> dst_format` can use a direct raw vkCmdCopyImage without losing sRGB
/// byte encoding or skipping an R<->B channel swap.
[[nodiscard]] constexpr bool CanRawCopyFrameGenColor(vk::Format src_format, vk::Format dst_format,
                                                     bool swap_rb) noexcept {
    if (swap_rb) {
        return false;
    }
    return src_format == dst_format || (IsRgba8(src_format) && IsRgba8(dst_format)) ||
           (IsBgra8(src_format) && IsBgra8(dst_format));
}

/// Chooses the ImageView format for sampling FrameGen output into FsrPass + PostProcessingPass so
/// its RGB order and hardware sRGB decode match the real frame's `real_view_fmt`.
[[nodiscard]] constexpr vk::Format FrameGenPresenterViewFormat(vk::Format fg_src_fmt,
                                                               vk::Format real_view_fmt) noexcept {
    if (IsSrgbFormat(real_view_fmt)) {
        if (fg_src_fmt == vk::Format::eR8G8B8A8Unorm) {
            return vk::Format::eR8G8B8A8Srgb;
        }
        if (fg_src_fmt == vk::Format::eB8G8R8A8Unorm) {
            return vk::Format::eB8G8R8A8Srgb;
        }
    }
    return fg_src_fmt;
}

/// Clamps native-session SceneSize to the guest depth/display extent so native sub-1080p modes
/// (720p, 900p, 360p) never fail FrameGen's `render <= display` check.
[[nodiscard]] constexpr std::array<u32, 2> ClampNativeSceneExtent(std::array<u32, 2> render,
                                                                  u32 depth_w, u32 depth_h,
                                                                  bool scaled_session) noexcept {
    if (scaled_session || !depth_w || !depth_h) {
        return render;
    }
    const u32 w = render[0] ? std::min(render[0], depth_w) : depth_w;
    const u32 h = render[1] ? std::min(render[1], depth_h) : depth_h;
    return {w, h};
}

enum class FrameGenBackend : int {
    None = 0,
    Fsr3 = 1,
    Dlss = 2,
};

/// Resolves which frame-generation backend runs given user mode (0=auto, 1=fsr3, 2=dlss) and GPU support.
[[nodiscard]] constexpr FrameGenBackend ResolveFrameGenBackend(int requested_mode,
                                                                 bool fsr3_supported,
                                                                 bool dlssg_supported,
                                                                 bool dlssg_failed) noexcept {
    const bool dlss_ready = dlssg_supported && !dlssg_failed;
    if (!fsr3_supported && !dlss_ready) {
        return FrameGenBackend::None;
    }
    if (requested_mode == static_cast<int>(FrameGenBackend::Fsr3)) {
        return fsr3_supported ? FrameGenBackend::Fsr3 : FrameGenBackend::Dlss;
    }
    return dlss_ready ? FrameGenBackend::Dlss : FrameGenBackend::Fsr3;
}

} // namespace Vulkan::FrameGenColor
