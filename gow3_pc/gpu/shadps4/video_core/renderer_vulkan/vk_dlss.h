// SPDX-FileCopyrightText: Copyright 2026 IFreemz, gow3 contributors
// SPDX-License-Identifier: GPL-2.0-or-later
//
// gow3: NVIDIA DLSS Super Resolution & DLSS Frame Generation through the optional gow3_dlss bridge
// (gpu/dlss_bridge). Built with no NVIDIA code: loads the bridge DLL/SO when present alongside
// the NGX runtime libraries.

#pragma once

#include <array>
#include <memory>
#include <string>
#include <vector>

#include "common/types.h"
#include "video_core/renderer_vulkan/vk_common.h"

namespace Vulkan {

class Dlss {
public:
    static Dlss* Get();
    ~Dlss();

    /// Instance and device creation: adds what NGX needs for Super Resolution and (when
    /// available) Frame Generation. Disables DLSS cleanly if the GPU or driver cannot run it.
    void AppendInstanceExtensions(std::vector<const char*>& enabled);
    void AppendDeviceExtensions(vk::Instance instance, vk::PhysicalDevice physical,
                                std::vector<const char*>& enabled);
    /// After the device exists.
    void Initialize(vk::Instance instance, vk::PhysicalDevice physical, VkDevice device);
    void Shutdown();

    [[nodiscard]] bool Available() const;
    /// Why DLSS Super Resolution cannot run on this system (empty when it can).
    [[nodiscard]] std::string Problem() const;

    [[nodiscard]] bool FrameGenAvailable() const;
    /// Why DLSS Frame Generation cannot run on this system (empty when it can).
    [[nodiscard]] std::string FrameGenProblem() const;
    [[nodiscard]] u32 FrameGenMaxMultiframe() const;

    struct Resource {
        vk::Image image;
        vk::ImageView view;
        vk::Format format;
        vk::ImageAspectFlags aspect;
        u32 width, height;
    };

    struct FeatureDesc {
        u32 input_width, input_height;
        u32 output_width, output_height;
        int quality;
        bool hdr;

        bool operator==(const FeatureDesc&) const noexcept = default;
    };

    struct Frame {
        Resource color, depth, motion, output;
        float jitter_x = 0.0f;
        float jitter_y = 0.0f;
        bool reset = false;
        float frame_ms = 16.6f;
        float sharpness = 0.0f;
    };

    struct FgFeatureDesc {
        u32 display_width, display_height;
        u32 render_width, render_height;
        vk::Format backbuffer_format;
        bool depth_inverted = false;
        bool hdr = false;

        bool operator==(const FgFeatureDesc&) const noexcept = default;
    };

    struct FgFrame {
        Resource backbuffer;
        Resource hudless;
        Resource depth;
        Resource motion;
        Resource output;
        std::array<float, 2> jitter{};
        std::array<float, 2> mvec_scale{1.0f, 1.0f};
        float camera_near = 0.1f;
        float camera_far = 3000.0f;
        float camera_fov_y = 1.0f;
        float camera_aspect = 16.0f / 9.0f;
        std::array<float, 3> camera_pos{0.0f, 0.0f, 0.0f};
        std::array<float, 3> camera_up{0.0f, 1.0f, 0.0f};
        std::array<float, 3> camera_right{1.0f, 0.0f, 0.0f};
        std::array<float, 3> camera_forward{0.0f, 0.0f, 1.0f};
        std::array<float, 16> camera_view_to_clip{};
        std::array<float, 16> clip_to_camera_view{};
        std::array<float, 16> clip_to_prev_clip{};
        std::array<float, 16> prev_clip_to_clip{};
        u64 frame_id = 0;
        bool depth_inverted = false;
        bool hdr = false;
        bool reset = false;
        u32 multi_frame_count = 1;
        u32 multi_frame_index = 1;
    };

    [[nodiscard]] bool HasFeature(const FeatureDesc& desc) const;
    bool CreateFeature(vk::CommandBuffer command, const FeatureDesc& desc);
    bool Evaluate(vk::CommandBuffer command, const Frame& frame);
    void ReleaseFeature();

    [[nodiscard]] bool HasFrameGenFeature(const FgFeatureDesc& desc) const;
    bool CreateFrameGenFeature(vk::CommandBuffer command, const FgFeatureDesc& desc);
    bool EvaluateFrameGen(vk::CommandBuffer command, const FgFrame& frame);
    void ReleaseFrameGenFeature();

    /// Matches TemporalUpscaler::EnsureResources' render-to-output scale.
    static int QualityForScale(float scale) noexcept;

private:
    Dlss();
    struct Impl;
    std::unique_ptr<Impl> impl;
};

} // namespace Vulkan
