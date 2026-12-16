// SPDX-License-Identifier: AGPL-3.0-or-later
// Exercise the exact event formatter without loading SteamVR or creating a display.
#define main desktop_program_main
#include "desktop_overlay.cpp"
#undef main
#include <limits>

int main() {
    using namespace vr;
    int cases = 0;
    auto expect = [&](const VREvent_t &event, const char *expected) {
        const auto actual = pointer_line(event, 1600, 900);
        ++cases;
        if (actual != expected) {
            std::fprintf(stderr, "Case %d, event %u: expected [%s], received [%s]\n",
                         cases, event.eventType, expected, actual.c_str());
            std::exit(1);
        }
    };
    auto mouse = [](EVREventType type, float x, float y, uint32_t button = 0) {
        VREvent_t e{};
        e.eventType = type;
        e.data.mouse.x = x;
        e.data.mouse.y = y;
        e.data.mouse.button = button;
        return e;
    };

    // Coordinates in GL originate at the bottom left, the output at the top left.
    expect(mouse(VREvent_MouseMove, 0, 900), "M 0 0\n");
    expect(mouse(VREvent_MouseMove, 1600, 900), "M 1000000 0\n");
    expect(mouse(VREvent_MouseMove, 0, 0), "M 0 1000000\n");
    expect(mouse(VREvent_MouseMove, 1600, 0), "M 1000000 1000000\n");
    expect(mouse(VREvent_MouseMove, 800, 450), "M 500000 500000\n");
    expect(mouse(VREvent_MouseMove, 1, 1), "M 625 998889\n");
    expect(mouse(VREvent_MouseButtonDown, 400, 675, VRMouseButton_Left), "D 1 250000 250000\n");
    expect(mouse(VREvent_MouseButtonUp, 1200, 225, VRMouseButton_Left), "U 1 750000 750000\n");
    expect(mouse(VREvent_MouseButtonDown, 1200, 675, VRMouseButton_Right), "D 2 750000 250000\n");
    expect(mouse(VREvent_MouseButtonUp, 400, 225, VRMouseButton_Right), "U 2 250000 750000\n");
    expect(mouse(VREvent_MouseButtonDown, 800, 450, VRMouseButton_Middle), "D 4 500000 500000\n");
    expect(mouse(VREvent_MouseButtonUp, 800, 450, VRMouseButton_Middle), "U 4 500000 500000\n");
    expect(mouse(VREvent_MouseButtonDown, 800, 450, 3), "");
    expect(mouse(VREvent_MouseButtonUp, 800, 450, 0), "");

    // Invalid pointer positions and loss of focus must release any held buttons.
    constexpr auto nan = std::numeric_limits<float>::quiet_NaN();
    constexpr auto inf = std::numeric_limits<float>::infinity();
    expect(mouse(VREvent_MouseMove, nan, 450), "R\n");
    expect(mouse(VREvent_MouseButtonDown, 800, nan, VRMouseButton_Left), "R\n");
    expect(mouse(VREvent_MouseButtonUp, 800, inf, VRMouseButton_Right), "R\n");
    expect(mouse(VREvent_MouseMove, -0.5f, 450), "R\n");
    expect(mouse(VREvent_MouseMove, 1600.5f, 450), "R\n");
    expect(mouse(VREvent_MouseMove, 800, -1), "R\n");
    expect(mouse(VREvent_MouseMove, 800, 901), "R\n");
    auto stale = mouse(VREvent_MouseButtonDown, 800, 450, VRMouseButton_Left);
    stale.eventAgeSeconds = .25f;
    expect(stale, "D 1 500000 500000\n");
    stale.eventAgeSeconds = .26f;
    expect(stale, "R\n");
    stale.eventType = VREvent_MouseButtonUp;
    expect(stale, "R\n");
    stale.eventType = VREvent_ScrollDiscrete;
    expect(stale, "R\n");
    stale.eventType = VREvent_MouseMove;
    stale.eventAgeSeconds = nan;
    expect(stale, "R\n");
    VREvent_t ev{};
    ev.eventType = VREvent_FocusLeave;
    expect(ev, "R\n");
    ev.eventType = VREvent_FocusEnter;
    expect(ev, "");

    ev.eventType = VREvent_ScrollDiscrete;
    ev.data.scroll.xdelta = 3;
    auto wheel = [&](float y, const char *expected) {
        ev.data.scroll.ydelta = y;
        expect(ev, expected);
    };
    wheel(0, "");
    wheel(nan, "");
    wheel(-inf, "");
    wheel(0.1f, "S -1\n");
    wheel(-1, "S 1\n");
    wheel(2.5f, "S -3\n");
    wheel(-9000, "S 8\n");
    wheel(std::numeric_limits<float>::max(), "S -8\n");
    ev.eventType = VREvent_ScrollSmooth;
    wheel(1, "");
    std::printf("PASS: %d synthetic OpenVR pointer events\n", cases);
}
