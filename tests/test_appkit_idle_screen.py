"""System idle time (CGEventSource) and NSScreen deviceDescription in the cocotron patch.

The idle-time logic is compiled with fake sd-bus and libxcb functions; nothing
talks to a real bus or X server.
"""
import re
import unittest

import test_runtime_compatibility as runtime

EVENT_SOURCE = 'CoreGraphics/CGEventSource.m'
SCREEN = 'AppKit/NSScreen.m'

HARNESS = r'''
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
''' + '%s' + r'''

static double fake_now;
static int fake_pid = 100;
static double now_fn(void) { return fake_now; }
static int pid_fn(void) { return fake_pid; }
static const char *fake_bus_env;
static const char *fake_display_env;
static char *env_fn(const char *name) {
    if (strcmp(name, "DBUS_SESSION_BUS_ADDRESS") == 0) return (char *) fake_bus_env;
    if (strcmp(name, "DISPLAY") == 0) return (char *) fake_display_env;
    return NULL;
}

/* sd-bus */
static int bus_start_result;
static int bus_opened, bus_closed;
static char bus_address[512];
static int mutter_mode;  /* 0 answer, 1 remote error, 2 transport failure */
static int saver_mode;
static uint64_t mutter_ms = 12345;
static uint32_t saver_ms = 777;
static int mutter_calls, saver_calls;
static int bus_token, msg_token, reply_token;
static const char *last_member;
static int bus_new(void **bus) { *bus = &bus_token; return 0; }
static int bus_set_address(void *bus, const char *a) { (void) bus; snprintf(bus_address, sizeof bus_address, "%%s", a); return 0; }
static int bus_set_client(void *bus, int c) { (void) bus; assert(c == 1); return 0; }
static int bus_start(void *bus) { (void) bus; if (bus_start_result == 0) bus_opened++; return bus_start_result; }
static void *bus_close(void *bus) { assert(bus == &bus_token); bus_closed++; return NULL; }
static int msg_new(void *bus, void **m, const char *dest, const char *path, const char *iface, const char *member) {
    assert(bus == &bus_token);
    if (strcmp(member, "GetIdletime") == 0) {
        assert(strcmp(dest, "org.gnome.Mutter.IdleMonitor") == 0);
        assert(strcmp(path, "/org/gnome/Mutter/IdleMonitor/Core") == 0);
        assert(strcmp(iface, "org.gnome.Mutter.IdleMonitor") == 0);
    } else {
        assert(strcmp(member, "GetSessionIdleTime") == 0);
        assert(strcmp(dest, "org.freedesktop.ScreenSaver") == 0);
        assert(strcmp(path, "/org/freedesktop/ScreenSaver") == 0);
        assert(strcmp(iface, "org.freedesktop.ScreenSaver") == 0);
    }
    last_member = member;
    *m = &msg_token;
    return 0;
}
static int bus_call(void *bus, void *m, uint64_t usec, struct cg_idle_bus_error *error, void **reply) {
    (void) bus; assert(m == &msg_token); assert(usec > 0 && usec <= 1000000);
    int mutter = strcmp(last_member, "GetIdletime") == 0;
    int mode = mutter ? mutter_mode : saver_mode;
    if (mutter) mutter_calls++; else saver_calls++;
    if (mode == 1) { error->name = "org.freedesktop.DBus.Error.ServiceUnknown"; return -113; }
    if (mode == 2) return -104;
    *reply = &reply_token;
    return 1;
}
static int msg_read(void *m, char type, void *p) {
    assert(m == &reply_token);
    if (strcmp(last_member, "GetIdletime") == 0) { assert(type == 't'); memcpy(p, &mutter_ms, 8); }
    else { assert(type == 'u'); memcpy(p, &saver_ms, 4); }
    return 1;
}
static void *msg_unref(void *m) { (void) m; return NULL; }
static void error_free(struct cg_idle_bus_error *e) { e->name = NULL; }
static unsigned int host_uid(void) { return 1000; }

/* libxcb */
static int xcb_connect_ok = 1, xcb_extension_present = 1;
static int xcb_connects, xcb_disconnects, xcb_requests, replies_freed;
static uint32_t xcb_idle_ms = 4321;
static int conn_token, error_conn_token;
static uint32_t screens[2][10] = { { 0x111 }, { 0x222 } };
static int connected_screen = 1;
static const char *connect_names[4];
static void *x_connect(const char *name, int *screen) {
    connect_names[xcb_connects++ & 3] = name;
    *screen = connected_screen;
    return xcb_connect_ok ? (void *) &conn_token : (void *) &error_conn_token;
}
static int x_has_error(void *c) { return c == &error_conn_token; }
static void x_disconnect(void *c) { (void) c; xcb_disconnects++; }
static const void *x_setup(void *c) { assert(c == &conn_token); return screens; }
static struct cg_idle_screen_iterator x_roots(const void *setup) {
    struct cg_idle_screen_iterator it = { (void *) setup, 2, 0 };
    return it;
}
static void x_next(struct cg_idle_screen_iterator *it) { it->data = (char *) it->data + sizeof screens[0]; it->rem--; it->index++; }
static uint8_t extension_reply[32];
static const void *x_extension(void *c, struct cg_idle_xcb_extension *ext) {
    assert(c == &conn_token);
    assert(strcmp(ext->name, "MIT-SCREEN-SAVER") == 0);
    extension_reply[8] = (uint8_t) xcb_extension_present;
    return extension_reply;
}
static unsigned int x_send(void *c, int flags, struct cg_idle_iovec *vector, const struct cg_idle_xcb_protocol_request *req) {
    assert(c == &conn_token);
    assert(flags == 1);
    /* libxcb writes the two entries before the vector it is given. */
    vector[-1].base = NULL; vector[-1].len = 0;
    vector[-2].base = NULL; vector[-2].len = 0;
    assert(req->count == 2 && req->opcode == 1 && req->isvoid == 0);
    assert(strcmp(req->ext->name, "MIT-SCREEN-SAVER") == 0);
    assert(vector[0].len == 8);
    const uint8_t *bytes = vector[0].base;
    assert(bytes[1] == 1);
    uint32_t drawable; memcpy(&drawable, bytes + 4, 4);
    assert(drawable == 0x222);  /* root of screen 1 */
    assert(vector[1].len == 0);
    xcb_requests++;
    return 7;
}
static void *x_wait(void *c, unsigned int sequence, void **error) {
    assert(c == &conn_token && sequence == 7 && error != NULL);
    uint8_t *reply = calloc(1, 32);
    memcpy(reply + 16, &xcb_idle_ms, 4);
    return reply;
}
static void host_free(void *p) { replies_freed++; free(p); }

static struct cg_idle_host full_host(void) {
    struct cg_idle_host h;
    memset(&h, 0, sizeof h);
    h.sd_bus_new = bus_new; h.sd_bus_set_address = bus_set_address; h.sd_bus_set_bus_client = bus_set_client;
    h.sd_bus_start = bus_start; h.sd_bus_flush_close_unref = bus_close;
    h.sd_bus_message_new_method_call = msg_new; h.sd_bus_call = bus_call;
    h.sd_bus_message_read_basic = msg_read; h.sd_bus_message_unref = msg_unref;
    h.sd_bus_error_free = error_free; h.host_getuid = host_uid;
    h.xcb_connect = x_connect; h.xcb_connection_has_error = x_has_error; h.xcb_disconnect = x_disconnect;
    h.xcb_get_setup = x_setup; h.xcb_setup_roots_iterator = x_roots; h.xcb_screen_next = x_next;
    h.xcb_get_extension_data = x_extension; h.xcb_send_request = x_send; h.xcb_wait_for_reply = x_wait;
    h.host_free = host_free;
    h.getenv = env_fn; h.now = now_fn; h.getpid = pid_fn;
    return h;
}

int main(void) {
    uint64_t ms = 0;
    struct cg_idle_host h = full_host();
    struct cg_idle_state s;

    /* GNOME: Mutter answers; the bus address comes from the host uid. */
    memset(&s, 0, sizeof s);
    assert(cg_idle_query(&h, &s, &ms) == 0 && ms == 12345);
    assert(strcmp(bus_address, "unix:path=/run/user/1000/bus") == 0);
    assert(cg_idle_query(&h, &s, &ms) == 0 && bus_opened == 1);  /* connection reused */

    /* A session bus address from the environment wins. */
    memset(&s, 0, sizeof s);
    fake_bus_env = "unix:path=/tmp/test-bus";
    assert(cg_idle_query(&h, &s, &ms) == 0);
    assert(strcmp(bus_address, "unix:path=/tmp/test-bus") == 0);
    fake_bus_env = NULL;

    /* No Mutter: org.freedesktop.ScreenSaver answers, and Mutter is not asked
     * again until the retry interval passes. */
    memset(&s, 0, sizeof s);
    mutter_mode = 1; mutter_calls = 0;
    assert(cg_idle_query(&h, &s, &ms) == 0 && ms == 777);
    assert(cg_idle_query(&h, &s, &ms) == 0 && ms == 777);
    assert(mutter_calls == 1);
    fake_now += 31;
    assert(cg_idle_query(&h, &s, &ms) == 0 && mutter_calls == 2);

    /* Neither service: MIT-SCREEN-SAVER on the default screen's root. */
    memset(&s, 0, sizeof s);
    saver_mode = 1;
    assert(cg_idle_query(&h, &s, &ms) == 0 && ms == 4321);
    assert(xcb_requests == 1 && replies_freed == 1 && connect_names[0] == NULL);
    assert(cg_idle_query(&h, &s, &ms) == 0 && xcb_connects == 1);  /* X connection reused */

    /* A broken bus is closed and the X11 source still answers. */
    memset(&s, 0, sizeof s);
    mutter_mode = 2; bus_closed = 0;
    assert(cg_idle_query(&h, &s, &ms) == 0 && ms == 4321);
    assert(bus_closed == 1 && s.bus == NULL);

    /* No bus at all. */
    memset(&s, 0, sizeof s);
    bus_start_result = -2; bus_closed = 0;
    assert(cg_idle_query(&h, &s, &ms) == 0 && ms == 4321);
    assert(bus_closed == 1);

    /* The X server lacks MIT-SCREEN-SAVER: no request is sent, the
     * connection closes, and reconnecting waits for the retry interval. */
    memset(&s, 0, sizeof s);
    xcb_extension_present = 0; xcb_connects = 0; xcb_disconnects = 0; xcb_requests = 0;
    assert(cg_idle_query(&h, &s, &ms) == -1);
    assert(xcb_requests == 0 && xcb_disconnects == 1 && xcb_connects == 1);
    assert(cg_idle_query(&h, &s, &ms) == -1 && xcb_connects == 1);
    fake_now += 31;
    xcb_extension_present = 1;
    assert(cg_idle_query(&h, &s, &ms) == 0 && xcb_connects == 2);

    /* No default display: the guest DISPLAY, then :0. */
    memset(&s, 0, sizeof s);
    xcb_connect_ok = 0; xcb_connects = 0; fake_display_env = ":7";
    assert(cg_idle_query(&h, &s, &ms) == -1);
    assert(xcb_connects == 3 && connect_names[0] == NULL);
    assert(strcmp(connect_names[1], ":7") == 0 && strcmp(connect_names[2], ":0") == 0);
    xcb_connect_ok = 1;

    /* A forked child forgets the parent's connections without closing them. */
    memset(&s, 0, sizeof s);
    bus_start_result = 0; mutter_mode = 0; bus_opened = 0; bus_closed = 0;
    assert(cg_idle_query(&h, &s, &ms) == 0 && bus_opened == 1);
    fake_pid = 101;
    assert(cg_idle_query(&h, &s, &ms) == 0 && bus_opened == 2 && bus_closed == 0);

    /* Nothing loaded: no answer, no crash. */
    struct cg_idle_host empty;
    memset(&empty, 0, sizeof empty);
    empty.now = now_fn; empty.getpid = pid_fn; empty.getenv = env_fn;
    memset(&s, 0, sizeof s);
    assert(cg_idle_query(&empty, &s, &ms) == -1);

    /* Missing host free(): X11 replies cannot be released, so X11 is off. */
    struct cg_idle_host no_free = full_host();
    no_free.host_free = NULL;
    no_free.sd_bus_new = NULL;
    memset(&s, 0, sizeof s);
    xcb_connects = 0;
    assert(cg_idle_query(&no_free, &s, &ms) == -1 && xcb_connects == 0);
    return 0;
}
'''


@unittest.skipUnless(runtime.shutil.which('cc') and runtime.shutil.which('patch'), 'C compiler and patch required')
class IdleTimeAndScreenDescription(unittest.TestCase):
    def patched(self, path):
        return runtime.CompatibilityChecks().patched('cocotron', path)

    def run_c(self, source):
        runtime.CompatibilityChecks().run_c(source)

    def idle_block(self, source):
        match = re.search(r'/\* darling-lol idle: begin \*/\n(.*?)/\* darling-lol idle: end \*/', source, re.S)
        self.assertIsNotNone(match, 'idle-time block markers missing')
        return match.group(1)

    def test_idle_sources_in_order_with_fallbacks(self):
        source = self.patched(EVENT_SOURCE)
        self.run_c(HARNESS % self.idle_block(source))

    def test_seconds_since_last_event_reports_host_idle_time_for_every_type(self):
        source = self.patched(EVENT_SOURCE)
        body = runtime.function(source, 'CGEventSourceSecondsSinceLastEventType')
        self.assertIn('cg_idle_query(&g_idleHost, &g_idleState, &ms)', body)
        self.assertIn('ms / 1000.0', body)
        self.assertIn('pthread_mutex_lock(&g_idleLock)', body)
        # kCGAnyInputEventType and per-type queries share the one host idle time.
        self.assertNotIn('eventType ==', body)
        self.assertNotIn('switch', body)

    def test_host_libraries_load_at_run_time(self):
        source = self.patched(EVENT_SOURCE)
        loader = runtime.function(source, 'cg_idle_load_host')
        for library in ('libsystemd.so.0', 'libxcb.so.1', 'libc.so.6'):
            self.assertIn('_elfcalls->dlopen("%s")' % library, loader)
        # dlopen, not dlopen_fatal: a missing library only skips a source.
        self.assertNotIn('_fatal', loader)
        self.assertNotIn('libXss', source)
        self.assertIn('if (_elfcalls == NULL)', loader)
        cmake = self.patched('CoreGraphics/CMakeLists.txt')
        self.assertIn('${CMAKE_SOURCE_DIR}/src/startup/mldr/elfcalls', cmake)
        framework = cmake.split('add_framework(CoreGraphics', 1)[1].split(')', 1)[0]
        for library in ('X11', 'xcb', 'systemd', 'dbus'):
            self.assertNotIn(library, framework.split('DEPENDENCIES', 1)[1])

    def test_screen_device_description_matches_macos_keys(self):
        source = self.patched(SCREEN)
        start = source.index('*) deviceDescription {')
        body = source[start:source.index('\n}\n', start)]
        self.assertIn('#import <AppKit/NSGraphics.h>', source)
        self.assertIn('NSDeviceSize : [NSValue valueWithSize: _frame.size]', body)
        self.assertIn('NSDeviceResolution : [NSValue valueWithSize: NSMakeSize(72.0 * scale, 72.0 * scale)]', body)
        self.assertIn('[self backingScaleFactor]', body)
        self.assertIn('NSDeviceIsScreen : @"YES"', body)
        self.assertIn('NSDeviceBitsPerSample : [NSNumber numberWithInteger: 8]', body)
        self.assertIn('NSDeviceColorSpaceName : NSCalibratedRGBColorSpace', body)
        self.assertIn('@"NSScreenNumber" : [NSNumber numberWithUnsignedInt: number]', body)
        self.assertIn('_directDisplayID != 0 ? _directDisplayID : 1', body)


if __name__ == '__main__':
    unittest.main()
