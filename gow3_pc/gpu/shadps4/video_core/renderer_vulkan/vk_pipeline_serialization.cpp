// SPDX-FileCopyrightText: Copyright 2025-2026 shadPS4 Emulator Project
// SPDX-License-Identifier: GPL-2.0-or-later

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdlib>
#include <deque>
#include <mutex>
#include <shared_mutex>
#include <thread>
#include <unordered_map>
#include <unordered_set>
#include <fstream>
#include <map>
#ifdef _WIN32
#include <windows.h>
#endif
#include <bit>
#include <array>
#include "common/elf_info.h"
#include "common/hash.h"
#include "common/path_util.h"
#include "common/serdes.h"
#include "common/scope_exit.h"
#include "shader_recompiler/backend/bindings.h"
#include "shader_recompiler/backend/spirv/emit_spirv.h"
#include "shader_recompiler/recompiler.h"
#include "video_core/blob_pack.h"
#include "video_core/host_shaders/fs_tri_vert.h"
#include "video_core/renderer_vulkan/vk_pipeline_serialization.h"
#include "common/thread.h"
#include "gow3_overlay.h"
#include "shader_recompiler/ir/passes/ir_passes.h"
#include "core/emulator_settings.h"
#include "shader_recompiler/frontend/decode.h"
#include "shader_recompiler/frontend/fetch_shader.h"
#include "shader_recompiler/info.h"
#include "shader_recompiler/render_size_literals.h"
#include "video_core/cache_storage.h"
#include "video_core/renderer_vulkan/vk_instance.h"
#include "video_core/renderer_vulkan/vk_pipeline_cache.h"
#include "video_core/renderer_vulkan/vk_shader_util.h"
#include "video_core/renderer_vulkan/vk_volumetric_light.h"
#include "video_core/renderer_vulkan/vk_warmup_inbox.h"

extern thread_local bool gow3_assert_throws;

namespace Serialization {
/* You should increment versions below once corresponding serialization scheme is changed. */
static constexpr u32 ShaderBinaryVersion = 11u; // MUBUF ADDR64 loads (gow3)
static constexpr u32 ShaderMetaVersion = 13u; // gow3: the hash of the binary it was written with
/// gow3 21 Oct 2026: metas of earlier builds (no binary hash) still load when their binary was
/// written together with them (DataBase::WrittenTogether).
static constexpr u32 LegacyShaderMetaVersion = 12u; // BufferResource::access_extent
static constexpr u32 PipelineKeyVersion = 5u; // gow3: Info layout (ImageResource::needs_native)
/// gow3 10 Nov 2026: starts the trailing WorkgroupSplit record of a compute shader's meta
/// ("WGSP"); older metas end without it (or with zero padding).
static constexpr u32 WorkgroupSplitMagic = 0x50534757u;
/// gow3 10 Nov 2026: starts the record of the direct memory access setting a shader was translated
/// under ("GDMA"), in every stage's meta.
static constexpr u32 DirectMemoryMagic = 0x414d4447u;
/// gow3 10 Nov 2026: starts the record of whether a compute shader's LDS accesses were
/// bounds-checked (SharedMemoryBoundsPass), "GLDB".
static constexpr u32 LdsBoundsMagic = 0x42444c47u;
/// gow3 12 Nov 2026: starts the record of the render size whose literals the game wrote into a
/// shader's code ("GRS2", a u32: width | height << 16, 0 for none; render_size_literals.h), for
/// a shader translated with the materials' ambient shadow grid read from the texture
/// (quarter_grid_pass.cpp). Metas with the first version of the record ("GRSZ") count as having
/// none.
static constexpr u32 RenderSizeMagic = 0x32535247u;
/// gow3 14 Nov 2026 (#55): starts the record of whether a compute shader was translated with
/// workgroup barriers made uniform (UniformBarrierPass, GOW3_UNIFORM_BARRIERS), "GUB3". Its
/// presence also marks a compute shader translated with its full VGPR count and with waterfall
/// loops over a relative register index served per lane (Translator::WaterfallLaneValue).
static constexpr u32 UniformBarriersMagic = 0x33425547u;
/// gow3 28 Nov 2026: starts the record of whether a fragment shader that reads a cube map was
/// translated with the cube gradients (Shader::Optimization::CubeGradientsOn), "GCG1". Such
/// shaders cached without the record compile again once; the others load as before.
static constexpr u32 CubeGradientsMagic = 0x31474347u;

/// The record's value: 0 off, else the version of the cube sampling (2: gradients and the
/// coordinates kept off the face borders; 3: cube views where Shader::SampledAsCube, else 2).
static u8 CubeGradientsRecord() {
    return Shader::CubeViewsOn() ? 3 : Shader::Optimization::CubeGradientsOn() ? 2 : 0;
}

static bool ReadsCubeMap(const Shader::Info& info, const Shader::StageSpecialization& spec) {
    return info.sw_stage == Shader::SwStage::Fragment &&
           std::ranges::any_of(spec.images, [](const auto& image) { return image.is_cube; });
}

/// gow3: the cache name of a shader's SPIR-V. Shaders that gained multi-wave LDS barriers get a
/// new name, so binaries cached before the fix are not found and only those shaders recompile.
static std::string ShaderBinaryName(u64 pgm_hash, size_t perm_idx) {
    // gow3 11 Nov 2026: and shaders compiled with lanes (lane_coarsening.cpp), "_lanes2".
    const u32 lanes = Shader::Optimization::LaneCoarsening(pgm_hash);
    // gow3 12 Nov 2026: and The Last of Us' quarter-size depth written at the ambient shadows'
    // pixels (quarter_depth_pass.cpp), "_qd2".
    // gow3 23 Nov 2026: and the flat buffer as a uniform block (Shader::FlatbufUniform), "_fu".
    // gow3 24 Nov 2026: and the ambient occlusion's center reads on a texel's center
    // (ao_center_texel_pass.cpp, #58), "_aoc".
    return fmt::format("{:#018x}_{}{}{}{}{}{}", pgm_hash, perm_idx,
                       Shader::Optimization::MultiwaveLdsBarriers(pgm_hash) ? "_lds4" : "",
                       lanes > 1 ? fmt::format("_lanes{}", lanes) : std::string{},
                       Shader::Optimization::QuarterDepthPointSample(pgm_hash) ? "_qd2" : "",
                       Shader::Optimization::AoCenterTexel(pgm_hash) ? "_aoc" : "",
                       Shader::FlatbufUniform() ? "_fu" : "");
}
} // namespace Serialization

namespace Vulkan {

namespace PipelineBinaryCache {
bool ValidKey(const Key& key) {
    return !key.empty() && key.size() <= VK_MAX_PIPELINE_BINARY_KEY_SIZE_KHR;
}

// gow3 25 Oct 2026: the shared store, <directory>/shared/<driver key>_<XXH3>.blob, the raw
// binary. Binaries read or written this session stay in memory (one 2 MiB binary for The Last of
// Us), up to a budget.
namespace {
std::mutex g_shared_mutex;
std::unordered_map<std::filesystem::path::string_type, std::shared_ptr<const std::vector<u8>>>
    g_shared_kept;
size_t g_shared_kept_bytes = 0;
constexpr size_t SharedKeptBudget = 256 * 1024 * 1024;
std::atomic<u64> g_shared_stored{0}, g_shared_read{0}, g_shared_damaged{0};

std::filesystem::path SharedPath(const std::filesystem::path& directory, const Key& key, u64 hash) {
    std::string name;
    for (const auto byte : key) {
        name += fmt::format("{:02x}", byte);
    }
    return directory / "shared" / fmt::format("{}_{:016x}.blob", name, hash);
}

std::shared_ptr<const std::vector<u8>> KeepShared(const std::filesystem::path& path,
                                                  std::shared_ptr<const std::vector<u8>> data) {
    std::scoped_lock lock{g_shared_mutex};
    const auto [it, inserted] = g_shared_kept.try_emplace(path.native());
    if (!inserted) {
        return it->second; // another thread read it first
    }
    if (g_shared_kept_bytes + data->size() > SharedKeptBudget) {
        g_shared_kept.erase(it);
        return data;
    }
    g_shared_kept_bytes += data->size();
    it->second = data;
    return data;
}

std::shared_ptr<const std::vector<u8>> LoadShared(const std::filesystem::path& directory,
                                                  const Key& key, u32 size, u64 hash) {
    const auto path = SharedPath(directory, key, hash);
    {
        std::scoped_lock lock{g_shared_mutex};
        if (const auto it = g_shared_kept.find(path.native()); it != g_shared_kept.end()) {
            return it->second->size() == size ? it->second : nullptr;
        }
    }
    std::ifstream stream(path, std::ios::binary | std::ios::ate);
    if (!stream) {
        return nullptr;
    }
    auto data = std::make_shared<std::vector<u8>>(size);
    const bool whole = stream.tellg() == std::streamoff(size) && stream.seekg(0) &&
                       stream.read(reinterpret_cast<char*>(data->data()), size);
    stream.close();
    if (!whole || XXH3_64bits(data->data(), data->size()) != hash) {
        ++g_shared_damaged;
        std::error_code error;
        std::filesystem::remove(path, error);
        return nullptr;
    }
    ++g_shared_read;
    return KeepShared(path, std::move(data));
}
} // namespace
std::vector<u8> Encode(const Key& global, const Key& pipeline, u64 graphics_hash,
                       const std::vector<Binary>& binaries) {
    if (!ValidKey(global) || !ValidKey(pipeline) || binaries.empty() ||
        binaries.size() > MaxBinaries) {
        return {};
    }
    std::vector<u8> bytes;
    const auto append = [&](const auto& value) {
        const auto* p = reinterpret_cast<const u8*>(&value);
        bytes.insert(bytes.end(), p, p + sizeof(value));
    };
    const auto blob = [&](const auto& data) {
        append(u32(data.size()));
        bytes.insert(bytes.end(), data.begin(), data.end());
    };
    // Version 2: each binary has a kind, 0 inline (size, data) or 1 shared (size, hash).
    const bool any_shared =
        std::ranges::any_of(binaries, [](const Binary& binary) { return binary.shared_hash != 0; });
    append(u32{0x31425047}); // GPB1, little-endian Windows/Linux cache format.
    append(u32{any_shared ? 2u : 1u});
    append(graphics_hash);
    blob(global);
    blob(pipeline);
    append(u32(binaries.size()));
    for (const auto& binary : binaries) {
        const bool shared = binary.shared_hash != 0;
        if (!ValidKey(binary.key) ||
            (shared ? !binary.shared_size || binary.shared_size > MaxFileSize
                    : binary.data.empty() || binary.data.size() > MaxFileSize) ||
            bytes.size() + binary.key.size() + (shared ? 0 : binary.data.size()) + 24 >
                MaxFileSize) {
            return {};
        }
        blob(binary.key);
        if (any_shared) {
            append(u32{shared ? 1u : 0u});
        }
        if (shared) {
            append(binary.shared_size);
            append(binary.shared_hash);
        } else {
            blob(binary.data);
        }
    }
    append(u64{XXH3_64bits(bytes.data(), bytes.size())});
    return bytes;
}
std::optional<std::vector<Binary>> Decode(std::span<const u8> bytes, const Key& global,
                                          const Key& pipeline, u64 graphics_hash) {
    if (bytes.size() < 8 || bytes.size() > MaxFileSize || !ValidKey(global) ||
        !ValidKey(pipeline)) {
        return std::nullopt;
    }
    u64 checksum;
    std::memcpy(&checksum, bytes.data() + bytes.size() - 8, 8);
    bytes = bytes.first(bytes.size() - 8);
    if (checksum != XXH3_64bits(bytes.data(), bytes.size())) {
        return std::nullopt;
    }
    size_t offset = 0;
    const auto read = [&](auto& value) {
        if (sizeof(value) > bytes.size() - offset) {
            return false;
        }
        std::memcpy(&value, bytes.data() + offset, sizeof(value));
        offset += sizeof(value);
        return true;
    };
    const auto blob = [&](auto& data, size_t limit) {
        u32 size;
        if (!read(size) || !size || size > limit || size > bytes.size() - offset) {
            return false;
        }
        data.assign(bytes.begin() + offset, bytes.begin() + offset + size);
        offset += size;
        return true;
    };
    u32 magic, version, count;
    u64 stored_hash;
    Key stored_global, stored_pipeline;
    if (!read(magic) || magic != 0x31425047 || !read(version) || (version != 1 && version != 2) ||
        !read(stored_hash) || stored_hash != graphics_hash || !blob(stored_global, 32) ||
        stored_global != global || !blob(stored_pipeline, 32) || stored_pipeline != pipeline ||
        !read(count) || !count || count > MaxBinaries) {
        return std::nullopt;
    }
    std::vector<Binary> binaries(count);
    for (auto& binary : binaries) {
        if (!blob(binary.key, 32)) {
            return std::nullopt;
        }
        u32 kind = 0;
        if (version == 2 && (!read(kind) || kind > 1)) {
            return std::nullopt;
        }
        if (kind == 1) {
            if (!read(binary.shared_size) || !binary.shared_size ||
                binary.shared_size > MaxFileSize || !read(binary.shared_hash) ||
                !binary.shared_hash) {
                return std::nullopt;
            }
        } else if (!blob(binary.data, MaxFileSize)) {
            return std::nullopt;
        }
    }
    return offset == bytes.size() ? std::optional{std::move(binaries)} : std::nullopt;
}
bool Save(const std::filesystem::path& file, std::span<const u8> bytes) {
    if (bytes.empty() || bytes.size() > MaxFileSize) {
        return false;
    }
    std::error_code error;
    std::filesystem::create_directories(file.parent_path(), error);
    if (error) {
        return false;
    }
    if (auto* pack = Storage::DataBase::Instance().PackFor(file.parent_path())) {
        pack->Invalidate(file.filename().string());
    }
    // Unique siblings avoid concurrent writers truncating one another's temporary data.
    static std::atomic<u64> sequence{0};
    auto temp = file;
    temp += "." + std::to_string(std::chrono::steady_clock::now().time_since_epoch().count()) +
            "." + std::to_string(sequence++) + ".tmp";
    bool written = false;
    {
        std::ofstream stream(temp, std::ios::binary | std::ios::trunc);
        if (stream) {
            stream.write(reinterpret_cast<const char*>(bytes.data()), bytes.size());
            stream.flush();
            written = bool(stream);
            stream.close();
            written = written && !stream.fail();
        }
    }
    bool renamed = false;
    if (written) {
#ifdef _WIN32
        renamed = MoveFileExW(temp.c_str(), file.c_str(), MOVEFILE_REPLACE_EXISTING) != 0;
#else
        std::filesystem::rename(temp, file, error);
        renamed = !error;
#endif
    }
    if (!renamed) {
        std::filesystem::remove(temp, error);
    }
    return renamed;
}
std::optional<std::vector<Binary>> Load(const std::filesystem::path& file, const Key& global,
                                        const Key& pipeline, u64 graphics_hash) {
    std::vector<u8> bytes;
    // gow3 13 Nov 2026 (blob_pack.h): the store's pack first, as the file is now.
    auto* pack = Storage::DataBase::Instance().PackFor(file.parent_path());
    const auto file_name = pack ? file.filename().string() : std::string{};
    if (!pack || !pack->Read(file_name, bytes) || bytes.size() > MaxFileSize) {
        std::ifstream stream(file, std::ios::binary | std::ios::ate);
        if (!stream) {
            return std::nullopt;
        }
        const auto size = stream.tellg();
        if (size <= 0 || size > std::streamoff(MaxFileSize)) {
            return std::nullopt;
        }
        bytes.resize(static_cast<size_t>(size));
        stream.seekg(0);
        if (!stream.read(reinterpret_cast<char*>(bytes.data()), bytes.size())) {
            return std::nullopt;
        }
        if (pack) {
            pack->Keep(file_name, bytes);
        }
    }
    auto binaries = Decode(bytes, global, pipeline, graphics_hash);
    if (!binaries) {
        return std::nullopt;
    }
    for (auto& binary : *binaries) {
        if (binary.shared_hash &&
            !(binary.shared = LoadShared(file.parent_path(), binary.key, binary.shared_size,
                                         binary.shared_hash))) {
            return std::nullopt;
        }
    }
    return binaries;
}

bool HasLargeInline(const std::vector<Binary>& binaries) {
    return std::ranges::any_of(binaries, [](const Binary& binary) {
        return !binary.shared_hash && binary.data.size() >= SharedMinSize;
    });
}

bool StoreShared(const std::filesystem::path& directory, std::vector<Binary>& binaries) {
    bool stored_all = true;
    for (auto& binary : binaries) {
        if (binary.shared_hash || binary.data.size() < SharedMinSize ||
            binary.data.size() > MaxFileSize) {
            continue;
        }
        const u64 hash = XXH3_64bits(binary.data.data(), binary.data.size());
        if (!hash) {
            continue;
        }
        const u32 size = u32(binary.data.size());
        // A stored copy is used when it reads back whole (a damaged one is written again).
        auto data = LoadShared(directory, binary.key, size, hash);
        if (!data) {
            auto owned = std::make_shared<std::vector<u8>>(std::move(binary.data));
            if (!Save(SharedPath(directory, binary.key, hash), *owned)) {
                binary.data = std::move(*owned);
                stored_all = false;
                continue;
            }
            ++g_shared_stored;
            data = KeepShared(SharedPath(directory, binary.key, hash), std::move(owned));
        }
        binary.data.clear();
        binary.data.shrink_to_fit();
        binary.shared = std::move(data);
        binary.shared_size = size;
        binary.shared_hash = hash;
    }
    return stored_all;
}
} // namespace PipelineBinaryCache

namespace {
std::atomic<u64> binary_hits{}, binary_misses{}, binary_rejected{}, binary_saved{}, binary_errors{};
std::atomic<u64> binary_restore_ns{}, binary_compile_ns{};
std::atomic<u64> binary_restore_calls{}, binary_compile_calls{};
std::atomic<u64> binary_key_ns{}, binary_load_ns{}, binary_handles_ns{};
std::atomic<u64> binary_moved_to_shared{};
u64 ElapsedNs(std::chrono::steady_clock::time_point started) {
    return u64(std::chrono::duration_cast<std::chrono::nanoseconds>(
                   std::chrono::steady_clock::now() - started).count());
}
PipelineBinaryCache::Key BinaryKey(const vk::PipelineBinaryKeyKHR& key) {
    if (!key.keySize || key.keySize > VK_MAX_PIPELINE_BINARY_KEY_SIZE_KHR) {
        return {};
    }
    return {key.key.begin(), key.key.begin() + key.keySize};
}

std::optional<std::vector<PipelineBinaryCache::Binary>> LoadLegacyBinary(
    const std::filesystem::path& directory, const std::string& name,
    const PipelineBinaryCache::Key& global, const PipelineBinaryCache::Key& pipeline) {
    using Index = std::unordered_multimap<std::string, std::pair<std::filesystem::path, u64>>;
    static std::mutex mutex;
    static std::map<std::filesystem::path, Index> indexes;
    std::vector<std::pair<std::filesystem::path, u64>> candidates;
    {
        std::scoped_lock lock{mutex};
        auto [it, inserted] = indexes.try_emplace(directory);
        if (inserted) {
            std::error_code error;
            for (std::filesystem::directory_iterator files(directory, error), end;
                 !error && files != end; files.increment(error)) {
                const auto stem = files->path().stem().string();
                if (files->path().extension() != ".bin" || stem.size() < 18 || stem[16] != '_') {
                    continue;
                }
                try {
                    size_t used = 0;
                    const auto hash = std::stoull(stem.substr(0, 16), &used, 16);
                    if (used == 16) {
                        it->second.emplace(stem.substr(17), std::pair{files->path(), hash});
                    }
                } catch (const std::exception&) {
                }
            }
        }
        const auto [first, last] = it->second.equal_range(name);
        for (auto entry = first; entry != last; ++entry) {
            candidates.push_back(entry->second);
        }
    }
    for (const auto& [file, hash] : candidates) {
        if (auto binaries = PipelineBinaryCache::Load(file, global, pipeline, hash)) {
            return binaries;
        }
    }
    return std::nullopt;
}
} // namespace

void ReportPipelineBinaryCache() {
    const auto hits = binary_hits.load();
    const auto misses = binary_misses.load();
    std::printf("Pipeline binary cache: %llu hits, %llu compiled, %llu rejected, %llu saved, "
                "%llu cache errors (restore %.3f ms, compile %.3f ms each); shared binaries: "
                "%llu stored, %llu read, %llu damaged, %llu files moved to them\n",
                static_cast<unsigned long long>(hits), static_cast<unsigned long long>(misses),
                static_cast<unsigned long long>(binary_rejected.load()),
                static_cast<unsigned long long>(binary_saved.load()),
                static_cast<unsigned long long>(binary_errors.load()),
                binary_restore_ns.load() / 1e6 / std::max(u64{1}, binary_restore_calls.load()),
                binary_compile_ns.load() / 1e6 / std::max(u64{1}, binary_compile_calls.load()),
                static_cast<unsigned long long>(PipelineBinaryCache::g_shared_stored.load()),
                static_cast<unsigned long long>(PipelineBinaryCache::g_shared_read.load()),
                static_cast<unsigned long long>(PipelineBinaryCache::g_shared_damaged.load()),
                static_cast<unsigned long long>(binary_moved_to_shared.load()));
}

vk::ResultValue<vk::UniquePipeline> CreateCachedGraphicsPipeline(
    vk::Device device, vk::PipelineCache cache, const vk::GraphicsPipelineCreateInfo& info,
    const GraphicsPipelineKey& key, const vk::PipelineBinaryKeyKHR& global_key,
    const std::filesystem::path& directory) {
    using namespace PipelineBinaryCache;
    const auto& dispatch = VULKAN_HPP_DEFAULT_DISPATCHER;
    const bool enabled = global_key.keySize && EmulatorSettings.IsPipelineCacheEnabled();
    const auto create = [&](vk::PipelineCache used_cache, const auto& used_info, bool restored) {
        const auto started = std::chrono::steady_clock::now();
        auto result = device.createGraphicsPipelineUnique(used_cache, used_info);
        const auto ns = u64(std::chrono::duration_cast<std::chrono::nanoseconds>(
                                std::chrono::steady_clock::now() - started)
                                .count());
        extern std::atomic<u64> g_gow3_pipeline_driver_ns;
        g_gow3_pipeline_driver_ns += ns;
        if (enabled) {
            (restored ? binary_restore_ns : binary_compile_ns) += ns;
            ++(restored ? binary_restore_calls : binary_compile_calls);
        }
        return result;
    };
    if (!enabled) {
        return create(cache, info, false);
    }
    SCOPE_EXIT {
        const auto count = binary_hits.load() + binary_misses.load();
        if (count && count % 256 == 0) {
            ReportPipelineBinaryCache();
        }
    };
    const auto global = BinaryKey(global_key);
    vk::PipelineCreateFlags2CreateInfoKHR flags{
        .pNext = info.pNext,
        .flags = vk::PipelineCreateFlags2{static_cast<VkPipelineCreateFlags>(info.flags)} |
                 vk::PipelineCreateFlagBits2::eCaptureDataKHR,
    };
    auto captured_info = info;
    captured_info.pNext = &flags;
    vk::PipelineCreateInfoKHR key_info{.pNext = &captured_info};
    vk::PipelineBinaryKeyKHR pipeline_key;
    const auto key_started = std::chrono::steady_clock::now();
    const auto key_result = device.getPipelineKeyKHR(&key_info, &pipeline_key);
    binary_key_ns += ElapsedNs(key_started);
    if (key_result != vk::Result::eSuccess ||
        !ValidKey(global) || !ValidKey(BinaryKey(pipeline_key))) {
        ++binary_errors;
        ++binary_misses;
        return create(cache, info, false);
    }
    const auto pipeline_id = BinaryKey(pipeline_key);
    std::string name;
    for (const auto byte : pipeline_id) {
        name += fmt::format("{:02x}", byte);
    }
    // The driver key identifies the pipeline independently of emulator draw-state keys.
    const auto file = directory / (name + ".bin");
    std::vector<VkPipelineBinaryKHR> handles;
    const auto destroy = [&] {
        for (auto handle : handles) {
            if (handle) {
                dispatch.vkDestroyPipelineBinaryKHR(device, handle, nullptr);
            }
        }
        handles.clear();
    };
    SCOPE_EXIT { destroy(); };
    try {
        const auto load_started = std::chrono::steady_clock::now();
        auto binaries = Load(file, global, pipeline_id, 0);
        if (!binaries) {
            binaries = LoadLegacyBinary(directory, name, global, pipeline_id);
            if (binaries) {
                StoreShared(directory, *binaries);
                Save(file, Encode(global, pipeline_id, 0, *binaries));
            }
        } else if (HasLargeInline(*binaries) && StoreShared(directory, *binaries) &&
                   Save(file, Encode(global, pipeline_id, 0, *binaries))) {
            ++binary_moved_to_shared; // gow3 25 Oct 2026: a file of before the shared store
        }
        binary_load_ns += ElapsedNs(load_started);
        if (binaries) {
            std::vector<VkPipelineBinaryKeyKHR> keys(binaries->size());
            std::vector<VkPipelineBinaryDataKHR> data(binaries->size());
            for (size_t i = 0; i < binaries->size(); ++i) {
                keys[i].sType = VK_STRUCTURE_TYPE_PIPELINE_BINARY_KEY_KHR;
                keys[i].keySize = u32((*binaries)[i].key.size());
                std::ranges::copy((*binaries)[i].key, keys[i].key);
                const auto bytes = (*binaries)[i].Bytes();
                data[i] = {bytes.size(), const_cast<u8*>(bytes.data())};
            }
            VkPipelineBinaryKeysAndDataKHR stored{u32(keys.size()), keys.data(), data.data()};
            VkPipelineBinaryCreateInfoKHR binary_info{
                VK_STRUCTURE_TYPE_PIPELINE_BINARY_CREATE_INFO_KHR};
            binary_info.pKeysAndDataInfo = &stored;
            handles.resize(keys.size());
            VkPipelineBinaryHandlesInfoKHR output{
                VK_STRUCTURE_TYPE_PIPELINE_BINARY_HANDLES_INFO_KHR};
            output.pipelineBinaryCount = u32(handles.size());
            output.pPipelineBinaries = handles.data();
            const auto handles_started = std::chrono::steady_clock::now();
            const auto handles_result =
                dispatch.vkCreatePipelineBinariesKHR(device, &binary_info, nullptr, &output);
            binary_handles_ns += ElapsedNs(handles_started);
            if (handles_result == VK_SUCCESS) {
                VkPipelineBinaryInfoKHR restored{VK_STRUCTURE_TYPE_PIPELINE_BINARY_INFO_KHR};
                restored.pNext = &flags;
                restored.binaryCount = u32(handles.size());
                restored.pPipelineBinaries = handles.data();
                // CAPTURE_DATA is only for compilation, never for binary-backed creation.
                flags.flags =
                    vk::PipelineCreateFlags2{static_cast<VkPipelineCreateFlags>(info.flags)};
                auto restored_info = info;
                restored_info.pNext = &restored;
                auto result = create(nullptr, restored_info, true);
                if (result.result == vk::Result::eSuccess) {
                    ++binary_hits;
                    return result;
                }
            }
            ++binary_rejected;
            destroy();
        }
    } catch (const std::exception&) {
        ++binary_errors;
        destroy();
    }
    ++binary_misses;
    flags.flags = vk::PipelineCreateFlags2{static_cast<VkPipelineCreateFlags>(info.flags)} |
                  vk::PipelineCreateFlagBits2::eCaptureDataKHR;
    auto result = create(nullptr, captured_info, false);
    if (result.result != vk::Result::eSuccess) {
        ++binary_errors;
        return create(cache, info, false);
    }
    VkReleaseCapturedPipelineDataInfoKHR release{
        VK_STRUCTURE_TYPE_RELEASE_CAPTURED_PIPELINE_DATA_INFO_KHR};
    release.pipeline = *result.value;
    SCOPE_EXIT {
        if (dispatch.vkReleaseCapturedPipelineDataKHR(device, &release, nullptr) != VK_SUCCESS) {
            ++binary_errors;
        }
    };
    try {
        VkPipelineBinaryCreateInfoKHR binary_info{
            VK_STRUCTURE_TYPE_PIPELINE_BINARY_CREATE_INFO_KHR};
        binary_info.pipeline = *result.value;
        VkPipelineBinaryHandlesInfoKHR output{VK_STRUCTURE_TYPE_PIPELINE_BINARY_HANDLES_INFO_KHR};
        if (dispatch.vkCreatePipelineBinariesKHR(device, &binary_info, nullptr, &output) !=
                VK_SUCCESS ||
            !output.pipelineBinaryCount || output.pipelineBinaryCount > MaxBinaries) {
            ++binary_errors;
            return result;
        }
        handles.resize(output.pipelineBinaryCount);
        output.pPipelineBinaries = handles.data();
        if (dispatch.vkCreatePipelineBinariesKHR(device, &binary_info, nullptr, &output) !=
            VK_SUCCESS) {
            ++binary_errors;
            return result;
        }
        std::vector<Binary> binaries;
        size_t total_size = 0;
        for (const auto handle : handles) {
            VkPipelineBinaryDataInfoKHR data_info{VK_STRUCTURE_TYPE_PIPELINE_BINARY_DATA_INFO_KHR};
            data_info.pipelineBinary = handle;
            vk::PipelineBinaryKeyKHR binary_key;
            size_t size = 0;
            auto* raw_key = reinterpret_cast<VkPipelineBinaryKeyKHR*>(&binary_key);
            if (dispatch.vkGetPipelineBinaryDataKHR(device, &data_info, raw_key, &size, nullptr) !=
                    VK_SUCCESS ||
                !size || size > MaxFileSize || total_size + size > MaxFileSize ||
                !ValidKey(BinaryKey(binary_key))) {
                ++binary_errors;
                return result;
            }
            total_size += size;
            Binary binary{BinaryKey(binary_key), std::vector<u8>(size)};
            if (dispatch.vkGetPipelineBinaryDataKHR(device, &data_info, raw_key, &size,
                                                    binary.data.data()) != VK_SUCCESS ||
                size > binary.data.size()) {
                ++binary_errors;
                return result;
            }
            binary.key = BinaryKey(binary_key);
            binary.data.resize(size);
            binaries.push_back(std::move(binary));
        }
        StoreShared(directory, binaries);
        const auto encoded = Encode(global, pipeline_id, 0, binaries);
        if (Save(file, encoded)) {
            ++binary_saved;
        } else {
            ++binary_errors;
        }
    } catch (const std::exception&) {
        ++binary_errors;
    }
    return result;
}

// gow3: GOW3_PARALLEL_WARMUP=1. The cache store is still read and the shader modules created in
// order on the calling thread (program_cache and its permutation checks are not thread-safe);
// only the pipeline objects, the slow part, are built here. The runtime compiler builds
// pipelines on worker threads the same way (vk_pipeline_cache.cpp).
struct PipelineCache::WarmupPool {
    explicit WarmupPool(u32 count, bool low_priority = false) {
        for (u32 i = 0; i < count; ++i) {
            threads.emplace_back([this, low_priority] {
                if (low_priority) {
                    Common::SetCurrentThreadName("GoW3:ShaderWarmup");
                    Common::SetCurrentThreadPriority(Common::ThreadPriority::Low);
                }
                Run();
            });
        }
    }
    ~WarmupPool() {
        {
            std::scoped_lock lock{mutex};
            jobs.clear(); // only the running ones finish
            closing = true;
        }
        cv.notify_all();
        for (auto& thread : threads) {
            thread.join();
        }
    }
    void Push(std::function<bool()> job) {
        {
            std::scoped_lock lock{mutex};
            jobs.push_back(std::move(job));
        }
        cv.notify_one();
    }
    /// Waits for every job; `tick` runs on this thread meanwhile (the loading screen).
    void Wait(const std::function<void()>& tick) {
        std::unique_lock lock{mutex};
        while (!jobs.empty() || running) {
            idle.wait_for(lock, std::chrono::milliseconds(50));
            lock.unlock();
            tick();
            lock.lock();
        }
    }
    /// Drops the queued jobs and waits for the running ones; the threads stay parked.
    void Drain() {
        std::unique_lock lock{mutex};
        jobs.clear();
        idle.wait(lock, [this] { return running == 0; });
    }
    bool Idle() {
        std::scoped_lock lock{mutex};
        return jobs.empty() && !running;
    }
    static u32 Threads() {
        const char* env = std::getenv("GOW3_PARALLEL_WARMUP");
        if (!env || !*env || *env == '0') {
            return 0;
        }
        const u32 cores = std::max(1u, std::thread::hardware_concurrency());
        return std::clamp(cores > 2 ? cores - 2 : 1u, 1u, 6u);
    }

    std::atomic<u32> built{0};
    std::atomic<u32> failed{0};

private:
    void Run() {
        std::unique_lock lock{mutex};
        while (true) {
            cv.wait(lock, [this] { return closing || !jobs.empty(); });
            if (jobs.empty()) {
                return;
            }
            auto job = std::move(jobs.front());
            jobs.pop_front();
            ++running;
            lock.unlock();
            bool ok = false;
            try {
                ok = job();
            } catch (const std::exception& e) {
                LOG_ERROR(Render_Vulkan, "gow3: warm-up pipeline failed: {}", e.what());
            } catch (...) {
                LOG_ERROR(Render_Vulkan, "gow3: warm-up pipeline failed");
            }
            (ok ? built : failed).fetch_add(1, std::memory_order_relaxed);
            lock.lock();
            --running;
            idle.notify_all();
        }
    }

    std::mutex mutex;
    std::condition_variable cv, idle;
    std::deque<std::function<bool()>> jobs;
    std::vector<std::thread> threads;
    u32 running = 0;
    bool closing = false;
};

void RegisterPipelineData(const ComputePipelineKey& key,
                          ComputePipeline::SerializationSupport& sdata) {
    if (!Storage::DataBase::Instance().IsOpened()) {
        return;
    }

    Serialization::Archive ar{};
    Serialization::Writer pldata{ar};

    pldata.Write(Serialization::PipelineKeyVersion);
    pldata.Write(u32{1}); // compute

    key.Serialize(ar);
    sdata.Serialize(ar);

    Storage::DataBase::Instance().Save(Storage::BlobType::PipelineKey,
                                       fmt::format("c_{:#018x}", key.value), ar.TakeOff());
}

void RegisterPipelineData(const GraphicsPipelineKey& key, u64 hash,
                          GraphicsPipeline::SerializationSupport& sdata) {
    if (!Storage::DataBase::Instance().IsOpened()) {
        return;
    }

    Serialization::Archive ar{};
    Serialization::Writer pldata{ar};

    pldata.Write(Serialization::PipelineKeyVersion);
    pldata.Write(u32{0}); // graphics

    key.Serialize(ar);
    sdata.Serialize(ar);

    Storage::DataBase::Instance().Save(Storage::BlobType::PipelineKey,
                                       fmt::format("g_{:#018x}", hash), ar.TakeOff());
}

// gow3 21 Oct 2026 (a tiled floor drawn flat red on one PC only): a meta and
// the binary of the same permutation are separate files. On 20 Oct a session rewrote
// 0x91304408_4.spv with another permutation's code while the rename of its meta failed (the
// warm-up was reading the old one; only that .meta.tmp was left), and every later start drew the
// floor with the wrong shader. A meta now carries the hash of the binary written just before it,
// and a binary that does not match its meta is not used (the permutation compiles again).
std::mutex g_binary_hash_mutex;
std::unordered_map<u64, u64> g_binary_hashes; // HashCombine(program, permutation) -> XXH3 of SPIR-V

u64 TakeBinaryHash(u64 perm_hash) {
    std::scoped_lock lock{g_binary_hash_mutex};
    const auto it = g_binary_hashes.find(perm_hash);
    if (it == g_binary_hashes.end()) {
        return 0;
    }
    const u64 hash = it->second;
    g_binary_hashes.erase(it);
    return hash;
}

/// Whether `spv` (the binary named by `pgm_hash`/`perm_idx`) is the one its meta was written
/// with. Metas of earlier builds have no hash (0): their files must have been written together.
bool BinaryMatchesMeta(const std::vector<u32>& spv, u64 binary_hash, u64 pgm_hash,
                       size_t perm_idx) {
    const auto meta_name = fmt::format("{:#018x}", HashCombine(pgm_hash, u64(perm_idx)));
    const auto binary_name = Serialization::ShaderBinaryName(pgm_hash, perm_idx);
    auto& db = Storage::DataBase::Instance();
    const bool matches =
        binary_hash != 0 ? XXH3_64bits(spv.data(), spv.size() * sizeof(u32)) == binary_hash
                         : db.WrittenTogether(Storage::BlobType::ShaderMeta, meta_name,
                                              Storage::BlobType::ShaderBinary, binary_name);
    if (!matches) {
        // Neither file is trusted again: the permutation compiles and saves anew when used.
        db.Remove(Storage::BlobType::ShaderMeta, meta_name);
        db.Remove(Storage::BlobType::ShaderBinary, binary_name);
        static std::atomic<u32> reported{0};
        if (reported.fetch_add(1, std::memory_order_relaxed) < 32) {
            std::printf("Pipeline cache: shader %#llx permutation %zu: its binary is not the one "
                        "its description was written with (%s); compiled again\n",
                        static_cast<unsigned long long>(pgm_hash), perm_idx,
                        binary_hash != 0 ? "hash differs" : "written at another time");
            std::fflush(stdout);
        }
    }
    return matches;
}

/// gow3 12 Nov 2026 (render_size_literals.h, #5/#66): whether this cached shader was translated
/// from code the game had written another render size into. Its meta records that size; a meta
/// of an earlier build has no record and its binary is searched for another size's literals
/// (every cache before 11 Nov 2026 was translated at 1080p), and in a pixel shader for this
/// size's too: they are the ambient shadows' grid as fixed numbers, which QuarterGridPass now
/// reads from the texture (drawn at half size by tools/probe_tlou.py). Such a shader compiles
/// again.
bool StaleRenderSize(const Shader::Info& info, const std::vector<u32>& spv) {
    // GOW3_RENDER_SIZE_CACHE=0 (diagnostics): cached shaders load whatever size they were
    // translated for, as before.
    static const bool on = [] {
        const char* env = std::getenv("GOW3_RENDER_SIZE_CACHE");
        return !(env && env[0] == '0' && env[1] == 0);
    }();
    if (!on) {
        return false;
    }
    const u32 size = Shader::GameRenderSize();
    const auto fixed_grid = [&] {
        if (info.sw_stage != Shader::SwStage::Fragment ||
            !Shader::Optimization::QuarterGridOn()) {
            return false;
        }
        const auto words = Shader::RenderSizeLiteralWords();
        return std::ranges::any_of(spv, [&](u32 word) {
            return std::ranges::find(words, word) != words.end();
        });
    };
    const bool stale = info.render_size_record
                           ? info.render_size_literals != 0 && info.render_size_literals != size
                           : Shader::HoldsOtherRenderSizeLiterals(spv) || fixed_grid();
    if (stale) {
        static std::atomic<u32> count{0};
        const u32 n = count.fetch_add(1, std::memory_order_relaxed) + 1;
        if (n == 1 || n == 100 || n == 1000) {
            std::printf("Pipeline cache: %u shader(s) cached for another render size than %ux%u "
                        "compile again (latest: %#llx)\n",
                        n, size & 0xFFFF, size >> 16,
                        static_cast<unsigned long long>(info.pgm_hash));
            std::fflush(stdout);
        }
    }
    return stale;
}

// gow3 21 Oct 2026 (#92, #95): before the compile-storm fix, two compute shaders
// (8f067540, 7d7e7206) built a new version for every set of garbage floats in buffer slots
// they don't use, and the cache kept each one: 1,268 and 383 versions here, 23,845 compute
// pipelines in one reporter's cache. The warm-up built all of them at every start (332 s in #95;
// an RX 9070 XT's driver crashed near the end in #92), and none is ever used again: those slots
// now count as empty. A shader with this many cached versions (normal ones have a few dozen at
// most, 35 here) is not warmed up and its files are removed; the versions it needs compile on
// first use and are cached anew.
constexpr size_t CrowdedShaderVersions = 100;
// Filled before a warm-up reads the store, then read by the same thread only.
std::unordered_set<u64> g_crowded_programs;

void FindCrowdedShaders() {
    g_crowded_programs.clear();
    auto& db = Storage::DataBase::Instance();
    std::unordered_map<u64, std::vector<std::string>> binaries;
    db.ForEachBlobName(Storage::BlobType::ShaderBinary, [&](const std::string& name) {
        unsigned long long pgm_hash{};
        if (std::sscanf(name.c_str(), "%llx_", &pgm_hash) == 1) {
            binaries[pgm_hash].push_back(name);
        }
    });
    for (const auto& [pgm_hash, names] : binaries) {
        if (names.size() < CrowdedShaderVersions) {
            continue;
        }
        g_crowded_programs.insert(pgm_hash);
        // Each version's binary, description and compute pipeline key (named by the same hash).
        for (const auto& name : names) {
            unsigned long long pgm{};
            size_t perm_idx{};
            if (std::sscanf(name.c_str(), "%llx_%zu", &pgm, &perm_idx) != 2) {
                continue;
            }
            const u64 perm_hash = HashCombine(pgm_hash, u64(perm_idx));
            db.Remove(Storage::BlobType::ShaderBinary, name);
            db.Remove(Storage::BlobType::ShaderMeta, fmt::format("{:#018x}", perm_hash));
            db.Remove(Storage::BlobType::PipelineKey, fmt::format("c_{:#018x}", perm_hash));
        }
        std::printf("Pipeline cache: shader %#llx has %zu cached versions (left by a compile "
                    "storm): not warmed up, removed; the ones in use compile again\n",
                    static_cast<unsigned long long>(pgm_hash), names.size());
    }
    std::fflush(stdout);
}

bool IsCrowdedShader(u64 pgm_hash) {
    return g_crowded_programs.contains(pgm_hash);
}

void RegisterShaderMeta(const Shader::Info& info,
                        const std::optional<Shader::Gcn::FetchShaderData>& fetch_shader_data,
                        const Shader::StageSpecialization& spec, size_t perm_hash,
                        size_t perm_idx) {
    if (!Storage::DataBase::Instance().IsOpened()) {
        return;
    }

    Serialization::Archive ar;
    Serialization::Writer meta{ar};

    meta.Write(Serialization::ShaderMetaVersion);
    meta.Write(Serialization::ShaderBinaryVersion);

    meta.Write(perm_hash);
    meta.Write(perm_idx);
    meta.Write(TakeBinaryHash(perm_hash));

    spec.Serialize(ar);
    info.Serialize(ar);
    // gow3 10 Nov 2026: trailing records, absent from older metas, which load as before.
    // The direct memory access switch the shader was translated under: a shader translated with
    // it off has no DMA buffers and uses_dma = false, which said nothing about the switch, so
    // turning it back on kept those binaries (the PS4 menu's translucent surfaces drawn wrong, and
    // pipelines of one program mixing permutations of both kinds: layout errors 07988/07990).
    {
        Serialization::Writer tail{ar};
        tail.Write(Serialization::DirectMemoryMagic);
        tail.Write(static_cast<u8>(EmulatorSettings.IsDirectMemoryAccessEnabled()));
    }
    // WorkgroupSplit: only a hint for LoadShaderMeta (whether to compile again); the dispatch
    // takes the split from the binary's LocalSize.
    if (info.sw_stage == Shader::SwStage::Compute) {
        Serialization::Writer tail{ar};
        tail.Write(Serialization::WorkgroupSplitMagic);
        tail.Write(static_cast<u8>(info.cs_split_eligible));
        tail.Write(static_cast<u8>(Shader::WorkgroupSplit(info.cs_split_eligible,
                                                          spec.runtime_info.hw.cs)));
        // SharedMemoryBoundsPass (GOW3_LDS_BOUNDS): whether its LDS accesses were checked.
        tail.Write(Serialization::LdsBoundsMagic);
        tail.Write(static_cast<u8>(Shader::Optimization::SharedMemoryBounds(info.pgm_hash)));
    }
    // The render size the game wrote into the shader's code (StaleRenderSize), in every stage.
    {
        Serialization::Writer tail{ar};
        tail.Write(Serialization::RenderSizeMagic);
        tail.Write(info.render_size_literals);
    }
    // CubeGradients: whether its cube map samples were translated with them.
    if (Serialization::ReadsCubeMap(info, spec)) {
        Serialization::Writer tail{ar};
        tail.Write(Serialization::CubeGradientsMagic);
        tail.Write(Serialization::CubeGradientsRecord());
    }
    // UniformBarrierPass (GOW3_UNIFORM_BARRIERS): whether it ran. Last, so earlier builds, which
    // stop at a record they do not know, still read the ones above.
    if (info.sw_stage == Shader::SwStage::Compute) {
        Serialization::Writer tail{ar};
        tail.Write(Serialization::UniformBarriersMagic);
        tail.Write(static_cast<u8>(Shader::Optimization::UniformBarriersOn()));
    }

    Storage::DataBase::Instance().Save(Storage::BlobType::ShaderMeta,
                                       fmt::format("{:#018x}", perm_hash), ar.TakeOff());
}

void RegisterShaderBinary(std::vector<u32>&& spv, u64 pgm_hash, size_t perm_idx) {
    if (!Storage::DataBase::Instance().IsOpened()) {
        return;
    }

    {
        std::scoped_lock lock{g_binary_hash_mutex};
        g_binary_hashes[HashCombine(pgm_hash, u64(perm_idx))] =
            XXH3_64bits(spv.data(), spv.size() * sizeof(u32));
    }
    Storage::DataBase::Instance().Save(Storage::BlobType::ShaderBinary,
                                       Serialization::ShaderBinaryName(pgm_hash, perm_idx),
                                       std::move(spv));
}

bool DecodeRawShaderMeta(Serialization::Archive& ar, Shader::Info& info,
                         Shader::StageSpecialization& spec, size_t& perm_idx, u64& binary_hash,
                         bool& has_tail, bool& has_dma_record, bool& has_uniform_record,
                         u8& eligible, u8& applied, u8& dma_at_compile, u8& lds_bounds,
                         u8& uniform_barriers, u8& cube_gradients) {
    Serialization::Reader meta{ar};

    u32 meta_version{};
    meta.Read(meta_version);
    if (meta_version != Serialization::ShaderMetaVersion &&
        meta_version != Serialization::LegacyShaderMetaVersion) {
        return false;
    }

    u32 binary_version{};
    meta.Read(binary_version);
    if (binary_version != Serialization::ShaderBinaryVersion) {
        return false;
    }

    u64 perm_hash_ar{};
    meta.Read(perm_hash_ar);
    meta.Read(perm_idx);
    binary_hash = 0;
    if (meta_version == Serialization::ShaderMetaVersion) {
        meta.Read(binary_hash);
    }

    spec.Deserialize(ar);
    info.Deserialize(ar);

    // gow3 10 Nov 2026: the trailing records (RegisterShaderMeta), in any order; zero padding or
    // anything else ends them.
    has_tail = false;
    has_dma_record = false;
    has_uniform_record = false;
    eligible = 0;
    applied = 1;
    dma_at_compile = 0;
    lds_bounds = 0;
    uniform_barriers = 0;
    cube_gradients = 0;
    info.render_size_record = false;
    info.render_size_literals = 0;
    while (ar.Remaining() >= sizeof(u32)) {
        Serialization::Reader tail{ar};
        u32 magic{};
        tail.Read(magic);
        if (magic == Serialization::WorkgroupSplitMagic && ar.Remaining() >= 2 * sizeof(u8)) {
            tail.Read(eligible);
            tail.Read(applied);
            has_tail = true;
        } else if (magic == Serialization::DirectMemoryMagic && ar.Remaining() >= sizeof(u8)) {
            tail.Read(dma_at_compile);
            has_dma_record = true;
        } else if (magic == Serialization::LdsBoundsMagic && ar.Remaining() >= sizeof(u8)) {
            tail.Read(lds_bounds);
        } else if (magic == Serialization::UniformBarriersMagic && ar.Remaining() >= sizeof(u8)) {
            tail.Read(uniform_barriers);
            has_uniform_record = true;
        } else if (magic == Serialization::CubeGradientsMagic && ar.Remaining() >= sizeof(u8)) {
            tail.Read(cube_gradients);
        } else if (magic == Serialization::RenderSizeMagic && ar.Remaining() >= sizeof(u32)) {
            tail.Read(info.render_size_literals);
            info.render_size_record = true;
        } else {
            break;
        }
    }
    return true;
}

bool LoadShaderMeta(Serialization::Archive& ar, Shader::Info& info,
                    std::optional<Shader::Gcn::FetchShaderData>& fetch_shader_data,
                    Shader::StageSpecialization& spec, size_t& perm_idx, u64& binary_hash) {
    bool has_tail = false, has_dma_record = false, has_uniform_record = false;
    u8 eligible = 0, applied = 1, dma_at_compile = 0, lds_bounds = 0, uniform_barriers = 0;
    u8 cube_gradients = 0;
    if (!DecodeRawShaderMeta(ar, info, spec, perm_idx, binary_hash, has_tail, has_dma_record,
                             has_uniform_record, eligible, applied, dma_at_compile, lds_bounds,
                             uniform_barriers, cube_gradients)) {
        return false;
    }
    // gow3 28 Nov 2026: a fragment shader reading a cube map translated with the cube gradients
    // the other way (or before them: no record) compiles again.
    if (Serialization::ReadsCubeMap(info, spec) &&
        cube_gradients != Serialization::CubeGradientsRecord()) {
        return false;
    }
    // A shader translated under the other direct memory access setting compiles again, either way.
    if (has_dma_record &&
        (dma_at_compile != 0) != EmulatorSettings.IsDirectMemoryAccessEnabled()) {
        return false;
    }
    // A compute shader translated with the LDS bounds checks the other way (or before them: no
    // record) compiles again once (SharedMemoryBoundsPass, GOW3_LDS_BOUNDS).
    if (info.sw_stage == Shader::SwStage::Compute &&
        (lds_bounds != 0) != Shader::Optimization::SharedMemoryBounds(info.pgm_hash)) {
        return false;
    }
    // gow3 14 Nov 2026 (#55): a compute shader translated with UniformBarrierPass the other way
    // compiles again. Metas from before the record compile again too: they were translated with
    // 4 VGPRs too few (FillComputeRuntimeInfo), which the permutation key cannot tell apart.
    if (info.sw_stage == Shader::SwStage::Compute &&
        (!has_uniform_record ||
         (uniform_barriers != 0) != Shader::Optimization::UniformBarriersOn())) {
        return false;
    }

    // WorkgroupSplit (shader_recompiler/runtime_info.h): a compute shader cached before the split
    // (no record), or cached with the switch the other way, compiles again when the split would
    // change its binary. Other shaders load as before.
    if (info.sw_stage == Shader::SwStage::Compute) {
        info.cs_split_eligible = has_tail && eligible != 0;
        const auto& cs = spec.runtime_info.hw.cs;
        const bool would_split = Shader::WorkgroupSplitSize(cs.workgroup_size) && !cs.indirect;
        if (would_split && !has_tail) {
            return false; // eligibility unknown: translated again once
        }
        if (has_tail && Shader::WorkgroupSplit(info.cs_split_eligible, cs) != applied) {
            return false;
        }
    }

    // Motion vertex shaders embed session-local buffer device addresses. They must be
    // recompiled for the current allocation, never loaded from a previous process.
    if (info.hw_stage == Shader::HwStage::Vertex && spec.runtime_info.hw.vs.motion_vectors) {
        return false;
    }
    // gow3 3 Nov 2026: shaders cached with direct memory access read guest memory by address;
    // with GOW3_DIRECT_MEMORY_ACCESS=0 they are compiled again without it (the cache holds no
    // trace of the setting, so turning it off in the launcher changed nothing).
    if (info.uses_dma && !EmulatorSettings.IsDirectMemoryAccessEnabled()) {
        return false;
    }
    // gow3 2 Nov 2026: the rain's alpha is scaled by the recompiler (GOW3_RAIN_SCALE); caches made
    // before that hold the original, and this small shader compiles in no time.
    if (info.pgm_hash == 0x2288df23) {
        return false;
    }

    fetch_shader_data = spec.fetch_shader_data;
    return true;
}

void ComputePipelineKey::Serialize(Serialization::Archive& ar) const {
    Serialization::Writer key{ar};
    key.Write(value);
}

bool ComputePipelineKey::Deserialize(Serialization::Archive& ar) {
    Serialization::Reader key{ar};
    key.Read(value);
    return true;
}

void ComputePipeline::SerializationSupport::Serialize(Serialization::Archive& ar) const {
    // Nothing here yet
    return;
}

bool ComputePipeline::SerializationSupport::Deserialize(Serialization::Archive& ar) {
    // Nothing here yet
    return true;
}

bool PipelineCache::LoadComputePipeline(Serialization::Archive& ar) {
    compute_key.Deserialize(ar);

    ComputePipeline::SerializationSupport sdata{};
    sdata.Deserialize(ar);

    std::vector<u8> meta_blob;
    Storage::DataBase::Instance().Load(Storage::BlobType::ShaderMeta,
                                       fmt::format("{:#018x}", compute_key.value), meta_blob);
    if (meta_blob.empty()) {
        return false;
    }

    Serialization::Archive meta_ar{std::move(meta_blob)};

    if (!LoadPipelineStage(meta_ar, 0)) {
        return false;
    }

    const auto [it, is_new] = compute_pipelines.try_emplace(compute_key);
    ASSERT(is_new);

    if (warmup_pool) {
        // The slot stays null until WarmUp moves the built pipeline in (the map may rehash).
        warmup_pool->Push([this, key = compute_key, info = sel.infos[0], module = sel.modules[0],
                           sdata]() mutable {
            auto pipeline = std::make_unique<ComputePipeline>(
                instance, scheduler, desc_heap, profile, StoredPipelineCache(), key, *info, module,
                sdata, true);
            std::scoped_lock lock{warmup_results_mutex};
            warmup_compute.emplace_back(key, std::move(pipeline));
            return true;
        });
    } else {
        it.value() = std::make_unique<ComputePipeline>(instance, scheduler, desc_heap, profile,
                                                       StoredPipelineCache(), compute_key,
                                                       *sel.infos[0], sel.modules[0], sdata, true);
    }

    sel.infos.fill(nullptr);
    sel.modules.fill(nullptr);

    return true;
}

void GraphicsPipelineKey::Serialize(Serialization::Archive& ar) const {
    Serialization::Writer key{ar};

    key.Write(this, sizeof(*this));
}

bool GraphicsPipelineKey::Deserialize(Serialization::Archive& ar) {
    Serialization::Reader key{ar};

    key.Read(this, sizeof(*this));
    return true;
}

void GraphicsPipeline::SerializationSupport::Serialize(Serialization::Archive& ar) const {
    Serialization::Writer sdata{ar};

    sdata.Write(&vertex_attributes, sizeof(vertex_attributes));
    sdata.Write(&vertex_bindings, sizeof(vertex_bindings));
    sdata.Write(&divisors, sizeof(divisors));
    sdata.Write(multisampling);
    sdata.Write(tcs);
    sdata.Write(tes);
}

bool GraphicsPipeline::SerializationSupport::Deserialize(Serialization::Archive& ar) {
    Serialization::Reader sdata{ar};

    sdata.Read(&vertex_attributes, sizeof(vertex_attributes));
    sdata.Read(&vertex_bindings, sizeof(vertex_bindings));
    sdata.Read(&divisors, sizeof(divisors));
    sdata.Read(multisampling);
    sdata.Read(tcs);
    sdata.Read(tes);
    return true;
}

bool PipelineCache::LoadGraphicsPipeline(Serialization::Archive& ar) {
    sel.graphics_key.Deserialize(ar);

    GraphicsPipeline::SerializationSupport sdata{};
    sdata.Deserialize(ar);

    for (int stage_idx = 0; stage_idx < MaxShaderStages; ++stage_idx) {
        const auto& hash = sel.graphics_key.stage_hashes[stage_idx];
        if (!hash) {
            continue;
        }

        std::vector<u8> meta_blob;
        Storage::DataBase::Instance().Load(Storage::BlobType::ShaderMeta,
                                           fmt::format("{:#018x}", hash), meta_blob);
        if (meta_blob.empty()) {
            return false;
        }

        Serialization::Archive meta_ar{std::move(meta_blob)};

        if (!LoadPipelineStage(meta_ar, stage_idx)) {
            return false;
        }
    }

    const auto [it, is_new] = graphics_pipelines.try_emplace(sel.graphics_key);
    ASSERT(is_new);

    if (warmup_pool) {
        warmup_pool->Push([this, key = sel.graphics_key, infos = sel.infos,
                           runtime_infos = sel.runtime_infos, fetch = sel.fetch_shader,
                           modules = sel.modules, sdata]() mutable {
            auto pipeline = std::make_unique<GraphicsPipeline>(
                instance, scheduler, desc_heap, profile, key, *pipeline_cache, infos,
                runtime_infos, fetch, modules, sdata, true);
            std::scoped_lock lock{warmup_results_mutex};
            warmup_graphics.emplace_back(key, std::move(pipeline));
            return true;
        });
    } else {
        it.value() = std::make_unique<GraphicsPipeline>(
            instance, scheduler, desc_heap, profile, sel.graphics_key, *pipeline_cache, sel.infos,
            sel.runtime_infos, sel.fetch_shader, sel.modules, sdata, true);
    }

    sel.infos.fill(nullptr);
    sel.modules.fill(nullptr);
    sel.fetch_shader.reset();

    return true;
}

bool PipelineCache::LoadPipelineStage(Serialization::Archive& ar, size_t stage) {
    auto program = std::make_unique<Program>();
    Shader::StageSpecialization spec{};
    spec.info = &program->info;
    size_t perm_idx{};
    u64 binary_hash{};
    if (!LoadShaderMeta(ar, program->info, sel.fetch_shader, spec, perm_idx, binary_hash) ||
        IsCrowdedShader(program->info.pgm_hash)) {
        return false;
    }

    std::vector<u32> spv{};
    Storage::DataBase::Instance().Load(Storage::BlobType::ShaderBinary,
                                       Serialization::ShaderBinaryName(program->info.pgm_hash, perm_idx),
                                       spv);
    if (spv.empty() ||
        !BinaryMatchesMeta(spv, binary_hash, program->info.pgm_hash, perm_idx) ||
        StaleRenderSize(program->info, spv)) {
        return false;
    }

    // Permutation hash depends on shader variation index. To prevent collisions, we need insert it
    // at the exact position rather than append

    vk::ShaderModule module{};

    auto [it_pgm, new_program] = program_cache.try_emplace(program->info.pgm_hash);
    if (new_program) {
        module = CompileSPV(VolumetricLight::ModuleCode(program->info, spv), instance.GetDevice());
        it_pgm.value() = std::move(program);
    } else {
        const auto& it = std::ranges::find(it_pgm.value()->modules, spec, &Program::Module::spec);
        if (it != it_pgm.value()->modules.end()) {
            // A matching permutation is valid only at its original index. A different index means
            // the store holds entries from more than one cache generation, so this pipeline is
            // left to compile at runtime.
            const auto idx = std::distance(it_pgm.value()->modules.begin(), it);
            if (perm_idx != idx) {
                LOG_WARNING(Render_Vulkan,
                            "Cached permutation {} of {}_{:x} conflicts with index {}, skipping "
                            "preload",
                            perm_idx, program->info.hw_stage, program->info.pgm_hash, idx);
                return false;
            }
            module = it->module;
        } else {
            module = CompileSPV(VolumetricLight::ModuleCode(it_pgm.value()->info, spv),
                                instance.GetDevice());
        }
    }
    it_pgm.value()->InsertPermut(module, std::move(spec), perm_idx);

    sel.infos[stage] = &it_pgm.value()->info;
    sel.modules[stage] = module;

    return true;
}

bool PipelineCache::CheckCacheProfile() {
    if (!EmulatorSettings.IsPipelineCacheEnabled()) {
        return false;
    }

    Storage::DataBase::Instance().Open();

    // Check if cache is compatible
    std::vector<u8> profile_data{};
    Storage::DataBase::Instance().Load(Storage::BlobType::ShaderProfile, "profile", profile_data);
    if (profile_data.empty()) {
        Storage::DataBase::Instance().FinishPreload();

        profile_data.resize(sizeof(profile));
        std::memcpy(profile_data.data(), &profile, sizeof(profile));
        Storage::DataBase::Instance().Save(Storage::BlobType::ShaderProfile, "profile",
                                           std::move(profile_data));
        return false;
    }
    if (profile_data.size() != sizeof(Shader::Profile)) {
        LOG_WARNING(Render, "Pipeline cache profile has unexpected size ({} != {})",
                    profile_data.size(), sizeof(Shader::Profile));
    }
    Shader::Profile cached_profile{};
    if (profile_data.size() == sizeof(Shader::Profile)) {
        std::memcpy(&cached_profile, profile_data.data(), sizeof(cached_profile));
    }
    if (profile_data.size() != sizeof(Shader::Profile) || cached_profile != profile) {
        // gow3: upstream closed the cache for the session here, so it was never rewritten
        // and every later session compiled every shader again (stutters on each new area).
        // Start a fresh cache for this build and GPU instead.
        LOG_WARNING(Render, "Pipeline cache isn't compatible with current system: rebuilding it");
        // gow3 21 Oct 2026: a profile of the same build but another GPU (hybrid laptops) is kept
        // aside instead, and this GPU's own cache comes back if it was kept (SwapCache).
        if (profile_data.size() == sizeof(Shader::Profile)) {
            const bool restored = Storage::DataBase::Instance().SwapCache(
                [&](const std::vector<u8>& data) {
                    Shader::Profile stored{};
                    if (data.size() != sizeof(stored)) {
                        return false;
                    }
                    std::memcpy(&stored, data.data(), sizeof(stored));
                    return stored == profile;
                });
            if (restored) {
                return true;
            }
        } else {
            Storage::DataBase::Instance().Clear();
        }
        Storage::DataBase::Instance().FinishPreload();
        profile_data.resize(sizeof(profile));
        std::memcpy(profile_data.data(), &profile, sizeof(profile));
        Storage::DataBase::Instance().Save(Storage::BlobType::ShaderProfile, "profile",
                                           std::move(profile_data));
        return false;
    }
    return true;
}

void PipelineCache::WarmUp(const std::function<void(u32, u32)>& progress) {
    WarmUpImpl(progress, 0);
}

void PipelineCache::WarmUpImpl(const std::function<void(u32, u32)>& progress, u32 override_threads,
                               u32* out_loaded, u32* out_total) {
    if (!CheckCacheProfile()) {
        return;
    }

    FindCrowdedShaders();
    u32 num_pipelines{};
    u32 num_total_pipelines{};
    const u32 expected =
        u32(Storage::DataBase::Instance().CountBlobs(Storage::BlobType::PipelineKey));
    const auto started = std::chrono::steady_clock::now();
    const u32 warmup_threads = override_threads ? override_threads : WarmupPool::Threads();
    std::unique_ptr<WarmupPool> pool;
    if (warmup_threads) {
        pool = std::make_unique<WarmupPool>(warmup_threads);
        warmup_pool = pool.get();
    }
    // In parallel mode the screen follows the pipelines built, not the ones read.
    const auto report = [&] {
        if (progress) {
            const u32 done = pool ? pool->built + pool->failed : num_total_pipelines;
            progress(done, std::max(expected, num_total_pipelines));
        }
    };

    Storage::DataBase::Instance().ForEachBlob(
        Storage::BlobType::PipelineKey, [&](std::vector<u8>&& data) {
            ++num_total_pipelines;
            report();

            // gow3 (SpartanPort c22329f): a damaged record is skipped, and the stage selection
            // it left half filled is cleared.
            try {
                Serialization::Archive ar{std::move(data)};
                Serialization::Reader pldata{ar};

                u32 version{};
                pldata.Read(version);
                if (version != Serialization::PipelineKeyVersion) {
                    return;
                }

                u32 is_compute{};
                pldata.Read(is_compute);

                bool result{};
                if (is_compute) {
                    result = LoadComputePipeline(ar);
                } else {
                    result = LoadGraphicsPipeline(ar);
                }

                if (result) {
                    ++num_pipelines;
                }
            } catch (const std::exception&) {
                sel.infos.fill(nullptr);
                sel.modules.fill(nullptr);
                sel.fetch_shader.reset();
            }
        });

    if (pool) {
        pool->Wait(report);
        warmup_pool = nullptr;
        // Every slot was reserved by the loaders; the ones whose build failed stay out.
        for (auto& [key, pipeline] : warmup_graphics) {
            graphics_pipelines[key] = std::move(pipeline);
        }
        for (auto& [key, pipeline] : warmup_compute) {
            compute_pipelines[key] = std::move(pipeline);
        }
        for (auto it = graphics_pipelines.begin(); it != graphics_pipelines.end();) {
            it = it->second ? std::next(it) : graphics_pipelines.erase(it);
        }
        for (auto it = compute_pipelines.begin(); it != compute_pipelines.end();) {
            it = it->second ? std::next(it) : compute_pipelines.erase(it);
        }
        num_pipelines -= pool->failed;
        warmup_graphics.clear();
        warmup_compute.clear();
        pool.reset();
    }
    std::printf("Pipeline warm-up: %u of %u pipelines in %.2f s (%u threads)\n", num_pipelines,
                num_total_pipelines,
                std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count(),
                warmup_threads);
    LOG_INFO(Render, "Preloaded {} pipelines", num_pipelines);
    ReportPipelineBinaryCache();
    if (num_total_pipelines > num_pipelines) {
        LOG_WARNING(Render, "{} stale pipelines were found. Consider re-generating the cache",
                    num_total_pipelines - num_pipelines);
    }
    if (out_loaded) {
        *out_loaded = num_pipelines;
    }
    if (out_total) {
        *out_total = num_total_pipelines;
    }

    Storage::DataBase::Instance().FinishPreload();
}

bool PipelineCache::TryLoadCachedProgram(u64 pgm_hash) {
    auto& db = Storage::DataBase::Instance();
    if (!db.IsOpened() || !db.ConcurrentReads() || IsCrowdedShader(pgm_hash)) {
        return false;
    }
    std::unique_ptr<Program> program;
    for (size_t perm_idx = 0; perm_idx < Program::MaxPermutations; ++perm_idx) {
        const u64 perm_hash = HashCombine(pgm_hash, perm_idx);
        const auto meta_name = fmt::format("{:#018x}", perm_hash);
        if (!db.Exists(Storage::BlobType::ShaderMeta, meta_name)) {
            break;
        }
        std::vector<u8> meta_blob;
        db.Load(Storage::BlobType::ShaderMeta, meta_name, meta_blob);
        if (meta_blob.empty()) {
            break;
        }
        auto stage_info = std::make_unique<Shader::Info>();
        Shader::StageSpecialization spec{};
        spec.info = stage_info.get();
        std::optional<Shader::Gcn::FetchShaderData> fetch_unused;
        size_t file_perm_idx{};
        u64 binary_hash{};
        bool meta_ok = false;
        try {
            Serialization::Archive ar{std::move(meta_blob)};
            meta_ok = LoadShaderMeta(ar, *stage_info, fetch_unused, spec, file_perm_idx,
                                     binary_hash);
        } catch (const std::exception&) {
            meta_ok = false;
        }
        if (!meta_ok || file_perm_idx != perm_idx || stage_info->pgm_hash != pgm_hash) {
            break;
        }
        std::vector<u32> spv;
        db.Load(Storage::BlobType::ShaderBinary,
                Serialization::ShaderBinaryName(pgm_hash, perm_idx), spv);
        if (spv.empty() || !BinaryMatchesMeta(spv, binary_hash, pgm_hash, perm_idx) ||
            StaleRenderSize(*stage_info, spv)) {
            break;
        }
        const vk::ShaderModule module = CompileSPV(VolumetricLight::ModuleCode(*stage_info, spv),
                                                   instance.GetDevice());
        if (!program) {
            program = std::make_unique<Program>();
            program->info = *stage_info;
            program->info_template = std::make_unique<Shader::Info>(program->info);
        }
        spec.info = &program->info;
        program->InsertPermut(module, std::move(spec), perm_idx);
    }
    if (!program || program->modules.empty()) {
        on_demand_shader_misses.fetch_add(1, std::memory_order_relaxed);
        return false;
    }
    std::unique_lock lk{programs_mutex};
    if (program_cache.try_emplace(pgm_hash, std::move(program)).second) {
        on_demand_shader_hits.fetch_add(1, std::memory_order_relaxed);
        return true;
    }
    return false;
}

namespace {
Shader::Gcn::FetchShaderSnapshot MakeOfflineFetchSnapshot(const Shader::Info& info,
                                                          const Shader::StageSpecialization& spec) {
    Shader::Gcn::FetchShaderSnapshot snap;
    snap.info = &info;
    snap.fetch = spec.fetch_shader_data;
    if (snap.fetch) {
        snap.buffers.resize(snap.fetch->attributes.size());
        for (size_t i = 0; i < snap.fetch->attributes.size(); ++i) {
            AmdGpu::Buffer buf = AmdGpu::Buffer::Null();
            buf.num_records = 1;
            buf.data_format = static_cast<u32>(AmdGpu::DataFormat::Format32_32_32_32);
            if (i < spec.vs_attribs.size()) {
                const auto& attr = spec.vs_attribs[i];
                switch (attr.num_class) {
                case AmdGpu::NumberClass::Sint:
                    buf.num_format = static_cast<u32>(AmdGpu::NumberFormat::Sint);
                    break;
                case AmdGpu::NumberClass::Uint:
                    buf.num_format = static_cast<u32>(AmdGpu::NumberFormat::Uint);
                    break;
                default:
                    buf.num_format = static_cast<u32>(AmdGpu::NumberFormat::Float);
                    break;
                }
                buf.dst_sel_x = static_cast<u32>(attr.dst_select.r);
                buf.dst_sel_y = static_cast<u32>(attr.dst_select.g);
                buf.dst_sel_z = static_cast<u32>(attr.dst_select.b);
                buf.dst_sel_w = static_cast<u32>(attr.dst_select.a);
            } else {
                buf.num_format = static_cast<u32>(AmdGpu::NumberFormat::Float);
            }
            snap.buffers[i] = buf;
        }
    }
    return snap;
}
} // namespace

void PipelineCache::ConfigureHeadlessCache(const std::filesystem::path& cache_root,
                                           const std::string& serial) {
    std::error_code ec;
    std::filesystem::create_directories(cache_root / serial, ec);
    Common::ElfInfo::Instance().SetHeadlessSerial(serial);
    Common::FS::SetUserPath(Common::FS::PathType::CacheDir, cache_root);
}

static u64 AvailableSystemMemoryMiB() {
#ifdef _WIN32
    MEMORYSTATUSEX st{};
    st.dwLength = sizeof(st);
    if (GlobalMemoryStatusEx(&st)) {
        return static_cast<u64>(st.ullAvailPhys >> 20);
    }
    return 0;
#elif defined(__linux__)
    std::ifstream mem("/proc/meminfo");
    std::string key;
    u64 kb = 0;
    std::string unit;
    while (mem >> key >> kb >> unit) {
        if (key == "MemAvailable:") {
            return kb >> 10;
        }
    }
    return 0;
#else
    return 0;
#endif
}

static u32 OfflineWorkerCount(u32 requested_threads) {
    if (const char* env = std::getenv("GOW3_PRECOMPILE_THREADS"); env && *env) {
        if (const int forced = std::atoi(env); forced > 0) {
            return std::clamp<u32>(static_cast<u32>(forced), 1u, 16u);
        }
    }
    if (requested_threads > 0) {
        return std::clamp<u32>(requested_threads, 1u, 16u);
    }
    const u32 cores = std::max(1u, std::thread::hardware_concurrency());
    // Scale up cleanly on higher-core CPUs while leaving 1-2 threads for the desktop/OS.
    u32 by_cpu = cores <= 2 ? 1u : (cores <= 4 ? cores - 1u : cores - 2u);
    by_cpu = std::clamp<u32>(by_cpu, 1u, 12u);
    const u64 avail_mb = AvailableSystemMemoryMiB();
    if (avail_mb > 0) {
        const u32 by_ram = std::max<u32>(1u, static_cast<u32>(avail_mb / 640u));
        by_cpu = std::min(by_cpu, by_ram);
    }
    return std::max(1u, by_cpu);
}

PipelineCache::OfflineWarmStats PipelineCache::WarmCacheOffline(const OfflineWarmOptions& opt) {
    OfflineWarmStats stats{};
    auto& db = Storage::DataBase::Instance();
    db.Open();
    if (!db.IsOpened()) {
        return stats;
    }

    std::vector<u8> profile_data;
    db.Load(Storage::BlobType::ShaderProfile, "profile", profile_data);
    bool profile_changed = profile_data.size() != sizeof(Shader::Profile);
    if (!profile_changed) {
        Shader::Profile stored{};
        std::memcpy(&stored, profile_data.data(), sizeof(stored));
        profile_changed = stored != profile;
    }

    if ((profile_changed && opt.migrate_profile) || opt.retranslate_stale) {
        std::vector<std::string> meta_names;
        db.ForEachBlobName(Storage::BlobType::ShaderMeta,
                           [&](const std::string& name) { meta_names.push_back(name); });
        const u32 total_metas = static_cast<u32>(meta_names.size());
        if (opt.retranslate_progress && total_metas > 0) {
            opt.retranslate_progress(0, total_metas);
        }
        auto offline_pools = std::make_unique<Shader::Pools>();
        u32 pool_iters = 0;
        for (const auto& name : meta_names) {
            ++stats.metas_scanned;
            if (opt.retranslate_progress) {
                opt.retranslate_progress(static_cast<u32>(stats.metas_scanned), total_metas);
            }
            std::vector<u8> meta_blob;
            db.Load(Storage::BlobType::ShaderMeta, name, meta_blob);
            if (meta_blob.empty()) {
                ++stats.retranslate_failed;
                continue;
            }
            Shader::Info raw_info{};
            Shader::StageSpecialization raw_spec{};
            raw_spec.info = &raw_info;
            size_t perm_idx{};
            u64 binary_hash{};
            bool has_tail = false, has_dma = false, has_uniform = false;
            u8 eligible = 0, applied = 1, dma_compile = 0, lds_bounds = 0, uniform_barriers = 0;
            u8 cube_gradients = 0;
            bool parsed = false;
            try {
                Serialization::Archive ar{std::move(meta_blob)};
                parsed = DecodeRawShaderMeta(ar, raw_info, raw_spec, perm_idx, binary_hash,
                                             has_tail, has_dma, has_uniform, eligible, applied,
                                             dma_compile, lds_bounds, uniform_barriers,
                                             cube_gradients);
            } catch (const std::exception&) {
                parsed = false;
            }
            if (!parsed) {
                ++stats.retranslate_failed;
                continue;
            }
            std::vector<u32> cur_spv;
            db.Load(Storage::BlobType::ShaderBinary,
                    Serialization::ShaderBinaryName(raw_info.pgm_hash, perm_idx), cur_spv);
            const bool spv_ok =
                !cur_spv.empty() &&
                (binary_hash == 0 ||
                 XXH3_64bits(cur_spv.data(), cur_spv.size() * sizeof(u32)) == binary_hash);
            const bool stale_size = spv_ok && StaleRenderSize(raw_info, cur_spv);
            const bool stale_flags =
                (raw_info.sw_stage == Shader::SwStage::Compute &&
                 ((lds_bounds != 0) != Shader::Optimization::SharedMemoryBounds(raw_info.pgm_hash) ||
                  !has_uniform ||
                  (uniform_barriers != 0) != Shader::Optimization::UniformBarriersOn())) ||
                (Serialization::ReadsCubeMap(raw_info, raw_spec) &&
                 cube_gradients != Serialization::CubeGradientsRecord());
            if (!profile_changed && spv_ok && !stale_size && !stale_flags) {
                continue;
            }
            const auto gcn_code =
                opt.lookup_gcn ? opt.lookup_gcn(raw_info.pgm_hash, raw_info.hw_stage)
                               : std::span<const u32>{};
            if (gcn_code.empty() || raw_spec.runtime_info.hw.vs.motion_vectors) {
                ++stats.retranslate_skipped;
                continue;
            }
            std::array<u32, Shader::ShaderParams::NumShaderUserData> ud_copy{};
            const size_t copy_dw = std::min(ud_copy.size(), raw_info.flattened_ud_buf.size());
            std::copy_n(raw_info.flattened_ud_buf.data(), copy_dw, ud_copy.data());
            Shader::ShaderParams params{
                .user_data = ud_copy,
                .code = gcn_code,
                .hash = raw_info.pgm_hash,
            };
            Shader::Info work_info{raw_info.hw_stage, raw_info.sw_stage, params};
            work_info.offline_flatbuf = true;
            work_info.flattened_ud_buf = raw_info.flattened_ud_buf;
            work_info.pgm_base = raw_info.pgm_base;
            if (raw_info.has_fetch_shader && !raw_spec.fetch_shader_data) {
                ++stats.retranslate_skipped;
                continue;
            }
            std::optional<Shader::Gcn::FetchShaderSnapshot> snap;
            std::optional<Shader::Gcn::ScopedFetchShaderSnapshot> snap_scope;
            if (raw_info.has_fetch_shader && raw_spec.fetch_shader_data) {
                snap.emplace(MakeOfflineFetchSnapshot(work_info, raw_spec));
                snap_scope.emplace(*snap);
            }
            Shader::RuntimeInfo rt = raw_spec.runtime_info;
            Shader::Backend::Bindings binding = raw_spec.start;
            Shader::Backend::Bindings start_binding = raw_spec.start;
            if ((++pool_iters & 127u) == 0) {
                offline_pools = std::make_unique<Shader::Pools>();
            } else {
                offline_pools->ReleaseContents();
            }
            const auto ir =
                Shader::TranslateProgram(gcn_code, *offline_pools, work_info, rt, profile);
            if (work_info.translation_failed ||
                (has_tail || !raw_spec.buffers.empty() || !raw_spec.images.empty()) &&
                    (work_info.buffers.size() != raw_info.buffers.size() ||
                     work_info.images.size() != raw_info.images.size() ||
                     work_info.samplers.size() != raw_info.samplers.size())) {
                ++stats.retranslate_failed;
                continue;
            }
            auto new_spv = Shader::Backend::SPIRV::EmitSPIRV(profile, rt, ir, binding);
            Shader::StageSpecialization new_spec{work_info, rt, profile, start_binding};
            const u64 perm_hash = HashCombine(work_info.pgm_hash, perm_idx);
            RegisterShaderBinary(std::move(new_spv), work_info.pgm_hash, perm_idx);
            RegisterShaderMeta(work_info, new_spec.fetch_shader_data, new_spec, perm_hash,
                               perm_idx);
            ++stats.retranslated;
        }
    }

    if (profile_changed) {
        std::vector<u8> new_prof(sizeof(profile));
        std::memcpy(new_prof.data(), &profile, sizeof(profile));
        db.Save(Storage::BlobType::ShaderProfile, "profile", std::move(new_prof));
        stats.profile_updated = true;
    }
    db.Flush(std::chrono::seconds(120));

    std::vector<std::string> key_priority;
    if (opt.pack_blobs) {
        for (const auto& name : ReadWarmupOrder()) {
            key_priority.push_back(name + ".key");
        }
    }

    if (opt.warm_pipelines) {
        const u32 default_threads = OfflineWorkerCount(opt.threads);
        u32 loaded = 0, total = 0;
        WarmUpImpl(opt.progress, default_threads, &loaded, &total);
        stats.pipelines_warmed = loaded;
        stats.pipelines_total = total;
        SyncDriverPipelineCache();
        stats.driver_cache_bytes = driver_cache_saved_size.load();
    } else if (!driver_cache_file.empty()) {
        SyncDriverPipelineCache();
        stats.driver_cache_bytes = driver_cache_saved_size.load();
    }

    db.Flush(std::chrono::seconds(120));
    db.Close();

    if (opt.pack_blobs && !EmulatorSettings.IsPipelineCacheArchived()) {
        const auto cache_dir = Common::FS::GetUserPath(Common::FS::PathType::CacheDir) /
                               std::string{Common::ElfInfo::Instance().GameSerial()};
        const auto s_res = Storage::BlobPack::PackDirectory(
            cache_dir, "shaders.pack",
            [](std::string_view file) {
                return file.ends_with(".meta") || file.ends_with(".spv") || file.ends_with(".key");
            },
            key_priority);
        stats.shaders_packed = s_res.entries;
        const auto b_res = Storage::BlobPack::PackDirectory(
            cache_dir / "pipeline-binaries", "binaries.pack",
            [](std::string_view file) { return file.ends_with(".bin"); });
        stats.binaries_packed = b_res.entries;
    }
    return stats;
}

void PipelineCache::StartOnDemand() {
    CheckCacheProfile();
    Storage::DataBase::Instance().FinishPreload();
    std::printf("Pipeline startup: on demand, no bulk warm-up\n");
}

// gow3: one cached shader stage read by the background warm-up, shared by every cached
// pipeline that uses it. A pool thread fills it; the GPU thread merges it into program_cache
// once (MergeWarmStage).
struct PipelineCache::WarmStage {
    vk::Device device;
    std::unique_ptr<Program> program;
    Shader::StageSpecialization spec{};
    std::optional<Shader::Gcn::FetchShaderData> fetch;
    size_t perm_idx{};
    vk::ShaderModule module{};
    std::once_flag loaded; ///< the first reader that needs it reads it; the others wait
    // GPU thread, from the merge on.
    bool merged = false;
    bool module_kept = false;           ///< the module now belongs to a Program
    const Shader::Info* info = nullptr; ///< null: not usable (read failed or conflict)
    vk::ShaderModule result{};

    ~WarmStage() {
        if (module && !module_kept) {
            device.destroyShaderModule(module);
        }
    }
};

// gow3: StartBackgroundWarmUp. The pool reads the store and builds the pipelines at low
// priority; the GPU thread merges the stages and publishes the pipelines a few at a time.
struct PipelineCache::BackgroundWarmup {
    struct Entry {
        std::chrono::steady_clock::time_point queued;
        bool compute = false;
        GraphicsPipelineKey graphics_key{};
        ComputePipelineKey compute_key{};
        GraphicsPipeline::SerializationSupport sdata{};
        std::array<std::shared_ptr<WarmStage>, MaxShaderStages> stages{};
    };
    struct Built {
        GraphicsPipelineKey graphics_key{};
        ComputePipelineKey compute_key{};
        std::unique_ptr<GraphicsPipeline> graphics;
        std::unique_ptr<ComputePipeline> compute;
    };

    std::unordered_map<u64, std::shared_ptr<WarmStage>> stages; ///< readers, under stages_mutex
    std::mutex stages_mutex;
    std::vector<std::string> order; ///< PipelineKey names, in reading order
    std::atomic<size_t> next_read{0};
    std::atomic<u32> readers_running{0};
    std::chrono::steady_clock::time_point reader_started{};
    WarmupInbox<Entry> read;
    WarmupInbox<Built> built;
    std::atomic<u32> total{0}, done{0};
    std::atomic<bool> reading{true}, stopping{false};
    std::atomic<u64> reader_ns{0}, entry_ns{0}, shader_io_ns{0}, module_ns{0};
    std::atomic<u64> read_queue_ns{0}, build_queue_ns{0}, build_ns{0};
    std::atomic<u32> entries{0}, modules{0}, submitted{0}, completed{0};
    std::atomic<u32> in_order{0}; ///< read first, in the last session's order of use
    u64 pump_ns = 0, pump_max_ns = 0, pump_gap_max_ns = 0;
    u32 batches = 0;
    bool finished = false;
    u32 loaded = 0, threads = 0, readers = 1;
    std::chrono::steady_clock::time_point started, last_batch;
    std::chrono::steady_clock::time_point last_pump{}, last_report{};
    std::unique_ptr<WarmupPool> pool; ///< last: its jobs use the members above
};

bool PipelineCache::StartBackgroundWarmUp() {
    if (!Storage::DataBase::Instance().ConcurrentReads()) {
        return false;
    }
    if (!CheckCacheProfile()) {
        return true; // nothing cached yet
    }
    background = new BackgroundWarmup;
    auto& warm = *background;
    warm.started = std::chrono::steady_clock::now();
    warm.threads = WarmupThreadCount(std::max(1u, std::thread::hardware_concurrency()));
    // gow3 19 Nov 2026: restoring pipeline binaries, the NVIDIA driver serializes the work: the
    // warm-up took 49-51 s with 6, 3 or 2 threads (13,290 pipelines, GTX 1050 Ti), each restore
    // 17.9, 7.8 and 5.4 ms; six threads only kept four more cores busy while the game started
    // (gameplay 46.2 vs 47.0 FPS). With binaries two threads; compiling (no binaries: Intel, AMD
    // APUs) keeps the count above. GOW3_WARMUP_THREADS=<n> sets it; 0: the count above with
    // binaries too (as before).
    const char* threads_env = std::getenv("GOW3_WARMUP_THREADS");
    const bool old_count = threads_env && threads_env[0] == '0' && !threads_env[1];
    if (!old_count && instance.GetPipelineBinaryGlobalKey().keySize != 0) {
        warm.threads = std::min(warm.threads, 2u);
    }
    if (threads_env && std::atoi(threads_env) > 0) {
        warm.threads = std::clamp(u32(std::atoi(threads_env)), 1u, 16u);
    }
    warm.pool = std::make_unique<WarmupPool>(warm.threads, true);
    // The first job reads the whole store; with one thread the builds queue behind it.
    warm.pool->Push([this, &warm] {
        const auto reader_started = std::chrono::steady_clock::now();
        auto& db = Storage::DataBase::Instance();
        FindCrowdedShaders();
        // gow3 25 Oct 2026: the pipelines the game used last come first (SaveWarmupOrder). In
        // directory order the ones a start needs (menu, the area of the save) were spread over
        // the whole read (~16 s), and the game built ~100 of them itself in its first seconds
        // (frames of 40-130 ms).
        std::vector<std::string> names;
        db.ForEachBlobName(Storage::BlobType::PipelineKey,
                           [&](const std::string& name) { names.push_back(name); });
        warm.total = u32(names.size());
        previous_warm_order = ReadWarmupOrder();
        std::unordered_set<std::string> unread{names.begin(), names.end()};
        std::vector<std::string> order;
        order.reserve(names.size());
        for (const auto& name : previous_warm_order) {
            if (unread.erase(name)) {
                order.push_back(name);
            }
        }
        warm.in_order = u32(order.size());
        // gow3 19 Nov 2026: only the 1,000 pipelines used last are warmed up; the others load
        // on demand when the game first uses them (as GOW3_ON_DEMAND_PIPELINES=1). A session
        // uses ~520 of the ~13,700 cached. Walking route, GTX 1050 Ti, 16 GB, 2 runs each:
        // all warmed 23-25 GB private, 44-48 FPS, worst frames 357-436 ms, warm-up ~50 s; on
        // demand only 5.3 GB, 52 FPS, 644-728 ms; the last 1,000 6.2 GB, 52-53 FPS,
        // 152-191 ms, warm-up ~4 s (the last 2,500: 8 GB, no better). GOW3_WARMUP_LIMIT=<n>
        // sets the count, 0 warms up every cached pipeline as before.
        static const size_t limit = [] {
            const char* env = std::getenv("GOW3_WARMUP_LIMIT");
            return env && *env ? size_t(std::strtoull(env, nullptr, 10)) : size_t{1000};
        }();
        if (limit) {
            if (order.size() > limit) {
                order.resize(limit);
            }
            warm.in_order = u32(order.size());
            warm.total = u32(order.size());
        } else {
            for (auto& name : names) {
                if (unread.contains(name)) {
                    order.push_back(std::move(name));
                }
            }
        }
        warm.order = std::move(order);
        warm.reader_started = reader_started;
        previous_warm_order_read = true;
        // gow3 26 Oct 2026: several readers (half the pool, GOW3_WARMUP_READERS=<n>): one read
        // only ~280-400 entries a second while the game loaded (two small files per new shader
        // stage, ~2.8 ms each), and the session's first pipelines waited behind it.
        static const u32 readers_wanted = [] {
            const char* env = std::getenv("GOW3_WARMUP_READERS");
            return env && *env ? u32(std::strtoul(env, nullptr, 10)) : 0u;
        }();
        const u32 readers = std::clamp(readers_wanted ? readers_wanted : warm.threads / 2, 1u,
                                       warm.threads);
        warm.readers = readers;
        warm.readers_running = readers;
        for (u32 i = 1; i < readers; ++i) {
            warm.pool->Push([this, &warm] {
                ReadWarmEntries(warm);
                return true;
            });
        }
        ReadWarmEntries(warm);
        return true;
    });
    std::printf("Pipeline warm-up: loading in the background (%u threads)\n", warm.threads);
    return true;
}

void PipelineCache::ReadWarmEntries(BackgroundWarmup& warm) {
    auto& db = Storage::DataBase::Instance();
    for (size_t i = warm.next_read.fetch_add(1, std::memory_order_relaxed); i < warm.order.size();
         i = warm.next_read.fetch_add(1, std::memory_order_relaxed)) {
        if (warm.stopping.load(std::memory_order_relaxed)) {
            break;
        }
        std::vector<u8> data;
        db.Load(Storage::BlobType::PipelineKey, warm.order[i], data);
        if (!data.empty()) {
            // gow3: a damaged record is skipped; the reader keeps going.
            try {
                ReadWarmEntry(warm, std::move(data));
            } catch (const std::exception&) {
                warm.done.fetch_add(1, std::memory_order_relaxed);
            }
        }
    }
    // The last reader ends the reading (the GPU thread waits for `reading` to finish up).
    if (warm.readers_running.fetch_sub(1, std::memory_order_acq_rel) == 1) {
        {
            std::scoped_lock lock{warm.stages_mutex};
            warm.stages.clear();
        }
        warm.reader_ns = ElapsedNs(warm.reader_started);
        warm.reading = false;
    }
}

void PipelineCache::ReadWarmEntry(BackgroundWarmup& warm, std::vector<u8>&& data) {
    const auto entry_started = std::chrono::steady_clock::now();
    SCOPE_EXIT { warm.entry_ns += ElapsedNs(entry_started); ++warm.entries; };
    const auto skip = [&] { warm.done.fetch_add(1, std::memory_order_relaxed); };
    Serialization::Archive ar{std::move(data)};
    Serialization::Reader pldata{ar};
    u32 version{};
    pldata.Read(version);
    if (version != Serialization::PipelineKeyVersion) {
        return skip();
    }
    u32 is_compute{};
    pldata.Read(is_compute);

    BackgroundWarmup::Entry entry{};
    entry.compute = is_compute != 0;
    std::array<u64, MaxShaderStages> hashes{};
    if (entry.compute) {
        entry.compute_key.Deserialize(ar);
        ComputePipeline::SerializationSupport sdata{};
        sdata.Deserialize(ar);
        hashes[0] = entry.compute_key.value;
    } else {
        entry.graphics_key.Deserialize(ar);
        entry.sdata.Deserialize(ar);
        for (u32 i = 0; i < MaxShaderStages; ++i) {
            hashes[i] = entry.graphics_key.stage_hashes[i];
        }
    }

    auto& db = Storage::DataBase::Instance();
    for (u32 i = 0; i < MaxShaderStages; ++i) {
        if (!hashes[i]) {
            continue;
        }
        std::shared_ptr<WarmStage> stage;
        {
            std::scoped_lock lock{warm.stages_mutex};
            auto& slot = warm.stages[hashes[i]];
            if (!slot) {
                slot = std::make_shared<WarmStage>();
            }
            stage = slot;
        }
        std::call_once(stage->loaded, [&] {
            stage->device = instance.GetDevice();
            stage->program = std::make_unique<Program>();
            stage->spec.info = &stage->program->info;
            const auto io_started = std::chrono::steady_clock::now();
            u64 module_time = 0;
            std::vector<u8> meta_blob;
            db.Load(Storage::BlobType::ShaderMeta, fmt::format("{:#018x}", hashes[i]), meta_blob);
            if (!meta_blob.empty()) {
                Serialization::Archive meta_ar{std::move(meta_blob)};
                u64 binary_hash{};
                // gow3: a damaged meta leaves the stage unusable (no module), not thrown out of
                // call_once to every record that shares it.
                bool meta_ok = false;
                try {
                    meta_ok = LoadShaderMeta(meta_ar, stage->program->info, stage->fetch,
                                             stage->spec, stage->perm_idx, binary_hash);
                } catch (const std::exception&) {
                }
                if (meta_ok && !IsCrowdedShader(stage->program->info.pgm_hash)) {
                    std::vector<u32> spv;
                    db.Load(Storage::BlobType::ShaderBinary,
                            Serialization::ShaderBinaryName(stage->program->info.pgm_hash,
                                                            stage->perm_idx),
                            spv);
                    if (!spv.empty() &&
                        BinaryMatchesMeta(spv, binary_hash, stage->program->info.pgm_hash,
                                          stage->perm_idx) &&
                        !StaleRenderSize(stage->program->info, spv)) {
                        const auto module_started = std::chrono::steady_clock::now();
                        stage->module = CompileSPV(
                            VolumetricLight::ModuleCode(stage->program->info, spv), stage->device);
                        module_time = ElapsedNs(module_started);
                        warm.module_ns += module_time;
                        ++warm.modules;
                    }
                }
            }
            warm.shader_io_ns += ElapsedNs(io_started) - module_time;
            if (!stage->module) {
                stage->merged = true; // unusable: info stays null
            }
        });
        entry.stages[i] = stage;
    }
    entry.queued = std::chrono::steady_clock::now();
    warm.read.Push(std::move(entry));
}

bool PipelineCache::MergeWarmStage(WarmStage& stage) {
    stage.merged = true;
    const u64 hash = stage.program->info.pgm_hash;
    const auto it_pgm = program_cache.find(hash);
    if (it_pgm == program_cache.end()) {
        Program* program = stage.program.get();
        program->InsertPermut(stage.module, std::move(stage.spec), stage.perm_idx);
        program_cache.emplace(hash, std::move(stage.program));
        stage.module_kept = true;
        stage.result = stage.module;
        stage.info = &program->info;
        return true;
    }
    // The game already uses this shader: its permutations are the ones that count.
    Program& program = *it_pgm->second;
    if (program.pending) {
        return false; // the game is compiling a permutation that takes the next index
    }
    const auto it = std::ranges::find(program.modules, stage.spec, &Program::Module::spec);
    if (it != program.modules.end()) {
        if (size_t(std::distance(program.modules.begin(), it)) != stage.perm_idx) {
            return false;
        }
        stage.result = it->module;
    } else {
        if (stage.perm_idx < program.modules.size() && program.modules[stage.perm_idx].module) {
            return false;
        }
        stage.spec.info = &program.info;
        program.InsertPermut(stage.module, std::move(stage.spec), stage.perm_idx);
        stage.module_kept = true;
        stage.result = stage.module;
    }
    stage.info = &program.info;
    return true;
}

void PipelineCache::PumpWarmUp() {
    if (!background || background->finished) {
        return;
    }
    auto& warm = *background;
    using namespace std::chrono_literals;
    const auto pump_started = std::chrono::steady_clock::now();
    if (warm.last_pump.time_since_epoch().count()) {
        warm.pump_gap_max_ns = std::max(warm.pump_gap_max_ns,
            u64(std::chrono::duration_cast<std::chrono::nanoseconds>(
                    pump_started - warm.last_pump).count()));
    }
    warm.last_pump = pump_started;
    SCOPE_EXIT {
        const auto ns = ElapsedNs(pump_started);
        warm.pump_ns += ns;
        warm.pump_max_ns = std::max(warm.pump_max_ns, ns);
    };

    // Built pipelines: the first one ready for a key wins (the game may have compiled it).
    for (auto& built : warm.built.Take(64)) {
        const bool kept =
            built.graphics
                ? PublishFirst(graphics_pipelines, built.graphics_key, std::move(built.graphics))
                : PublishFirst(compute_pipelines, built.compute_key, std::move(built.compute));
        warm.loaded += kept;
        warm.done.fetch_add(1, std::memory_order_relaxed);
    }

    const auto now = std::chrono::steady_clock::now();
    if (now - warm.last_batch < 4ms) {
        return;
    }
    warm.last_batch = now;
    ++warm.batches;
    const u32 done = warm.done + warm.pool->failed;
    Gow3Overlay::SetBackgroundLoading(done, std::max(warm.total.load(), done));

    static const std::array<Shader::RuntimeInfo, MaxShaderStages> no_runtime_infos{};
    for (auto& entry : warm.read.Take(32)) {
        warm.read_queue_ns += ElapsedNs(entry.queued);
        if (entry.compute ? compute_pipelines.contains(entry.compute_key)
                          : graphics_pipelines.contains(entry.graphics_key)) {
            warm.done.fetch_add(1, std::memory_order_relaxed); // the game compiled it first
            continue;
        }
        std::array<const Shader::Info*, MaxShaderStages> infos{};
        std::array<vk::ShaderModule, MaxShaderStages> modules{};
        std::optional<Shader::Gcn::FetchShaderData> fetch;
        bool usable = true;
        {
            std::unique_lock lock{programs_mutex};
            for (u32 i = 0; i < MaxShaderStages && usable; ++i) {
                if (!entry.stages[i]) {
                    continue;
                }
                auto& stage = *entry.stages[i];
                if (!stage.merged) {
                    MergeWarmStage(stage);
                }
                usable = stage.info != nullptr;
                infos[i] = stage.info;
                modules[i] = stage.result;
                fetch = stage.fetch; // the blocking load keeps the last stage's too
            }
        }
        if (!usable) {
            warm.done.fetch_add(1, std::memory_order_relaxed);
            continue;
        }
        ++warm.submitted;
        warm.pool->Push([this, &warm, queued = std::chrono::steady_clock::now(),
                          compute = entry.compute, graphics_key = entry.graphics_key,
                         compute_key = entry.compute_key, sdata = entry.sdata, infos, modules,
                         fetch]() mutable {
            const auto build_started = std::chrono::steady_clock::now();
            warm.build_queue_ns += ElapsedNs(queued);
            SCOPE_EXIT { warm.build_ns += ElapsedNs(build_started); ++warm.completed; };
            BackgroundWarmup::Built built{graphics_key, compute_key};
            if (compute) {
                ComputePipeline::SerializationSupport compute_data{};
                built.compute = std::make_unique<ComputePipeline>(
                    instance, scheduler, desc_heap, profile, *pipeline_cache, compute_key,
                    *infos[0], modules[0], compute_data, true);
            } else {
                built.graphics = std::make_unique<GraphicsPipeline>(
                    instance, scheduler, desc_heap, profile, graphics_key, *pipeline_cache, infos,
                    no_runtime_infos, fetch, modules, sdata, true);
            }
            warm.built.Push(std::move(built));
            return true;
        });
    }

    if (now - warm.last_report >= 1s) {
        warm.last_report = now;
        std::printf("Warm-up progress: %.2f s, read %u, submitted %u, completed %u, done %u/%u, "
                    "batches %u, reading %u\n",
                    std::chrono::duration<double>(now - warm.started).count(),
                    warm.entries.load(), warm.submitted.load(), warm.completed.load(),
                    warm.done.load(), warm.total.load(), warm.batches, unsigned(warm.reading.load()));
    }

    if (warm.reading || !warm.read.Empty() || !warm.pool->Idle() || !warm.built.Empty()) {
        return;
    }
    std::printf("Pipeline warm-up: %u of %u pipelines in %.2f s in the background (%u threads, "
                "%u reading), %u read first in the order of their last use\n",
                warm.loaded, warm.total.load(),
                std::chrono::duration<double>(now - warm.started).count(), warm.threads,
                warm.readers, warm.in_order.load());
    LOG_INFO(Render, "Preloaded {} pipelines in the background", warm.loaded);
    ReportPipelineBinaryCache();
    std::printf("Warm-up profile: reader wall %.3f s, entries %.3f s, shader IO/meta %.3f s, "
                "modules %.3f s (%u); GPU pump %.3f s, max %.3f ms, gap max %.3f ms, "
                "batches %u; builds %.3f thread-s, read queue %.3f item-s, "
                "build queue %.3f item-s\n",
                warm.reader_ns.load() / 1e9, warm.entry_ns.load() / 1e9,
                warm.shader_io_ns.load() / 1e9, warm.module_ns.load() / 1e9, warm.modules.load(),
                warm.pump_ns / 1e9, warm.pump_max_ns / 1e6, warm.pump_gap_max_ns / 1e6,
                warm.batches, warm.build_ns.load() / 1e9, warm.read_queue_ns.load() / 1e9,
                warm.build_queue_ns.load() / 1e9);
    std::printf("Pipeline binary profile: keys %.3f thread-s, disk/decode/migration %.3f thread-s, "
                "binary handles %.3f thread-s, driver restore %.3f thread-s, "
                "driver compile %.3f thread-s\n",
                binary_key_ns.load() / 1e9, binary_load_ns.load() / 1e9,
                binary_handles_ns.load() / 1e9, binary_restore_ns.load() / 1e9,
                binary_compile_ns.load() / 1e9);
    Storage::DataBase::Instance().ReportPacks();
    // gow3 13 Nov 2026: the packs written from the warm-up's reads, for the next start.
    Storage::DataBase::Instance().FinishPacks();
    extern std::atomic<u64> g_gow3_pipeline_total_ns, g_gow3_pipeline_driver_ns;
    extern std::atomic<u32> g_gow3_pipelines_built;
    const u32 built = std::max(1u, g_gow3_pipelines_built.load());
    std::printf("Pipeline build time: %u graphics pipelines, %.1f ms each (driver %.1f ms, the rest "
                "%.1f ms), %.1f s in all\n",
                built, g_gow3_pipeline_total_ns / 1e6 / built, g_gow3_pipeline_driver_ns / 1e6 / built,
                (g_gow3_pipeline_total_ns - g_gow3_pipeline_driver_ns) / 1e6 / built,
                g_gow3_pipeline_total_ns / 1e9);
    // The idle threads stay parked (StopWarmUp).
    warm.finished = true;
    Gow3Overlay::SetBackgroundLoading(0, 0);
    Storage::DataBase::Instance().FinishPreload();
}

namespace {
constexpr std::string_view WarmupOrderHeader = "gow3 warm-up order 1\n";
} // namespace

// gow3 25 Oct 2026: warmup-order.bin, a text file of PipelineKey blob names, one a line, the
// pipelines used most recently first.
std::vector<std::string> PipelineCache::ReadWarmupOrder() {
    auto& db = Storage::DataBase::Instance();
    std::vector<std::string> names;
    if (!db.Exists(Storage::BlobType::ShaderProfile, "warmup-order")) {
        return names;
    }
    std::vector<u8> data;
    db.Load(Storage::BlobType::ShaderProfile, "warmup-order", data);
    const std::string_view text{reinterpret_cast<const char*>(data.data()), data.size()};
    if (!text.starts_with(WarmupOrderHeader)) {
        return names;
    }
    for (size_t at = WarmupOrderHeader.size(); at < text.size();) {
        const size_t end = std::min(text.find('\n', at), text.size());
        if (end > at) {
            names.emplace_back(text.substr(at, end - at));
        }
        at = end + 1;
    }
    return names;
}

void PipelineCache::NoteWarmupOrder() {
    // Every 4096 lookups a clock read; a save a minute after the warm-up and every minute on.
    if ((++warm_order_calls & 4095) != 0 || (background && !background->finished)) {
        return;
    }
    auto& db = Storage::DataBase::Instance();
    if (!db.IsOpened() || !db.ConcurrentReads()) {
        return;
    }
    const auto now = std::chrono::steady_clock::now();
    if (warm_order_saved == std::chrono::steady_clock::time_point{}) {
        warm_order_saved = now;
        return;
    }
    if (now - warm_order_saved < std::chrono::seconds(60)) {
        return;
    }
    warm_order_saved = now;
    SaveWarmupOrder();
    // gow3 13 Nov 2026: without a background warm-up, the packs written from the reads so far are
    // completed a minute in (blob_pack.h; once a session).
    db.FinishPacks();
    SaveDriverPipelineCache(false);
}

void PipelineCache::SaveWarmupOrder() {
    const auto started = std::chrono::steady_clock::now();
    if (!previous_warm_order_read) {
        previous_warm_order = ReadWarmupOrder();
        previous_warm_order_read = true;
    }
    std::vector<std::pair<u64, std::string>> used;
    used.reserve(graphics_pipelines.size() + compute_pipelines.size());
    for (const auto& [key, pipeline] : graphics_pipelines) {
        if (pipeline && pipeline->last_use) {
            used.emplace_back(pipeline->last_use,
                              fmt::format("g_{:#018x}", std::hash<GraphicsPipelineKey>{}(key)));
        }
    }
    for (const auto& [key, pipeline] : compute_pipelines) {
        if (pipeline && pipeline->last_use) {
            used.emplace_back(pipeline->last_use, fmt::format("c_{:#018x}", key.value));
        }
    }
    std::ranges::stable_sort(used, std::greater{}, &std::pair<u64, std::string>::first);
    // The ones this session did not use keep their place after it.
    std::unordered_set<std::string_view> listed;
    std::string text{WarmupOrderHeader};
    for (const auto& [tick, name] : used) {
        if (listed.insert(name).second) {
            text += name;
            text += '\n';
        }
    }
    u32 kept = 0;
    for (const auto& name : previous_warm_order) {
        if (listed.insert(name).second) {
            text += name;
            text += '\n';
            ++kept;
        }
    }
    Storage::DataBase::Instance().Save(Storage::BlobType::ShaderProfile, "warmup-order",
                                       std::vector<u8>(text.begin(), text.end()));
    static bool reported = false;
    if (!reported) {
        reported = true;
        std::printf("Pipeline warm-up order: %zu used this session, %u kept from before (%.1f ms; "
                    "saved every minute)\n",
                    used.size(), kept, ElapsedNs(started) / 1e6);
    }
}

void PipelineCache::StopWarmUp() {
    if (!background) {
        return;
    }
    background->stopping = true;
    background->pool->Drain();
    // ponytail: leaked with its parked threads (this runs at exit only): a thread that ended
    // while the game ran crashed in ntdll (RtlWakeAllConditionVariable). Join them once the
    // cause is known.
    background = nullptr;
    Gow3Overlay::SetBackgroundLoading(0, 0);
}

void PipelineCache::Sync() {
    StopWarmUp();
    FinishCompilations();
    Storage::DataBase::Instance().Close();
}

namespace {

constexpr std::array<u32, 83> kOfflineDummyFragSpv = {
    0x07230203, 0x00010600, 0x0008000b, 0x0000000c, 0x00000000, 0x00020011, 0x00000001, 0x0006000b,
    0x00000001, 0x4c534c47, 0x6474732e, 0x3035342e, 0x00000000, 0x0003000e, 0x00000000, 0x00000001,
    0x0006000f, 0x00000004, 0x00000004, 0x6e69616d, 0x00000000, 0x00000009, 0x00030010, 0x00000004,
    0x00000007, 0x00030003, 0x00000002, 0x000001c2, 0x00040005, 0x00000004, 0x6e69616d, 0x00000000,
    0x00040005, 0x00000009, 0x5f74756f, 0x006c6f63, 0x00040047, 0x00000009, 0x0000001e, 0x00000000,
    0x00020013, 0x00000002, 0x00030021, 0x00000003, 0x00000002, 0x00030016, 0x00000006, 0x00000020,
    0x00040017, 0x00000007, 0x00000006, 0x00000004, 0x00040020, 0x00000008, 0x00000003, 0x00000007,
    0x0004003b, 0x00000008, 0x00000009, 0x00000003, 0x0004002b, 0x00000006, 0x0000000a, 0x00000000,
    0x0007002c, 0x00000007, 0x0000000b, 0x0000000a, 0x0000000a, 0x0000000a, 0x0000000a, 0x00050036,
    0x00000002, 0x00000004, 0x00000000, 0x00000003, 0x000200f8, 0x00000005, 0x0003003e, 0x00000009,
    0x0000000b, 0x000100fd, 0x00010038,
};

bool OfflineContainsFetchJump(std::span<const u32> code) {
    Shader::Gcn::GcnCodeSlice slice(code.data(), code.data() + code.size());
    Shader::Gcn::GcnDecodeContext decoder;
    while (!slice.atEnd()) {
        const auto inst = decoder.decodeInstruction(slice);
        if (inst.opcode == Shader::Gcn::Opcode::S_SWAPPC_B64) {
            return true;
        }
        if (inst.opcode == Shader::Gcn::Opcode::S_ENDPGM) {
            break;
        }
    }
    return false;
}

} // namespace

PipelineCache::OfflineGcnStats PipelineCache::CompileGcnCorpusOffline(
    std::span<const OfflineGcnEntry> entries, bool create_vk_module, bool create_vk_pipelines,
    const std::function<void(u32 done, u32 total)>& progress, u32 threads,
    bool create_vk_graphics_pipelines) {
    OfflineGcnStats stats{};
    stats.total = entries.size();
    const u32 total_u32 = static_cast<u32>(entries.size());
    if (progress && total_u32 > 0) {
        progress(0, total_u32);
    }

    const vk::Device device = instance.GetDevice();
    const u32 max_push_descriptors = instance.MaxPushDescriptors();
    const vk::PipelineCache compute_cache = StoredPipelineCache();
    const vk::PipelineCache graphics_cache = pipeline_cache ? *pipeline_cache : compute_cache;
    // Keep per-worker ephemeral graphics pipeline caches flushed when they aren't stored on disk
    // so compiling ~49k corpus shaders stays O(1) in Mesa/driver memory instead of ballooning GEM.
    const bool ephemeral_gfx_cache = !pipeline_cache || (*pipeline_cache != compute_cache);

    vk::UniqueShaderModule dummy_vert;
    vk::UniqueShaderModule dummy_frag;
    if (create_vk_pipelines && create_vk_graphics_pipelines && device) {
        vk::ShaderModuleCreateInfo vci{
            .codeSize = sizeof(FS_TRI_VERT),
            .pCode = FS_TRI_VERT,
        };
        if (auto [res, mod] = device.createShaderModuleUnique(vci); res == vk::Result::eSuccess) {
            dummy_vert = std::move(mod);
        }
        vk::ShaderModuleCreateInfo fci{
            .codeSize = kOfflineDummyFragSpv.size() * sizeof(u32),
            .pCode = kOfflineDummyFragSpv.data(),
        };
        if (auto [res, mod] = device.createShaderModuleUnique(fci); res == vk::Result::eSuccess) {
            dummy_frag = std::move(mod);
        }
    }

    u32 worker_count = 1;
    if (entries.size() > 1) {
        worker_count = std::min<u32>(OfflineWorkerCount(threads), total_u32);
    }

    std::atomic<std::size_t> next_idx{0};
    std::atomic<u32> completed{0};
    std::atomic<u64> compiled_ok{0};
    std::atomic<u64> spirv_bytes{0};
    std::atomic<u64> vk_modules_ok{0};
    std::atomic<u64> vk_modules_failed{0};
    std::atomic<u64> vk_pipelines_ok{0};
    std::atomic<u64> vk_pipelines_failed{0};
    std::atomic<u64> skipped_fetch{0};
    std::atomic<u64> skipped_gs{0};
    std::atomic<u64> failed{0};
    std::mutex progress_mu;

    const vk::ShaderModule dummy_vert_handle = dummy_vert ? *dummy_vert : vk::ShaderModule{};
    const vk::ShaderModule dummy_frag_handle = dummy_frag ? *dummy_frag : vk::ShaderModule{};

    auto worker = [&] {
        struct AssertThrowGuard {
            bool prev;
            AssertThrowGuard() : prev(::gow3_assert_throws) { ::gow3_assert_throws = true; }
            ~AssertThrowGuard() { ::gow3_assert_throws = prev; }
        } assert_guard;

        Common::SetCurrentThreadPriority(Common::ThreadPriority::Low);
        auto offline_pools = std::make_unique<Shader::Pools>();
        u32 pool_iters = 0;
        vk::UniquePipelineCache local_gfx_cache;
        u32 gfx_pipe_iters = 0;
        auto acquire_gfx_cache = [&]() -> vk::PipelineCache {
            if (!ephemeral_gfx_cache || !device) {
                return graphics_cache;
            }
            if (!local_gfx_cache || gfx_pipe_iters >= 250) {
                local_gfx_cache.reset();
                if (auto [c_res, c_val] = device.createPipelineCacheUnique({});
                    c_res == vk::Result::eSuccess) {
                    local_gfx_cache = std::move(c_val);
                }
                gfx_pipe_iters = 0;
            }
            ++gfx_pipe_iters;
            return local_gfx_cache ? *local_gfx_cache : graphics_cache;
        };
        while (true) {
            const std::size_t idx = next_idx.fetch_add(1, std::memory_order_relaxed);
            if (idx >= entries.size()) {
                break;
            }
            const auto& entry = entries[idx];
            if (entry.hw_stage == Shader::HwStage::Geometry || entry.stage_id == 6 ||
                entry.code.empty()) {
                skipped_gs.fetch_add(1, std::memory_order_relaxed);
            } else if (entry.hw_stage == Shader::HwStage::Vertex &&
                       OfflineContainsFetchJump(entry.code)) {
                skipped_fetch.fetch_add(1, std::memory_order_relaxed);
            } else {
                std::vector<u32> out_spv;
                boost::container::small_vector<vk::DescriptorSetLayoutBinding, 32> bindings;
                u8 mrt_mask = 0;
                bool ok = false;
                const bool build_vk_pipeline =
                    create_vk_pipelines &&
                    (entry.hw_stage == Shader::HwStage::Compute || create_vk_graphics_pipelines);
                try {
                    std::array<u32, Shader::ShaderParams::NumShaderUserData> zero_ud{};
                    Shader::ShaderParams params{
                        .user_data = zero_ud,
                        .code = entry.code,
                        .hash = entry.hash,
                    };
                    Shader::Info info{entry.hw_stage, entry.sw_stage, params};
                    info.offline_flatbuf = true;
                    info.offline_synthetic = true;
                    info.flattened_ud_buf.resize(256, 0);

                    Shader::RuntimeInfo rt{};
                    rt.Initialize(entry.hw_stage, entry.sw_stage);
                    if (entry.hw_stage == Shader::HwStage::Compute) {
                        rt.hw.cs.workgroup_size = {64, 1, 1};
                    } else if (entry.hw_stage == Shader::HwStage::Fragment) {
                        rt.hw.fs.num_inputs = 32;
                        rt.hw.fs.en_flags.persp_center_ena = 1;
                        rt.hw.fs.addr_flags.persp_center_ena = 1;
                        for (u32 i = 0; i < 32; ++i) {
                            rt.hw.fs.inputs[i].param_index = static_cast<u8>(i);
                            rt.hw.fs.inputs[i].is_default = false;
                            rt.hw.fs.inputs[i].is_flat = false;
                        }
                        for (auto& cb : rt.hw.fs.color_buffers) {
                            cb.data_format = AmdGpu::DataFormat::Format16_16_16_16;
                            cb.num_format = AmdGpu::NumberFormat::Float;
                            cb.export_format = AmdGpu::ShaderExportFormat::ABGR_FP16;
                            cb.swizzle = AmdGpu::IdentityMapping;
                        }
                    }

                    if ((++pool_iters & 127u) == 0) {
                        offline_pools = std::make_unique<Shader::Pools>();
                    } else {
                        offline_pools->ReleaseContents();
                    }
                    const auto ir =
                        Shader::TranslateProgram(entry.code, *offline_pools, info, rt, profile);
                    if (!info.translation_failed) {
                        Shader::Backend::Bindings binding{};
                        out_spv = Shader::Backend::SPIRV::EmitSPIRV(profile, rt, ir, binding);
                        ok = out_spv.size() >= 5 && out_spv[0] == 0x07230203u;
                        if (ok && build_vk_pipeline) {
                            mrt_mask = info.mrt_mask;
                            const vk::ShaderStageFlags stage_flag =
                                entry.hw_stage == Shader::HwStage::Compute
                                    ? vk::ShaderStageFlagBits::eCompute
                                    : AllGraphicsStageBits;
                            u32 b_idx = 0;
                            for (const auto& buffer : info.buffers) {
                                bindings.push_back({
                                    .binding = b_idx++,
                                    .descriptorType = BufferDescriptorType(buffer),
                                    .descriptorCount = 1,
                                    .stageFlags = stage_flag,
                                });
                            }
                            for (const auto& image : info.images) {
                                const u32 count = std::max<u32>(1, image.NumBindings(info));
                                bindings.push_back({
                                    .binding = b_idx,
                                    .descriptorType = image.is_written
                                                          ? vk::DescriptorType::eStorageImage
                                                          : vk::DescriptorType::eSampledImage,
                                    .descriptorCount = count,
                                    .stageFlags = stage_flag,
                                });
                                b_idx += count;
                            }
                            for ([[maybe_unused]] const auto& sampler : info.samplers) {
                                bindings.push_back({
                                    .binding = b_idx++,
                                    .descriptorType = vk::DescriptorType::eSampler,
                                    .descriptorCount = 1,
                                    .stageFlags = stage_flag,
                                });
                            }
                        }
                    }
                } catch (...) {
                    ok = false;
                }

                if (!ok) {
                    failed.fetch_add(1, std::memory_order_relaxed);
                } else {
                    compiled_ok.fetch_add(1, std::memory_order_relaxed);
                    spirv_bytes.fetch_add(out_spv.size() * sizeof(u32), std::memory_order_relaxed);

                    if (!entry.spirv_out.empty()) {
                        std::error_code ec;
                        std::filesystem::create_directories(entry.spirv_out.parent_path(), ec);
                        std::ofstream out(entry.spirv_out, std::ios::binary | std::ios::trunc);
                        out.write(reinterpret_cast<const char*>(out_spv.data()),
                                  std::streamsize(out_spv.size() * sizeof(u32)));
                    }

                    if (create_vk_module && device) {
                        vk::ShaderModuleCreateInfo ci{
                            .codeSize = out_spv.size() * sizeof(u32),
                            .pCode = out_spv.data(),
                        };
                        auto [res, mod] = device.createShaderModuleUnique(ci);
                        if (res == vk::Result::eSuccess && mod) {
                            vk_modules_ok.fetch_add(1, std::memory_order_relaxed);
                            if (build_vk_pipeline) {
                                const vk::ShaderStageFlags push_stage =
                                    entry.hw_stage == Shader::HwStage::Compute
                                        ? vk::ShaderStageFlagBits::eCompute
                                        : AllGraphicsStageBits;
                                const bool use_push_desc = bindings.size() < max_push_descriptors;
                                const vk::DescriptorSetLayoutCreateInfo dci{
                                    .flags = use_push_desc
                                                 ? vk::DescriptorSetLayoutCreateFlagBits::ePushDescriptorKHR
                                                 : vk::DescriptorSetLayoutCreateFlags{},
                                    .bindingCount = static_cast<u32>(bindings.size()),
                                    .pBindings = bindings.data(),
                                };
                                auto [d_res, d_layout] = device.createDescriptorSetLayoutUnique(dci);
                                if (d_res == vk::Result::eSuccess && d_layout) {
                                    const vk::DescriptorSetLayout set_layout = *d_layout;
                                    const vk::PushConstantRange pc_range{
                                        .stageFlags = push_stage,
                                        .offset = 0,
                                        .size = sizeof(Shader::PushData),
                                    };
                                    const vk::PipelineLayoutCreateInfo lci{
                                        .setLayoutCount = 1U,
                                        .pSetLayouts = &set_layout,
                                        .pushConstantRangeCount = 1U,
                                        .pPushConstantRanges = &pc_range,
                                    };
                                    auto [l_res, p_layout] =
                                        device.createPipelineLayoutUnique(lci);
                                    if (l_res == vk::Result::eSuccess && p_layout) {
                                        if (entry.hw_stage == Shader::HwStage::Compute) {
                                            const vk::ComputePipelineCreateInfo cpci{
                                                .stage =
                                                    {
                                                        .stage = vk::ShaderStageFlagBits::eCompute,
                                                        .module = *mod,
                                                        .pName = "main",
                                                    },
                                                .layout = *p_layout,
                                            };
                                            auto [p_res, pipe] = device.createComputePipelineUnique(
                                                compute_cache, cpci);
                                            if (p_res == vk::Result::eSuccess && pipe) {
                                                vk_pipelines_ok.fetch_add(1,
                                                                          std::memory_order_relaxed);
                                            } else {
                                                vk_pipelines_failed.fetch_add(
                                                    1, std::memory_order_relaxed);
                                            }
                                        } else if ((entry.hw_stage == Shader::HwStage::Fragment &&
                                                    dummy_vert_handle) ||
                                                   (entry.hw_stage == Shader::HwStage::Vertex &&
                                                    dummy_frag_handle)) {
                                            const std::array<vk::PipelineShaderStageCreateInfo, 2>
                                                stages_ci{
                                                    vk::PipelineShaderStageCreateInfo{
                                                        .stage = vk::ShaderStageFlagBits::eVertex,
                                                        .module =
                                                            entry.hw_stage == Shader::HwStage::Vertex
                                                                ? *mod
                                                                : dummy_vert_handle,
                                                        .pName = "main",
                                                    },
                                                    vk::PipelineShaderStageCreateInfo{
                                                        .stage = vk::ShaderStageFlagBits::eFragment,
                                                        .module = entry.hw_stage ==
                                                                          Shader::HwStage::Fragment
                                                                      ? *mod
                                                                      : dummy_frag_handle,
                                                        .pName = "main",
                                                    },
                                                };
                                            const u32 num_col = std::max(
                                                1u, static_cast<u32>(std::bit_width(mrt_mask)));
                                            boost::container::small_vector<vk::Format, 8> col_fmts(
                                                num_col, vk::Format::eR16G16B16A16Sfloat);
                                            boost::container::small_vector<
                                                vk::PipelineColorBlendAttachmentState, 8>
                                                blend_atts(num_col);
                                            const vk::PipelineRenderingCreateInfo dyn_rend{
                                                .colorAttachmentCount = num_col,
                                                .pColorAttachmentFormats = col_fmts.data(),
                                                .depthAttachmentFormat =
                                                    vk::Format::eD32SfloatS8Uint,
                                            };
                                            const vk::PipelineVertexInputStateCreateInfo vi{};
                                            const vk::PipelineInputAssemblyStateCreateInfo ia{
                                                .topology = vk::PrimitiveTopology::eTriangleList,
                                            };
                                            const vk::PipelineViewportStateCreateInfo vp{
                                                .viewportCount = 1,
                                                .scissorCount = 1,
                                            };
                                            const vk::PipelineRasterizationStateCreateInfo rs{
                                                .cullMode = vk::CullModeFlagBits::eNone,
                                                .lineWidth = 1.0f,
                                            };
                                            const vk::PipelineMultisampleStateCreateInfo ms{
                                                .rasterizationSamples = vk::SampleCountFlagBits::e1,
                                            };
                                            const vk::PipelineDepthStencilStateCreateInfo ds{};
                                            const vk::PipelineColorBlendStateCreateInfo cb{
                                                .attachmentCount = num_col,
                                                .pAttachments = blend_atts.data(),
                                            };
                                            const std::array dyn_states{
                                                vk::DynamicState::eViewport,
                                                vk::DynamicState::eScissor,
                                            };
                                            const vk::PipelineDynamicStateCreateInfo dyn{
                                                .dynamicStateCount =
                                                    static_cast<u32>(dyn_states.size()),
                                                .pDynamicStates = dyn_states.data(),
                                            };
                                            const vk::GraphicsPipelineCreateInfo gpci{
                                                .pNext = &dyn_rend,
                                                .stageCount = static_cast<u32>(stages_ci.size()),
                                                .pStages = stages_ci.data(),
                                                .pVertexInputState = &vi,
                                                .pInputAssemblyState = &ia,
                                                .pViewportState = &vp,
                                                .pRasterizationState = &rs,
                                                .pMultisampleState = &ms,
                                                .pDepthStencilState = &ds,
                                                .pColorBlendState = &cb,
                                                .pDynamicState = &dyn,
                                                .layout = *p_layout,
                                            };
                                            auto [p_res, pipe] =
                                                device.createGraphicsPipelineUnique(acquire_gfx_cache(),
                                                                                    gpci);
                                            if (p_res == vk::Result::eSuccess && pipe) {
                                                vk_pipelines_ok.fetch_add(1,
                                                                          std::memory_order_relaxed);
                                            } else {
                                                vk_pipelines_failed.fetch_add(
                                                    1, std::memory_order_relaxed);
                                            }
                                        }
                                    } else {
                                        vk_pipelines_failed.fetch_add(1, std::memory_order_relaxed);
                                    }
                                } else {
                                    vk_pipelines_failed.fetch_add(1, std::memory_order_relaxed);
                                }
                            }
                        } else {
                            vk_modules_failed.fetch_add(1, std::memory_order_relaxed);
                        }
                    }
                }
            }

            if (progress) {
                const u32 done = completed.fetch_add(1, std::memory_order_relaxed) + 1;
                if (done == total_u32 || (done % 10) == 0) {
                    std::scoped_lock lock{progress_mu};
                    progress(done, total_u32);
                }
            }
        }
    };

    if (worker_count <= 1) {
        worker();
    } else {
        std::vector<std::thread> threads;
        threads.reserve(worker_count);
        for (u32 w = 0; w < worker_count; ++w) {
            threads.emplace_back(worker);
        }
        for (auto& t : threads) {
            t.join();
        }
    }

    stats.compiled_ok = compiled_ok.load();
    stats.spirv_bytes = spirv_bytes.load();
    stats.vk_modules_ok = vk_modules_ok.load();
    stats.vk_modules_failed = vk_modules_failed.load();
    stats.vk_pipelines_ok = vk_pipelines_ok.load();
    stats.vk_pipelines_failed = vk_pipelines_failed.load();
    stats.skipped_fetch = skipped_fetch.load();
    stats.skipped_gs = skipped_gs.load();
    stats.failed = failed.load();

    if (create_vk_pipelines && !driver_cache_file.empty()) {
        SyncDriverPipelineCache();
        stats.driver_cache_bytes = driver_cache_saved_size.load();
    }
    return stats;
}

} // namespace Vulkan

namespace Shader {

void Info::Serialize(Serialization::Archive& ar) const {
    Serialization::Writer info{ar};

    info.Write(this, sizeof(InfoPersistent));
    info.Write(flattened_ud_buf);
    srt_info.Serialize(ar);
}

bool Info::Deserialize(Serialization::Archive& ar) {
    Serialization::Reader info{ar};

    info.Read(this, sizeof(Shader::InfoPersistent));
    info.Read(flattened_ud_buf);

    return srt_info.Deserialize(ar);
}

void Gcn::FetchShaderData::Serialize(Serialization::Archive& ar) const {
    Serialization::Writer fetch{ar};
    ar.Grow(6 + attributes.size() * sizeof(VertexAttribute));

    fetch.Write(size);
    fetch.Write(vertex_offset_sgpr);
    fetch.Write(instance_offset_sgpr);
    fetch.Write(attributes);
}

bool Gcn::FetchShaderData::Deserialize(Serialization::Archive& ar) {
    Serialization::Reader fetch{ar};

    fetch.Read(size);
    fetch.Read(vertex_offset_sgpr);
    fetch.Read(instance_offset_sgpr);
    fetch.Read(attributes);

    return true;
}

void PersistentSrtInfo::Serialize(Serialization::Archive& ar) const {
    Serialization::Writer srt{ar};

    srt.Write(this, sizeof(*this));
    if (walker_func_size) {
        srt.Write(reinterpret_cast<void*>(walker_func), walker_func_size);
    }
}

bool PersistentSrtInfo::Deserialize(Serialization::Archive& ar) {
    Serialization::Reader srt{ar};

    srt.Read(this, sizeof(*this));

    if (walker_func_size) {
        // gow3: truncated walker code is rejected before registering bytes past the record.
        if (walker_func_size > ar.Remaining()) {
            walker_func = nullptr;
            throw Serialization::CorruptData{};
        }
        walker_func = RegisterWalkerCode(ar.CurrPtr(), walker_func_size);
        ar.Advance(walker_func_size);
    }

    return true;
}

void StageSpecialization::Serialize(Serialization::Archive& ar) const {
    Serialization::Writer spec{ar};

    spec.Write(start);
    spec.Write(runtime_info);

    spec.Write(bitset.to_string());

    if (fetch_shader_data) {
        spec.Write(sizeof(*fetch_shader_data));
        fetch_shader_data->Serialize(ar);
    } else {
        spec.Write(size_t{0});
    }

    spec.Write(vs_attribs);
    spec.Write(buffers);
    spec.Write(images);
    spec.Write(fmasks);
    spec.Write(samplers);
}

bool StageSpecialization::Deserialize(Serialization::Archive& ar) {
    Serialization::Reader spec{ar};

    spec.Read(start);
    spec.Read(runtime_info);

    std::string bits{};
    spec.Read(bits);
    bitset = std::bitset<MaxStageResources>(bits);

    u64 fetch_data_size{};
    spec.Read(fetch_data_size);

    if (fetch_data_size) {
        Gcn::FetchShaderData fetch_data;
        fetch_data.Deserialize(ar);
        fetch_shader_data = fetch_data;
    }

    spec.Read(vs_attribs);
    spec.Read(buffers);
    spec.Read(images);
    spec.Read(fmasks);
    spec.Read(samplers);

    return true;
}

} // namespace Shader
