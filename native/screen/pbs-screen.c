// SPDX-License-Identifier: AGPL-3.0-or-later
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <libswscale/swscale.h>
#include "screencopy.h"

typedef struct zwlr_screencopy_frame_v1 Frame;
typedef struct zwlr_screencopy_manager_v1 Manager;

struct output {
    struct output *next;
    struct wl_output *wl;
    uint32_t id;
    char *name;
    int w, h, transform;
};

struct source {
    struct wl_buffer *buffer;
    uint8_t *map;
    uint32_t format, w, h, stride;
    size_t size;
};

struct app {
    struct wl_display *display;
    struct wl_registry *registry;
    struct wl_shm *shm;
    struct output *outputs, *selected;
    Manager *manager;
    uint32_t manager_id, shm_id, version;
    bool list, test, failed, offered, ready, inverted;
    bool zoom_control, zoomed, control_eof;
    int zx, zy;
    char line[32];
    unsigned used;
    int w, h, fps;
    struct source src;
    struct SwsContext *scale;
    uint8_t *rgba, *rotated;
};

static volatile sig_atomic_t stopped, paused;
static void handle(int sig) {
    if (sig == SIGUSR1) paused = 1;
    else if (sig == SIGUSR2) paused = 0;
    else stopped = 1;
}

static void fail(struct app *a, const char *why) {
    if (!a->failed) fprintf(stderr, "pbs-screen: %s\n", why);
    a->failed = true;
}

static int64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static void geometry(void *data, struct wl_output *wl, int x, int y, int w, int h,
                     int subpixel, const char *make, const char *model, int transform) {
    ((struct output *)data)->transform = transform;
}
static void mode(void *data, struct wl_output *wl, uint32_t flags, int w, int h, int rate) {
    if (flags & WL_OUTPUT_MODE_CURRENT) {
        struct output *o = data;
        o->w = w; o->h = h;
    }
}
static void output_name(void *data, struct wl_output *wl, const char *name) {
    struct output *o = data;
    if (!o->name && name && *name && !strpbrk(name, " \t\r\n")) o->name = strdup(name);
}
static void done(void *data, struct wl_output *wl) {}
static void scale(void *data, struct wl_output *wl, int factor) {}
static void desc(void *data, struct wl_output *wl, const char *description) {}
static const struct wl_output_listener output_events = {
    .geometry = geometry, .mode = mode, .done = done, .scale = scale,
    .name = output_name, .description = desc
};

static void global(void *data, struct wl_registry *reg, uint32_t id, const char *iface, uint32_t version) {
    struct app *a = data;
    if (!strcmp(iface, wl_output_interface.name) && version >= 4) {
        struct output *o = calloc(1, sizeof(*o));
        if (!o) return fail(a, "Kein Speicher für Ausgabeliste");
        o->id = id;
        o->next = a->outputs;
        a->outputs = o;
        o->wl = wl_registry_bind(reg, id, &wl_output_interface, 4);
        if (!o->wl || wl_output_add_listener(o->wl, &output_events, o) < 0)
            fail(a, "wl_output konnte nicht initialisiert werden");
    } else if (!strcmp(iface, wl_shm_interface.name)) {
        a->shm_id = id;
    } else if (!strcmp(iface, zwlr_screencopy_manager_v1_interface.name)) {
        a->manager_id = id;
        a->version = version < 3 ? version : 3;
    }
}

static void remove_global(void *data, struct wl_registry *reg, uint32_t id) {
    struct app *a = data;
    if (id == a->manager_id || id == a->shm_id)
        fail(a, "Wayland hat die Aufnahme beendet");
    for (struct output *o = a->outputs; o; o = o->next) {
        if (o->id != id || !o->wl) continue;
        if (a->selected == o) fail(a, "Der gewählte Monitor wurde getrennt");
        wl_output_release(o->wl);
        o->wl = NULL;
    }
}
static const struct wl_registry_listener registry_events = {global, remove_global};

static void discover(struct app *a, const char *name) {
    a->display = wl_display_connect(NULL);
    if (!a->display) return fail(a, "Wayland-Verbindung fehlgeschlagen");
    a->registry = wl_display_get_registry(a->display);
    if (!a->registry || wl_registry_add_listener(a->registry, &registry_events, a) < 0 ||
        wl_display_roundtrip(a->display) < 0 || wl_display_roundtrip(a->display) < 0)
        return fail(a, "Wayland-Ausgabeliste nicht verfügbar");
    if (a->failed) return;
    if (!a->manager_id || !a->shm_id)
        return fail(a, "Wayland benötigt wlr-screencopy und wl_shm");
    int count = 0;
    for (struct output *o = a->outputs; o; o = o->next) {
        if (!o->wl || !o->name || o->w < 1 || o->h < 1) continue;
        ++count;
        if (a->list) {
            const bool sideways = o->transform & 1;
            printf("%s %d %d\n", o->name, sideways ? o->h : o->w, sideways ? o->w : o->h);
        } else if (!strcmp(o->name, name)) {
            if (a->selected) return fail(a, "Monitorname ist nicht eindeutig");
            a->selected = o;
        }
    }
    if (!count) return fail(a, "Kein aktiver Monitor mit wl_output.name (v4)");
    // Listing never binds the capture interface or opens a frame.
    if (a->list) return;
    if (!a->selected) return fail(a, "Der gewählte Monitor ist nicht verfügbar");
    a->manager = wl_registry_bind(a->registry, a->manager_id,
                                  &zwlr_screencopy_manager_v1_interface, a->version);
    a->shm = wl_registry_bind(a->registry, a->shm_id, &wl_shm_interface, 1);
    if (!a->manager || !a->shm) fail(a, "Wayland-Aufnahme nicht verfügbar");
}

static enum AVPixelFormat pixel_format(uint32_t f) {
    switch (f) {
    case WL_SHM_FORMAT_ARGB8888: case WL_SHM_FORMAT_XRGB8888: return AV_PIX_FMT_BGR0;
    case WL_SHM_FORMAT_ABGR8888: case WL_SHM_FORMAT_XBGR8888: return AV_PIX_FMT_RGB0;
    case WL_SHM_FORMAT_RGBA8888: case WL_SHM_FORMAT_RGBX8888: return AV_PIX_FMT_0BGR;
    case WL_SHM_FORMAT_BGRA8888: case WL_SHM_FORMAT_BGRX8888: return AV_PIX_FMT_0RGB;
    case WL_SHM_FORMAT_ARGB2101010: case WL_SHM_FORMAT_XRGB2101010: return AV_PIX_FMT_X2RGB10LE;
    case WL_SHM_FORMAT_ABGR2101010: case WL_SHM_FORMAT_XBGR2101010: return AV_PIX_FMT_X2BGR10LE;
    default: return AV_PIX_FMT_NONE;
    }
}

static void release_source(struct source *s) {
    if (s->buffer) wl_buffer_destroy(s->buffer);
    if (s->map) munmap(s->map, s->size);
    *s = (struct source){0};
}

static void offer(void *data, Frame *frame, uint32_t f, uint32_t w, uint32_t h, uint32_t stride) {
    struct app *a = data;
    struct source *s = &a->src;
    if (paused || stopped || a->failed) return;
    if (pixel_format(f) == AV_PIX_FMT_NONE) {
        fprintf(stderr, "pbs-screen: wl_shm 0x%08x\n", f);
        return fail(a, "Unbekanntes Pixelformat");
    }
    if (!w || !h || w > 16384 || h > 16384 || stride < 4*w ||
        (uint64_t)stride*h > 512u*1024*1024)
        return fail(a, "Ungültige Bildabmessungen");
    if (!s->buffer || s->format != f || s->w != w || s->h != h || s->stride != stride) {
        release_source(s);
        size_t bytes = (size_t)stride*h + 64;
        int fd = memfd_create("pbs-screen", MFD_CLOEXEC);
        if (fd < 0 || ftruncate(fd, (off_t)bytes) != 0) {
            if (fd >= 0) close(fd);
            return fail(a, "memfd konnte nicht angelegt werden");
        }
        void *map = mmap(NULL, bytes, PROT_READ, MAP_SHARED, fd, 0);
        struct wl_shm_pool *pool = map == MAP_FAILED ? NULL : wl_shm_create_pool(a->shm, fd, (int)bytes);
        close(fd);
        if (!pool) {
            if (map != MAP_FAILED) munmap(map, bytes);
            return fail(a, "Wayland-Speicher nicht verfügbar");
        }
        *s = (struct source){.map = map, .size = bytes, .format = f, .w = w, .h = h, .stride = stride};
        s->buffer = wl_shm_pool_create_buffer(pool, 0, (int)w, (int)h, (int)stride, f);
        wl_shm_pool_destroy(pool);
        if (!s->buffer) return fail(a, "Wayland-Bildpuffer nicht verfügbar");
    }
    a->offered = true;
    if (a->version < 3) zwlr_screencopy_frame_v1_copy(frame, s->buffer);
}

static void buffers_done(void *data, Frame *frame) {
    struct app *a = data;
    if (a->failed || paused || stopped) return;
    if (!a->offered) return fail(a, "Der Monitor bietet keinen wl_shm-Puffer an");
    zwlr_screencopy_frame_v1_copy(frame, a->src.buffer);
}
static void flags(void *data, Frame *frame, uint32_t value) {
    ((struct app *)data)->inverted = !!(value & ZWLR_SCREENCOPY_FRAME_V1_FLAGS_Y_INVERT);
}
static void ready(void *data, Frame *frame, uint32_t hi, uint32_t lo, uint32_t ns) {
    ((struct app *)data)->ready = true;
}
static void failed(void *data, Frame *frame) { fail(data, "Aufnahme vom Compositor beendet"); }
static void damage(void *data, Frame *frame, uint32_t x, uint32_t y, uint32_t w, uint32_t h) {}
static void dma(void *data, Frame *frame, uint32_t f, uint32_t w, uint32_t h) {}
static const struct zwlr_screencopy_frame_v1_listener frame_events = {
    .buffer = offer, .flags = flags, .ready = ready, .failed = failed, .damage = damage,
    .linux_dmabuf = dma, .buffer_done = buffers_done,
};

// A single poll loop services hot-unplug and Wayland even under pipe backpressure.
static void pump(struct app *a, int ms, bool writing) {
    struct pollfd fds[2] = {{STDOUT_FILENO, writing ? POLLOUT : 0, 0}, {-1, POLLIN, 0}};
    if (a->display) {
        fds[1].fd = wl_display_get_fd(a->display);
        if (wl_display_flush(a->display) < 0) {
            if (errno != EAGAIN) return fail(a, "Wayland-Verbindung unterbrochen");
            fds[1].events |= POLLOUT;
        }
    }
    if (poll(fds, 2, ms) < 0) {
        if (errno != EINTR) fail(a, "poll fehlgeschlagen");
        return;
    }
    if (fds[0].revents & (POLLERR|POLLHUP|POLLNVAL)) stopped = 1;
    if (fds[1].revents & (POLLERR|POLLHUP|POLLNVAL)) return fail(a, "Wayland beendet");
    if ((fds[1].revents & POLLIN) && wl_display_dispatch(a->display) < 0)
        fail(a, "Wayland-Ereignisfehler");
}

static void capture(struct app *a) {
    a->offered = a->ready = a->inverted = false;
    Frame *frame = zwlr_screencopy_manager_v1_capture_output(a->manager, 1, a->selected->wl);
    if (!frame) return fail(a, "Keine Aufnahme möglich");
    if (zwlr_screencopy_frame_v1_add_listener(frame, &frame_events, a) < 0)
        fail(a, "Wayland-Frame nicht verfügbar");
    const int64_t deadline = now_ns() + 5000000000LL;
    while (!stopped && !paused && !a->failed && !a->ready) {
        pump(a, 100, false);
        if (now_ns() >= deadline && !a->ready) fail(a, "Zeitüberschreitung beim Bildempfang");
    }
    zwlr_screencopy_frame_v1_destroy(frame);
    if (!a->ready) release_source(&a->src);
}

// Read complete commands only, retaining the last valid crop across frames.
// Limit work per frame even if the controller writes faster than we draw.
static void command(struct app *a) {
    if (a->used >= sizeof a->line) return;
    if (a->used == 1 && a->line[0] == 'F') {
        a->zoomed = false;
        return;
    }
    if (a->used < 5 || memcmp(a->line, "Z ", 2)) return;
    unsigned i = 2;
    int xy[2] = {0};
    for (int n = 0; n < 2; ++n) {
        unsigned start = i;
        while (i < a->used && a->line[i] >= '0' && a->line[i] <= '9') {
            xy[n] = 10*xy[n] + (a->line[i++] - '0');
            if (xy[n] > 600000) return;
        }
        if (i == start) return;
        if (!n && (i == a->used || a->line[i++] != ' ')) return;
    }
    if (i != a->used) return;
    a->zx = xy[0];
    a->zy = xy[1];
    a->zoomed = true;
}

static void read_commands(struct app *a) {
    char buf[4096];
    for (int pass = 0; pass < 4; ++pass) {
        ssize_t n = read(STDIN_FILENO, buf, sizeof buf);
        if (!n) a->control_eof = true;
        if (n < 0 && errno != EAGAIN && errno != EINTR)
            return fail(a, "Fehler im Zoom-Steuerkanal");
        if (n <= 0) return;
        for (ssize_t i = 0; i < n; ++i) {
            if (buf[i] == '\n') {
                command(a);
                a->used = 0;
            } else if (a->used < sizeof a->line) {
                a->line[a->used++] = buf[i];
            }
        }
    }
}

static int crop_origin(int axis, int size, int *span) {
    *span = (2*size + 2)/5;
    if (!*span) *span = 1;
    int start = (int)(((int64_t)axis*size + 500000)/1000000);
    return start > size - *span ? size - *span : start;
}

static void convert(struct app *a) {
    const struct source *s = &a->src;
    int transform = a->selected ? a->selected->transform : WL_OUTPUT_TRANSFORM_NORMAL;
    // Undo the output transform. Reflections, including the two diagonal
    // reflections, are self-inverse. Quarter turns need the opposite angle.
    if (transform == WL_OUTPUT_TRANSFORM_90 || transform == WL_OUTPUT_TRANSFORM_270)
        transform ^= 2;
    int w = (transform & 1) ? a->h : a->w, h = (transform & 1) ? a->w : a->h;
    const uint8_t *input[4] = {s->map};
    int stride[4] = {(int)s->stride};
    if (a->inverted) {
        input[0] += (size_t)(s->h - 1)*s->stride;
        stride[0] = -stride[0];
    }
    int sw = (int)s->w, sh = (int)s->h;
    if (a->zoomed) {
        // Invert the same transform as the output loop, using the available
        // travel (60% of the screen) for reflected rectangle origins.
        int x = a->zx, y = a->zy, u = x, v = y;
        switch (transform & 3) {
        case 1: u = 600000-y; v = x; break;
        case 2: u = 600000-x; v = 600000-y; break;
        case 3: u = y; v = 600000-x; break;
        }
        if (transform & 4) u = 600000-u;
        int left = crop_origin(u, sw, &sw);
        int top = crop_origin(v, sh, &sh);
        input[0] += (int64_t)top*stride[0] + 4*left;
    }
    if (transform && !a->rotated) {
        a->rotated = malloc((size_t)w*h*4 + 64);
        if (!a->rotated) return fail(a, "Kein Speicher zum Drehen");
    }
    uint8_t *out[4] = {transform ? a->rotated : a->rgba};
    int pitch[4] = {4*w};
    a->scale = sws_getCachedContext(a->scale, sw, sh, pixel_format(s->format),
                                    w, h, AV_PIX_FMT_RGBA,
                                    (a->zoom_control ? SWS_BICUBIC : SWS_BILINEAR) | SWS_FULL_CHR_H_INT,
                                    NULL, NULL, NULL);
    if (!a->scale || sws_scale(a->scale, input, stride, 0, sh, out, pitch) != h)
        return fail(a, "Farbumwandlung fehlgeschlagen");
    // Opaque desktop, even for XRGB where the compositor leaves X unspecified.
    uint32_t *dst = (uint32_t *)a->rgba;
    const uint32_t *src = (const uint32_t *)out[0];
    if (!transform) {
        for (int i = 0; i < w*h; i++) dst[i] |= 0xff000000u;
        return;
    }
    for (int y = 0; y < h; ++y) {
        for (int x = 0; x < w; ++x) {
            int u = (transform & 4) ? w-1-x : x;
            int row = y, col = u;
            switch (transform & 3) {
            case 1: row = w-1-u; col = y; break;
            case 2: row = h-1-y; col = w-1-u; break;
            case 3: row = u; col = h-1-y; break;
            }
            dst[row*a->w + col] = src[y*w+x] | 0xff000000u;
        }
    }
}

static void pattern(struct app *a, unsigned tick) {
    const int w = 320, h = 180;
    struct source *s = &a->src;
    if (!s->map) {
        *s = (struct source){.format = WL_SHM_FORMAT_XRGB8888, .w = w, .h = h,
                             .stride = w*4, .size = (size_t)w*h*4 + 64};
        s->map = mmap(NULL, s->size, PROT_READ|PROT_WRITE, MAP_PRIVATE|MAP_ANONYMOUS, -1, 0);
        if (s->map == MAP_FAILED) {
            s->map = NULL;
            return fail(a, "Kein Speicher für das Testbild");
        }
    }
    uint32_t *p = (uint32_t *)s->map;
    static const uint32_t colors[] = {0xff0000, 0x00ff00, 0x0000ff, 0xffff00};
    for (int y = 0; y < h; y++)
        for (int x = 0; x < w; x++)
            *p++ = y >= 86 && y < 94 && x/8 == (int)(tick % 40)
                 ? 0xffffff : colors[2*(y >= 90)+(x >= 160)];
    a->ready = true;
}

static void stream(struct app *a) {
    const size_t bytes = (size_t)a->w*a->h*4;
    int old = fcntl(STDOUT_FILENO, F_GETFL);
    if (old < 0 || fcntl(STDOUT_FILENO, F_SETFL, old | O_NONBLOCK) < 0)
        return fail(a, "Ausgabekanal nicht verfügbar");
    int in_flags = -1;
    if (a->zoom_control) {
        in_flags = fcntl(STDIN_FILENO, F_GETFL);
        if (in_flags < 0 || fcntl(STDIN_FILENO, F_SETFL, in_flags | O_NONBLOCK) < 0)
            fail(a, "Zoom-Steuerkanal nicht verfügbar");
    }
    a->rgba = malloc(bytes + 64);
    if (!a->rgba) fail(a, "Kein Speicher für RGBA");
    int64_t next = 0, period = 1000000000LL / a->fps;
    unsigned tick = 0;
    while (!a->failed && !stopped) {
        if (paused) {
            release_source(&a->src);
            pump(a, 100, false);
            next = 0;
            continue;
        }
        int64_t now = now_ns();
        if (now < next) {
            int ms = (int)((next-now+999999)/1000000);
            pump(a, ms > 100 ? 100 : ms, false);
            continue;
        }
        next = (next && now-next < period/2 ? next : now) + period;
        if (a->test) pattern(a, tick++);
        else capture(a);
        if (stopped || paused || a->failed || !a->ready) continue;
        if (a->zoom_control && !a->control_eof) read_commands(a);
        if (!a->failed) convert(a);
        // Never truncate an in-flight packet on pause. SIGTERM always exits.
        for (size_t pos = 0; pos < bytes && !stopped && !a->failed;) {
            if (paused && !pos) break;
            ssize_t n = write(STDOUT_FILENO, a->rgba + pos, bytes-pos);
            if (n > 0) pos += (size_t)n;
            else if (n < 0 && errno == EAGAIN) pump(a, 100, true);
            else if (n < 0 && errno == EINTR) continue;
            else if (n < 0 && errno == EPIPE) stopped = 1;
            else fail(a, "Schreiben des RGBA-Bildes fehlgeschlagen");
        }
    }
    if (in_flags >= 0) (void)fcntl(STDIN_FILENO, F_SETFL, in_flags);
    (void)fcntl(STDOUT_FILENO, F_SETFL, old);
}

static int number(const char *text, int max) {
    char *end;
    long n = strtol(text, &end, 10);
    return (*end || n < 1 || n > max) ? 0 : (int)n;
}
static int usage(int code) {
    fprintf(stderr, "pbs-screen --list\n"
            "pbs-screen (--output NAME | --test) [--width 1600 --height 900 --fps 20] [--zoom-control]\n"
            "Zoom über stdin mit Z x y (0 bis 600000) oder F für Vollbild.\n"
            "stdout: RGBA8, top-down. SIGUSR1: Pause, SIGUSR2: weiter.\n");
    return code;
}

int main(int argc, char **argv) {
    const pid_t supervisor = getppid();
    struct app a = {.w = 1600, .h = 900, .fps = 20};
    const char *name = NULL;
    static const struct option opts[] = {
        {"output", required_argument, NULL, 'o'}, {"width", required_argument, NULL, 'w'},
        {"height", required_argument, NULL, 'h'}, {"fps", required_argument, NULL, 'f'},
        {"test", no_argument, NULL, 't'}, {"list", no_argument, NULL, 'l'},
        {"zoom-control", no_argument, NULL, 'z'},
        {"help", no_argument, NULL, 'H'}, {NULL, 0, NULL, 0}
    };
    int c;
    while ((c = getopt_long(argc, argv, "", opts, NULL)) >= 0) {
        switch (c) {
        case 'o': if (name || !*optarg) return usage(2); name = optarg; break;
        case 'w': a.w = number(optarg, 8192); break;
        case 'h': a.h = number(optarg, 8192); break;
        case 'f': a.fps = number(optarg, 120); break;
        case 'z': a.zoom_control = true; break;
        case 't': a.test = true; break;
        case 'l': a.list = true; break;
        case 'H': return usage(0);
        default: return usage(2);
        }
    }
    if (optind != argc || a.list + a.test + !!name != 1 || !a.w || !a.h || !a.fps ||
        (a.list && a.zoom_control) || (!a.list && isatty(STDOUT_FILENO))) return usage(2);
    // Also end a paused capture if its supervisor died before we could arm
    // PDEATHSIG, or gets killed later without closing its pipes cleanly.
    if (!a.list && (supervisor <= 1 || prctl(PR_SET_DUMPABLE, 0L, 0L, 0L, 0L) < 0 ||
                    prctl(PR_SET_PDEATHSIG, SIGKILL) < 0 ||
                    getppid() != supervisor)) {
        fprintf(stderr, "pbs-screen: Kein aktiver Steuerprozess\n");
        return 1;
    }
    struct sigaction action = {.sa_handler = handle};
    sigemptyset(&action.sa_mask);
    sigaction(SIGTERM, &action, NULL);
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGUSR1, &action, NULL);
    sigaction(SIGUSR2, &action, NULL);
    signal(SIGPIPE, SIG_IGN);
    struct rlimit no_core = {0, 0};
    setrlimit(RLIMIT_CORE, &no_core);
    if (!a.test) discover(&a, name);
    if (!a.list && !a.failed && !stopped) {
        fprintf(stderr, "pbs-screen: %s %dx%d RGBA %d fps\n", a.test ? "Test" : name, a.w, a.h, a.fps);
        stream(&a);
    }
    release_source(&a.src);
    sws_freeContext(a.scale);
    free(a.rgba);
    free(a.rotated);
    if (a.manager) zwlr_screencopy_manager_v1_destroy(a.manager);
    if (a.shm) wl_shm_destroy(a.shm);
    while (a.outputs) {
        struct output *o = a.outputs;
        a.outputs = o->next;
        if (o->wl) wl_output_release(o->wl);
        free(o->name);
        free(o);
    }
    if (a.registry) wl_registry_destroy(a.registry);
    if (a.display) wl_display_disconnect(a.display);
    return a.failed ? 1 : 0;
}
