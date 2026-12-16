// SPDX-License-Identifier: AGPL-3.0-or-later
// Private Wayland server over a socketpair. No display socket or real input.
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <linux/input-event-codes.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>
#include <wayland-server.h>
#include "virtual-pointer-server.h"

enum mode { NORMAL, CHECK, MISSING, OLD, DUPLICATE, UNPLUG, TERMINATE, CLOSED, HELD };
static struct {
    enum mode mode;
    struct wl_global *target;
    pid_t pid;
    char log[1024];
    int bound, ended, interrupted, writer;
    struct wl_listener destroyed;
} test;

static void record(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void record(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    size_t off = strlen(test.log);
    int n = vsnprintf(test.log+off, sizeof(test.log)-off, fmt, ap);
    va_end(ap);
    assert(n > 0 && (size_t)n < sizeof(test.log)-off);
}
static void destroy(struct wl_client *c, struct wl_resource *r) { wl_resource_destroy(r); }
static void destroy_pointer(struct wl_client *c, struct wl_resource *r) { record("X"); destroy(c,r); }
static void motion(struct wl_client *c, struct wl_resource *r, uint32_t t, uint32_t x, uint32_t y,
                   uint32_t w, uint32_t h) {
    assert(w == 1000000 && h == 1000000);
    record("M%u,%u", x,y);
}
static void button(struct wl_client *c, struct wl_resource *r, uint32_t t, uint32_t b, uint32_t state) {
    assert(state <= 1 && (b == BTN_LEFT || b == BTN_RIGHT || b == BTN_MIDDLE));
    record("%c%c", state ? 'D' : 'U', b == BTN_LEFT ? 'L' : b == BTN_RIGHT ? 'R' : 'M');
}
static void source(struct wl_client *c, struct wl_resource *r, uint32_t s) {
    assert(s == WL_POINTER_AXIS_SOURCE_WHEEL);
    record("W");
}
static void scroll(struct wl_client *c, struct wl_resource *r, uint32_t t, uint32_t axis,
                   wl_fixed_t delta, int32_t steps) {
    assert(axis == WL_POINTER_AXIS_VERTICAL_SCROLL && delta == wl_fixed_from_int(15*steps));
    record("S%d",steps);
}
static void frame(struct wl_client *c, struct wl_resource *r) {
    record("|");
    if (test.interrupted++) return;
    if (test.mode == UNPLUG) wl_global_remove(test.target);
    if (test.mode == TERMINATE) assert(!kill(test.pid, SIGTERM));
    if (test.mode == HELD) assert(!close(test.writer));
}
static const struct zwlr_virtual_pointer_v1_interface ptr_impl = {
    .motion_absolute = motion, .button = button, .frame = frame,
    .axis_source = source, .axis_discrete = scroll, .destroy = destroy_pointer
};
static void create(struct wl_client *c, struct wl_resource *r, struct wl_resource *seat,
                   struct wl_resource *out, uint32_t id) {
    assert(!seat && out && !strcmp(wl_resource_get_user_data(out),"VIRTUAL-A"));
    struct wl_resource *p = wl_resource_create(c,&zwlr_virtual_pointer_v1_interface,2,id);
    assert(p);
    wl_resource_set_implementation(p,&ptr_impl,NULL,NULL);
    record("P");
}
static const struct zwlr_virtual_pointer_manager_v1_interface mgr_impl = {
    .create_virtual_pointer_with_output = create, .destroy = destroy
};
static void bind_manager(struct wl_client *c, void *data, uint32_t v, uint32_t id) {
    assert(v == 2);
    ++test.bound;
    struct wl_resource *r = wl_resource_create(c,&zwlr_virtual_pointer_manager_v1_interface,2,id);
    assert(r);
    wl_resource_set_implementation(r,&mgr_impl,NULL,NULL);
}
static const struct wl_output_interface out_impl = {.release=destroy};
static void bind_output(struct wl_client *c, void *data, uint32_t v, uint32_t id) {
    assert(v == 4);
    struct wl_resource *r = wl_resource_create(c,&wl_output_interface,4,id);
    assert(r);
    wl_resource_set_implementation(r,&out_impl,data,NULL);
    wl_output_send_name(r,data);
    wl_output_send_mode(r,WL_OUTPUT_MODE_CURRENT,800,600,60000);
    wl_output_send_done(r);
}
static void disconnect_client(struct wl_listener *listener, void *data) { test.ended=1; }

static void run(enum mode mode, const char *input, int status, const char *expected) {
    memset(&test,0,sizeof(test));
    test.mode=mode;
    int way[2], in[2], out[2];
    assert(!socketpair(AF_UNIX,SOCK_STREAM,0,way) && !pipe(in) && !pipe(out));
    test.pid=fork();
    assert(test.pid>=0);
    if (!test.pid) {
        close(way[0]); close(in[1]); close(out[0]);
        assert(dup2(in[0],0) == 0 && dup2(out[1],1) == 1);
        close(in[0]); close(out[1]);
        char socket_id[32];
        snprintf(socket_id,sizeof(socket_id),"%d",way[1]);
        assert(!setenv("WAYLAND_SOCKET",socket_id,1));
        assert(!setenv("WAYLAND_DISPLAY","/nonexistent/pbs-test-only",1));
        const char *op = mode==CHECK ? "--check" :
                         (mode==CLOSED || mode==HELD) ? "--session-output" : "--output";
        execl("build/pbs-pointer","pbs-pointer",op,
              mode==MISSING?"NOWHERE":"VIRTUAL-A",(char*)NULL);
        _exit(127);
    }
    close(way[1]); close(in[0]); close(out[1]);
    struct wl_display *d=wl_display_create();
    assert(d);
    assert(wl_global_create(d,&zwlr_virtual_pointer_manager_v1_interface,mode==OLD?1:2,NULL,bind_manager));
    test.target=wl_global_create(d,&wl_output_interface,4,"VIRTUAL-A",bind_output);
    assert(test.target);
    assert(wl_global_create(d,&wl_output_interface,4,mode==DUPLICATE?"VIRTUAL-A":"VIRTUAL-B",bind_output));
    struct wl_client *c=wl_client_create(d,way[0]);
    assert(c);
    test.destroyed.notify=disconnect_client;
    wl_client_add_destroy_listener(c,&test.destroyed);
    size_t n=strlen(input);
    if (n) assert(write(in[1],input,n)==(ssize_t)n);
    if (mode==HELD) {test.writer=in[1];in[1]=-1;}
    else if (mode!=UNPLUG && mode!=TERMINATE) {close(in[1]);in[1]=-1;}
    alarm(4);
    while (!test.ended) {
        wl_display_flush_clients(d);
        assert(wl_event_loop_dispatch(wl_display_get_event_loop(d),100)>=0);
    }
    int result;
    assert(waitpid(test.pid,&result,0)==test.pid);
    alarm(0);
    if (in[1]>=0) close(in[1]);
    assert(WIFEXITED(result) && WEXITSTATUS(result)==status);
    char reply[64]={0};
    assert(read(out[0],reply,sizeof(reply)-1)>=0);
    assert(!strcmp(reply,mode==CHECK || *expected?"READY\n":""));
    close(out[0]);
    if (strcmp(test.log,expected)) fprintf(stderr,"got %s, expected %s\n",test.log,expected);
    assert(!strcmp(test.log,expected));
    assert(test.bound==(*expected!=0));
    wl_display_destroy(d);
}
int main(void) {
    run(CHECK,"",0,"");
    run(MISSING,"",1,"");
    run(OLD,"",1,"");
    run(DUPLICATE,"",1,"");
    run(NORMAL,"M 0 1000000\nD 1 1 2\nU 1 3 4\nS -8\nS 8\n",0,
        "PM0,1000000|M1,2DL|M3,4UL|WS-8|WS8|X");
    run(NORMAL,"D 1 1 1\nD 2 2 2\nD 4 3 3\nR\nR\n",0,
        "PM1,1DL|M2,2DR|M3,3DM|UL|UR|UM|X");
    run(NORMAL,"D 1 0 0\nD 1 2 3\n",0,"PM0,0DL|M2,3|UL|X");
    run(NORMAL,"D 2 0 0\nD 4 1 2\n",0,"PM0,0DR|M1,2DM|UR|UM|X");
    run(NORMAL,"D 4 0 0\nM 1 1000001\n",1,"PM0,0DM|UM|X");
    run(NORMAL,"D 2 2 5\nS -9\n",1,"PM2,5DR|UR|X");
    run(NORMAL,"D 1 1 5\nD 3 0 0\n",1,"PM1,5DL|UL|X");
    run(NORMAL,"M 99999999999999999999999999 0\n",1,"PX");
    run(NORMAL,"M 1 2",1,"PX");
    run(UNPLUG,"D 1 7 3\n",1,"PM7,3DL|UL|X");
    run(TERMINATE,"D 2 9 2\n",0,"PM9,2DR|UR|X");
    run(HELD,"D 1 4 4\n",0,"PM4,4DL|UL|X");
    run(CLOSED,"D 1 2 3\nU 1 2 3\nS 1\n",0,"PX");
    puts("17 isolated virtual pointer protocol tests passed");
}
