// SPDX-FileCopyrightText: Copyright 2026 IFreemz (shadps4_dlss bridge), gow3 contributors
// SPDX-License-Identifier: MIT
//
// gow3_dlss.dll / libgow3_dlss.so: the only part of the project that links the NVIDIA DLSS (NGX) SDK.
// Exposes Super Resolution (DLSS / DLAA) and Frame Generation (DLSS-G) behind a pure C ABI.

#include <algorithm>
#include <array>
#include <cstdarg>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "gow3_dlss_bridge.h" // Vulkan first: NGX headers expect Vk* types
#include <nvsdk_ngx_helpers.h>
#include <nvsdk_ngx_vk.h>
#include <nvsdk_ngx_helpers_vk.h>
#include <nvsdk_ngx_helpers_dlssg_vk.h>

namespace {

constexpr char ProjectId[] = "42359704-c9f3-4806-9fb5-d469000fdb8a";
#ifdef _WIN32
constexpr char EngineVersion[] = "gow3-windows";
#define GOW3_DLSS_EXPORT __declspec(dllexport)
#else
constexpr char EngineVersion[] = "gow3-linux";
#define GOW3_DLSS_EXPORT __attribute__((visibility("default")))
#endif

struct State {
    bool configured{};
    Gow3DlssLogFn log{};
    std::wstring dll_directory;
    std::wstring data_directory;
    const wchar_t* search_paths[1]{};
    NVSDK_NGX_FeatureCommonInfo common{};
    NVSDK_NGX_FeatureDiscoveryInfo sr_discovery{};
    NVSDK_NGX_FeatureDiscoveryInfo fg_discovery{};

    VkInstance instance{};
    VkPhysicalDevice physical{};
    VkDevice device{};
    NVSDK_NGX_Parameter* capabilities{};

    // Super Resolution (DLSS / DLAA)
    NVSDK_NGX_Parameter* sr_parameters{};
    NVSDK_NGX_Handle* sr_feature{};

    // Frame Generation (DLSS-G)
    NVSDK_NGX_Parameter* fg_parameters{};
    NVSDK_NGX_Handle* fg_feature{};
};

State state;

void CopyMessage(char* dst, size_t dst_bytes, const std::string& msg) {
    if (!dst || !dst_bytes) {
        return;
    }
    const size_t n = std::min(dst_bytes - 1, msg.size());
    if (n > 0) {
        std::memcpy(dst, msg.data(), n);
    }
    dst[n] = '\0';
}

void Log(int warning, const char* format, ...) {
    if (!state.log) {
        return;
    }
    char buffer[512];
    va_list arguments;
    va_start(arguments, format);
    std::vsnprintf(buffer, sizeof(buffer), format, arguments);
    va_end(arguments);
    state.log(warning, buffer);
}

bool Check(const char* operation, NVSDK_NGX_Result result) {
    if (NVSDK_NGX_FAILED(result)) {
        Log(1, "%s failed (NGX 0x%08x)", operation, static_cast<unsigned>(result));
        return false;
    }
    return true;
}

void NVSDK_CONV NgxLog(const char* message, NVSDK_NGX_Logging_Level, NVSDK_NGX_Feature) {
    if (message && *message) {
        Log(0, "%s", message);
    }
}

void AppendCodePoint(std::wstring& out, uint32_t cp) {
    if constexpr (sizeof(wchar_t) == 2) {
        if (cp <= 0xFFFFu) {
            out.push_back(static_cast<wchar_t>(cp));
        } else {
            cp -= 0x10000u;
            out.push_back(static_cast<wchar_t>(0xD800u + (cp >> 10)));
            out.push_back(static_cast<wchar_t>(0xDC00u + (cp & 0x3FFu)));
        }
    } else {
        out.push_back(static_cast<wchar_t>(cp));
    }
}

std::wstring Utf8ToWide(const char* utf8) {
    if (!utf8 || !*utf8) {
        return {};
    }
    std::wstring out;
    const auto* p = reinterpret_cast<const unsigned char*>(utf8);
    while (*p) {
        uint32_t cp = *p++;
        if (cp < 0x80u) {
            AppendCodePoint(out, cp);
        } else if ((cp & 0xE0u) == 0xC0u && (p[0] & 0xC0u) == 0x80u) {
            cp = ((cp & 0x1Fu) << 6) | (p[0] & 0x3Fu);
            ++p;
            AppendCodePoint(out, cp);
        } else if ((cp & 0xF0u) == 0xE0u && (p[0] & 0xC0u) == 0x80u &&
                   (p[1] & 0xC0u) == 0x80u) {
            cp = ((cp & 0x0Fu) << 12) | ((p[0] & 0x3Fu) << 6) | (p[1] & 0x3Fu);
            p += 2;
            AppendCodePoint(out, cp);
        } else if ((cp & 0xF8u) == 0xF0u && (p[0] & 0xC0u) == 0x80u &&
                   (p[1] & 0xC0u) == 0x80u && (p[2] & 0xC0u) == 0x80u) {
            cp = ((cp & 0x07u) << 18) | ((p[0] & 0x3Fu) << 12) | ((p[1] & 0x3Fu) << 6) |
                 (p[2] & 0x3Fu);
            p += 3;
            AppendCodePoint(out, cp);
        } else {
            AppendCodePoint(out, 0xFFFDu);
        }
    }
    return out;
}

NVSDK_NGX_FeatureDiscoveryInfo MakeDiscovery(NVSDK_NGX_Feature feature_id) {
    NVSDK_NGX_FeatureDiscoveryInfo info{};
    info.SDKVersion = NVSDK_NGX_Version_API;
    info.FeatureID = feature_id;
    info.Identifier.IdentifierType = NVSDK_NGX_Application_Identifier_Type_Project_Id;
    info.Identifier.v.ProjectDesc = {ProjectId, NVSDK_NGX_ENGINE_TYPE_CUSTOM, EngineVersion};
    info.ApplicationDataPath = state.data_directory.c_str();
    info.FeatureInfo = &state.common;
    return info;
}

std::string DescribeSupportFailure(NVSDK_NGX_Feature_Support_Result flags, bool frame_gen) {
    if (flags & NVSDK_NGX_FeatureSupportResult_AdapterUnsupported) {
        return frame_gen ? "requires an NVIDIA RTX 40-series or newer GPU"
                         : "requires an NVIDIA GeForce RTX GPU";
    }
    if (flags & NVSDK_NGX_FeatureSupportResult_DriverVersionUnsupported) {
        return "NVIDIA driver update required";
    }
    if (flags & NVSDK_NGX_FeatureSupportResult_OSVersionBelowMinimumSupported) {
        return "OS version unsupported for this NVIDIA DLSS feature";
    }
    if (flags & (NVSDK_NGX_FeatureSupportResult_CheckNotPresent |
                 NVSDK_NGX_FeatureSupportResult_NotImplemented)) {
        return frame_gen ? "DLSS Frame Generation component missing or unsupported"
                         : "DLSS component missing or unsupported";
    }
    char buf[96];
    std::snprintf(buf, sizeof(buf), "unsupported by GPU/driver (code 0x%x)",
                  static_cast<unsigned>(flags));
    return buf;
}

NVSDK_NGX_Resource_VK WrapImage(const Gow3DlssImage& image, bool writable) {
    return NVSDK_NGX_Create_ImageView_Resource_VK(image.view, image.image, image.range,
                                                  image.format, image.width, image.height,
                                                  writable);
}

int32_t Configure(const char* feature_directory_utf8, const char* data_directory_utf8,
                  Gow3DlssLogFn log) {
    state.log = log;
    state.dll_directory = Utf8ToWide(feature_directory_utf8);
    state.data_directory = Utf8ToWide(data_directory_utf8);
    if (state.dll_directory.empty() || state.data_directory.empty()) {
        return 0;
    }
    state.search_paths[0] = state.dll_directory.c_str();
    state.common.PathListInfo = {state.search_paths, 1};
    state.common.LoggingInfo = {NgxLog, NVSDK_NGX_LOGGING_LEVEL_OFF, false};
    state.sr_discovery = MakeDiscovery(NVSDK_NGX_Feature_SuperSampling);
    state.fg_discovery = MakeDiscovery(NVSDK_NGX_Feature_FrameGeneration);
    state.configured = true;
    return 1;
}

int32_t InstanceExtensions(uint32_t* count, const VkExtensionProperties** extensions) {
    VkExtensionProperties* required{};
    if (!state.configured || !count || !extensions ||
        !Check("Instance extension query",
               NVSDK_NGX_VULKAN_GetFeatureInstanceExtensionRequirements(&state.sr_discovery, count,
                                                                       &required))) {
        return 0;
    }
    *extensions = required;
    return 1;
}

int32_t FrameGenInstanceExtensions(uint32_t* count, const VkExtensionProperties** extensions) {
    VkExtensionProperties* required{};
    if (!state.configured || !count || !extensions) {
        return 0;
    }
    const NVSDK_NGX_Result res = NVSDK_NGX_VULKAN_GetFeatureInstanceExtensionRequirements(
        &state.fg_discovery, count, &required);
    if (NVSDK_NGX_FAILED(res)) {
        *count = 0;
        *extensions = nullptr;
        return 0;
    }
    *extensions = required;
    return 1;
}

int32_t DeviceExtensions(VkInstance instance, VkPhysicalDevice physical, uint32_t* count,
                         const VkExtensionProperties** extensions) {
    if (!state.configured || !count || !extensions) {
        return 0;
    }
    NVSDK_NGX_FeatureRequirement support{};
    if (!Check("Feature requirement query",
               NVSDK_NGX_VULKAN_GetFeatureRequirements(instance, physical, &state.sr_discovery,
                                                       &support))) {
        return 0;
    }
    if (support.FeatureSupported != NVSDK_NGX_FeatureSupportResult_Supported) {
        Log(1, "DLSS is not supported on this GPU or driver (code 0x%x)",
            static_cast<unsigned>(support.FeatureSupported));
        return 0;
    }
    VkExtensionProperties* required{};
    if (!Check("Device extension query",
               NVSDK_NGX_VULKAN_GetFeatureDeviceExtensionRequirements(
                   instance, physical, &state.sr_discovery, count, &required))) {
        return 0;
    }
    *extensions = required;
    return 1;
}

int32_t FrameGenDeviceExtensions(VkInstance instance, VkPhysicalDevice physical, uint32_t* count,
                                 const VkExtensionProperties** extensions, char* problem,
                                 size_t problem_bytes) {
    if (!state.configured || !count || !extensions) {
        CopyMessage(problem, problem_bytes, "bridge not configured");
        return 0;
    }
    NVSDK_NGX_FeatureRequirement support{};
    const NVSDK_NGX_Result req_res = NVSDK_NGX_VULKAN_GetFeatureRequirements(
        instance, physical, &state.fg_discovery, &support);
    if (NVSDK_NGX_FAILED(req_res)) {
        CopyMessage(problem, problem_bytes,
                    "requires RTX 40-series or newer GPU (or driver lacks DLSS-G)");
        *count = 0;
        *extensions = nullptr;
        return 0;
    }
    if (support.FeatureSupported != NVSDK_NGX_FeatureSupportResult_Supported) {
        CopyMessage(problem, problem_bytes,
                    DescribeSupportFailure(support.FeatureSupported, true));
        *count = 0;
        *extensions = nullptr;
        return 0;
    }
    VkExtensionProperties* required{};
    const NVSDK_NGX_Result ext_res = NVSDK_NGX_VULKAN_GetFeatureDeviceExtensionRequirements(
        instance, physical, &state.fg_discovery, count, &required);
    if (NVSDK_NGX_FAILED(ext_res)) {
        CopyMessage(problem, problem_bytes, "DLSS-G device extension query failed");
        *count = 0;
        *extensions = nullptr;
        return 0;
    }
    *extensions = required;
    return 1;
}

int32_t Initialize(VkInstance instance, VkPhysicalDevice physical, VkDevice device,
                   PFN_vkGetInstanceProcAddr get_instance_proc,
                   PFN_vkGetDeviceProcAddr get_device_proc) {
    if (!state.configured) {
        return 0;
    }
    if (!Check("NGX initialization",
               NVSDK_NGX_VULKAN_Init_with_ProjectID(
                   ProjectId, NVSDK_NGX_ENGINE_TYPE_CUSTOM, EngineVersion,
                   state.data_directory.c_str(), instance, physical, device, get_instance_proc,
                   get_device_proc, &state.common))) {
        return 0;
    }
    state.instance = instance;
    state.physical = physical;
    state.device = device;
    if (!Check("Capability query", NVSDK_NGX_VULKAN_GetCapabilityParameters(&state.capabilities))) {
        return 0;
    }
    int available = 0;
    int needs_driver = 0;
    NVSDK_NGX_Parameter_GetI(state.capabilities, NVSDK_NGX_Parameter_SuperSampling_Available,
                             &available);
    NVSDK_NGX_Parameter_GetI(state.capabilities,
                             NVSDK_NGX_Parameter_SuperSampling_NeedsUpdatedDriver, &needs_driver);
    if (needs_driver) {
        Log(1, "DLSS wants a newer NVIDIA driver");
    }
    if (!available) {
        Log(1, "DLSS is not available on this device");
        return 0;
    }
    return 1;
}

void ReleaseFeature() {
    if (state.sr_feature) {
        NVSDK_NGX_VULKAN_ReleaseFeature(state.sr_feature);
        state.sr_feature = nullptr;
    }
    if (state.sr_parameters) {
        NVSDK_NGX_VULKAN_DestroyParameters(state.sr_parameters);
        state.sr_parameters = nullptr;
    }
}

int32_t CreateFeature(VkCommandBuffer command, const Gow3DlssFeature* desc) {
    if (!state.device || !desc) {
        return 0;
    }
    ReleaseFeature();
    if (!Check("Parameter allocation", NVSDK_NGX_VULKAN_AllocateParameters(&state.sr_parameters))) {
        return 0;
    }
    for (const char* key : {NVSDK_NGX_Parameter_DLSS_Hint_Render_Preset_DLAA,
                            NVSDK_NGX_Parameter_DLSS_Hint_Render_Preset_Quality,
                            NVSDK_NGX_Parameter_DLSS_Hint_Render_Preset_Balanced,
                            NVSDK_NGX_Parameter_DLSS_Hint_Render_Preset_Performance,
                            NVSDK_NGX_Parameter_DLSS_Hint_Render_Preset_UltraPerformance,
                            NVSDK_NGX_Parameter_DLSS_Hint_Render_Preset_UltraQuality}) {
        NVSDK_NGX_Parameter_SetUI(state.sr_parameters, key, desc->preset);
    }
    constexpr std::array<NVSDK_NGX_PerfQuality_Value, 5> qualities = {
        NVSDK_NGX_PerfQuality_Value_DLAA, NVSDK_NGX_PerfQuality_Value_MaxQuality,
        NVSDK_NGX_PerfQuality_Value_Balanced, NVSDK_NGX_PerfQuality_Value_MaxPerf,
        NVSDK_NGX_PerfQuality_Value_UltraPerformance};
    NVSDK_NGX_DLSS_Create_Params settings{};
    settings.Feature.InWidth = desc->input_width;
    settings.Feature.InHeight = desc->input_height;
    settings.Feature.InTargetWidth = desc->output_width;
    settings.Feature.InTargetHeight = desc->output_height;
    settings.Feature.InPerfQualityValue = qualities[std::clamp(desc->quality, 0, 4)];
    settings.InFeatureCreateFlags =
        NVSDK_NGX_DLSS_Feature_Flags_MVLowRes |
        (desc->depth_inverted ? NVSDK_NGX_DLSS_Feature_Flags_DepthInverted : 0) |
        (desc->hdr ? NVSDK_NGX_DLSS_Feature_Flags_IsHDR | NVSDK_NGX_DLSS_Feature_Flags_AutoExposure
                   : 0);
    const NVSDK_NGX_Result result =
        NGX_VULKAN_CREATE_DLSS_EXT(command, 1, 1, &state.sr_feature, state.sr_parameters, &settings);
    if (!Check("DLSS feature creation", result) || !state.sr_feature) {
        ReleaseFeature();
        return 0;
    }
    return 1;
}

int32_t Evaluate(VkCommandBuffer command, const Gow3DlssEvaluate* frame) {
    if (!state.sr_feature || !state.sr_parameters || !frame) {
        return 0;
    }
    NVSDK_NGX_Resource_VK color = WrapImage(frame->color, false);
    NVSDK_NGX_Resource_VK depth = WrapImage(frame->depth, false);
    NVSDK_NGX_Resource_VK motion = WrapImage(frame->motion, false);
    NVSDK_NGX_Resource_VK output = WrapImage(frame->output, true);
    NVSDK_NGX_VK_DLSS_Eval_Params parameters{};
    parameters.Feature.pInColor = &color;
    parameters.Feature.pInOutput = &output;
    parameters.Feature.InSharpness = frame->sharpness;
    parameters.pInDepth = &depth;
    parameters.pInMotionVectors = &motion;
    parameters.InJitterOffsetX = frame->jitter_x;
    parameters.InJitterOffsetY = frame->jitter_y;
    parameters.InRenderSubrectDimensions = {frame->color.width, frame->color.height};
    parameters.InReset = frame->reset ? 1 : 0;
    parameters.InMVScaleX = parameters.InMVScaleY = 1.0f;
    parameters.InFrameTimeDeltaInMsec = frame->frame_ms;
    return Check("DLSS evaluation", NGX_VULKAN_EVALUATE_DLSS_EXT(command, state.sr_feature,
                                                                 state.sr_parameters, &parameters))
               ? 1
               : 0;
}

int32_t FrameGenAvailable(uint32_t* out_max_multiframe, char* problem, size_t problem_bytes) {
    if (out_max_multiframe) {
        *out_max_multiframe = 0;
    }
    if (!state.device || !state.capabilities) {
        CopyMessage(problem, problem_bytes, "NGX not initialized");
        return 0;
    }
    int available = 0;
    int needs_driver = 0;
    int init_result = 0;
    NVSDK_NGX_Parameter_GetI(state.capabilities, NVSDK_NGX_Parameter_FrameGeneration_Available,
                             &available);
    NVSDK_NGX_Parameter_GetI(state.capabilities,
                             NVSDK_NGX_Parameter_FrameGeneration_NeedsUpdatedDriver,
                             &needs_driver);
    NVSDK_NGX_Parameter_GetI(state.capabilities,
                             NVSDK_NGX_Parameter_FrameGeneration_FeatureInitResult,
                             &init_result);
    if (!available) {
        if (needs_driver) {
            uint32_t major = 0, minor = 0;
            NVSDK_NGX_Parameter_GetUI(state.capabilities,
                                      NVSDK_NGX_Parameter_FrameGeneration_MinDriverVersionMajor,
                                      &major);
            NVSDK_NGX_Parameter_GetUI(state.capabilities,
                                      NVSDK_NGX_Parameter_FrameGeneration_MinDriverVersionMinor,
                                      &minor);
            char msg[128];
            std::snprintf(msg, sizeof(msg),
                          "update NVIDIA driver (minimum %u.%u required for DLSS Frame Generation)",
                          major, minor);
            CopyMessage(problem, problem_bytes, msg);
        } else {
            char msg[128];
            std::snprintf(msg, sizeof(msg),
                          "requires RTX 40-series or newer GPU (init 0x%x)",
                          static_cast<unsigned>(init_result));
            CopyMessage(problem, problem_bytes, msg);
        }
        return 0;
    }
    uint32_t max_mf = 1;
    NVSDK_NGX_Parameter_GetUI(state.capabilities, NVSDK_NGX_DLSSG_Parameter_MultiFrameCountMax,
                              &max_mf);
    if (out_max_multiframe) {
        *out_max_multiframe = std::max(max_mf, 1u);
    }
    return 1;
}

void ReleaseFrameGen() {
    if (state.fg_feature) {
        NVSDK_NGX_VULKAN_ReleaseFeature(state.fg_feature);
        state.fg_feature = nullptr;
    }
    if (state.fg_parameters) {
        NVSDK_NGX_VULKAN_DestroyParameters(state.fg_parameters);
        state.fg_parameters = nullptr;
    }
}

int32_t CreateFrameGen(VkCommandBuffer command, const Gow3DlssFgFeature* desc) {
    if (!state.device || !desc || !desc->display_width || !desc->display_height ||
        !desc->render_width || !desc->render_height) {
        return 0;
    }
    ReleaseFrameGen();
    if (!Check("DLSS-G parameter allocation",
               NVSDK_NGX_VULKAN_AllocateParameters(&state.fg_parameters))) {
        return 0;
    }
    NVSDK_NGX_DLSSG_Create_Params create_params{};
    create_params.Width = desc->display_width;
    create_params.Height = desc->display_height;
    create_params.NativeBackbufferFormat = static_cast<unsigned int>(desc->backbuffer_format);
    create_params.RenderWidth = desc->render_width;
    create_params.RenderHeight = desc->render_height;
    create_params.DynamicResolutionScaling = false;

    // Explicit opt-out of separate UI alpha recomposition when HUDless + final backbuffer are supplied.
    NVSDK_NGX_Parameter_SetUI(state.fg_parameters,
                              NVSDK_NGX_DLSSG_Parameter_UserInterfaceRecompositionEnabled, 0u);

    const NVSDK_NGX_Result result = NGX_VK_CREATE_DLSSG(
        command, 1u, 1u, &state.fg_feature, state.fg_parameters, &create_params);
    if (!Check("DLSS-G feature creation", result) || !state.fg_feature) {
        ReleaseFrameGen();
        return 0;
    }
    return 1;
}

int32_t EvaluateFrameGen(VkCommandBuffer command, const Gow3DlssFgEvaluate* eval) {
    if (!state.fg_feature || !state.fg_parameters || !eval || !eval->backbuffer.image ||
        !eval->depth.image || !eval->motion.image || !eval->output.image) {
        return 0;
    }

    NVSDK_NGX_Resource_VK backbuffer = WrapImage(eval->backbuffer, false);
    NVSDK_NGX_Resource_VK depth = WrapImage(eval->depth, false);
    NVSDK_NGX_Resource_VK motion = WrapImage(eval->motion, false);
    NVSDK_NGX_Resource_VK output = WrapImage(eval->output, true);
    NVSDK_NGX_Resource_VK hudless{};

    NVSDK_NGX_VK_DLSSG_Eval_Params params{};
    params.pBackbuffer = &backbuffer;
    params.pDepth = &depth;
    params.pMVecs = &motion;
    if (eval->hudless.image && eval->hudless.view) {
        hudless = WrapImage(eval->hudless, false);
        params.pHudless = &hudless;
    }
    params.pOutputInterpFrame = &output;

    NVSDK_NGX_DLSSG_Opt_Eval_Params opt{};
    opt.multiFrameCount = eval->multi_frame_count ? eval->multi_frame_count : 1u;
    opt.multiFrameIndex = eval->multi_frame_index ? eval->multi_frame_index : 1u;
    std::memcpy(opt.cameraViewToClip, eval->camera_view_to_clip, sizeof(opt.cameraViewToClip));
    std::memcpy(opt.clipToCameraView, eval->clip_to_camera_view, sizeof(opt.clipToCameraView));
    std::memcpy(opt.clipToPrevClip, eval->clip_to_prev_clip, sizeof(opt.clipToPrevClip));
    std::memcpy(opt.prevClipToClip, eval->prev_clip_to_clip, sizeof(opt.prevClipToClip));
    // Identity lens clip matrix (no lens distortion map) and non-zero invalid MV sentinel so valid (0, 0) static pixels are kept.
    opt.clipToLensClip[0][0] = 1.0f;
    opt.clipToLensClip[1][1] = 1.0f;
    opt.clipToLensClip[2][2] = 1.0f;
    opt.clipToLensClip[3][3] = 1.0f;

    opt.jitterOffset[0] = eval->jitter_x;
    opt.jitterOffset[1] = eval->jitter_y;
    opt.mvecScale[0] = eval->mvec_scale_x != 0.0f ? eval->mvec_scale_x : 1.0f;
    opt.mvecScale[1] = eval->mvec_scale_y != 0.0f ? eval->mvec_scale_y : 1.0f;
    std::memcpy(opt.cameraPos, eval->camera_pos, sizeof(opt.cameraPos));
    std::memcpy(opt.cameraUp, eval->camera_up, sizeof(opt.cameraUp));
    std::memcpy(opt.cameraRight, eval->camera_right, sizeof(opt.cameraRight));
    std::memcpy(opt.cameraFwd, eval->camera_forward, sizeof(opt.cameraFwd));
    opt.cameraNear = eval->camera_near;
    opt.cameraFar = eval->camera_far;
    opt.cameraFOV = eval->camera_fov_y;
    opt.cameraAspectRatio = eval->camera_aspect;
    opt.colorBuffersHDR = eval->hdr != 0;
    opt.depthInverted = eval->depth_inverted != 0;
    opt.cameraMotionIncluded = true;
    opt.reset = eval->reset != 0;
    opt.notRenderingGameFrames = false;
    opt.orthoProjection = false;
    opt.motionVectorsInvalidValue = 3.4028234e+38f;
    opt.motionVectorsDilated = false;
    opt.menuDetectionEnabled = true;

    NVSDK_NGX_Parameter_SetULL(state.fg_parameters, NVSDK_NGX_DLSSG_Parameter_BackbufferFrameID,
                               eval->frame_id);
    NVSDK_NGX_Parameter_SetUI(state.fg_parameters, NVSDK_NGX_DLSSG_Parameter_MvecJittered, 0u);

    const NVSDK_NGX_Result res =
        NGX_VK_EVALUATE_DLSSG(command, state.fg_feature, state.fg_parameters, &params, &opt);
    return Check("DLSS-G evaluation", res) ? 1 : 0;
}

void Shutdown() {
    ReleaseFrameGen();
    ReleaseFeature();
    if (state.capabilities) {
        NVSDK_NGX_VULKAN_DestroyParameters(state.capabilities);
        state.capabilities = nullptr;
    }
    if (state.device) {
        NVSDK_NGX_VULKAN_Shutdown1(state.device);
        state.device = VK_NULL_HANDLE;
    }
    state.instance = VK_NULL_HANDLE;
    state.physical = VK_NULL_HANDLE;
}

const Gow3DlssApi Api{
    GOW3_DLSS_BRIDGE_ABI,
    Configure,
    InstanceExtensions,
    DeviceExtensions,
    Initialize,
    CreateFeature,
    Evaluate,
    ReleaseFeature,
    Shutdown,
    FrameGenInstanceExtensions,
    FrameGenDeviceExtensions,
    FrameGenAvailable,
    CreateFrameGen,
    EvaluateFrameGen,
    ReleaseFrameGen,
};

} // namespace

extern "C" GOW3_DLSS_EXPORT const Gow3DlssApi* Gow3DlssGetApi(void) {
    return &Api;
}
