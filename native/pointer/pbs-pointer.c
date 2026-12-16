// PICO Business desktop pointer bridge for wlroots-compatible compositors.
// SPDX-License-Identifier: AGPL-3.0-or-later
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <linux/input-event-codes.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include "virtual-pointer.h"

enum { EXTENT = 1000000 };
typedef struct zwlr_virtual_pointer_v1 Pointer;
typedef struct zwlr_virtual_pointer_manager_v1 Manager;

struct output {
    struct output *next;
    struct wl_output *obj;
    uint32_t id;
    bool matches;
};

struct app {
    struct wl_display *display;
    struct wl_registry *registry;
    struct output *outputs, *selected;
    const char *name;
    uint32_t manager_id;
    Manager *manager;
    Pointer *pointer;
    unsigned held;
    bool failed;
};

static volatile sig_atomic_t stopped;
static void stop(int sig) { stopped = 1; }

static void fail(struct app *a, const char *msg) {
    if (!a->failed) fprintf(stderr, "pbs-pointer: %s\n", msg);
    a->failed = true;
}

static uint32_t millis(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint32_t)((uint64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000);
}

static void geometry(void *d, struct wl_output *o, int x, int y, int w, int h,
                     int subpixel, const char *make, const char *model, int transform) {}
static void mode(void *d, struct wl_output *o, uint32_t flags, int w, int h, int rate) {}
static void done(void *d, struct wl_output *o) {}
static void scale(void *d, struct wl_output *o, int factor) {}
static void description(void *d, struct wl_output *o, const char *desc) {}
static void named(void *data, struct wl_output *obj, const char *name) {
    struct app *a = data;
    for (struct output *o = a->outputs; o; o = o->next) {
        if (o->obj != obj) continue;
        o->matches = name && !strcmp(name, a->name);
        if (a->selected && (o == a->selected) != o->matches)
            fail(a, "Monitorzuordnung geändert");
        return;
    }
}

static const struct wl_output_listener output_events = {
    .geometry = geometry, .mode = mode, .done = done, .scale = scale,
    .name = named, .description = description
};

static void global(void *data, struct wl_registry *registry, uint32_t id,
                   const char *interface, uint32_t version) {
    struct app *a = data;
    if (!strcmp(interface, wl_output_interface.name) && version >= 4) {
        struct output *o = calloc(1, sizeof(*o));
        if (!o) { fail(a, "Kein Speicher"); return; }
        o->id = id;
        o->next = a->outputs;
        a->outputs = o;
        o->obj = wl_registry_bind(registry, id, &wl_output_interface, 4);
        if (!o->obj || wl_output_add_listener(o->obj, &output_events, a) < 0)
            fail(a, "wl_output nicht verfügbar");
    } else if (!strcmp(interface, zwlr_virtual_pointer_manager_v1_interface.name)
               && version >= 2 && !a->manager_id) {
        a->manager_id = id;
    }
}

static void removed(void *data, struct wl_registry *registry, uint32_t id) {
    struct app *a = data;
    if (id == a->manager_id) fail(a, "Virtuelle Maus nicht mehr verfügbar");
    for (struct output *o = a->outputs; o; o = o->next) {
        if (o->id != id || !o->obj) continue;
        if (o == a->selected) fail(a, "Monitor getrennt");
        wl_output_release(o->obj);
        o->obj = NULL;
    }
}
static const struct wl_registry_listener registry_events = {global, removed};

static void connect_pointer(struct app *a, bool check) {
    a->display = wl_display_connect(NULL);
    if (!a->display) { fail(a, "Wayland-Verbindung fehlgeschlagen"); return; }
    a->registry = wl_display_get_registry(a->display);
    if (!a->registry || wl_registry_add_listener(a->registry, &registry_events, a) < 0 ||
        wl_display_roundtrip(a->display) < 0 || wl_display_roundtrip(a->display) < 0) {
        fail(a, "Wayland-Ausgabeliste fehlt");
        return;
    }
    if (!a->manager_id) { fail(a, "wlr-virtual-pointer v2 fehlt"); return; }
    for (struct output *o = a->outputs; o; o = o->next) {
        if (!o->obj || !o->matches) continue;
        if (a->selected) { fail(a, "Monitorname ist nicht eindeutig"); return; }
        a->selected = o;
    }
    if (!a->selected) { fail(a, "Gewählter Monitor fehlt"); return; }
    // A check only binds the registry and named output objects.
    if (check || a->failed || stopped) return;
    a->manager = wl_registry_bind(a->registry, a->manager_id,
                                  &zwlr_virtual_pointer_manager_v1_interface, 2);
    if (a->manager)
        a->pointer = zwlr_virtual_pointer_manager_v1_create_virtual_pointer_with_output(
            a->manager, NULL, a->selected->obj);
    if (!a->pointer || wl_display_roundtrip(a->display) < 0)
        fail(a, "Virtuelle Maus konnte nicht angelegt werden");
}

static void button(struct app *a, uint32_t t, unsigned bit, bool down) {
    if (!!(a->held & bit) == down) return;
    uint32_t code = bit == 1 ? BTN_LEFT : bit == 2 ? BTN_RIGHT : BTN_MIDDLE;
    zwlr_virtual_pointer_v1_button(a->pointer, t, code,
        down ? WL_POINTER_BUTTON_STATE_PRESSED : WL_POINTER_BUTTON_STATE_RELEASED);
    if (down) a->held |= bit;
    else a->held &= ~bit;
}

static void release_all(struct app *a) {
    if (!a->held) return;
    uint32_t t = millis();
    // GTK3 can coalesce multiple releases in one wl_pointer frame, leaving
    // the application dragging even though the compositor released all keys.
    for (unsigned bit = 1; bit <= 4; bit <<= 1) {
        if (!(a->held & bit)) continue;
        button(a, t, bit, false);
        zwlr_virtual_pointer_v1_frame(a->pointer);
    }
}

// Decimal integers only. Check bounds before multiplying even on long lines.
static bool number(const char **at, unsigned max, unsigned *out) {
    const char *p = *at;
    if (*p < '0' || *p > '9') return false;
    unsigned n = 0;
    do {
        unsigned digit = (unsigned)(*p++ - '0');
        if (n > max / 10 || (n == max / 10 && digit > max % 10)) return false;
        n = n * 10 + digit;
    } while (*p >= '0' && *p <= '9');
    *out = n;
    *at = p;
    return true;
}

static bool command(struct app *a, const char *line) {
    const char *p = line;
    char op = *p++;
    if (op == 'R' && !*p) { release_all(a); return true; }
    if (!op || *p++ != ' ') return false;
    uint32_t t = millis();
    if (op == 'S') {
        int sign = *p == '-' ? -1 : 1;
        if (*p == '-' || *p == '+') ++p;
        unsigned n;
        if (!number(&p, 8, &n) || *p) return false;
        if (!n) return true;
        int steps = sign * (int)n;
        zwlr_virtual_pointer_v1_axis_source(a->pointer, WL_POINTER_AXIS_SOURCE_WHEEL);
        zwlr_virtual_pointer_v1_axis_discrete(a->pointer, t, WL_POINTER_AXIS_VERTICAL_SCROLL,
                                             wl_fixed_from_int(15 * steps), steps);
    } else {
        unsigned bit = 0, x, y;
        if (op == 'D' || op == 'U') {
            if (!number(&p, 4, &bit) || (bit != 1 && bit != 2 && bit != 4) || *p++ != ' ')
                return false;
        } else if (op != 'M') return false;
        if (!number(&p, EXTENT, &x) || *p++ != ' ' || !number(&p, EXTENT, &y) || *p)
            return false;
        zwlr_virtual_pointer_v1_motion_absolute(a->pointer, t, x, y, EXTENT, EXTENT);
        if (bit) button(a, t, bit, op == 'D');
    }
    zwlr_virtual_pointer_v1_frame(a->pointer);
    return true;
}

static void run(struct app *a, bool session) {
    char line[64];
    size_t used = 0;
    while (!stopped && !a->failed) {
        struct pollfd fds[] = {{wl_display_get_fd(a->display), POLLIN, 0}, {STDIN_FILENO, POLLIN, 0}};
        if (wl_display_flush(a->display) < 0) {
            if (errno != EAGAIN) { fail(a, "Wayland-Verbindung unterbrochen"); break; }
            fds[0].events |= POLLOUT;
            // Still observe the session ending when the compositor stalls.
            if (session) fds[1].events = 0;
            else fds[1].fd = -1;
        }
        if (poll(fds, 2, 200) < 0) {
            if (errno == EINTR) continue;
            fail(a, "poll fehlgeschlagen");
            break;
        }
        if (fds[0].revents & (POLLERR|POLLNVAL|POLLHUP) ||
            ((fds[0].revents & POLLIN) && wl_display_dispatch(a->display) < 0)) {
            fail(a, "Wayland beendet");
            break;
        }
        // In session mode a closed writer revokes consent immediately. Drop
        // queued clicks and release held buttons in cleanup. A stand-alone
        // --output invocation still executes its complete script on EOF.
        if (session && (fds[1].revents & (POLLERR|POLLNVAL|POLLHUP))) break;
        // Handle output loss before processing any more pointer input.
        if (a->failed || stopped || !fds[1].revents) continue;
        char data[256];
        ssize_t size = read(STDIN_FILENO, data, sizeof(data));
        if (!size) {
            if (used) fail(a, "Unvollständige Eingabe");
            break;
        }
        if (size < 0) {
            if (errno == EINTR || errno == EAGAIN) continue;
            fail(a, "Eingabe unterbrochen");
            break;
        }
        for (ssize_t i = 0; i < size && !stopped; ++i) {
            if (data[i] == '\n') {
                line[used] = 0;
                if (!command(a, line)) { fail(a, "Ungültiger Befehl"); break; }
                used = 0;
            } else if (!data[i] || used >= sizeof(line)-1) {
                fail(a, "Ungültige Eingabe");
                break;
            } else line[used++] = data[i];
        }
    }
}

static void acknowledged(void *data, struct wl_callback *callback, uint32_t serial) {
    *(bool *)data = true;
}

// Closing immediately after flush can discard queued releases at disconnect.
// Wait for a Wayland barrier, with a bound in case the compositor is gone.
static void finish(struct wl_display *d) {
    static const struct wl_callback_listener listener = {.done = acknowledged};
    bool ack = false;
    struct wl_callback *barrier = wl_display_sync(d);
    if (barrier) wl_callback_add_listener(barrier, &listener, &ack);
    uint32_t start = millis();
    while (!ack) {
        struct pollfd fd = {wl_display_get_fd(d), POLLIN, 0};
        if (wl_display_flush(d) < 0) {
            if (errno != EAGAIN) break;
            fd.events |= POLLOUT;
        }
        uint32_t elapsed = millis() - start;
        if (!barrier || elapsed >= 250) break;
        int rc = poll(&fd, 1, (int)(250-elapsed));
        if (rc < 0 && errno == EINTR) continue;
        if (rc <= 0 || (fd.revents & (POLLERR|POLLNVAL|POLLHUP))) break;
        if ((fd.revents & POLLIN) && wl_display_dispatch(d) < 0) break;
    }
    if (barrier) wl_callback_destroy(barrier);
}

static void cleanup(struct app *a) {
    if (a->pointer) {
        release_all(a);
        zwlr_virtual_pointer_v1_destroy(a->pointer);
    }
    if (a->manager) zwlr_virtual_pointer_manager_v1_destroy(a->manager);
    while (a->outputs) {
        struct output *o = a->outputs;
        a->outputs = o->next;
        if (o->obj) wl_output_release(o->obj);
        free(o);
    }
    if (a->registry) wl_registry_destroy(a->registry);
    if (a->display) {
        if (a->pointer && !wl_display_get_error(a->display)) finish(a->display);
        wl_display_disconnect(a->display);
    }
}

int main(int argc, char **argv) {
    bool session = argc == 3 && !strcmp(argv[1], "--session-output");
    if (argc != 3 || (!session && strcmp(argv[1], "--check") && strcmp(argv[1], "--output"))
        || !*argv[2] || strpbrk(argv[2], " \t\r\n")) {
        fprintf(stderr, "pbs-pointer (--check NAME | --output NAME | --session-output NAME)\n");
        return 2;
    }
    bool check = !strcmp(argv[1], "--check");
    struct sigaction action = {.sa_handler = stop};
    sigemptyset(&action.sa_mask);
    sigaction(SIGTERM, &action, NULL);
    sigaction(SIGINT, &action, NULL);
    sigaction(SIGHUP, &action, NULL);
    signal(SIGPIPE, SIG_IGN);
    struct app a = {.name = argv[2]};
    connect_pointer(&a, check);
    if (!a.failed && !stopped) {
        if (write(STDOUT_FILENO, "READY\n", 6) != 6) fail(&a, "Statuskanal nicht verfügbar");
        else if (!check) run(&a, session);
    }
    cleanup(&a);
    return a.failed ? 1 : 0;
}
