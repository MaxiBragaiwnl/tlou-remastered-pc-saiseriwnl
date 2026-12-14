// Tests automatic and overridden low-VRAM mode selection for discrete and integrated GPUs.
#include <cassert>
#include <string_view>

#include "video_core/renderer_vulkan/vk_low_vram.h"

int main() {
    using Vulkan::LowVram::Decide;
    using Vulkan::LowVram::Decision;
    using Vulkan::LowVram::Enabled;
    using Vulkan::LowVram::Evaluate;

    // AMD Vega 8 APU with 2 GiB dedicated VRAM carve-out should enable LowVram automatically.
    const Decision vega_2gb = Evaluate(u64{2048} << 20, true);
    assert(vega_2gb.enabled);
    assert(std::string_view{vega_2gb.reason} == "integrated GPU with 3 GiB or less");

    // Integrated GPU reporting 512 MiB carve-out also enables LowVram.
    const Decision apu_512mb = Evaluate(u64{512} << 20, true);
    assert(apu_512mb.enabled);

    // Intel UHD Graphics sharing 16 GiB RAM (11786 MiB device-local) stays off.
    const Decision uhd_16gb = Evaluate(u64{11786} << 20, true);
    assert(!uhd_16gb.enabled);
    assert(std::string_view{uhd_16gb.reason} == "more than 3 GiB");

    // Discrete 2 GiB / 3 GiB cards enable LowVram; 4 GiB+ stays off.
    const Decision gtx_2gb = Evaluate(u64{2048} << 20, false);
    assert(gtx_2gb.enabled);
    assert(std::string_view{gtx_2gb.reason} == "3 GiB or less");
    assert(Evaluate(u64{3} << 30, false).enabled);
    assert(!Evaluate(u64{4} << 30, false).enabled);
    assert(!Evaluate(0, true).enabled);

    // Explicit overrides win regardless of reported heap size.
    assert(Evaluate(u64{8} << 30, false, "1").enabled);
    assert(Evaluate(u64{8} << 30, true, "on").enabled);
    assert(!Evaluate(u64{2048} << 20, true, "0").enabled);
    assert(!Evaluate(u64{2048} << 20, false, "off").enabled);

    // Process-wide Decide() runs once and exposes Enabled().
    Decide(u64{2048} << 20, true);
    assert(Enabled());
    return 0;
}
