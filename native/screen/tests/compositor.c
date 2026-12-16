/* Local-only Wayland fixture. No socket path, physical outputs, or screen access.
 * The test supplies a private socketpair, two synthetic monitors and RGB bars. */
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <wayland-server.h>
#include "screencopy-server.h"

enum { W = 128, H = 72, STRIDE = W * 4 + 32 };
static const uint32_t formats[] = {
    WL_SHM_FORMAT_XRGB8888, WL_SHM_FORMAT_XBGR8888,
    WL_SHM_FORMAT_XRGB2101010, WL_SHM_FORMAT_XBGR2101010,
    WL_SHM_FORMAT_RGBA8888, WL_SHM_FORMAT_BGRA8888,
};
static struct wl_display *server;
static struct wl_global *selected;
static unsigned frames;
static const char *test;
static void finish(struct wl_listener *listener, void *data) { wl_display_terminate(server); }
static void destroy(struct wl_client *c, struct wl_resource *r) { wl_resource_destroy(r); }
static void output(struct wl_client *c, void *data, uint32_t version, uint32_t id) {
    static const struct wl_output_interface impl = {.release = destroy};
    struct wl_resource *r = wl_resource_create(c, &wl_output_interface, version, id);
    wl_resource_set_implementation(r, &impl, data, NULL);
    wl_output_send_name(r, data);
    wl_output_send_description(r, "Simulated display");
    int transform = !strncmp(test, "rotation", 8) ? atoi(test+8) : WL_OUTPUT_TRANSFORM_NORMAL;
    wl_output_send_geometry(r, 0, 0, 400, 200, 0, "Test", "Test", transform);
    wl_output_send_mode(r, WL_OUTPUT_MODE_CURRENT, W, H, 60000);
    wl_output_send_scale(r, 1);
    wl_output_send_done(r);
}
static uint32_t format(void) { return formats[(frames / 2) % 6]; }
static void copy(struct wl_client *c, struct wl_resource *r, struct wl_resource *target) {
    struct wl_shm_buffer *b = wl_shm_buffer_get(target);
    assert(b && wl_shm_buffer_get_format(b) == format());
    assert(wl_shm_buffer_get_width(b) == W && wl_shm_buffer_get_height(b) == H);
    assert(wl_shm_buffer_get_stride(b) == STRIDE);
    wl_shm_buffer_begin_access(b);
    uint8_t *bytes = wl_shm_buffer_get_data(b);
    const int invert = frames & 1;
    const unsigned f = frames/2 % 6;
    for (int y = 0; y < H; ++y) {
        uint32_t *row = (uint32_t *)(bytes + STRIDE * (invert ? H-1-y : y));
        for (int x = 0; x < W; ++x) {
            unsigned red = y < H/2 ? x < W/2 : x >= W/2;
            unsigned green = x >= W/2, blue = y >= H/2 && x < W/2;
            if (f & 1) { unsigned tmp = red; red = blue; blue = tmp; }
            if (f == 2 || f == 3)
                row[x] = ((red << 20) | (green << 10) | blue) * 1023;
            else
                row[x] = (((red << 16) | (green << 8) | blue) * 255) << (f >= 4 ? 8 : 0);
        }
    }
    wl_shm_buffer_end_access(b);
    zwlr_screencopy_frame_v1_send_flags(r, invert);
    zwlr_screencopy_frame_v1_send_ready(r, 0, 0, frames);
    if (++frames == 12) wl_global_remove(selected);
}
static void capture(struct wl_client *c, struct wl_resource *m, uint32_t id, int cursor, struct wl_resource *o) {
    assert(!strcmp(wl_resource_get_user_data(o), "TEST-B") && cursor == 1);
    static const struct zwlr_screencopy_frame_v1_interface impl = {.copy = copy, .destroy = destroy};
    uint32_t version = wl_resource_get_version(m);
    struct wl_resource *r = wl_resource_create(c, &zwlr_screencopy_frame_v1_interface, version, id);
    wl_resource_set_implementation(r, &impl, NULL, NULL);
    if (!strcmp(test, "denied")) {
        zwlr_screencopy_frame_v1_send_failed(r);
        return;
    }
    if (strcmp(test, "dma-only"))
        zwlr_screencopy_frame_v1_send_buffer(r, format(), W, H, STRIDE);
    if (version >= 3) {
        zwlr_screencopy_frame_v1_send_linux_dmabuf(r, WL_SHM_FORMAT_XBGR8888, W, H);
        zwlr_screencopy_frame_v1_send_buffer_done(r);
    }
}
static void manager(struct wl_client *c, void *data, uint32_t version, uint32_t id) {
    static const struct zwlr_screencopy_manager_v1_interface impl = {.capture_output = capture, .destroy = destroy};
    struct wl_resource *r = wl_resource_create(c, &zwlr_screencopy_manager_v1_interface, version, id);
    wl_resource_set_implementation(r, &impl, NULL, NULL);
}

int main(int argc, char **argv) {
    assert(argc == 3);
    test = argv[1];
    server = wl_display_create();
    assert(server && wl_display_init_shm(server) == 0);
    for (int i = 1; i < 6; ++i) wl_display_add_shm_format(server, formats[i]);
    wl_global_create(server, &wl_output_interface, 4, "TEST-A", output);
    selected = wl_global_create(server, &wl_output_interface, 4, "TEST-B", output);
    wl_global_create(server, &zwlr_screencopy_manager_v1_interface,
                     !strcmp(test, "v2") ? 2 : 3, NULL, manager);
    struct wl_client *c = wl_client_create(server, atoi(argv[2]));
    assert(c);
    struct wl_listener l = {.notify = finish};
    wl_client_add_destroy_listener(c, &l);
    wl_display_run(server);
    wl_display_destroy(server);
    return 0;
}
