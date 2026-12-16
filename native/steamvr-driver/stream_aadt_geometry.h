#pragma once
#include <cstdint>

// PICO Business Streaming 2.2 calculates each eye axis independently. Truncate
// the effective dimensions first, then round the codec extent UP to 64.
constexpr uint32_t kAadtHighResThreshold = 3000u;

constexpr uint32_t EffectiveStreamAadtDim(uint32_t dim) {
    return static_cast<uint32_t>(dim < kAadtHighResThreshold
        ? (uint64_t{dim} * 2u) / 3u
        : (uint64_t{dim} * 11u) / 20u);
}

constexpr uint32_t CalcStreamAadtDim(uint32_t dim, bool business1 = false) {
    // The four Neo3 Business 1.2.10 profiles round two thirds of the eye
    // dimension to the nearest 32 pixels. All pixels belong to the image.
    if (business1) return ((dim + 24u) / 48u) * 32u;
    return (EffectiveStreamAadtDim(dim) + 63u) & ~63u;
}

// The decoder crops the right and lower padding before applying its mesh.
// Keep normalized UVs unchanged for the standard 1728/1920/2208 profiles.
constexpr float StreamAadtUvScale(uint32_t dim, bool business1 = false) {
    if (business1) return 1.0f;
    const uint32_t effective = EffectiveStreamAadtDim(dim);
    return effective ? float(CalcStreamAadtDim(dim)) / float(effective) : 1.0f;
}
