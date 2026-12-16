#version 450

#extension GL_GOOGLE_include_directive : require
#include "stream_aadt_curve.glsl"

// Forward compression for the fixed 48x48 expansion mesh in PICO Business 2.2.
// Each output pixel is box-filtered over its footprint in the high-res SteamVR eye texture
// (`dFdx`/`dFdy`, 1 / 2x2 / 4x4 taps) since SteamVR swapchains have no mipmaps.

layout(set = 0, binding = 0) uniform sampler2D u_eye_tex;

layout(push_constant) uniform StreamAadtPush {
    vec4 bounds;       // uMin, uMax, vMin, vMax
    vec2 uv_scale;     // aligned codec extent / active video extent
    int large_size;    // 1 if render_width >= 3000 else 0
    int decode_srgb;   // 1 if source view is UNORM holding sRGB values (needs sRGB->linear before SRGB RT)
} pc;

layout(location = 0) in vec2 in_uv;
layout(location = 0) out vec4 out_color;

vec3 srgb_to_linear(vec3 c) {
    vec3 lo = c / 12.92;
    vec3 hi = pow((c + 0.055) / 1.055, vec3(2.4));
    return mix(lo, hi, step(vec3(0.04045), c));
}

// RGBA: alpha matters for overlay layers, which are blended over the scene.
vec4 fetch_linear(vec2 uv) {
    vec4 rgba = clamp(texture(u_eye_tex, uv), vec4(0.0), vec4(1.0));
    if (pc.decode_srgb != 0) {
        rgba.rgb = srgb_to_linear(rgba.rgb);
    }
    return rgba;
}

// Averaging taps of an overlay must weight colour by alpha: a transparent texel's colour is
// meaningless (often black) and would darken the overlay's edges.
vec4 premul(vec4 c) {
    return vec4(c.rgb * c.a, c.a);
}

void main() {
    bool large = pc.large_size != 0;
    // Padding repeats the outer edge. The headset crops it before expansion.
    vec2 active_uv = min(in_uv * pc.uv_scale, vec2(1.0));
    vec2 screen_uv = pc.large_size == 2
        ? vec2(inv_business_1(active_uv.x), inv_business_1(active_uv.y))
        : vec2(inv_mesh(active_uv.x, large), inv_mesh(active_uv.y, large));
    vec2 sample_uv = vec2(
        mix(pc.bounds.x, pc.bounds.y, clamp(screen_uv.x, 0.0, 1.0)),
        mix(pc.bounds.z, pc.bounds.w, clamp(screen_uv.y, 0.0, 1.0))
    );

    // Analytic pixel footprint in source texture UV space (no mipmaps on SteamVR swapchains).
    vec2 dx = dFdx(sample_uv);
    vec2 dy = dFdy(sample_uv);
    vec2 tex_sz = vec2(textureSize(u_eye_tex, 0));
    float max_span = max(length(dx * tex_sz), length(dy * tex_sz));

    vec4 acc = vec4(0.0);
    if (max_span <= 1.25) {
        // Near 1:1 native sampling in fovea center: single hardware bilinear tap preserves maximum sharpness
        acc = fetch_linear(sample_uv);
    } else if (max_span <= 2.75) {
        // Moderate minification (1.25x..2.75x): 2x2 stratified supersampling (+/-0.25 px)
        const float o[2] = float[2](-0.25, 0.25);
        for (int j = 0; j < 2; ++j) {
            for (int i = 0; i < 2; ++i) {
                acc += premul(fetch_linear(clamp(sample_uv + dx * o[i] + dy * o[j], vec2(0.0), vec2(1.0))));
            }
        }
        acc *= 0.25;
    } else {
        // Strong minification in outer periphery/floor (2.75x..16x): 4x4 stratified box filter
        const float o[4] = float[4](-0.375, -0.125, 0.125, 0.375);
        for (int j = 0; j < 4; ++j) {
            for (int i = 0; i < 4; ++i) {
                acc += premul(fetch_linear(clamp(sample_uv + dx * o[i] + dy * o[j], vec2(0.0), vec2(1.0))));
            }
        }
        acc *= 0.0625;
    }
    if (max_span > 1.25) {
        // Back to straight alpha for the SRC_ALPHA / ONE_MINUS_SRC_ALPHA blend.
        acc.rgb = acc.a > 1e-5 ? acc.rgb / acc.a : vec3(0.0);
    }

    out_color = acc;
}
