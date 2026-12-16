// Fixed AADT in PICO Business Streaming 2.2. Shared by GLSL and the CPU test.
// The headset's mesh has 48 equal cells on each axis. Find the encoded
// coordinate's cell in constant time and invert its linear interpolation.
// Symmetry lets us work on the lower half. At high resolutions the corner
// of the analytic curve is INSIDE cell 15, so its upper endpoint uses the
// central slope while its lower endpoint uses the quadratic.
float inv_mesh(float y, bool large) {
    float z = max(0.0f, min(y, 1.0f - y));
    float quadratic = large ? 1.7213555574417114f : 2.0f;
    float slope_inv = large ? 0.55f : (2.0f / 3.0f);
    float first_linear = large ? 16.0f : 12.0f;
    float center = 0.5f + (z - 0.5f) * slope_inv;
    float s = center;
    if (center * 48.0f < first_linear) {
        float i = min(floor(sqrt(z / quadratic) * 48.0f), first_linear - 1.0f);
        float lo = i / 48.0f;
        float hi = (i + 1.0f) / 48.0f;
        float v0 = quadratic * lo * lo;
        float v1 = large && i == 15.0f ? 0.5f + (hi - 0.5f) / slope_inv
                                       : quadratic * hi * hi;
        s = lo + (z - v0) / ((v1 - v0) * 48.0f);
    }
    return y > 0.5f ? 1.0f - s : s;
}


// Version 1.2.10 expands each fragment analytically, without the 2.x grid.
// Map the outgoing texture back to its source coordinate on the full eye.
float inv_business_1(float u) {
    float z = max(0.0f, min(u, 1.0f-u));
    float coord = z < 0.125f ? sqrt(z * 0.5f) : 0.25f + (z - 0.125f) * (2.0f / 3.0f);
    return u > 0.5f ? 1.0f - coord : coord;
}
