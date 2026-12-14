// SPDX-FileCopyrightText: Copyright 2026 IFreemz (shadps4_dlss bridge), gow3 contributors
// SPDX-License-Identifier: MIT
//
// C interface between gow3 and the optional DLSS bridge (gow3_dlss.dll / libgow3_dlss.so).
// The port contains no NVIDIA SDK code: it loads the bridge at runtime when present alongside
// the DLSS libraries on NVIDIA RTX systems.

#pragma once

#include <stddef.h>
#include <stdint.h>
#include <vulkan/vulkan.h>

#ifdef __cplusplus
extern "C" {
#endif

#define GOW3_DLSS_BRIDGE_ABI 2

typedef void (*Gow3DlssLogFn)(int warning, const char* message);

typedef struct Gow3DlssImage {
    VkImage image;
    VkImageView view;
    VkImageSubresourceRange range;
    VkFormat format;
    uint32_t width;
    uint32_t height;
} Gow3DlssImage;

typedef struct Gow3DlssFeature {
    uint32_t input_width;
    uint32_t input_height;
    uint32_t output_width;
    uint32_t output_height;
    int32_t quality;        // 0 = DLAA, 1 = Quality, 2 = Balanced, 3 = Performance, 4 = UltraPerformance
    uint32_t depth_inverted;
    uint32_t preset;        // NVSDK_NGX_DLSS_Hint_Render_Preset value (0 = default)
    uint32_t hdr;
} Gow3DlssFeature;

typedef struct Gow3DlssEvaluate {
    Gow3DlssImage color;  // sampled
    Gow3DlssImage depth;  // sampled, hardware depth
    Gow3DlssImage motion; // sampled, render-resolution pixels, current to previous
    Gow3DlssImage output; // storage, general layout
    float jitter_x;       // render pixels, [-0.5, 0.5]
    float jitter_y;
    uint32_t reset;
    float frame_ms;
    float sharpness;
} Gow3DlssEvaluate;

typedef struct Gow3DlssFgFeature {
    uint32_t display_width;
    uint32_t display_height;
    uint32_t render_width;
    uint32_t render_height;
    VkFormat backbuffer_format;
    uint32_t depth_inverted;
    uint32_t hdr;
} Gow3DlssFgFeature;

typedef struct Gow3DlssFgEvaluate {
    Gow3DlssImage backbuffer; // sampled, display-resolution post-UI color (general layout)
    Gow3DlssImage hudless;    // sampled, optional display-resolution pre-UI scene color (general layout)
    Gow3DlssImage depth;      // sampled, render-resolution depth (general layout)
    Gow3DlssImage motion;     // sampled, render-resolution pixel deltas current -> previous
    Gow3DlssImage output;     // storage+sampled, display-resolution interpolated frame (general layout)
    float jitter_x;
    float jitter_y;
    float mvec_scale_x;
    float mvec_scale_y;
    float camera_near;
    float camera_far;
    float camera_fov_y;
    float camera_aspect;
    float camera_pos[3];
    float camera_up[3];
    float camera_right[3];
    float camera_forward[3];
    float camera_view_to_clip[16];
    float clip_to_camera_view[16];
    float clip_to_prev_clip[16];
    float prev_clip_to_clip[16];
    uint64_t frame_id;
    uint32_t depth_inverted;
    uint32_t hdr;
    uint32_t reset;
    uint32_t multi_frame_count;
    uint32_t multi_frame_index;
} Gow3DlssFgEvaluate;

typedef struct Gow3DlssApi {
    uint32_t abi;
    int32_t (*Configure)(const char* feature_directory_utf8, const char* data_directory_utf8,
                         Gow3DlssLogFn log);
    int32_t (*InstanceExtensions)(uint32_t* count, const VkExtensionProperties** extensions);
    int32_t (*DeviceExtensions)(VkInstance instance, VkPhysicalDevice physical, uint32_t* count,
                                const VkExtensionProperties** extensions);
    int32_t (*Initialize)(VkInstance instance, VkPhysicalDevice physical, VkDevice device,
                          PFN_vkGetInstanceProcAddr get_instance_proc,
                          PFN_vkGetDeviceProcAddr get_device_proc);
    int32_t (*CreateFeature)(VkCommandBuffer command, const Gow3DlssFeature* feature);
    int32_t (*Evaluate)(VkCommandBuffer command, const Gow3DlssEvaluate* evaluate);
    void (*ReleaseFeature)(void);
    void (*Shutdown)(void);
    int32_t (*FrameGenInstanceExtensions)(uint32_t* count,
                                          const VkExtensionProperties** extensions);
    int32_t (*FrameGenDeviceExtensions)(VkInstance instance, VkPhysicalDevice physical,
                                        uint32_t* count, const VkExtensionProperties** extensions,
                                        char* problem, size_t problem_bytes);
    int32_t (*FrameGenAvailable)(uint32_t* out_max_multiframe, char* problem, size_t problem_bytes);
    int32_t (*CreateFrameGen)(VkCommandBuffer command, const Gow3DlssFgFeature* feature);
    int32_t (*EvaluateFrameGen)(VkCommandBuffer command, const Gow3DlssFgEvaluate* evaluate);
    void (*ReleaseFrameGen)(void);
} Gow3DlssApi;

typedef const Gow3DlssApi* (*Gow3DlssGetApiFn)(void);

#ifdef __cplusplus
}
#endif
