// SPDX-License-Identifier: GPL-2.0-or-later
// Offline shader and pipeline cache precompiler CLI for The Last of Us Remastered.
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <string>
#include <string_view>
#include <unordered_map>
#include <utility>
#include <vector>

#include <fmt/format.h>
#include "common/elf_info.h"
#include "common/path_util.h"
#include "video_core/blob_pack.h"
#include "video_core/renderer_vulkan/vk_instance.h"
#include "video_core/renderer_vulkan/vk_pipeline_cache.h"
#include "video_core/renderer_vulkan/vk_scheduler.h"
#include "video_core/buffer_cache/buffer_cache.h"

namespace {

namespace fs = std::filesystem;

constexpr std::array<char, 4> kGcnBatchMagic{'G', 'S', 'C', 'N'};
constexpr u32 kGcnBatchVersion = 1u;
constexpr u32 kSpirvMagic = 0x07230203u;

struct GcnKey {
    u64 hash{};
    Shader::HwStage hw_stage{};

    bool operator==(const GcnKey&) const = default;
};

struct GcnKeyHash {
    size_t operator()(const GcnKey& k) const noexcept {
        return std::hash<u64>{}(k.hash ^ (static_cast<u64>(k.hw_stage) << 56));
    }
};

struct GcnEntry {
    u64 hash{};
    u8 stage_id{};
    Shader::HwStage hw_stage{};
    Shader::SwStage sw_stage{};
    bool is_srt{};
    std::vector<u32> code;
};

std::pair<Shader::HwStage, Shader::SwStage> MapOrbStage(u8 stage_id) {
    switch (stage_id) {
    case 0:
        return {Shader::HwStage::Fragment, Shader::SwStage::Fragment};
    case 1:
    case 6:
        return {Shader::HwStage::Vertex, Shader::SwStage::Vertex};
    case 4:
        return {Shader::HwStage::Compute, Shader::SwStage::Compute};
    case 5:
        return {Shader::HwStage::Geometry, Shader::SwStage::Geometry};
    default:
        return {Shader::HwStage::Fragment, Shader::SwStage::Fragment};
    }
}

const char* StageTag(u8 stage_id) {
    switch (stage_id) {
    case 0:
        return "ps";
    case 1:
        return "vs";
    case 4:
        return "cs";
    case 5:
        return "gs";
    case 6:
        return "vs_copy";
    default:
        return "unk";
    }
}

bool LoadGcnBatch(const fs::path& path, std::vector<GcnEntry>& entries,
                  std::unordered_map<GcnKey, size_t, GcnKeyHash>& index_map) {
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        std::fprintf(stderr, "error: cannot open GCN batch %s\n", path.string().c_str());
        return false;
    }
    std::array<char, 4> magic{};
    u32 version = 0, count = 0;
    in.read(magic.data(), magic.size());
    in.read(reinterpret_cast<char*>(&version), sizeof(version));
    in.read(reinterpret_cast<char*>(&count), sizeof(count));
    if (!in || magic != kGcnBatchMagic || version != kGcnBatchVersion) {
        std::fprintf(stderr, "error: invalid GCN batch header in %s\n", path.string().c_str());
        return false;
    }
    entries.reserve(count);
    for (u32 i = 0; i < count; ++i) {
        u64 hash = 0;
        u8 stage_id = 0, is_srt = 0;
        u16 reserved = 0;
        u32 code_bytes = 0;
        in.read(reinterpret_cast<char*>(&hash), sizeof(hash));
        in.read(reinterpret_cast<char*>(&stage_id), sizeof(stage_id));
        in.read(reinterpret_cast<char*>(&is_srt), sizeof(is_srt));
        in.read(reinterpret_cast<char*>(&reserved), sizeof(reserved));
        in.read(reinterpret_cast<char*>(&code_bytes), sizeof(code_bytes));
        if (!in || (code_bytes % sizeof(u32)) != 0 || code_bytes > (4u << 20)) {
            std::fprintf(stderr, "error: truncated GCN record %u in %s\n", i,
                         path.string().c_str());
            return false;
        }
        GcnEntry entry{};
        entry.hash = hash;
        entry.stage_id = stage_id;
        std::tie(entry.hw_stage, entry.sw_stage) = MapOrbStage(stage_id);
        entry.is_srt = is_srt != 0;
        entry.code.resize(code_bytes / sizeof(u32));
        if (code_bytes > 0 &&
            !in.read(reinterpret_cast<char*>(entry.code.data()), std::streamsize(code_bytes))) {
            std::fprintf(stderr, "error: truncated GCN code payload %u in %s\n", i,
                         path.string().c_str());
            return false;
        }
        const size_t idx = entries.size();
        index_map.try_emplace(GcnKey{entry.hash, entry.hw_stage}, idx);
        entries.push_back(std::move(entry));
    }
    return true;
}

fs::path ConfigureCacheRoot(const fs::path& cache_arg, const std::string& serial) {
    fs::path root = cache_arg;
    if (root.filename() == serial) {
        root = root.parent_path();
    }
    if (root.empty()) {
        root = ".";
    }
    Vulkan::PipelineCache::ConfigureHeadlessCache(root, serial);
    return root / serial;
}

void PrintUsage(const char* argv0) {
    std::printf(
        "Usage: %s --cache-dir <dir> [options]\n"
        "  --serial <id>           Game serial directory inside cache-dir (default CUSA00552)\n"
        "  --gcn-batch <file>      Compact GSCN batch exported by tools/precompile_shaders.py\n"
        "  --compile-gcn           Translate game PSARC shaders to SPIR-V & warm VkPipelineCache\n"
        "  --spirv-out <dir>       Write standalone compiled .spv modules to <dir>\n"
        "  --no-vk-module          Skip VkShaderModule validation in --compile-gcn\n"
        "  --no-vk-pipelines       Skip VkPipeline creation in --compile-gcn\n"
        "  --vk-dummy-graphics     Also stress-test graphics shaders paired with dummy stages\n"
        "  --warm-cache            Build VkPipelineCache/pipeline-binaries & pack sequential BlobPacks\n"
        "  --migrate-profile       Preserve and re-translate cached metas for current GPU profile\n"
        "  --retranslate-stale     Re-translate stale cached shaders even on matching GPU profile\n"
        "  --no-warm-pipelines     Skip VkPipeline creation during --warm-cache\n"
        "  --no-pack               Skip sequential BlobPack generation\n"
        "  --pack-only             Only repack shaders.pack / binaries.pack without Vulkan\n"
        "  --device <idx>          Vulkan physical device index (default -1 auto)\n"
        "  -j, --threads <n>       Worker threads for pipeline warming\n"
        "  --progress              Stream machine-readable PROGRESS lines to stdout\n"
        "  --json <file>           Write structured JSON stats report\n",
        argv0);
}

void EmitProgress(bool enabled, const char* phase, u32 done, u32 total) {
    if (!enabled || total == 0) {
        return;
    }
    std::printf("PROGRESS %s %u %u\n", phase, done, total);
    std::fflush(stdout);
}

} // namespace

int main(int argc, char** argv) {
    fs::path cache_dir;
    std::string serial = "CUSA00552";
    fs::path gcn_batch_path;
    fs::path spirv_out;
    fs::path json_out;
    bool do_compile_gcn = false;
    bool create_vk_module = true;
    bool create_vk_pipelines = true;
    bool create_vk_graphics_pipelines = false;
    bool do_warm_cache = false;
    bool migrate_profile = false;
    bool retranslate_stale = false;
    bool do_pack = true;
    bool do_warm_pipelines = true;
    bool pack_only = false;
    bool stream_progress = false;
    s32 device_idx = -1;
    u32 threads = 0;

    for (int i = 1; i < argc; ++i) {
        const std::string_view arg = argv[i];
        const auto next = [&]() -> const char* {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "Missing value for %s\n", argv[i]);
                std::exit(2);
            }
            return argv[++i];
        };
        if (arg == "--help" || arg == "-h") {
            PrintUsage(argv[0]);
            return 0;
        } else if (arg == "--cache-dir") {
            cache_dir = next();
        } else if (arg == "--serial") {
            serial = next();
        } else if (arg == "--gcn-batch") {
            gcn_batch_path = next();
        } else if (arg == "--compile-gcn") {
            do_compile_gcn = true;
        } else if (arg == "--spirv-out") {
            spirv_out = next();
        } else if (arg == "--no-vk-module") {
            create_vk_module = false;
        } else if (arg == "--no-vk-pipelines") {
            create_vk_pipelines = false;
        } else if (arg == "--vk-dummy-graphics") {
            create_vk_graphics_pipelines = true;
        } else if (arg == "--warm-cache") {
            do_warm_cache = true;
        } else if (arg == "--migrate-profile") {
            migrate_profile = true;
        } else if (arg == "--retranslate-stale") {
            retranslate_stale = true;
        } else if (arg == "--no-pack") {
            do_pack = false;
        } else if (arg == "--no-warm-pipelines") {
            do_warm_pipelines = false;
        } else if (arg == "--pack-only") {
            pack_only = true;
        } else if (arg == "--progress") {
            stream_progress = true;
        } else if (arg == "--device") {
            device_idx = std::atoi(next());
        } else if (arg == "-j" || arg == "--threads") {
            threads = static_cast<u32>(std::strtoul(next(), nullptr, 10));
        } else if (arg == "--json") {
            json_out = next();
        } else {
            std::fprintf(stderr, "Unknown option: %s\n", argv[i]);
            PrintUsage(argv[0]);
            return 2;
        }
    }

    if (cache_dir.empty() && (do_warm_cache || pack_only)) {
        std::fprintf(stderr, "--cache-dir is required for --warm-cache / --pack-only\n");
        return 2;
    }

    const auto started = std::chrono::steady_clock::now();
    fs::path effective_cache_dir;
    if (!cache_dir.empty()) {
        effective_cache_dir = ConfigureCacheRoot(cache_dir, serial);
    } else {
        Vulkan::PipelineCache::ConfigureHeadlessCache(fs::temp_directory_path(), serial);
    }

    if (pack_only) {
        const auto s_res = Storage::BlobPack::PackDirectory(
            effective_cache_dir, "shaders.pack",
            [](std::string_view file) {
                return file.ends_with(".meta") || file.ends_with(".spv") || file.ends_with(".key");
            });
        const auto b_res = Storage::BlobPack::PackDirectory(
            effective_cache_dir / "pipeline-binaries", "binaries.pack",
            [](std::string_view file) { return file.ends_with(".bin"); });
        const double elapsed_s =
            std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
        std::printf("Pack only: shaders=%zu (%.2f MiB), binaries=%zu (%.2f MiB) in %.2f s\n",
                    s_res.entries, s_res.bytes / 1048576.0, b_res.entries, b_res.bytes / 1048576.0,
                    elapsed_s);
        if (!json_out.empty()) {
            std::ofstream out(json_out);
            out << fmt::format(
                "{{\"mode\":\"pack-only\",\"elapsed_s\":{:.3f},\"shaders_packed\":{},\"shaders_bytes\":{},\"binaries_packed\":{},\"binaries_bytes\":{}}}\n",
                elapsed_s, s_res.entries, s_res.bytes, b_res.entries, b_res.bytes);
        }
        return 0;
    }

    std::vector<GcnEntry> gcn_entries;
    std::unordered_map<GcnKey, size_t, GcnKeyHash> gcn_index;
    if (!gcn_batch_path.empty() && !LoadGcnBatch(gcn_batch_path, gcn_entries, gcn_index)) {
        return 1;
    }

    Vulkan::Instance instance(device_idx, false);
    Vulkan::Scheduler scheduler(instance);
    const u32 sparse_shift = VideoCore::BufferCache::QuerySparsePageShift(instance);
    Vulkan::PipelineCache pipeline_cache(instance, scheduler, nullptr, sparse_shift);

    Vulkan::PipelineCache::OfflineGcnStats compile_stats{};
    if (do_compile_gcn && !gcn_entries.empty()) {
        std::vector<Vulkan::PipelineCache::OfflineGcnEntry> offline_entries;
        offline_entries.reserve(gcn_entries.size());
        for (const auto& entry : gcn_entries) {
            fs::path out_file;
            if (!spirv_out.empty()) {
                out_file = spirv_out / fmt::format("{:#018x}_{}.spv", entry.hash, StageTag(entry.stage_id));
            }
            offline_entries.push_back({
                .hash = entry.hash,
                .stage_id = entry.stage_id,
                .hw_stage = entry.hw_stage,
                .sw_stage = entry.sw_stage,
                .is_srt = entry.is_srt,
                .code = entry.code,
                .spirv_out = std::move(out_file),
            });
        }
        compile_stats = pipeline_cache.CompileGcnCorpusOffline(
            offline_entries, create_vk_module, create_vk_pipelines && create_vk_module,
            [&](u32 done, u32 total) { EmitProgress(stream_progress, "gcn", done, total); },
            threads, create_vk_graphics_pipelines);
        std::printf(
            "Standalone GCN compile: total=%zu compiled=%zu (%.2f MiB SPIR-V), "
            "vk_modules_ok=%zu, vk_modules_failed=%zu, vk_pipelines_ok=%zu, "
            "vk_pipelines_failed=%zu, skipped_fetch=%zu, skipped_gs=%zu, failed=%zu\n",
            compile_stats.total, compile_stats.compiled_ok, compile_stats.spirv_bytes / 1048576.0,
            compile_stats.vk_modules_ok, compile_stats.vk_modules_failed,
            compile_stats.vk_pipelines_ok, compile_stats.vk_pipelines_failed,
            compile_stats.skipped_fetch, compile_stats.skipped_gs, compile_stats.failed);
    }

    Vulkan::PipelineCache::OfflineWarmStats warm_stats{};
    if (do_warm_cache) {
        Vulkan::PipelineCache::OfflineWarmOptions opts{};
        opts.migrate_profile = migrate_profile;
        opts.retranslate_stale = retranslate_stale;
        opts.pack_blobs = do_pack;
        opts.warm_pipelines = do_warm_pipelines;
        opts.threads = threads;
        if (!gcn_entries.empty()) {
            opts.lookup_gcn = [&](u64 hash, Shader::HwStage stage) -> std::span<const u32> {
                const auto it = gcn_index.find(GcnKey{hash, stage});
                if (it == gcn_index.end()) {
                    return {};
                }
                return gcn_entries[it->second].code;
            };
        }
        u32 last_ret = ~0u;
        opts.retranslate_progress = [&](u32 done, u32 total) {
            if (stream_progress && total > 0 && (done == 0 || done == total || done - last_ret >= 25)) {
                last_ret = done;
                EmitProgress(true, "retranslate", done, total);
            }
        };
        u32 last_pipe = ~0u;
        opts.progress = [&](u32 done, u32 total) {
            if (stream_progress && total > 0 && (done == 0 || done == total || done - last_pipe >= 10)) {
                last_pipe = done;
                EmitProgress(true, "pipelines", done, total);
            }
        };
        warm_stats = pipeline_cache.WarmCacheOffline(opts);
        if (compile_stats.driver_cache_bytes > warm_stats.driver_cache_bytes) {
            warm_stats.driver_cache_bytes = compile_stats.driver_cache_bytes;
        }
        std::printf(
            "Offline cache warm: profile_updated=%s metas=%zu retranslated=%zu skipped=%zu "
            "failed=%zu pipelines=%zu/%zu driver_cache=%.2f MiB packed=(%zu shaders, %zu binaries)\n",
            warm_stats.profile_updated ? "yes" : "no", warm_stats.metas_scanned,
            warm_stats.retranslated, warm_stats.retranslate_skipped, warm_stats.retranslate_failed,
            warm_stats.pipelines_warmed, warm_stats.pipelines_total,
            warm_stats.driver_cache_bytes / 1048576.0, warm_stats.shaders_packed,
            warm_stats.binaries_packed);
    }

    const double elapsed_s =
        std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    if (!json_out.empty()) {
        std::ofstream out(json_out);
        out << fmt::format(
            "{{\"elapsed_s\":{:.3f},\"gcn\":{{\"total\":{},\"compiled\":{},\"spirv_bytes\":{},"
            "\"vk_modules_ok\":{},\"vk_modules_failed\":{},\"vk_pipelines_ok\":{},\"vk_pipelines_failed\":{},"
            "\"skipped_fetch\":{},\"skipped_gs\":{},\"failed\":{}}},"
            "\"warm\":{{\"profile_updated\":{},\"metas_scanned\":{},\"retranslated\":{},"
            "\"retranslate_skipped\":{},\"retranslate_failed\":{},\"pipelines_warmed\":{},"
            "\"pipelines_total\":{},\"driver_cache_bytes\":{},\"shaders_packed\":{},\"binaries_packed\":{}}}}}\n",
            elapsed_s, compile_stats.total, compile_stats.compiled_ok, compile_stats.spirv_bytes,
            compile_stats.vk_modules_ok, compile_stats.vk_modules_failed,
            compile_stats.vk_pipelines_ok, compile_stats.vk_pipelines_failed,
            compile_stats.skipped_fetch, compile_stats.skipped_gs, compile_stats.failed,
            warm_stats.profile_updated ? "true" : "false", warm_stats.metas_scanned,
            warm_stats.retranslated, warm_stats.retranslate_skipped, warm_stats.retranslate_failed,
            warm_stats.pipelines_warmed, warm_stats.pipelines_total,
            warm_stats.driver_cache_bytes, warm_stats.shaders_packed, warm_stats.binaries_packed);
    }
    return (do_compile_gcn && compile_stats.vk_modules_failed > 0) ? 1 : 0;
}
