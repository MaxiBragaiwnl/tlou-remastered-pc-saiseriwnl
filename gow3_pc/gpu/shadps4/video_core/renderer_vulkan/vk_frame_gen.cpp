// SPDX-FileCopyrightText: Copyright 2026 The Last of Us Remastered PC contributors
// SPDX-License-Identifier: GPL-2.0-or-later

#include "video_core/renderer_vulkan/vk_frame_gen.h"

#include <algorithm>
#include <array>
#include <cstdio>

#include "ffx_vk_portable.h"
#include "gow3_settings.h"
#include "video_core/host_shaders/fg_color_copy_comp.h"
#include "video_core/host_shaders/fg_color_copy_hdr_comp.h"
#include "video_core/host_shaders/fg_depth_copy_comp.h"
#include "video_core/renderer_vulkan/vk_dlss.h"
#include "video_core/renderer_vulkan/vk_frame_gen_format.h"
#include "video_core/renderer_vulkan/vk_instance.h"
#include "video_core/renderer_vulkan/vk_shader_util.h"

namespace Vulkan {

namespace {

FfxVkPortableImage DescribeFgImage(vk::Image image, vk::Format format, u32 width, u32 height,
                                   vk::ImageUsageFlags usage, vk::ImageAspectFlags aspect,
                                   FfxVkPortableResourceState state) {
    FfxVkPortableImage out{};
    out.structSize = sizeof(out);
    out.image = image;
    out.format = static_cast<VkFormat>(format);
    out.extent = {width, height};
    out.mipCount = 1;
    out.arrayLayers = 1;
    out.aspect = static_cast<VkImageAspectFlags>(aspect);
    out.usage = static_cast<VkImageUsageFlags>(usage);
    out.state = state;
    return out;
}

void PrintFgIssues(const char* what, u64 issues) {
    std::printf("FrameGen: %s invalid:", what);
    for (u32 bit = 0; bit < 64; ++bit) {
        if (issues & (1ull << bit)) {
            std::printf(" %s", ffxVkPortableValidationIssueName(1ull << bit));
        }
    }
    std::printf("\n");
}

vk::UniquePipeline CreateCopyPipeline(vk::Device device, std::span<const u32> code,
                                      vk::PipelineLayout layout) {
    const vk::ShaderModule mod = CompileSPV(code, device);
    ASSERT(mod);
    const vk::ComputePipelineCreateInfo info{
        .stage{
            .stage = vk::ShaderStageFlagBits::eCompute,
            .module = mod,
            .pName = "main",
        },
        .layout = layout,
    };
    vk::UniquePipeline pipe = Check(device.createComputePipelineUnique({}, info));
    device.destroyShaderModule(mod);
    return pipe;
}

vk::ImageView CreateColorStorageView(vk::Device device, vk::Image image, vk::Format format) {
    return Check(device.createImageView({
        .image = image,
        .viewType = vk::ImageViewType::e2D,
        .format = format,
        .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
    }));
}

} // namespace

FrameGenerator::FrameGenerator(const Instance& instance_) : instance{instance_} {
    FfxVkPortableDeviceCapabilities caps{};
    caps.structSize = sizeof(caps);
    const FfxVkPortableResult res =
        ffxVkPortableQueryDeviceCapabilities(instance.GetPhysicalDevice(), &caps);
    fsr3_supported = res == FFX_VK_PORTABLE_OK && caps.fsr3FrameGenerationPrerequisites &&
                     instance.IsStorageImageWriteWithoutFormatEnabled();
    if (const Dlss* dlss = Dlss::Get()) {
        dlssg_supported = dlss->FrameGenAvailable();
        dlssg_problem = dlss->FrameGenProblem();
    } else {
        dlssg_problem = "not installed (DLSS files missing)";
    }
    supported = fsr3_supported || dlssg_supported;
    std::printf("FrameGen: FSR 3.1 %s (prerequisites=%d writeWithoutFormat=%d), DLSS-G %s%s%s\n",
                fsr3_supported ? "supported" : "unavailable",
                res == FFX_VK_PORTABLE_OK ? int(caps.fsr3FrameGenerationPrerequisites) : -1,
                int(instance.IsStorageImageWriteWithoutFormatEnabled()),
                dlssg_supported ? "supported" : "unavailable",
                dlssg_problem.empty() ? "" : ": ",
                dlssg_problem.c_str());
}

FrameGenerator::~FrameGenerator() {
    DestroyContextOnly();
    depth_copy_pipeline.reset();
    depth_copy_pipeline_layout.reset();
    depth_copy_desc_layout.reset();
    copy_pipeline_rgba16f.reset();
    copy_pipeline_rgba8.reset();
    copy_pipeline_layout.reset();
    copy_desc_layout.reset();
    copy_sampler.reset();
}

void FrameGenerator::DestroyContextOnly() {
    (void)instance.GetDevice().waitIdle();
    if (context) {
        ffxVkPortableFrameGenerationContextDestroy(context);
        context = nullptr;
    }
    if (dlssg_context_created) {
        if (Dlss* dlss = Dlss::Get()) {
            dlss->ReleaseFrameGenFeature();
        }
        dlssg_context_created = false;
    }
    active_backend = FrameGenColor::FrameGenBackend::None;
    copy_views.clear();
    hudless_view.reset();
    current_view.reset();
    output_view.reset();
    dlssg_depth_view.reset();
    dlssg_motion_view.reset();
    hudless_image = VideoCore::UniqueImage{};
    current_image = VideoCore::UniqueImage{};
    output_image = VideoCore::UniqueImage{};
    dlssg_depth_image = VideoCore::UniqueImage{};
    dlssg_motion_image = VideoCore::UniqueImage{};
    render_w = render_h = 0;
    display_w = display_h = 0;
    source_format = vk::Format::eUndefined;
    active_hdr = false;
    prepared_this_frame = false;
    force_reset = true;
}

bool FrameGenerator::EnsureCopyPipelines() {
    if (copy_pipeline_rgba8 && copy_pipeline_rgba16f) {
        return true;
    }
    const vk::Device device = instance.GetDevice();
    copy_sampler = Check(device.createSamplerUnique({
        .magFilter = vk::Filter::eNearest,
        .minFilter = vk::Filter::eNearest,
        .mipmapMode = vk::SamplerMipmapMode::eNearest,
        .addressModeU = vk::SamplerAddressMode::eClampToEdge,
        .addressModeV = vk::SamplerAddressMode::eClampToEdge,
        .addressModeW = vk::SamplerAddressMode::eClampToEdge,
    }));
    const std::array bindings{
        vk::DescriptorSetLayoutBinding{
            .binding = 0,
            .descriptorType = vk::DescriptorType::eCombinedImageSampler,
            .descriptorCount = 1,
            .stageFlags = vk::ShaderStageFlagBits::eCompute,
            .pImmutableSamplers = &*copy_sampler,
        },
        vk::DescriptorSetLayoutBinding{
            .binding = 1,
            .descriptorType = vk::DescriptorType::eStorageImage,
            .descriptorCount = 1,
            .stageFlags = vk::ShaderStageFlagBits::eCompute,
        },
    };
    copy_desc_layout = Check(device.createDescriptorSetLayoutUnique({
        .flags = vk::DescriptorSetLayoutCreateFlagBits::ePushDescriptor,
        .bindingCount = u32(bindings.size()),
        .pBindings = bindings.data(),
    }));
    const vk::PushConstantRange pc_range{
        .stageFlags = vk::ShaderStageFlagBits::eCompute,
        .offset = 0,
        .size = sizeof(u32) * 2,
    };
    copy_pipeline_layout = Check(device.createPipelineLayoutUnique({
        .setLayoutCount = 1,
        .pSetLayouts = &*copy_desc_layout,
        .pushConstantRangeCount = 1,
        .pPushConstantRanges = &pc_range,
    }));
    copy_pipeline_rgba8 =
        CreateCopyPipeline(device, FG_COLOR_COPY_COMP, *copy_pipeline_layout);
    copy_pipeline_rgba16f =
        CreateCopyPipeline(device, FG_COLOR_COPY_HDR_COMP, *copy_pipeline_layout);
    return true;
}

bool FrameGenerator::EnsureDepthCopyPipeline() {
    if (depth_copy_pipeline) {
        return true;
    }
    const vk::Device device = instance.GetDevice();
    const std::array bindings{
        vk::DescriptorSetLayoutBinding{
            .binding = 0,
            .descriptorType = vk::DescriptorType::eSampledImage,
            .descriptorCount = 1,
            .stageFlags = vk::ShaderStageFlagBits::eCompute,
        },
        vk::DescriptorSetLayoutBinding{
            .binding = 1,
            .descriptorType = vk::DescriptorType::eStorageImage,
            .descriptorCount = 1,
            .stageFlags = vk::ShaderStageFlagBits::eCompute,
        },
    };
    depth_copy_desc_layout = Check(device.createDescriptorSetLayoutUnique({
        .bindingCount = u32(bindings.size()),
        .pBindings = bindings.data(),
    }));
    const vk::PushConstantRange pc_range{
        .stageFlags = vk::ShaderStageFlagBits::eCompute,
        .offset = 0,
        .size = sizeof(u32) * 2,
    };
    const vk::DescriptorSetLayout layouts[] = {*depth_copy_desc_layout};
    depth_copy_pipeline_layout = Check(device.createPipelineLayoutUnique({
        .setLayoutCount = 1,
        .pSetLayouts = layouts,
        .pushConstantRangeCount = 1,
        .pPushConstantRanges = &pc_range,
    }));
    depth_copy_pipeline =
        CreateCopyPipeline(device, FG_DEPTH_COPY_COMP, *depth_copy_pipeline_layout);
    return true;
}

vk::ImageView FrameGenerator::GetOrCreateCopySourceView(vk::Image src, vk::Format view_fmt,
                                                        bool swap_rb, bool is_depth) {
    for (const auto& cached : copy_views) {
        if (cached.image == src && cached.format == view_fmt && cached.swap_rb == swap_rb &&
            cached.is_depth == is_depth) {
            return *cached.view;
        }
    }
    const vk::ComponentMapping components =
        is_depth ? vk::ComponentMapping{}
        : swap_rb ? vk::ComponentMapping{vk::ComponentSwizzle::eB, vk::ComponentSwizzle::eG,
                                         vk::ComponentSwizzle::eR, vk::ComponentSwizzle::eOne}
                  : vk::ComponentMapping{vk::ComponentSwizzle::eR, vk::ComponentSwizzle::eG,
                                         vk::ComponentSwizzle::eB, vk::ComponentSwizzle::eOne};
    const vk::ImageAspectFlags aspect =
        is_depth ? vk::ImageAspectFlagBits::eDepth : vk::ImageAspectFlagBits::eColor;
    if (copy_views.size() >= 24) {
        // Rare display-buffer reallocation: ensure GPU finished reading old views first.
        (void)instance.GetDevice().waitIdle();
        copy_views.clear();
    }
    vk::UniqueImageView view = Check(instance.GetDevice().createImageViewUnique({
        .image = src,
        .viewType = vk::ImageViewType::e2D,
        .format = view_fmt,
        .components = components,
        .subresourceRange = {aspect, 0, 1, 0, 1},
    }));
    const vk::ImageView handle = *view;
    copy_views.push_back(CachedCopyView{src, view_fmt, swap_rb, is_depth, std::move(view)});
    return handle;
}

void FrameGenerator::NormalizeColorInput(vk::CommandBuffer cmdbuf, vk::Image src,
                                         vk::ImageLayout src_layout, vk::Format src_format,
                                         bool swap_rb, vk::Image dst, vk::ImageView dst_view) {
    if (FrameGenColor::CanRawCopyFrameGenColor(src_format, source_format, swap_rb)) {
        const vk::ImageMemoryBarrier2 dst_to_copy{
            .srcStageMask = vk::PipelineStageFlagBits2::eAllCommands,
            .srcAccessMask = vk::AccessFlagBits2::eMemoryRead | vk::AccessFlagBits2::eMemoryWrite,
            .dstStageMask = vk::PipelineStageFlagBits2::eTransfer,
            .dstAccessMask = vk::AccessFlagBits2::eTransferWrite,
            .oldLayout = vk::ImageLayout::eUndefined,
            .newLayout = vk::ImageLayout::eTransferDstOptimal,
            .image = dst,
            .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
        };
        cmdbuf.pipelineBarrier2({.imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &dst_to_copy});
        const vk::ImageCopy copy{
            .srcSubresource = {vk::ImageAspectFlagBits::eColor, 0, 0, 1},
            .dstSubresource = {vk::ImageAspectFlagBits::eColor, 0, 0, 1},
            .extent = {display_w, display_h, 1},
        };
        cmdbuf.copyImage(src, src_layout, dst, vk::ImageLayout::eTransferDstOptimal, copy);
        const vk::ImageMemoryBarrier2 dst_to_general{
            .srcStageMask = vk::PipelineStageFlagBits2::eTransfer,
            .srcAccessMask = vk::AccessFlagBits2::eTransferWrite,
            .dstStageMask = vk::PipelineStageFlagBits2::eAllCommands,
            .dstAccessMask = vk::AccessFlagBits2::eShaderRead,
            .oldLayout = vk::ImageLayout::eTransferDstOptimal,
            .newLayout = vk::ImageLayout::eGeneral,
            .image = dst,
            .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
        };
        cmdbuf.pipelineBarrier2(
            {.imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &dst_to_general});
        return;
    }

    EnsureCopyPipelines();
    const vk::ImageMemoryBarrier2 dst_to_uav{
        .srcStageMask = vk::PipelineStageFlagBits2::eAllCommands,
        .srcAccessMask = vk::AccessFlagBits2::eMemoryRead | vk::AccessFlagBits2::eMemoryWrite,
        .dstStageMask = vk::PipelineStageFlagBits2::eComputeShader,
        .dstAccessMask = vk::AccessFlagBits2::eShaderWrite,
        .oldLayout = vk::ImageLayout::eUndefined,
        .newLayout = vk::ImageLayout::eGeneral,
        .image = dst,
        .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
    };
    cmdbuf.pipelineBarrier2({.imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &dst_to_uav});

    const vk::ImageView src_view =
        GetOrCreateCopySourceView(src, FrameGenColor::LdrUnormFormat(src_format), swap_rb);
    const std::array image_infos{
        vk::DescriptorImageInfo{
            .imageView = src_view,
            .imageLayout = src_layout,
        },
        vk::DescriptorImageInfo{
            .imageView = dst_view,
            .imageLayout = vk::ImageLayout::eGeneral,
        },
    };
    const std::array writes{
        vk::WriteDescriptorSet{
            .dstBinding = 0,
            .descriptorCount = 1,
            .descriptorType = vk::DescriptorType::eCombinedImageSampler,
            .pImageInfo = &image_infos[0],
        },
        vk::WriteDescriptorSet{
            .dstBinding = 1,
            .descriptorCount = 1,
            .descriptorType = vk::DescriptorType::eStorageImage,
            .pImageInfo = &image_infos[1],
        },
    };
    const vk::Pipeline pipeline = source_format == vk::Format::eR16G16B16A16Sfloat
                                      ? *copy_pipeline_rgba16f
                                      : *copy_pipeline_rgba8;
    const std::array<u32, 2> dims{display_w, display_h};
    cmdbuf.bindPipeline(vk::PipelineBindPoint::eCompute, pipeline);
    cmdbuf.pushDescriptorSetKHR(vk::PipelineBindPoint::eCompute, *copy_pipeline_layout, 0, writes);
    cmdbuf.pushConstants(*copy_pipeline_layout, vk::ShaderStageFlagBits::eCompute, 0,
                         sizeof(dims), dims.data());
    cmdbuf.dispatch((display_w + 7) / 8, (display_h + 7) / 8, 1);

    const vk::ImageMemoryBarrier2 dst_to_read{
        .srcStageMask = vk::PipelineStageFlagBits2::eComputeShader,
        .srcAccessMask = vk::AccessFlagBits2::eShaderWrite,
        .dstStageMask = vk::PipelineStageFlagBits2::eAllCommands,
        .dstAccessMask = vk::AccessFlagBits2::eShaderRead,
        .oldLayout = vk::ImageLayout::eGeneral,
        .newLayout = vk::ImageLayout::eGeneral,
        .image = dst,
        .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
    };
    cmdbuf.pipelineBarrier2({.imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &dst_to_read});
}

void FrameGenerator::SnapshotDepthForDlssg(vk::CommandBuffer cmdbuf, vk::Image depth_image,
                                           vk::ImageLayout depth_layout, vk::Format depth_format) {
    if (depth_layout != vk::ImageLayout::eGeneral) {
        const vk::ImageMemoryBarrier2 depth_barrier{
            .srcStageMask = vk::PipelineStageFlagBits2::eAllCommands,
            .srcAccessMask = vk::AccessFlagBits2::eMemoryRead | vk::AccessFlagBits2::eMemoryWrite,
            .dstStageMask = vk::PipelineStageFlagBits2::eComputeShader,
            .dstAccessMask = vk::AccessFlagBits2::eShaderRead,
            .oldLayout = depth_layout,
            .newLayout = vk::ImageLayout::eGeneral,
            .image = depth_image,
            .subresourceRange = {vk::ImageAspectFlagBits::eDepth, 0, 1, 0, 1},
        };
        cmdbuf.pipelineBarrier2({.imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &depth_barrier});
    }

    EnsureDepthCopyPipeline();
    const vk::Image dst = vk::Image(dlssg_depth_image);
    const vk::ImageMemoryBarrier2 dst_to_uav{
        .srcStageMask = vk::PipelineStageFlagBits2::eAllCommands,
        .srcAccessMask = vk::AccessFlagBits2::eMemoryRead | vk::AccessFlagBits2::eMemoryWrite,
        .dstStageMask = vk::PipelineStageFlagBits2::eComputeShader,
        .dstAccessMask = vk::AccessFlagBits2::eShaderWrite,
        .oldLayout = vk::ImageLayout::eUndefined,
        .newLayout = vk::ImageLayout::eGeneral,
        .image = dst,
        .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
    };
    cmdbuf.pipelineBarrier2({.imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &dst_to_uav});

    const vk::ImageView src_view =
        GetOrCreateCopySourceView(depth_image, depth_format, false, true);
    const std::array image_infos{
        vk::DescriptorImageInfo{
            .imageView = src_view,
            .imageLayout = vk::ImageLayout::eGeneral,
        },
        vk::DescriptorImageInfo{
            .imageView = *dlssg_depth_view,
            .imageLayout = vk::ImageLayout::eGeneral,
        },
    };
    const std::array writes{
        vk::WriteDescriptorSet{
            .dstBinding = 0,
            .descriptorCount = 1,
            .descriptorType = vk::DescriptorType::eSampledImage,
            .pImageInfo = &image_infos[0],
        },
        vk::WriteDescriptorSet{
            .dstBinding = 1,
            .descriptorCount = 1,
            .descriptorType = vk::DescriptorType::eStorageImage,
            .pImageInfo = &image_infos[1],
        },
    };
    const std::array<u32, 2> dims{render_w, render_h};
    cmdbuf.bindPipeline(vk::PipelineBindPoint::eCompute, *depth_copy_pipeline);
    cmdbuf.pushDescriptorSetKHR(vk::PipelineBindPoint::eCompute, *depth_copy_pipeline_layout, 0,
                                writes);
    cmdbuf.pushConstants(*depth_copy_pipeline_layout, vk::ShaderStageFlagBits::eCompute, 0,
                         sizeof(dims), dims.data());
    cmdbuf.dispatch((render_w + 7) / 8, (render_h + 7) / 8, 1);

    const vk::ImageMemoryBarrier2 dst_to_read{
        .srcStageMask = vk::PipelineStageFlagBits2::eComputeShader,
        .srcAccessMask = vk::AccessFlagBits2::eShaderWrite,
        .dstStageMask = vk::PipelineStageFlagBits2::eAllCommands,
        .dstAccessMask = vk::AccessFlagBits2::eShaderRead,
        .oldLayout = vk::ImageLayout::eGeneral,
        .newLayout = vk::ImageLayout::eGeneral,
        .image = dst,
        .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
    };
    cmdbuf.pipelineBarrier2({.imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &dst_to_read});
}

void FrameGenerator::SnapshotMotionForDlssg(vk::CommandBuffer cmdbuf, vk::Image motion_src) {
    const vk::Image dst = vk::Image(dlssg_motion_image);
    const std::array<vk::ImageMemoryBarrier2, 2> pre_copy{{
        {
            .srcStageMask = vk::PipelineStageFlagBits2::eAllCommands,
            .srcAccessMask = vk::AccessFlagBits2::eShaderWrite,
            .dstStageMask = vk::PipelineStageFlagBits2::eTransfer,
            .dstAccessMask = vk::AccessFlagBits2::eTransferRead,
            .oldLayout = vk::ImageLayout::eGeneral,
            .newLayout = vk::ImageLayout::eGeneral,
            .image = motion_src,
            .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
        },
        {
            .srcStageMask = vk::PipelineStageFlagBits2::eAllCommands,
            .srcAccessMask = vk::AccessFlagBits2::eMemoryRead | vk::AccessFlagBits2::eMemoryWrite,
            .dstStageMask = vk::PipelineStageFlagBits2::eTransfer,
            .dstAccessMask = vk::AccessFlagBits2::eTransferWrite,
            .oldLayout = vk::ImageLayout::eUndefined,
            .newLayout = vk::ImageLayout::eTransferDstOptimal,
            .image = dst,
            .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
        },
    }};
    cmdbuf.pipelineBarrier2(
        {.imageMemoryBarrierCount = u32(pre_copy.size()), .pImageMemoryBarriers = pre_copy.data()});

    const vk::ImageCopy copy{
        .srcSubresource = {vk::ImageAspectFlagBits::eColor, 0, 0, 1},
        .dstSubresource = {vk::ImageAspectFlagBits::eColor, 0, 0, 1},
        .extent = {render_w, render_h, 1},
    };
    cmdbuf.copyImage(motion_src, vk::ImageLayout::eGeneral, dst,
                     vk::ImageLayout::eTransferDstOptimal, copy);

    const std::array<vk::ImageMemoryBarrier2, 2> post_copy{{
        {
            .srcStageMask = vk::PipelineStageFlagBits2::eTransfer,
            .srcAccessMask = vk::AccessFlagBits2::eTransferWrite,
            .dstStageMask = vk::PipelineStageFlagBits2::eAllCommands,
            .dstAccessMask = vk::AccessFlagBits2::eShaderRead,
            .oldLayout = vk::ImageLayout::eTransferDstOptimal,
            .newLayout = vk::ImageLayout::eGeneral,
            .image = dst,
            .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
        },
        {
            .srcStageMask = vk::PipelineStageFlagBits2::eTransfer,
            .srcAccessMask = vk::AccessFlagBits2::eTransferRead,
            .dstStageMask = vk::PipelineStageFlagBits2::eAllCommands,
            .dstAccessMask = vk::AccessFlagBits2::eShaderRead,
            .oldLayout = vk::ImageLayout::eGeneral,
            .newLayout = vk::ImageLayout::eGeneral,
            .image = motion_src,
            .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
        },
    }};
    cmdbuf.pipelineBarrier2(
        {.imageMemoryBarrierCount = u32(post_copy.size()), .pImageMemoryBarriers = post_copy.data()});
}

void FrameGenerator::ReleaseContext() {
    if (context || dlssg_context_created || output_image) {
        DestroyContextOnly();
        std::printf("FrameGen: released context\n");
    }
    fsr3_failed = false;
    dlssg_failed = false;
    Gow3Settings::Get().frame_gen_backend_active = int(FrameGenColor::ResolveFrameGenBackend(
        Gow3Settings::Get().frame_gen_mode, fsr3_supported, dlssg_supported, dlssg_failed));
}

bool FrameGenerator::EnsureResources(vk::CommandBuffer cmdbuf, u32 rw, u32 rh, u32 dw, u32 dh,
                                     vk::Format format, bool is_hdr) {
    if (!supported || !rw || !rh || !dw || !dh || rw > dw || rh > dh ||
        format == vk::Format::eUndefined) {
        return false;
    }

    auto target_backend = FrameGenColor::ResolveFrameGenBackend(
        Gow3Settings::Get().frame_gen_mode, fsr3_supported && !fsr3_failed, dlssg_supported,
        dlssg_failed);
    if (target_backend == FrameGenColor::FrameGenBackend::None) {
        return false;
    }
    const bool have_backend =
        (target_backend == FrameGenColor::FrameGenBackend::Fsr3 && context) ||
        (target_backend == FrameGenColor::FrameGenBackend::Dlss && dlssg_context_created);
    if (have_backend && active_backend == target_backend && render_w == rw && render_h == rh &&
        display_w == dw && display_h == dh && source_format == format && active_hdr == is_hdr) {
        return true;
    }

    DestroyContextOnly();
    render_w = rw;
    render_h = rh;
    display_w = dw;
    display_h = dh;
    source_format = format;
    active_hdr = is_hdr;

    const auto device = instance.GetDevice();
    const auto allocator = instance.GetAllocator();

    const auto make_img = [&](VideoCore::UniqueImage& img, vk::Format img_fmt, u32 w, u32 h,
                              vk::ImageUsageFlags usage, vk::ImageCreateFlags flags = {}) {
        img = VideoCore::UniqueImage(device, allocator);
        img.Create(vk::ImageCreateInfo{
            .flags = flags,
            .imageType = vk::ImageType::e2D,
            .format = img_fmt,
            .extent = {w, h, 1},
            .mipLevels = 1,
            .arrayLayers = 1,
            .samples = vk::SampleCountFlagBits::e1,
            .tiling = vk::ImageTiling::eOptimal,
            .usage = usage,
            .initialLayout = vk::ImageLayout::eUndefined,
        });
    };
    const auto input_usage = vk::ImageUsageFlagBits::eSampled |
                             vk::ImageUsageFlagBits::eTransferSrc |
                             vk::ImageUsageFlagBits::eTransferDst |
                             vk::ImageUsageFlagBits::eStorage;
    make_img(hudless_image, format, dw, dh, input_usage);
    make_img(current_image, format, dw, dh, input_usage);
    hudless_view =
        vk::UniqueImageView{CreateColorStorageView(device, vk::Image(hudless_image), format), device};
    current_view =
        vk::UniqueImageView{CreateColorStorageView(device, vk::Image(current_image), format), device};
    make_img(output_image, format, dw, dh,
             vk::ImageUsageFlagBits::eStorage | vk::ImageUsageFlagBits::eSampled |
                 vk::ImageUsageFlagBits::eTransferSrc,
             vk::ImageCreateFlagBits::eMutableFormat);
    output_view =
        vk::UniqueImageView{CreateColorStorageView(device, vk::Image(output_image), format), device};

    if (target_backend == FrameGenColor::FrameGenBackend::Dlss) {
        make_img(dlssg_depth_image, vk::Format::eR32Sfloat, rw, rh,
                 vk::ImageUsageFlagBits::eStorage | vk::ImageUsageFlagBits::eSampled);
        dlssg_depth_view = vk::UniqueImageView{
            CreateColorStorageView(device, vk::Image(dlssg_depth_image), vk::Format::eR32Sfloat),
            device};
        make_img(dlssg_motion_image, vk::Format::eR16G16Sfloat, rw, rh,
                 vk::ImageUsageFlagBits::eTransferDst | vk::ImageUsageFlagBits::eSampled);
        dlssg_motion_view = vk::UniqueImageView{
            CreateColorStorageView(device, vk::Image(dlssg_motion_image),
                                   vk::Format::eR16G16Sfloat),
            device};

        Dlss* dlss = Dlss::Get();
        const Dlss::FgFeatureDesc fg_desc{dw, dh, rw, rh, format, false, is_hdr};
        if (dlss && dlss->CreateFrameGenFeature(cmdbuf, fg_desc)) {
            dlssg_context_created = true;
            active_backend = FrameGenColor::FrameGenBackend::Dlss;
            Gow3Settings::Get().frame_gen_backend_active = int(active_backend);
            force_reset = true;
            std::printf("FrameGen: DLSS Frame Generation context %ux%u -> %ux%u (%s%s)\n", rw, rh,
                        dw, dh, vk::to_string(format).c_str(), is_hdr ? ", HDR" : "");
            return true;
        }
        std::printf("FrameGen: DLSS-G feature creation failed; falling back to FSR 3.1\n");
        dlssg_failed = true;
        dlssg_problem = "DLSS-G creation failed; fell back to FSR 3.1";
        Gow3Settings::Get().dlss_fg_problem = dlssg_problem.c_str();
        DestroyContextOnly();
        if (fsr3_supported && !fsr3_failed) {
            return EnsureResources(cmdbuf, rw, rh, dw, dh, format, is_hdr);
        }
        Gow3Settings::Get().frame_gen_backend_active =
            int(FrameGenColor::FrameGenBackend::None);
        return false;
    }

    FfxVkPortableDeviceInfo device_info{};
    device_info.structSize = sizeof(device_info);
    device_info.instance = instance.GetInstance();
    device_info.physicalDevice = instance.GetPhysicalDevice();
    device_info.device = device;
    device_info.getDeviceProcAddr = VULKAN_HPP_DEFAULT_DISPATCHER.vkGetDeviceProcAddr;
    device_info.queue = instance.GetGraphicsQueue();
    device_info.queueFamilyIndex = instance.GetGraphicsQueueFamilyIndex();
    device_info.shaderFloat16Enabled = instance.IsShaderFloat16Enabled();
    device_info.subgroupSizeControlEnabled = instance.IsSubgroupSizeControlEnabled();
    device_info.synchronization2Enabled = VK_TRUE;
    device_info.shaderStorageImageWriteWithoutFormatEnabled = VK_TRUE;

    FfxVkPortableFrameGenerationCreateInfo create_info{};
    create_info.structSize = sizeof(create_info);
    create_info.flags = 0;
    create_info.maxRenderSize = {rw, rh};
    create_info.displaySize = {dw, dh};
    create_info.interpolationSourceFormat = static_cast<VkFormat>(format);
    create_info.outputFormat = static_cast<VkFormat>(format);

    if (const u64 issues = ffxVkPortableValidateFrameGenerationCreateInfo(&create_info)) {
        PrintFgIssues("create", issues);
        fsr3_failed = true;
        DestroyContextOnly();
        return false;
    }
    const FfxVkPortableResult res =
        ffxVkPortableFrameGenerationContextCreate(&device_info, &create_info, &context);
    if (res != FFX_VK_PORTABLE_OK || !context) {
        std::printf("FrameGen: FSR 3.1 context creation failed (%d)\n", int(res));
        context = nullptr;
        fsr3_failed = true;
        DestroyContextOnly();
        return false;
    }

    active_backend = FrameGenColor::FrameGenBackend::Fsr3;
    Gow3Settings::Get().frame_gen_backend_active = int(active_backend);
    force_reset = true;
    std::printf("FrameGen: FSR 3.1 context %ux%u -> %ux%u (%s)\n", rw, rh, dw, dh,
                vk::to_string(format).c_str());
    return true;
}

void FrameGenerator::MarkSkipped() {
    prepared_this_frame = false;
    force_reset = true;
    ++frame_id;
}

bool FrameGenerator::Prepare(const PrepareParams& params) {
    prepared_this_frame = false;
    if (!EnsureResources(params.cmdbuf, params.render_w, params.render_h, params.display_w,
                         params.display_h, params.fg_format, params.is_hdr)) {
        force_reset = true;
        return false;
    }

    const auto cmdbuf = params.cmdbuf;
    // Copy/normalize HUD-less scene color before transitioning/reading depth & motion inputs.
    NormalizeColorInput(cmdbuf, params.hudless_src, params.hudless_layout, params.hudless_src_format,
                        params.hudless_swap_rb, vk::Image(hudless_image), *hudless_view);

    const auto now = std::chrono::steady_clock::now();
    float frame_ms = last_prepare.time_since_epoch().count() != 0
                         ? std::chrono::duration<float, std::milli>(now - last_prepare).count()
                         : 16.6f;
    if (frame_ms <= 0.1f || frame_ms > 200.0f) {
        frame_ms = 16.6f;
    }
    last_prepare = now;

    const u64 next_id = ++frame_id;
    const bool use_reset = params.reset || force_reset;

    const bool ok = active_backend == FrameGenColor::FrameGenBackend::Dlss
                        ? PrepareDlssg(params, frame_ms, next_id, use_reset)
                        : PrepareFsr3(params, frame_ms, next_id, use_reset);
    if (!ok) {
        return false;
    }

    active_frame_id = next_id;
    active_reset = use_reset;
    active_frame_ms = frame_ms;
    active_near = std::max(params.camera_near, 1e-4f);
    active_far = std::max(params.camera_far, active_near + 1.0f);
    active_fov_y = std::clamp(params.camera_fov_y, 0.05f, 3.0f);
    active_jitter = params.jitter;
    active_pos = params.camera_pos;
    active_up = params.camera_up;
    active_right = params.camera_right;
    active_forward = params.camera_forward;
    active_matrices = params.camera_matrices.valid
                          ? params.camera_matrices
                          : DlssgMath::FallbackPerspective(
                                active_fov_y, float(display_w) / float(display_h), active_near,
                                active_far);
    prepared_this_frame = true;
    force_reset = false;
    return true;
}

bool FrameGenerator::PrepareFsr3(const PrepareParams& params, float frame_ms, u64 next_id,
                                 bool use_reset) {
    const auto cmdbuf = params.cmdbuf;
    if (params.depth_layout != vk::ImageLayout::eGeneral) {
        const vk::ImageMemoryBarrier2 depth_barrier{
            .srcStageMask = vk::PipelineStageFlagBits2::eAllCommands,
            .srcAccessMask = vk::AccessFlagBits2::eMemoryRead | vk::AccessFlagBits2::eMemoryWrite,
            .dstStageMask = vk::PipelineStageFlagBits2::eComputeShader,
            .dstAccessMask = vk::AccessFlagBits2::eShaderRead,
            .oldLayout = params.depth_layout,
            .newLayout = vk::ImageLayout::eGeneral,
            .image = params.depth_image,
            .subresourceRange = {vk::ImageAspectFlagBits::eDepth, 0, 1, 0, 1},
        };
        cmdbuf.pipelineBarrier2({.imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &depth_barrier});
    }

    FfxVkPortableFrameGenerationPrepareInfo info{};
    info.structSize = sizeof(info);
    info.commandBuffer = cmdbuf;
    info.depth = DescribeFgImage(params.depth_image, params.depth_format, params.depth_w,
                                 params.depth_h, params.depth_usage, vk::ImageAspectFlagBits::eDepth,
                                 FFX_VK_PORTABLE_RESOURCE_STATE_GENERIC_READ);
    info.motionVectors = DescribeFgImage(params.motion_image, vk::Format::eR16G16Sfloat, render_w,
                                         render_h,
                                         vk::ImageUsageFlagBits::eStorage |
                                             vk::ImageUsageFlagBits::eSampled,
                                         vk::ImageAspectFlagBits::eColor,
                                         FFX_VK_PORTABLE_RESOURCE_STATE_GENERIC_READ);
    info.renderSize = {render_w, render_h};
    info.jitterOffset = {params.jitter[0], params.jitter[1]};
    info.motionVectorScale = {1.0f, 1.0f};
    info.frameTimeMilliseconds = frame_ms;
    info.cameraNear = std::max(params.camera_near, 1e-4f);
    info.cameraFar = std::max(params.camera_far, info.cameraNear + 1.0f);
    info.cameraVerticalFovRadians = std::clamp(params.camera_fov_y, 0.05f, 3.0f);
    info.viewSpaceToMeters = 1.0f;
    info.minLuminance = 0.0f;
    info.maxLuminance = 1.0f;
    info.transferFunction = FFX_VK_PORTABLE_TRANSFER_FUNCTION_SRGB;
    info.cameraPosition = {params.camera_pos[0], params.camera_pos[1], params.camera_pos[2]};
    info.cameraUp = {params.camera_up[0], params.camera_up[1], params.camera_up[2]};
    info.cameraRight = {params.camera_right[0], params.camera_right[1], params.camera_right[2]};
    info.cameraForward = {params.camera_forward[0], params.camera_forward[1],
                          params.camera_forward[2]};
    info.reset = use_reset ? VK_TRUE : VK_FALSE;
    info.frameId = next_id;

    const FfxVkPortableImage source = DescribeFgImage(
        vk::Image(hudless_image), source_format, display_w, display_h,
        vk::ImageUsageFlagBits::eSampled | vk::ImageUsageFlagBits::eTransferSrc |
            vk::ImageUsageFlagBits::eTransferDst,
        vk::ImageAspectFlagBits::eColor, FFX_VK_PORTABLE_RESOURCE_STATE_GENERIC_READ);

    FfxVkPortableFrameGenerationCreateInfo create_info{};
    create_info.structSize = sizeof(create_info);
    create_info.flags = 0;
    create_info.maxRenderSize = {render_w, render_h};
    create_info.displaySize = {display_w, display_h};
    create_info.interpolationSourceFormat = static_cast<VkFormat>(source_format);
    create_info.outputFormat = static_cast<VkFormat>(source_format);

    if (const u64 issues = ffxVkPortableValidateFrameGenerationPrepareInfo(&create_info, &info)) {
        PrintFgIssues("prepare", issues);
        fsr3_failed = true;
        return false;
    }
    const FfxVkPortableResult res = ffxVkPortableFrameGenerationContextPrepare(context, &info, &source);
    if (res != FFX_VK_PORTABLE_OK) {
        std::printf("FrameGen: FSR 3.1 Prepare failed (%d)\n", int(res));
        force_reset = true;
        return false;
    }
    return true;
}

bool FrameGenerator::PrepareDlssg(const PrepareParams& params, float, u64, bool) {
    SnapshotDepthForDlssg(params.cmdbuf, params.depth_image, params.depth_layout,
                          params.depth_format);
    SnapshotMotionForDlssg(params.cmdbuf, params.motion_image);
    return true;
}

bool FrameGenerator::Dispatch(vk::CommandBuffer cmdbuf, vk::Image current_src,
                              vk::ImageLayout current_layout, vk::Format current_src_format,
                              u32 width, u32 height, bool swap_rb) {
    const bool backend_ready =
        (active_backend == FrameGenColor::FrameGenBackend::Fsr3 && context) ||
        (active_backend == FrameGenColor::FrameGenBackend::Dlss && dlssg_context_created);
    if (!prepared_this_frame || !backend_ready || width != display_w || height != display_h) {
        prepared_this_frame = false;
        return false;
    }
    prepared_this_frame = false;

    NormalizeColorInput(cmdbuf, current_src, current_layout, current_src_format, swap_rb,
                        vk::Image(current_image), *current_view);

    const vk::ImageMemoryBarrier2 out_to_uav{
        .srcStageMask = vk::PipelineStageFlagBits2::eAllCommands,
        .srcAccessMask = vk::AccessFlagBits2::eMemoryRead | vk::AccessFlagBits2::eMemoryWrite,
        .dstStageMask = vk::PipelineStageFlagBits2::eAllCommands,
        .dstAccessMask = vk::AccessFlagBits2::eShaderRead | vk::AccessFlagBits2::eShaderWrite,
        .oldLayout = vk::ImageLayout::eUndefined,
        .newLayout = vk::ImageLayout::eGeneral,
        .image = vk::Image(output_image),
        .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
    };
    cmdbuf.pipelineBarrier2({.imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &out_to_uav});

    return active_backend == FrameGenColor::FrameGenBackend::Dlss ? DispatchDlssg(cmdbuf)
                                                                  : DispatchFsr3(cmdbuf);
}

bool FrameGenerator::DispatchFsr3(vk::CommandBuffer cmdbuf) {
    const auto input_usage = vk::ImageUsageFlagBits::eSampled |
                             vk::ImageUsageFlagBits::eTransferSrc |
                             vk::ImageUsageFlagBits::eTransferDst;
    const auto out_usage = vk::ImageUsageFlagBits::eStorage | vk::ImageUsageFlagBits::eSampled |
                           vk::ImageUsageFlagBits::eTransferSrc;

    FfxVkPortableFrameGenerationDispatchInfo info{};
    info.structSize = sizeof(info);
    info.commandBuffer = cmdbuf;
    info.currentColor = DescribeFgImage(vk::Image(current_image), source_format, display_w,
                                        display_h, input_usage, vk::ImageAspectFlagBits::eColor,
                                        FFX_VK_PORTABLE_RESOURCE_STATE_GENERIC_READ);
    info.hudlessColor = DescribeFgImage(vk::Image(hudless_image), source_format, display_w,
                                        display_h, input_usage, vk::ImageAspectFlagBits::eColor,
                                        FFX_VK_PORTABLE_RESOURCE_STATE_GENERIC_READ);
    info.distortionField.structSize = sizeof(info.distortionField);
    info.output = DescribeFgImage(vk::Image(output_image), source_format, display_w, display_h,
                                  out_usage, vk::ImageAspectFlagBits::eColor,
                                  FFX_VK_PORTABLE_RESOURCE_STATE_UNORDERED_ACCESS);
    info.displaySize = {display_w, display_h};
    info.interpolationRect = {0, 0, display_w, display_h};
    info.frameTimeMilliseconds = active_frame_ms;
    info.cameraNear = active_near;
    info.cameraFar = active_far;
    info.cameraVerticalFovRadians = active_fov_y;
    info.viewSpaceToMeters = 1.0f;
    info.minLuminance = 0.0f;
    info.maxLuminance = 1.0f;
    info.transferFunction = FFX_VK_PORTABLE_TRANSFER_FUNCTION_SRGB;
    info.reset = active_reset ? VK_TRUE : VK_FALSE;
    info.frameId = active_frame_id;

    FfxVkPortableFrameGenerationCreateInfo create_info{};
    create_info.structSize = sizeof(create_info);
    create_info.flags = 0;
    create_info.maxRenderSize = {render_w, render_h};
    create_info.displaySize = {display_w, display_h};
    create_info.interpolationSourceFormat = static_cast<VkFormat>(source_format);
    create_info.outputFormat = static_cast<VkFormat>(source_format);

    if (const u64 issues = ffxVkPortableValidateFrameGenerationDispatchInfo(&create_info, &info)) {
        PrintFgIssues("dispatch", issues);
        fsr3_failed = true;
        return false;
    }
    const FfxVkPortableResult res = ffxVkPortableFrameGenerationContextRecordDispatch(context, &info);
    if (res != FFX_VK_PORTABLE_OK) {
        std::printf("FrameGen: FSR 3.1 RecordDispatch failed (%d)\n", int(res));
        force_reset = true;
        return false;
    }
    return true;
}

bool FrameGenerator::DispatchDlssg(vk::CommandBuffer cmdbuf) {
    Dlss* dlss = Dlss::Get();
    if (!dlss || !dlss->FrameGenAvailable()) {
        dlssg_failed = true;
        force_reset = true;
        return false;
    }

    const Dlss::FgFrame frame{
        .backbuffer = {vk::Image(current_image), *current_view, source_format,
                       vk::ImageAspectFlagBits::eColor, display_w, display_h},
        .hudless = {vk::Image(hudless_image), *hudless_view, source_format,
                    vk::ImageAspectFlagBits::eColor, display_w, display_h},
        .depth = {vk::Image(dlssg_depth_image), *dlssg_depth_view, vk::Format::eR32Sfloat,
                  vk::ImageAspectFlagBits::eColor, render_w, render_h},
        .motion = {vk::Image(dlssg_motion_image), *dlssg_motion_view, vk::Format::eR16G16Sfloat,
                   vk::ImageAspectFlagBits::eColor, render_w, render_h},
        .output = {vk::Image(output_image), *output_view, source_format,
                   vk::ImageAspectFlagBits::eColor, display_w, display_h},
        .jitter = active_jitter,
        .mvec_scale = {1.0f, 1.0f},
        .camera_near = active_near,
        .camera_far = active_far,
        .camera_fov_y = active_fov_y,
        .camera_aspect = float(display_w) / float(std::max(display_h, 1u)),
        .camera_pos = active_pos,
        .camera_up = active_up,
        .camera_right = active_right,
        .camera_forward = active_forward,
        .camera_view_to_clip = active_matrices.camera_view_to_clip,
        .clip_to_camera_view = active_matrices.clip_to_camera_view,
        .clip_to_prev_clip = active_matrices.clip_to_prev_clip,
        .prev_clip_to_clip = active_matrices.prev_clip_to_clip,
        .frame_id = active_frame_id,
        .depth_inverted = false,
        .hdr = active_hdr,
        .reset = active_reset,
        .multi_frame_count = 1u,
        .multi_frame_index = 1u,
    };

    if (!dlss->EvaluateFrameGen(cmdbuf, frame)) {
        std::printf("FrameGen: DLSS-G evaluation failed; falling back to FSR 3.1\n");
        dlssg_failed = true;
        dlssg_problem = "DLSS-G evaluation failed; fell back to FSR 3.1";
        Gow3Settings::Get().dlss_fg_problem = dlssg_problem.c_str();
        force_reset = true;
        return false;
    }

    const vk::ImageMemoryBarrier2 out_to_read{
        .srcStageMask = vk::PipelineStageFlagBits2::eAllCommands,
        .srcAccessMask = vk::AccessFlagBits2::eShaderRead | vk::AccessFlagBits2::eShaderWrite,
        .dstStageMask = vk::PipelineStageFlagBits2::eAllCommands,
        .dstAccessMask = vk::AccessFlagBits2::eShaderRead,
        .oldLayout = vk::ImageLayout::eGeneral,
        .newLayout = vk::ImageLayout::eGeneral,
        .image = vk::Image(output_image),
        .subresourceRange = {vk::ImageAspectFlagBits::eColor, 0, 1, 0, 1},
    };
    cmdbuf.pipelineBarrier2({.imageMemoryBarrierCount = 1, .pImageMemoryBarriers = &out_to_read});
    return true;
}

} // namespace Vulkan
