// Offline numerical test, independent of OpenVR and any physical GPU.
#include "../stream_aadt_geometry.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>

using std::floor;
using std::max;
using std::min;
using std::sqrt;
#include "../shaders/stream_aadt_curve.glsl"

static_assert(StreamAadtUvScale(1728) == 1.0f);
static_assert(StreamAadtUvScale(1920) == 1.0f);
static_assert(StreamAadtUvScale(2208) == 1.0f);
static_assert(CalcStreamAadtDim(320) == 256);
static_assert(CalcStreamAadtDim(1728) == 1152);
static_assert(CalcStreamAadtDim(1920) == 1280);
static_assert(CalcStreamAadtDim(1921) == 1280);
static_assert(CalcStreamAadtDim(1922) == 1344);
static_assert(CalcStreamAadtDim(2208) == 1472);
static_assert(CalcStreamAadtDim(2999) == 2048);
static_assert(CalcStreamAadtDim(3000) == 1664);
static_assert(CalcStreamAadtDim(3840) == 2112);
static_assert(CalcStreamAadtDim(8192) == 4544);

// Neo3 Business 1.2.10 uses the full compressed image in each preset.
static_assert(CalcStreamAadtDim(1664, true) == 1120 && StreamAadtUvScale(1664, true) == 1.0f);
static_assert(CalcStreamAadtDim(1920, true) == 1280 && StreamAadtUvScale(1920, true) == 1.0f);
static_assert(CalcStreamAadtDim(2160, true) == 1440 && StreamAadtUvScale(2160, true) == 1.0f);
static_assert(CalcStreamAadtDim(2560, true) == 1696 && StreamAadtUvScale(2560, true) == 1.0f);

// Independent double-precision reference of the headset's forward expansion.
// These are the piecewise analytic values at vertices, not at screen pixels.
static double vertex(double s, bool large) {
    double b = large ? 0.325 : 0.25;
    double q = large ? 1.7213555574417114 : 2.0;
    if (s < b) return q * s * s;
    if (s > 1.0 - b) return 1.0 - q * (1.0 - s) * (1.0 - s);
    return large ? (s - b) * (20.0 / 11.0) + (2.0 / 11.0)
                 : (s - b) * 1.5 + 0.125;
}

int main() {
    double biggest = 0.0;
    for (unsigned i=0; i<=100000; ++i) {
        double y=double(i)/100000;
        double u=inv_business_1(float(y));
        double err=std::abs(vertex(u,false)-y);
        biggest=std::max(biggest,err);
        if(err>1e-6) return 7;
    }
    std::printf("1.2.10 analytical mapping, 100001 samples, worst error %.7f pixels at 1920\n",biggest*1920);
    for (unsigned n = 320; n <= 8192; ++n) {
        const auto effective = unsigned(n < 3000 ? n * 2.0 / 3.0 : n * 11.0 / 20.0);
        double cropped = double(effective) / CalcStreamAadtDim(n);
        if (std::abs(cropped * StreamAadtUvScale(n) - 1.0) > 1e-7 ||
            effective != EffectiveStreamAadtDim(n) ||
            unsigned(std::ceil(effective / 64.0) * 64.0) != CalcStreamAadtDim(n)) {
            std::fprintf(stderr, "Size mismatch at %u\n", n);
            return EXIT_FAILURE;
        }
    }

    for (bool large : {false, true}) {
        double worst = 0.0;
        float previous = 0.0f;
        for (int i = 0; i < 48; ++i) {
            double a = vertex(double(i) / 48, large);
            double b = vertex(double(i + 1) / 48, large);
            for (int j = 0; j <= 16384; ++j) {
                double t = double(j) / 16384;
                float uv = float(a + (b - a) * t);
                float s = inv_mesh(uv, large);
                double error = std::abs(s - (i + t) / 48.0);
                if (!(s >= 0.0f && s <= 1.0f && error < 1e-6 && s >= previous)) {
                    std::fprintf(stderr, "Bad warp at large=%d cell=%d step=%d s=%.9g prev=%.9g error=%.9g\n",
                                 int(large), i, j, s, previous, error);
                    return EXIT_FAILURE;
                }
                previous = s;
                worst = max(worst, error);
            }
        }
        std::printf("large=%d %d samples, worst round-trip error %.9g (%.6g px at 8192)\n",
                    int(large), 48 * 16385, worst, worst * 8192);
    }
    return EXIT_SUCCESS;
}
