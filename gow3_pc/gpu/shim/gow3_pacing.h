// SPDX-License-Identifier: GPL-2.0-or-later
// gow3: frame-pacing and in-flight present queue helpers shared across VideoOut, Presenter,
// the overlay UI, and unit tests.

#pragma once

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <string>

namespace Gow3Pacing {

/// Maximum unpresented frames permitted between Presenter::GetRenderFrame() and Present().
/// Keeping frames_queued at 1 prevents fast scenes (>55 FPS) or FrameGen FIFO backpressure
/// from stacking multiple stale frames in VideoOut queues ahead of scanout.
constexpr uint32_t AllowedInFlightPresents(int frames_queued, uint32_t total_frames) noexcept {
    if (total_frames == 0) {
        return 0;
    }
    if (frames_queued <= 0) {
        return total_frames;
    }
    return std::clamp<uint32_t>(static_cast<uint32_t>(frames_queued), 1u, total_frames);
}

/// Hysteresis gate for Frame Generation pacing so a single skipped frame does not oscillate
/// VideoOut cadence, while disabling FrameGen in the menu disengages immediately.
struct FrameGenGate {
    bool active = false;
    uint32_t inactive_streak = 0;

    bool Update(bool fg_enabled, bool fg_frame_active, uint32_t standby_delay = 8) noexcept {
        if (!fg_enabled) {
            active = false;
            inactive_streak = 0;
            return false;
        }
        if (fg_frame_active) {
            active = true;
            inactive_streak = 0;
            return true;
        }
        if (active && ++inactive_streak >= standby_delay) {
            active = false;
        }
        return active;
    }
};

struct VideoOutInputs {
    bool loading = false;
    uint32_t loading_limit = 0;
    bool fixed_limit = false;
    uint32_t env_limit = 0;
    int menu_fps_limit = 60;
    bool vsync = false;
    bool fg_enabled = false;
    bool fg_active_paced = false;
    bool adaptive_vblank = true;
    double refresh_hz = 60.0;
    std::chrono::nanoseconds base_period{1000000000LL / 480};
};

struct VideoOutPlan {
    uint32_t frame_limit = 60;
    uint32_t real_target_fps = 60;
    bool fg_paced = false;
    std::chrono::nanoseconds vblank_period{};
    std::chrono::nanoseconds frame_period{};

    bool operator==(const VideoOutPlan&) const = default;
};

inline VideoOutPlan ComputeVideoOutPacing(const VideoOutInputs& in, int max_fps_limit) noexcept {
    VideoOutPlan out{};
    const uint32_t clamped_menu = static_cast<uint32_t>(
        in.menu_fps_limit == 0 || in.menu_fps_limit > max_fps_limit ? max_fps_limit
                                                                    : in.menu_fps_limit);
    out.frame_limit = in.loading      ? in.loading_limit
                    : in.fixed_limit  ? in.env_limit
                                      : clamped_menu;
    out.fg_paced = !in.loading && in.fg_enabled && in.fg_active_paced;

    const bool valid_refresh = in.refresh_hz > 29.5 && in.refresh_hz < 120.5;
    const bool reaches_refresh = out.frame_limit == 0 || out.frame_limit + 0.5 >= in.refresh_hz;

    if (in.adaptive_vblank && !in.loading && valid_refresh && reaches_refresh &&
        (in.vsync || out.fg_paced)) {
        out.vblank_period = std::chrono::nanoseconds(static_cast<int64_t>(1e9 / in.refresh_hz));
    } else {
        out.vblank_period = in.base_period;
    }

    if (out.fg_paced) {
        const int64_t limit_ns = out.frame_limit > 0 ? (2000000000LL / out.frame_limit) : 0;
        const int64_t fifo_pair_ns =
            (valid_refresh && reaches_refresh) ? static_cast<int64_t>(2e9 / in.refresh_hz) : 0;
        const int64_t real_ns = std::max(limit_ns, fifo_pair_ns);
        out.frame_period = std::chrono::nanoseconds(real_ns);
        out.real_target_fps =
            real_ns > 0 ? static_cast<uint32_t>((1000000000LL + real_ns / 2) / real_ns) : 0u;
    } else {
        out.frame_period =
            out.vblank_period != in.base_period
                ? out.vblank_period
                : (out.frame_limit ? std::chrono::nanoseconds(1000000000LL / out.frame_limit)
                                   : std::chrono::nanoseconds(0));
        out.real_target_fps =
            (out.vblank_period != in.base_period && valid_refresh)
                ? static_cast<uint32_t>(std::llround(in.refresh_hz))
                : out.frame_limit;
    }
    return out;
}

/// Human-readable effective FPS cap note for the Performance overlay tab; empty when exact.
inline std::string FormatEffectiveLimitNote(int fps_limit, uint32_t vblank_hz, bool vsync,
                                            bool fg_enabled, double refresh_hz,
                                            bool fixed_env_limit) {
    char buf[128]{};
    if (fixed_env_limit) {
        return "Overridden by GOW3_FPS_LIMIT";
    }
    if (vblank_hz <= 60 && (fps_limit == 0 || fps_limit > 60)) {
        return "60 FPS until the game is started with 120";
    }
    const int refresh_i = refresh_hz > 1.0 ? static_cast<int>(std::llround(refresh_hz)) : 0;
    if (fg_enabled && refresh_i > 0) {
        if (fps_limit == 0 || fps_limit > refresh_i) {
            std::snprintf(buf, sizeof(buf), "%d output FPS (~%d real; %d Hz display FIFO)",
                          refresh_i, std::max(1, refresh_i / 2), refresh_i);
            return buf;
        }
        std::snprintf(buf, sizeof(buf), "%d output FPS (~%d real with FrameGen)",
                      fps_limit, std::max(1, fps_limit / 2));
        return buf;
    }
    if (vsync && refresh_i > 0 && (fps_limit == 0 || fps_limit > refresh_i)) {
        std::snprintf(buf, sizeof(buf), "%d FPS (monitor VSync is %d Hz)", refresh_i, refresh_i);
        return buf;
    }
    return "";
}

} // namespace Gow3Pacing
