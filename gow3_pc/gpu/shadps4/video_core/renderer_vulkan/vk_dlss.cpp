// SPDX-FileCopyrightText: Copyright 2026 IFreemz, gow3 contributors
// SPDX-License-Identifier: GPL-2.0-or-later

#include <algorithm>
#include <array>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "common/types.h"
#include "video_core/renderer_vulkan/vk_dlss.h"
#ifdef _WIN32
#include <windows.h>
#else
#include <dlfcn.h>
#include <unistd.h>
#endif
#include "../../../dlss_bridge/gow3_dlss_bridge.h"

namespace Vulkan {
namespace {

#ifdef _WIN32
using LibHandle = HMODULE;
constexpr const char* BridgeFileName = "gow3_dlss.dll";
constexpr std::array<const char*, 1> SrLibNames = {"nvngx_dlss.dll"};
constexpr std::array<const char*, 1> FgLibNames = {"nvngx_dlssg.dll"};
#else
using LibHandle = void*;
constexpr const char* BridgeFileName = "libgow3_dlss.so";
constexpr std::array<const char*, 2> SrLibNames = {"libnvidia-ngx-dlss.so.310.9.16",
                                                   "libnvidia-ngx-dlss.so"};
constexpr std::array<const char*, 2> FgLibNames = {"libnvidia-ngx-dlssg.so.310.9.16",
                                                   "libnvidia-ngx-dlssg.so"};
#endif

std::string PathToUtf8(const std::filesystem::path& path) {
    const auto u8 = path.u8string();
    return std::string(reinterpret_cast<const char*>(u8.data()), u8.size());
}

bool HasAnyFile(const std::filesystem::path& dir, const char* const* names, size_t count) {
    std::error_code ec;
    for (size_t i = 0; i < count; ++i) {
        if (std::filesystem::is_regular_file(dir / names[i], ec)) {
            return true;
        }
    }
    return false;
}

std::vector<std::filesystem::path> CandidateDirectories() {
    std::vector<std::filesystem::path> dirs;
    const auto push_unique = [&](const std::filesystem::path& dir) {
        if (dir.empty()) {
            return;
        }
        std::error_code ec;
        const auto norm = std::filesystem::weakly_canonical(dir, ec);
        const auto& chosen = ec ? dir : norm;
        if (std::ranges::find(dirs, chosen) == dirs.end()) {
            dirs.push_back(chosen);
        }
    };
#ifdef _WIN32
    wchar_t path[MAX_PATH];
    HMODULE self = nullptr;
    if (GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                               GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                           reinterpret_cast<LPCWSTR>(&CandidateDirectories), &self) &&
        GetModuleFileNameW(self, path, MAX_PATH)) {
        const auto dir = std::filesystem::path{path}.parent_path();
        push_unique(dir);
        push_unique(dir.parent_path());
    }
    if (const DWORD n = GetModuleFileNameW(nullptr, path, MAX_PATH); n > 0 && n < MAX_PATH) {
        push_unique(std::filesystem::path{path}.parent_path());
    }
#else
    Dl_info info{};
    if (dladdr(reinterpret_cast<const void*>(&CandidateDirectories), &info) && info.dli_fname) {
        const auto dir = std::filesystem::path{info.dli_fname}.parent_path();
        push_unique(dir);
        push_unique(dir.parent_path());
        push_unique(dir.parent_path() / "lib");
    }
    char exe_buf[4096];
    const ssize_t exe_len = ::readlink("/proc/self/exe", exe_buf, sizeof(exe_buf) - 1);
    if (exe_len > 0) {
        exe_buf[exe_len] = '\0';
        const auto dir = std::filesystem::path{exe_buf}.parent_path();
        push_unique(dir);
        push_unique(dir / "gpu");
        push_unique(dir / "lib");
    }
#endif
    return dirs;
}

LibHandle OpenDynamicLibrary(const std::filesystem::path& path) {
#ifdef _WIN32
    return LoadLibraryW(path.c_str());
#else
    return dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL);
#endif
}

void CloseDynamicLibrary(LibHandle handle) {
    if (!handle) {
        return;
    }
#ifdef _WIN32
    FreeLibrary(handle);
#else
    dlclose(handle);
#endif
}

template <typename Fn>
Fn LookupSymbol(LibHandle handle, const char* name) {
    if (!handle) {
        return nullptr;
    }
#ifdef _WIN32
    return reinterpret_cast<Fn>(GetProcAddress(handle, name));
#else
    return reinterpret_cast<Fn>(dlsym(handle, name));
#endif
}

void BridgeLog(int warning, const char* message) {
    if (message && *message) {
        std::printf("DLSS%s: %s\n", warning ? " warning" : "", message);
    }
}

bool CollectExtensions(const VkExtensionProperties* required, u32 count,
                       const std::vector<vk::ExtensionProperties>& available,
                       std::vector<std::string>& storage, std::vector<const char*>& enabled) {
    storage.clear();
    for (u32 i = 0; i < count; ++i) {
        const auto& request = required[i];
        const auto match = std::ranges::find_if(available, [&](const auto& extension) {
            return std::strcmp(extension.extensionName.data(), request.extensionName) == 0 &&
                   extension.specVersion >= request.specVersion;
        });
        if (match == available.end()) {
            std::printf("DLSS: missing Vulkan extension %s\n", request.extensionName);
            return false;
        }
        storage.emplace_back(request.extensionName);
    }
    for (const auto& name : storage) {
        if (std::ranges::none_of(enabled, [&](const char* current) { return name == current; })) {
            enabled.push_back(name.c_str());
        }
    }
    return true;
}

Gow3DlssImage ToBridgeImage(const Dlss::Resource& r) {
    const vk::ImageSubresourceRange range{r.aspect, 0, 1, 0, 1};
    return Gow3DlssImage{
        r.image,
        r.view,
        static_cast<VkImageSubresourceRange>(range),
        static_cast<VkFormat>(r.format),
        r.width,
        r.height,
    };
}

} // namespace

struct Dlss::Impl {
    LibHandle module{};
    const Gow3DlssApi* api{};
    std::vector<std::string> instance_extensions, device_extensions;
    std::vector<std::string> fg_instance_extensions, fg_device_extensions;
    std::optional<FeatureDesc> feature;
    std::optional<FgFeatureDesc> fg_feature;
    std::string problem;
    std::string fg_problem;
    bool bridge_files_present{false}, eligible{true}, instance_ready{}, device_ready{},
        initialized{}, available{};
    bool fg_file_present{false}, fg_instance_ready{true}, fg_device_ready{}, fg_available{};
    u32 fg_max_multiframe{0};

    void Disable(std::string_view reason) {
        if (eligible || problem.empty()) {
            std::printf("DLSS: %.*s\n", int(reason.size()), reason.data());
            problem = reason;
        }
        if (fg_problem.empty()) {
            fg_problem = problem;
        }
        eligible = false;
        available = false;
        fg_available = false;
    }

    void DisableFrameGen(std::string_view reason) {
        if (!reason.empty() && fg_problem != reason) {
            std::printf("DLSS-G: %.*s\n", int(reason.size()), reason.data());
            fg_problem = reason;
        }
        fg_device_ready = false;
        fg_available = false;
    }
};

Dlss::Dlss() : impl{std::make_unique<Impl>()} {
    std::filesystem::path bridge_path;
    std::filesystem::path feature_dir;

    if (const char* override_bridge = std::getenv("GOW3_DLSS_BRIDGE_PATH");
        override_bridge && override_bridge[0]) {
        bridge_path = override_bridge;
        feature_dir = bridge_path.parent_path();
        impl->bridge_files_present = true;
        impl->fg_file_present = true;
    } else {
        for (const auto& dir : CandidateDirectories()) {
            std::error_code ec;
            const auto candidate = dir / BridgeFileName;
            if (std::filesystem::is_regular_file(candidate, ec)) {
                bridge_path = candidate;
                feature_dir = dir;
                break;
            }
        }
        if (bridge_path.empty()) {
            impl->Disable("not installed (DLSS files missing)");
            return;
        }
        impl->bridge_files_present = true;
        if (!HasAnyFile(feature_dir, SrLibNames.data(), SrLibNames.size())) {
#ifdef _WIN32
            impl->Disable("not installed (nvngx_dlss.dll missing)");
#else
            impl->Disable("not installed (libnvidia-ngx-dlss.so missing)");
#endif
            return;
        }
        impl->fg_file_present = HasAnyFile(feature_dir, FgLibNames.data(), FgLibNames.size());
        if (!impl->fg_file_present) {
#ifdef _WIN32
            impl->fg_problem = "nvngx_dlssg.dll missing (DLSS-G files not installed)";
#else
            impl->fg_problem = "libnvidia-ngx-dlssg.so missing (DLSS-G files not installed)";
#endif
        }
#ifndef _WIN32
        // On Linux without an NVIDIA driver, libnvidia-ngx.so.1 is absent: avoid probing NGX core.
        if (LibHandle ngx = dlopen("libnvidia-ngx.so.1", RTLD_LAZY | RTLD_LOCAL)) {
            dlclose(ngx);
        } else {
            impl->Disable("NVIDIA NGX driver runtime unavailable (requires RTX GPU and driver)");
            return;
        }
#endif
    }

    impl->module = OpenDynamicLibrary(bridge_path);
    if (!impl->module) {
        impl->Disable("DLSS bridge library failed to load");
        return;
    }
    const auto get_api = LookupSymbol<Gow3DlssGetApiFn>(impl->module, "Gow3DlssGetApi");
    impl->api = get_api ? get_api() : nullptr;
    if (!impl->api || impl->api->abi != GOW3_DLSS_BRIDGE_ABI) {
        impl->Disable("DLSS bridge is missing or from another ABI version");
        return;
    }

    std::filesystem::path data = feature_dir / "dlss";
    if (const char* user = std::getenv("GOW3_GPU_USER_DIR"); user && user[0]) {
        data = std::filesystem::path{user} / "dlss";
    }
    std::error_code error;
    std::filesystem::create_directories(data, error);
    const std::string feature_utf8 = PathToUtf8(feature_dir);
    const std::string data_utf8 = PathToUtf8(data);
    if (!impl->api->Configure(feature_utf8.c_str(), data_utf8.c_str(), BridgeLog)) {
        impl->Disable("bridge configuration failed");
    }
}

Dlss::~Dlss() {
    Shutdown();
    CloseDynamicLibrary(impl->module);
    impl->module = nullptr;
}

Dlss* Dlss::Get() {
    static Dlss instance;
    return (instance.impl->api || instance.impl->bridge_files_present) ? &instance : nullptr;
}

void Dlss::AppendInstanceExtensions(std::vector<const char*>& enabled) {
    if (!impl->eligible || !impl->api) {
        return;
    }
    u32 count{};
    const VkExtensionProperties* required{};
    if (!impl->api->InstanceExtensions(&count, &required)) {
        return impl->Disable("instance extension query failed");
    }
    const auto [result, extensions] = vk::enumerateInstanceExtensionProperties();
    if (result != vk::Result::eSuccess ||
        !CollectExtensions(required, count, extensions, impl->instance_extensions, enabled)) {
        return impl->Disable("required Vulkan instance extensions are missing");
    }
    impl->instance_ready = true;

    // Optional DLSS-G instance extensions: keep SR intact if FG extension query fails.
    if (impl->fg_file_present && impl->api->FrameGenInstanceExtensions) {
        u32 fg_count{};
        const VkExtensionProperties* fg_required{};
        if (impl->api->FrameGenInstanceExtensions(&fg_count, &fg_required) && fg_count > 0) {
            if (!CollectExtensions(fg_required, fg_count, extensions,
                                   impl->fg_instance_extensions, enabled)) {
                impl->fg_instance_ready = false;
                impl->DisableFrameGen("required DLSS-G Vulkan instance extensions missing");
            }
        }
    }
}

void Dlss::AppendDeviceExtensions(vk::Instance instance, vk::PhysicalDevice physical,
                                  std::vector<const char*>& enabled) {
    if (!impl->eligible || !impl->api || !impl->instance_ready) {
        return;
    }
    const auto properties = physical.getProperties();
    if (properties.vendorID != 0x10de) {
        return impl->Disable("not an NVIDIA GPU");
    }
    u32 count{};
    const VkExtensionProperties* required{};
    if (!impl->api->DeviceExtensions(instance, physical, &count, &required)) {
        return impl->Disable("this GPU or driver does not support DLSS (GeForce RTX needed)");
    }
    const auto [result, extensions] = physical.enumerateDeviceExtensionProperties();
    if (result != vk::Result::eSuccess ||
        !CollectExtensions(required, count, extensions, impl->device_extensions, enabled)) {
        return impl->Disable("required Vulkan device extensions are missing");
    }
    impl->device_ready = true;

    if (impl->fg_file_present && impl->fg_instance_ready && impl->api->FrameGenDeviceExtensions) {
        u32 fg_count{};
        const VkExtensionProperties* fg_required{};
        char problem_buf[256]{};
        if (!impl->api->FrameGenDeviceExtensions(instance, physical, &fg_count, &fg_required,
                                                 problem_buf, sizeof(problem_buf))) {
            impl->DisableFrameGen(problem_buf[0] ? problem_buf : "DLSS-G unsupported on GPU");
        } else if (!CollectExtensions(fg_required, fg_count, extensions,
                                      impl->fg_device_extensions, enabled)) {
            impl->DisableFrameGen("required DLSS-G Vulkan device extensions missing");
        } else {
            impl->fg_device_ready = true;
        }
    }
}

void Dlss::Initialize(vk::Instance instance, vk::PhysicalDevice physical, VkDevice device) {
    if (!impl->eligible || !impl->api || !impl->device_ready || impl->initialized) {
        return;
    }
    impl->initialized = true;
    if (!impl->api->Initialize(instance, physical, device,
                               VULKAN_HPP_DEFAULT_DISPATCHER.vkGetInstanceProcAddr,
                               VULKAN_HPP_DEFAULT_DISPATCHER.vkGetDeviceProcAddr)) {
        return impl->Disable("NVIDIA NGX initialization failed (update the GPU driver)");
    }
    impl->available = true;
    std::printf("DLSS: Super Resolution ready\n");

    if (impl->fg_file_present && impl->fg_device_ready && impl->api->FrameGenAvailable) {
        u32 max_mf = 0;
        char problem_buf[256]{};
        if (impl->api->FrameGenAvailable(&max_mf, problem_buf, sizeof(problem_buf))) {
            impl->fg_available = true;
            impl->fg_max_multiframe = max_mf;
            impl->fg_problem.clear();
            std::printf("DLSS-G: Frame Generation ready (max %ux)\n", max_mf + 1u);
        } else {
            impl->DisableFrameGen(problem_buf[0] ? problem_buf : "DLSS-G unavailable");
        }
    }
}

bool Dlss::Available() const {
    return impl->available;
}

std::string Dlss::Problem() const {
    return impl->problem;
}

bool Dlss::FrameGenAvailable() const {
    return impl->available && impl->fg_available;
}

std::string Dlss::FrameGenProblem() const {
    return impl->fg_problem;
}

u32 Dlss::FrameGenMaxMultiframe() const {
    return impl->fg_max_multiframe;
}

bool Dlss::HasFeature(const FeatureDesc& desc) const {
    return impl->feature && *impl->feature == desc;
}

bool Dlss::CreateFeature(vk::CommandBuffer command, const FeatureDesc& desc) {
    if (!impl->available) {
        return false;
    }
    impl->feature.reset();
    const Gow3DlssFeature feature{desc.input_width,  desc.input_height, desc.output_width,
                                  desc.output_height, desc.quality,      0,
                                  0,                  desc.hdr ? 1u : 0u};
    if (!impl->api->CreateFeature(command, &feature)) {
        return false;
    }
    impl->feature = desc;
    return true;
}

bool Dlss::Evaluate(vk::CommandBuffer command, const Frame& frame) {
    if (!impl->available || !impl->feature) {
        return false;
    }
    const Gow3DlssEvaluate parameters{
        ToBridgeImage(frame.color),  ToBridgeImage(frame.depth), ToBridgeImage(frame.motion),
        ToBridgeImage(frame.output), frame.jitter_x,             frame.jitter_y,
        frame.reset ? 1u : 0u,       frame.frame_ms,             frame.sharpness};
    return impl->api->Evaluate(command, &parameters) != 0;
}

void Dlss::ReleaseFeature() {
    impl->feature.reset();
    if (impl->api) {
        impl->api->ReleaseFeature();
    }
}

bool Dlss::HasFrameGenFeature(const FgFeatureDesc& desc) const {
    return impl->fg_feature && *impl->fg_feature == desc;
}

bool Dlss::CreateFrameGenFeature(vk::CommandBuffer command, const FgFeatureDesc& desc) {
    if (!FrameGenAvailable() || !impl->api->CreateFrameGen) {
        return false;
    }
    impl->fg_feature.reset();
    const Gow3DlssFgFeature fg_desc{desc.display_width,
                                    desc.display_height,
                                    desc.render_width,
                                    desc.render_height,
                                    static_cast<VkFormat>(desc.backbuffer_format),
                                    desc.depth_inverted ? 1u : 0u,
                                    desc.hdr ? 1u : 0u};
    if (!impl->api->CreateFrameGen(command, &fg_desc)) {
        return false;
    }
    impl->fg_feature = desc;
    return true;
}

bool Dlss::EvaluateFrameGen(vk::CommandBuffer command, const FgFrame& frame) {
    if (!FrameGenAvailable() || !impl->fg_feature || !impl->api->EvaluateFrameGen) {
        return false;
    }
    Gow3DlssFgEvaluate eval{};
    eval.backbuffer = ToBridgeImage(frame.backbuffer);
    if (frame.hudless.image && frame.hudless.view) {
        eval.hudless = ToBridgeImage(frame.hudless);
    }
    eval.depth = ToBridgeImage(frame.depth);
    eval.motion = ToBridgeImage(frame.motion);
    eval.output = ToBridgeImage(frame.output);
    eval.jitter_x = frame.jitter[0];
    eval.jitter_y = frame.jitter[1];
    eval.mvec_scale_x = frame.mvec_scale[0];
    eval.mvec_scale_y = frame.mvec_scale[1];
    eval.camera_near = frame.camera_near;
    eval.camera_far = frame.camera_far;
    eval.camera_fov_y = frame.camera_fov_y;
    eval.camera_aspect = frame.camera_aspect;
    std::memcpy(eval.camera_pos, frame.camera_pos.data(), sizeof(eval.camera_pos));
    std::memcpy(eval.camera_up, frame.camera_up.data(), sizeof(eval.camera_up));
    std::memcpy(eval.camera_right, frame.camera_right.data(), sizeof(eval.camera_right));
    std::memcpy(eval.camera_forward, frame.camera_forward.data(), sizeof(eval.camera_forward));
    std::memcpy(eval.camera_view_to_clip, frame.camera_view_to_clip.data(),
                sizeof(eval.camera_view_to_clip));
    std::memcpy(eval.clip_to_camera_view, frame.clip_to_camera_view.data(),
                sizeof(eval.clip_to_camera_view));
    std::memcpy(eval.clip_to_prev_clip, frame.clip_to_prev_clip.data(),
                sizeof(eval.clip_to_prev_clip));
    std::memcpy(eval.prev_clip_to_clip, frame.prev_clip_to_clip.data(),
                sizeof(eval.prev_clip_to_clip));
    eval.frame_id = frame.frame_id;
    eval.depth_inverted = frame.depth_inverted ? 1u : 0u;
    eval.hdr = frame.hdr ? 1u : 0u;
    eval.reset = frame.reset ? 1u : 0u;
    eval.multi_frame_count = frame.multi_frame_count ? frame.multi_frame_count : 1u;
    eval.multi_frame_index = frame.multi_frame_index ? frame.multi_frame_index : 1u;
    return impl->api->EvaluateFrameGen(command, &eval) != 0;
}

void Dlss::ReleaseFrameGenFeature() {
    impl->fg_feature.reset();
    if (impl->api && impl->api->ReleaseFrameGen) {
        impl->api->ReleaseFrameGen();
    }
}

void Dlss::Shutdown() {
    if (!impl) {
        return;
    }
    impl->available = false;
    impl->fg_available = false;
    impl->feature.reset();
    impl->fg_feature.reset();
    if (impl->api && impl->initialized) {
        impl->api->Shutdown();
        impl->initialized = false;
    }
}

int Dlss::QualityForScale(float scale) noexcept {
    if (scale <= 1.05f) {
        return 0;
    }
    if (scale <= 1.6f) {
        return 1;
    }
    if (scale <= 1.85f) {
        return 2;
    }
    if (scale <= 2.5f) {
        return 3;
    }
    return 4;
}

} // namespace Vulkan
