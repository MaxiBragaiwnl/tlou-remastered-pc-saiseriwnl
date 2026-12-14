# SPDX-FileCopyrightText: Copyright 2026 IFreemz (shadps4_dlss bridge), gow3 contributors
# SPDX-License-Identifier: MIT
#
# gow3_dlss.dll (Windows, MSVC) / libgow3_dlss.so (Linux) links the NVIDIA DLSS (NGX) SDK and is
# built separately from the GPLv2+ port:
#   Windows: cmake -S gow3_pc/gpu/dlss_bridge -B ... -G "Visual Studio 17 2022" -A x64 -DDLSS_SDK_ROOT=<path>
#   Linux:   cmake -S gow3_pc/gpu/dlss_bridge -B ... -DDLSS_SDK_ROOT=<path> [-DGOW3_PORTABLE=ON]

cmake_minimum_required(VERSION 3.21)
project(gow3_dlss LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

if (NOT WIN32 AND NOT UNIX)
    message(FATAL_ERROR "Unsupported platform for gow3_dlss")
endif ()
if (WIN32 AND NOT MSVC)
    message(FATAL_ERROR "Windows gow3_dlss links nvsdk_ngx_s.lib and must be built with MSVC")
endif ()

set(DLSS_SDK_ROOT "" CACHE PATH "Path to an unpacked NVIDIA DLSS SDK (contains include/ and lib/)")
if (NOT EXISTS "${DLSS_SDK_ROOT}/include/nvsdk_ngx_vk.h")
    message(FATAL_ERROR "Set -DDLSS_SDK_ROOT=<NVIDIA DLSS SDK directory>")
endif ()
if (NOT EXISTS "${DLSS_SDK_ROOT}/include/nvsdk_ngx_helpers_dlssg_vk.h")
    message(FATAL_ERROR "DLSS SDK at ${DLSS_SDK_ROOT} is missing nvsdk_ngx_helpers_dlssg_vk.h")
endif ()

set(VULKAN_INCLUDE "" CACHE PATH "Path to Vulkan include directory (containing vulkan/vulkan.h)")
if (VULKAN_INCLUDE AND EXISTS "${VULKAN_INCLUDE}/vulkan/vulkan.h")
    set(_gow3_vulkan_inc "${VULKAN_INCLUDE}")
else ()
    find_package(Vulkan REQUIRED)
endif ()

option(GOW3_PORTABLE "Statically link the C++ runtime on Linux" OFF)

# nvsdk_ngx_s.lib is the static-CRT (/MT) variant: no Visual C++ runtime install needed.
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

add_library(gow3_dlss SHARED gow3_dlss_bridge.cpp gow3_dlss_bridge.h)
target_include_directories(gow3_dlss PRIVATE "${DLSS_SDK_ROOT}/include")
if (_gow3_vulkan_inc)
    target_include_directories(gow3_dlss PRIVATE "${_gow3_vulkan_inc}")
else ()
    target_link_libraries(gow3_dlss PRIVATE Vulkan::Headers)
endif ()

if (WIN32)
    target_link_libraries(gow3_dlss PRIVATE "${DLSS_SDK_ROOT}/lib/Windows_x86_64/x64/nvsdk_ngx_s.lib")
else ()
    if (NOT EXISTS "${DLSS_SDK_ROOT}/lib/Linux_x86_64/libnvsdk_ngx.a")
        message(FATAL_ERROR "Linux DLSS SDK at ${DLSS_SDK_ROOT} is missing lib/Linux_x86_64/libnvsdk_ngx.a")
    endif ()
    set_target_properties(gow3_dlss PROPERTIES PREFIX "lib" OUTPUT_NAME "gow3_dlss")
    target_compile_options(gow3_dlss PRIVATE -fvisibility=hidden -fvisibility-inlines-hidden)
    target_link_libraries(gow3_dlss PRIVATE
        "${DLSS_SDK_ROOT}/lib/Linux_x86_64/libnvsdk_ngx.a"
        ${CMAKE_DL_LIBS}
        pthread)
    if (GOW3_PORTABLE)
        target_link_options(gow3_dlss PRIVATE -static-libstdc++ -static-libgcc -Wl,--exclude-libs,ALL)
    else ()
        target_link_options(gow3_dlss PRIVATE -Wl,--exclude-libs,ALL)
    endif ()
endif ()
