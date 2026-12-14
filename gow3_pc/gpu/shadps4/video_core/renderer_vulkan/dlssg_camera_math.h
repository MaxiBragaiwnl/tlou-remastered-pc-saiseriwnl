// SPDX-FileCopyrightText: Copyright 2026 gow3 contributors
// SPDX-License-Identifier: GPL-2.0-or-later

#pragma once

#include <algorithm>
#include <array>
#include <cmath>

namespace Vulkan::DlssgMath {

struct Matrices {
    std::array<float, 16> camera_view_to_clip{};
    std::array<float, 16> clip_to_camera_view{};
    std::array<float, 16> clip_to_prev_clip{};
    std::array<float, 16> prev_clip_to_clip{};
    bool valid = false;
};

[[nodiscard]] constexpr std::array<float, 16> Identity() noexcept {
    return {
        1.0f, 0.0f, 0.0f, 0.0f,
        0.0f, 1.0f, 0.0f, 0.0f,
        0.0f, 0.0f, 1.0f, 0.0f,
        0.0f, 0.0f, 0.0f, 1.0f,
    };
}

[[nodiscard]] inline std::array<float, 16> Multiply4x4(const std::array<float, 16>& a,
                                                       const std::array<float, 16>& b) noexcept {
    std::array<float, 16> out{};
    for (int r = 0; r < 4; ++r) {
        for (int c = 0; c < 4; ++c) {
            float sum = 0.0f;
            for (int k = 0; k < 4; ++k) {
                sum += a[r * 4 + k] * b[k * 4 + c];
            }
            out[r * 4 + c] = sum;
        }
    }
    return out;
}

[[nodiscard]] inline std::array<float, 4> TransformRowVec(const std::array<float, 4>& v,
                                                            const std::array<float, 16>& m) noexcept {
    std::array<float, 4> out{};
    for (int c = 0; c < 4; ++c) {
        out[c] = v[0] * m[0 * 4 + c] + v[1] * m[1 * 4 + c] + v[2] * m[2 * 4 + c] +
                 v[3] * m[3 * 4 + c];
    }
    return out;
}

[[nodiscard]] inline bool Invert4x4(const std::array<float, 16>& m,
                                    std::array<float, 16>& out) noexcept {
    float inv[16]{};
    inv[0] = m[5] * m[10] * m[15] - m[5] * m[11] * m[14] - m[9] * m[6] * m[15] +
             m[9] * m[7] * m[14] + m[13] * m[6] * m[11] - m[13] * m[7] * m[10];
    inv[4] = -m[4] * m[10] * m[15] + m[4] * m[11] * m[14] + m[8] * m[6] * m[15] -
             m[8] * m[7] * m[14] - m[12] * m[6] * m[11] + m[12] * m[7] * m[10];
    inv[8] = m[4] * m[9] * m[15] - m[4] * m[11] * m[13] - m[8] * m[5] * m[15] +
             m[8] * m[7] * m[13] + m[12] * m[5] * m[11] - m[12] * m[7] * m[9];
    inv[12] = -m[4] * m[9] * m[14] + m[4] * m[10] * m[13] + m[8] * m[5] * m[14] -
              m[8] * m[6] * m[13] - m[12] * m[5] * m[10] + m[12] * m[6] * m[9];
    inv[1] = -m[1] * m[10] * m[15] + m[1] * m[11] * m[14] + m[9] * m[2] * m[15] -
             m[9] * m[3] * m[14] - m[13] * m[2] * m[11] + m[13] * m[3] * m[10];
    inv[5] = m[0] * m[10] * m[15] - m[0] * m[11] * m[14] - m[8] * m[2] * m[15] +
             m[8] * m[3] * m[14] + m[12] * m[2] * m[11] - m[12] * m[3] * m[10];
    inv[9] = -m[0] * m[9] * m[15] + m[0] * m[11] * m[13] + m[8] * m[1] * m[15] -
             m[8] * m[3] * m[13] - m[12] * m[1] * m[11] + m[12] * m[3] * m[9];
    inv[13] = m[0] * m[9] * m[14] - m[0] * m[10] * m[13] - m[8] * m[1] * m[14] +
              m[8] * m[2] * m[13] + m[12] * m[1] * m[10] - m[12] * m[2] * m[9];
    inv[2] = m[1] * m[6] * m[15] - m[1] * m[7] * m[14] - m[5] * m[2] * m[15] +
             m[5] * m[3] * m[14] + m[13] * m[2] * m[7] - m[13] * m[3] * m[6];
    inv[6] = -m[0] * m[6] * m[15] + m[0] * m[7] * m[14] + m[4] * m[2] * m[15] -
             m[4] * m[3] * m[14] - m[12] * m[2] * m[7] + m[12] * m[3] * m[6];
    inv[10] = m[0] * m[5] * m[15] - m[0] * m[7] * m[13] - m[4] * m[1] * m[15] +
              m[4] * m[3] * m[13] + m[12] * m[1] * m[7] - m[12] * m[3] * m[5];
    inv[14] = -m[0] * m[5] * m[14] + m[0] * m[6] * m[13] + m[4] * m[1] * m[14] -
              m[4] * m[2] * m[13] - m[12] * m[1] * m[6] + m[12] * m[2] * m[5];
    inv[3] = -m[1] * m[6] * m[11] + m[1] * m[7] * m[10] + m[5] * m[2] * m[11] -
             m[5] * m[3] * m[10] - m[9] * m[2] * m[7] + m[9] * m[3] * m[6];
    inv[7] = m[0] * m[6] * m[11] - m[0] * m[7] * m[10] - m[4] * m[2] * m[11] +
             m[4] * m[3] * m[10] + m[8] * m[2] * m[7] - m[8] * m[3] * m[6];
    inv[11] = -m[0] * m[5] * m[11] + m[0] * m[7] * m[9] + m[4] * m[1] * m[11] -
              m[4] * m[3] * m[9] - m[8] * m[1] * m[7] + m[8] * m[3] * m[5];
    inv[15] = m[0] * m[5] * m[10] - m[0] * m[6] * m[9] - m[4] * m[1] * m[10] +
              m[4] * m[2] * m[9] + m[8] * m[1] * m[6] - m[8] * m[2] * m[5];

    const float det = m[0] * inv[0] + m[1] * inv[4] + m[2] * inv[8] + m[3] * inv[12];
    if (!std::isfinite(det) || std::abs(det) < 1e-18f) {
        return false;
    }
    const float inv_det = 1.0f / det;
    for (int i = 0; i < 16; ++i) {
        out[i] = inv[i] * inv_det;
    }
    return true;
}

[[nodiscard]] inline std::array<float, 16> MakeProjectionRowMajor(float px, float py, float sx,
                                                                  float sy, float zs,
                                                                  float zo) noexcept {
    // Row-major acting on row vector (vx, vy, vz, 1):
    //   clip.x = vx * px + vz * sx, clip.y = vy * py + vz * sy,
    //   clip.z = vz * zs + zo,      clip.w = vz
    return {
        px,   0.0f, 0.0f, 0.0f,
        0.0f, py,   0.0f, 0.0f,
        sx,   sy,   zs,   1.0f,
        0.0f, 0.0f, zo,   0.0f,
    };
}

[[nodiscard]] inline Matrices FallbackPerspective(float fov_y, float aspect, float z_near,
                                                  float z_far) noexcept {
    Matrices res{};
    const float near_clamped = std::max(z_near, 1e-4f);
    const float far_clamped = std::max(z_far, near_clamped + 1.0f);
    const float fov = std::clamp(fov_y, 0.05f, 3.0f);
    const float asp = std::clamp(aspect, 0.25f, 6.0f);
    const float py = 1.0f / std::tan(0.5f * fov);
    const float px = py / asp;
    const float zs = far_clamped / (far_clamped - near_clamped);
    const float zo = -near_clamped * zs;
    res.camera_view_to_clip = MakeProjectionRowMajor(px, py, 0.0f, 0.0f, zs, zo);
    if (!Invert4x4(res.camera_view_to_clip, res.clip_to_camera_view)) {
        res.camera_view_to_clip = Identity();
        res.clip_to_camera_view = Identity();
    }
    res.clip_to_prev_clip = Identity();
    res.prev_clip_to_clip = Identity();
    res.valid = true;
    return res;
}

[[nodiscard]] inline Matrices FromVelocityCamera(const std::array<float, 12>& to_prev_clip,
                                                 const std::array<float, 4>& uv_to_view,
                                                 const std::array<float, 2>& depth_to_z) noexcept {
    Matrices res{};
    const float a = uv_to_view[0], b = uv_to_view[1], c = uv_to_view[2], d = uv_to_view[3];
    const float dz_x = depth_to_z[0], dz_y = depth_to_z[1];
    if (std::abs(a) < 1e-6f || std::abs(b) < 1e-6f || std::abs(dz_y) < 1e-6f) {
        return res;
    }
    const float px = 2.0f / a;
    const float py = -2.0f / b;
    const float sx = -(a + 2.0f * c) / a;
    const float sy = (b + 2.0f * d) / b;
    res.camera_view_to_clip = MakeProjectionRowMajor(px, py, sx, sy, dz_x, dz_y);
    if (!Invert4x4(res.camera_view_to_clip, res.clip_to_camera_view)) {
        return res;
    }

    // to_prev_clip rows 0, 1, 2 map column vector (vx, vy, vz, 1)^T to previous (clip.x, clip.y, clip.w)^T.
    // Convert to row-vector multiplication (vx, vy, vz, 1) * M, synthesizing col 2 for previous depth.
    const std::array<float, 16> view_to_prev_clip = {
        to_prev_clip[0], to_prev_clip[4], to_prev_clip[8] * dz_x,          to_prev_clip[8],
        to_prev_clip[1], to_prev_clip[5], to_prev_clip[9] * dz_x,          to_prev_clip[9],
        to_prev_clip[2], to_prev_clip[6], to_prev_clip[10] * dz_x,         to_prev_clip[10],
        to_prev_clip[3], to_prev_clip[7], to_prev_clip[11] * dz_x + dz_y,  to_prev_clip[11],
    };
    res.clip_to_prev_clip = Multiply4x4(res.clip_to_camera_view, view_to_prev_clip);
    if (!Invert4x4(res.clip_to_prev_clip, res.prev_clip_to_clip)) {
        res.clip_to_prev_clip = Identity();
        res.prev_clip_to_clip = Identity();
    }
    res.valid = true;
    return res;
}

[[nodiscard]] inline Matrices FromStandardCamera(const std::array<float, 4>& cur_proj,
                                                 const std::array<float, 4>& prev_proj,
                                                 const std::array<float, 12>& view_to_prev_view_col) noexcept {
    Matrices res{};
    if (std::abs(cur_proj[0]) < 1e-6f || std::abs(cur_proj[1]) < 1e-6f ||
        std::abs(cur_proj[3]) < 1e-6f || std::abs(prev_proj[0]) < 1e-6f ||
        std::abs(prev_proj[1]) < 1e-6f || std::abs(prev_proj[3]) < 1e-6f) {
        return res;
    }
    res.camera_view_to_clip =
        MakeProjectionRowMajor(cur_proj[0], cur_proj[1], 0.0f, 0.0f, cur_proj[2], cur_proj[3]);
    if (!Invert4x4(res.camera_view_to_clip, res.clip_to_camera_view)) {
        return res;
    }
    const std::array<float, 16> view_to_prev_view_row = {
        view_to_prev_view_col[0], view_to_prev_view_col[4], view_to_prev_view_col[8],  0.0f,
        view_to_prev_view_col[1], view_to_prev_view_col[5], view_to_prev_view_col[9],  0.0f,
        view_to_prev_view_col[2], view_to_prev_view_col[6], view_to_prev_view_col[10], 0.0f,
        view_to_prev_view_col[3], view_to_prev_view_col[7], view_to_prev_view_col[11], 1.0f,
    };
    const std::array<float, 16> prev_view_to_prev_clip = MakeProjectionRowMajor(
        prev_proj[0], prev_proj[1], 0.0f, 0.0f, prev_proj[2], prev_proj[3]);
    const auto clip_to_prev_view = Multiply4x4(res.clip_to_camera_view, view_to_prev_view_row);
    res.clip_to_prev_clip = Multiply4x4(clip_to_prev_view, prev_view_to_prev_clip);
    if (!Invert4x4(res.clip_to_prev_clip, res.prev_clip_to_clip)) {
        res.clip_to_prev_clip = Identity();
        res.prev_clip_to_clip = Identity();
    }
    res.valid = true;
    return res;
}

} // namespace Vulkan::DlssgMath
