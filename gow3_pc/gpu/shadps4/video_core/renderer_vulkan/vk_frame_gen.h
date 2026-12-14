// SPDX-FileCopyrightText: Copyright 2026 shadPS4 Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <array>
#include <chrono>
#include <string>
#include <vector>

#include "common/types.h"
#include "video_core/renderer_vulkan/dlssg_camera_math.h"
#include "video_core/renderer_vulkan/vk_common.h"
#include "video_core/renderer_vulkan/vk_frame_gen_format.h"
#include "video_core/texture_cache/image.h"

struct FfxVkPortableFrameGenerationContext;

namespace Vulkan {

class Instance;

/// Synchronous Frame Generation wrapper supporting NVIDIA DLSS-G and AMD FSR 3.1 Optical Flow +
/// Frame Interpolation. Prepare() snapshots HUD-less color, depth, motion, and camera state during
/// TemporalUpscaler before UI draws, and Dispatch() synthesizes the intermediate frame during Present.
class FrameGenerator {
public:
    explicit FrameGenerator(const Instance& instance);
    ~FrameGenerator();

    [[nodiscard]] bool Supported() const noexcept {
        return supported;
    }
    [[nodiscard]] bool Fsr3Supported() const noexcept {
        return fsr3_supported;
    }
    [[nodiscard]] bool DlssgSupported() const noexcept {
        return dlssg_supported && !dlssg_failed;
    }
    [[nodiscard]] const std::string& DlssgProblem() const noexcept {
        return dlssg_problem;
    }
    [[nodiscard]] FrameGenColor::FrameGenBackend ActiveBackend() const noexcept {
        return active_backend;
    }
    [[nodiscard]] bool PreparedThisFrame() const noexcept {
        return prepared_this_frame;
    }
    [[nodiscard]] u32 DisplayWidth() const noexcept {
        return display_w;
    }
    [[nodiscard]] u32 DisplayHeight() const noexcept {
        return display_h;
    }
    [[nodiscard]] vk::Format SourceFormat() const noexcept {
        return source_format;
    }
    [[nodiscard]] vk::Image OutputImage() const noexcept {
        return vk::Image(output_image);
    }
    [[nodiscard]] bool LastDispatchWasReset() const noexcept {
        return active_reset;
    }

    struct PrepareParams {
        vk::CommandBuffer cmdbuf;
        vk::Image depth_image;
        vk::ImageView depth_view;
        vk::ImageLayout depth_layout;
        vk::Format depth_format;
        vk::ImageUsageFlags depth_usage;
        u32 depth_w;
        u32 depth_h;
        vk::Image motion_image;
        u32 render_w;
        u32 render_h;
        vk::Image hudless_src;
        vk::ImageLayout hudless_layout;
        vk::Format hudless_src_format;
        bool hudless_swap_rb = false;
        u32 display_w;
        u32 display_h;
        vk::Format fg_format;
        bool is_hdr = false;
        std::array<float, 2> jitter{};
        float camera_near = 0.1f;
        float camera_far = 3000.0f;
        float camera_fov_y = 1.0f;
        std::array<float, 3> camera_pos{0.0f, 0.0f, 0.0f};
        std::array<float, 3> camera_up{0.0f, 1.0f, 0.0f};
        std::array<float, 3> camera_right{1.0f, 0.0f, 0.0f};
        std::array<float, 3> camera_forward{0.0f, 0.0f, 1.0f};
        DlssgMath::Matrices camera_matrices{};
        bool reset = false;
    };

    bool Prepare(const PrepareParams& params);

    /// Frame Interpolation Dispatch into `output_image` (left in eGeneral layout).
    bool Dispatch(vk::CommandBuffer cmdbuf, vk::Image current_src, vk::ImageLayout current_layout,
                  vk::Format current_src_format, u32 width, u32 height, bool swap_rb);

    /// Marks the current real frame as skipping FrameGen (2D/menu or discontinuity), resetting FI history.
    void MarkSkipped();

    /// Consumes the prepared flag after Presenter::PrepareFrame finishes.
    void ConsumePrepared() noexcept {
        prepared_this_frame = false;
    }

    /// Destroys the active frame-generation context and images after making the device idle.
    void ReleaseContext();

private:
    struct CachedCopyView {
        vk::Image image;
        vk::Format format;
        bool swap_rb = false;
        bool is_depth = false;
        vk::UniqueImageView view;
    };

    bool EnsureCopyPipelines();
    bool EnsureDepthCopyPipeline();
    vk::ImageView GetOrCreateCopySourceView(vk::Image src, vk::Format view_fmt, bool swap_rb,
                                            bool is_depth = false);
    void NormalizeColorInput(vk::CommandBuffer cmdbuf, vk::Image src, vk::ImageLayout src_layout,
                             vk::Format src_format, bool swap_rb, vk::Image dst,
                             vk::ImageView dst_view);
    void SnapshotDepthForDlssg(vk::CommandBuffer cmdbuf, vk::Image depth_image,
                               vk::ImageLayout depth_layout, vk::Format depth_format);
    void SnapshotMotionForDlssg(vk::CommandBuffer cmdbuf, vk::Image motion_src);
    bool EnsureResources(vk::CommandBuffer cmdbuf, u32 rw, u32 rh, u32 dw, u32 dh, vk::Format format,
                         bool is_hdr);
    bool PrepareFsr3(const PrepareParams& params, float frame_ms, u64 next_id, bool use_reset);
    bool PrepareDlssg(const PrepareParams& params, float frame_ms, u64 next_id, bool use_reset);
    bool DispatchFsr3(vk::CommandBuffer cmdbuf);
    bool DispatchDlssg(vk::CommandBuffer cmdbuf);
    void DestroyContextOnly();

    const Instance& instance;
    bool supported = false;
    bool fsr3_supported = false;
    bool dlssg_supported = false;
    bool fsr3_failed = false;
    bool dlssg_failed = false;
    bool dlssg_context_created = false;
    std::string dlssg_problem;
    FrameGenColor::FrameGenBackend active_backend = FrameGenColor::FrameGenBackend::None;

    FfxVkPortableFrameGenerationContext* context = nullptr;
    VideoCore::UniqueImage hudless_image;
    VideoCore::UniqueImage current_image;
    VideoCore::UniqueImage output_image;
    VideoCore::UniqueImage dlssg_depth_image;
    VideoCore::UniqueImage dlssg_motion_image;
    vk::UniqueImageView hudless_view;
    vk::UniqueImageView current_view;
    vk::UniqueImageView output_view;
    vk::UniqueImageView dlssg_depth_view;
    vk::UniqueImageView dlssg_motion_view;
    std::vector<CachedCopyView> copy_views;
    vk::UniqueSampler copy_sampler;
    vk::UniqueDescriptorSetLayout copy_desc_layout;
    vk::UniquePipelineLayout copy_pipeline_layout;
    vk::UniquePipeline copy_pipeline_rgba8;
    vk::UniquePipeline copy_pipeline_rgba16f;
    vk::UniqueDescriptorSetLayout depth_copy_desc_layout;
    vk::UniquePipelineLayout depth_copy_pipeline_layout;
    vk::UniquePipeline depth_copy_pipeline;

    u32 render_w = 0, render_h = 0;
    u32 display_w = 0, display_h = 0;
    vk::Format source_format = vk::Format::eUndefined;
    bool prepared_this_frame = false;
    bool force_reset = true;
    u64 frame_id = 0;
    u64 active_frame_id = 0;
    bool active_reset = true;
    bool active_hdr = false;
    float active_frame_ms = 16.6f;
    float active_near = 0.1f;
    float active_far = 3000.0f;
    float active_fov_y = 1.0f;
    std::array<float, 2> active_jitter{};
    std::array<float, 3> active_pos{0.0f, 0.0f, 0.0f};
    std::array<float, 3> active_up{0.0f, 1.0f, 0.0f};
    std::array<float, 3> active_right{1.0f, 0.0f, 0.0f};
    std::array<float, 3> active_forward{0.0f, 0.0f, 1.0f};
    DlssgMath::Matrices active_matrices{};
    std::chrono::steady_clock::time_point last_prepare{};
};

} // namespace Vulkan
