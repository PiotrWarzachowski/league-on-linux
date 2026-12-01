"""CGDisplayRegisterReconfigurationCallback, its X11 change source and the AppKit screen-parameters notification in the cocotron patch.

The registry and the XRandR layout comparison are compiled on the host with
the CoreGraphics types they need; nothing talks to an X server.
"""
import re
import unittest

import test_runtime_compatibility as runtime

CONFIGURATION = 'CoreGraphics/CGDisplayConfiguration.m'
CONFIGURATION_HEADER = 'CoreGraphics/include/CoreGraphics/CGDisplayConfiguration.h'
DISPLAY = 'AppKit/X11.backend/X11Display.m'
DISPLAY_HEADER = 'AppKit/X11.backend/X11Display.h'

TYPES = r'''
#include <assert.h>
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef int32_t CGError;
enum { kCGErrorSuccess = 0, kCGErrorFailure = 1000, kCGErrorIllegalArgument = 1001 };
typedef uint32_t CGDirectDisplayID;
typedef uint32_t CGDisplayChangeSummaryFlags;
enum {
    kCGDisplayBeginConfigurationFlag = (1 << 0),
    kCGDisplayMovedFlag = (1 << 1),
    kCGDisplaySetMainFlag = (1 << 2),
    kCGDisplaySetModeFlag = (1 << 3),
    kCGDisplayAddFlag = (1 << 4),
    kCGDisplayRemoveFlag = (1 << 5),
    kCGDisplayEnabledFlag = (1 << 8),
    kCGDisplayDisabledFlag = (1 << 9),
    kCGDisplayMirrorFlag = (1 << 10),
    kCGDisplayUnMirrorFlag = (1 << 11),
    kCGDisplayDesktopShapeChangedFlag = (1 << 12),
};
typedef void (*CGDisplayReconfigurationCallBack)(CGDirectDisplayID, CGDisplayChangeSummaryFlags, void *);
'''

REGISTRY_HARNESS = TYPES + '%s' + r'''
static struct cg_reconfig_registry reg = { .lock = PTHREAD_MUTEX_INITIALIZER };

static int calls_a, calls_b;
static void *last_info;
static CGDirectDisplayID last_display;
static CGDisplayChangeSummaryFlags last_flags;
static void cb_a(CGDirectDisplayID d, CGDisplayChangeSummaryFlags f, void *u) {
    calls_a++; last_display = d; last_flags = f; last_info = u;
}
static void cb_b(CGDirectDisplayID d, CGDisplayChangeSummaryFlags f, void *u) { (void) d; (void) f; (void) u; calls_b++; }

/* Removes cb_b while a notification is running, and registers itself again. */
static void cb_remover(CGDirectDisplayID d, CGDisplayChangeSummaryFlags f, void *u) {
    (void) d; (void) f;
    assert(cg_reconfig_remove(&reg, cb_b, NULL) == kCGErrorSuccess);
    assert(cg_reconfig_add(&reg, cb_remover, u) == kCGErrorSuccess);
}

static int thread_calls;
static void cb_thread(CGDirectDisplayID d, CGDisplayChangeSummaryFlags f, void *u) {
    (void) d; (void) f; (void) u; __atomic_add_fetch(&thread_calls, 1, __ATOMIC_RELAXED);
}
static char thread_infos[4][500];
static void *worker(void *arg) {
    char *infos = arg;
    for (int i = 0; i < 500; i++)
        assert(cg_reconfig_add(&reg, cb_thread, infos + i) == kCGErrorSuccess);
    for (int i = 0; i < 500; i += 2)
        assert(cg_reconfig_remove(&reg, cb_thread, infos + i) == kCGErrorSuccess);
    return NULL;
}

int main(void) {
    int x, y;

    /* macOS 15.5: a NULL callback is an illegal argument; removals succeed. */
    assert(cg_reconfig_add(&reg, NULL, &x) == kCGErrorIllegalArgument);
    assert(cg_reconfig_remove(&reg, NULL, &x) == kCGErrorSuccess);
    assert(cg_reconfig_remove(&reg, cb_a, &x) == kCGErrorSuccess);
    assert(reg.count == 0 && !cg_reconfig_has_callbacks(&reg));

    /* A (callback, userInfo) pair is stored once; another userInfo is another entry. */
    assert(cg_reconfig_add(&reg, cb_a, &x) == kCGErrorSuccess);
    assert(cg_reconfig_add(&reg, cb_a, &x) == kCGErrorSuccess);
    assert(cg_reconfig_add(&reg, cb_a, &y) == kCGErrorSuccess);
    assert(cg_reconfig_add(&reg, cb_b, NULL) == kCGErrorSuccess);
    assert(reg.count == 3 && cg_reconfig_has_callbacks(&reg));

    cg_reconfig_notify(&reg, 2, kCGDisplaySetModeFlag);
    assert(calls_a == 2 && calls_b == 1);
    assert(last_display == 2 && last_flags == kCGDisplaySetModeFlag && last_info == &y);

    /* Removing needs the same userInfo. */
    assert(cg_reconfig_remove(&reg, cb_a, &y) == kCGErrorSuccess);
    assert(cg_reconfig_remove(&reg, cb_b, &x) == kCGErrorSuccess);
    calls_a = calls_b = 0;
    cg_reconfig_notify(&reg, 1, kCGDisplayBeginConfigurationFlag);
    assert(calls_a == 1 && last_info == &x && calls_b == 1);
    assert(cg_reconfig_remove(&reg, cb_a, &x) == kCGErrorSuccess);
    assert(cg_reconfig_remove(&reg, cb_a, &x) == kCGErrorSuccess);
    assert(reg.count == 1);

    /* A callback removed by an earlier callback of the same round is skipped;
     * callbacks may register while a notification runs. */
    assert(cg_reconfig_remove(&reg, cb_b, NULL) == kCGErrorSuccess);
    assert(cg_reconfig_add(&reg, cb_remover, NULL) == kCGErrorSuccess);
    assert(cg_reconfig_add(&reg, cb_b, NULL) == kCGErrorSuccess);
    calls_b = 0;
    cg_reconfig_notify(&reg, 1, kCGDisplayMovedFlag);
    assert(calls_b == 0 && reg.count == 1);
    assert(cg_reconfig_remove(&reg, cb_remover, NULL) == kCGErrorSuccess);
    cg_reconfig_notify(&reg, 1, kCGDisplayMovedFlag);  /* empty registry */

    /* Concurrent registration and removal keep every surviving pair. */
    pthread_t threads[4];
    for (int i = 0; i < 4; i++)
        assert(pthread_create(&threads[i], NULL, worker, thread_infos[i]) == 0);
    for (int i = 0; i < 4; i++)
        pthread_join(threads[i], NULL);
    assert(reg.count == 4 * 250);
    cg_reconfig_notify(&reg, 1, kCGDisplayAddFlag);
    assert(thread_calls == 1000);
    for (int t = 0; t < 4; t++)
        for (int i = 1; i < 500; i += 2)
            assert(cg_reconfig_remove(&reg, cb_thread, thread_infos[t] + i) == kCGErrorSuccess);
    assert(reg.count == 0);

    /* The registry is bounded; a full registry still accepts a known pair. */
    static char many[CG_RECONFIG_MAX_CALLBACKS + 1];
    for (int i = 0; i < CG_RECONFIG_MAX_CALLBACKS; i++)
        assert(cg_reconfig_add(&reg, cb_thread, many + i) == kCGErrorSuccess);
    assert(cg_reconfig_add(&reg, cb_thread, many + CG_RECONFIG_MAX_CALLBACKS) == kCGErrorFailure);
    assert(cg_reconfig_add(&reg, cb_thread, many) == kCGErrorSuccess);
    assert(reg.count == CG_RECONFIG_MAX_CALLBACKS);
    assert(cg_reconfig_remove(&reg, cb_thread, many + 5) == kCGErrorSuccess);
    assert(cg_reconfig_add(&reg, cb_thread, many + CG_RECONFIG_MAX_CALLBACKS) == kCGErrorSuccess);
    return 0;
}
'''

CHANGES_HARNESS = TYPES + '%s' + r'''
typedef struct x11_reconfig_display D;
static uint32_t ids[8], flags[8];
static size_t diff(const D *old, size_t n_old, const D *cur, size_t n_cur) {
    memset(ids, 0, sizeof ids); memset(flags, 0, sizeof flags);
    return X11ReconfigChanges(old, n_old, cur, n_cur, ids, flags, 8);
}

int main(void) {
    const uint32_t SHAPE = kCGDisplayDesktopShapeChangedFlag;
    D one[] = { { 1, 0, 0, 2560, 1440 } };
    D two[] = { { 1, 0, 0, 2560, 1440 }, { 2, 2560, 0, 1920, 1080 } };

    /* Nothing changed: no callbacks. */
    assert(diff(one, 1, one, 1) == 0);
    assert(diff(two, 2, two, 2) == 0);

    /* A monitor mode change. */
    D mode[] = { { 1, 0, 0, 1920, 1080 } };
    assert(diff(one, 1, mode, 1) == 1);
    assert(ids[0] == 1 && flags[0] == (kCGDisplaySetModeFlag | SHAPE));

    /* A second monitor is connected, then disconnected. */
    assert(diff(one, 1, two, 2) == 1);
    assert(ids[0] == 2 && flags[0] == (kCGDisplayAddFlag | kCGDisplayEnabledFlag | SHAPE));
    assert(diff(two, 2, one, 1) == 1);
    assert(ids[0] == 2 && flags[0] == (kCGDisplayRemoveFlag | kCGDisplayDisabledFlag | SHAPE));

    /* The secondary monitor moves. */
    D moved[] = { { 1, 0, 0, 2560, 1440 }, { 2, -1920, 0, 1920, 1080 } };
    assert(diff(two, 2, moved, 2) == 1);
    assert(ids[0] == 2 && flags[0] == (kCGDisplayMovedFlag | SHAPE));

    /* The primary changes: the new main display gets kCGDisplaySetMainFlag and
     * frames relative to it move. */
    D swapped[] = { { 2, 0, 0, 1920, 1080 }, { 1, -2560, 0, 2560, 1440 } };
    assert(diff(two, 2, swapped, 2) == 2);
    assert(ids[0] == 2 && flags[0] == (kCGDisplaySetMainFlag | kCGDisplayMovedFlag | SHAPE));
    assert(ids[1] == 1 && flags[1] == (kCGDisplayMovedFlag | SHAPE));

    /* A main switch without geometry changes leaves the desktop shape alone. */
    D same_frames_a[] = { { 1, 0, 0, 1920, 1080 }, { 2, 0, 0, 1920, 1080 } };
    D same_frames_b[] = { { 2, 0, 0, 1920, 1080 }, { 1, 0, 0, 1920, 1080 } };
    assert(diff(same_frames_a, 2, same_frames_b, 2) == 1);
    assert(ids[0] == 2 && flags[0] == kCGDisplaySetMainFlag);

    /* The output never exceeds the space it is given. */
    uint32_t small_ids[1], small_flags[1];
    assert(X11ReconfigChanges(swapped, 2, two, 0, small_ids, small_flags, 1) == 1);
    assert(X11ReconfigChanges(NULL, 0, NULL, 0, small_ids, small_flags, 1) == 0);
    return 0;
}
'''


@unittest.skipUnless(runtime.shutil.which('cc') and runtime.shutil.which('patch'), 'C compiler and patch required')
class DisplayReconfigurationCallbacks(unittest.TestCase):
    def patched(self, path):
        return runtime.CompatibilityChecks().patched('cocotron', path)

    def run_c(self, source):
        runtime.CompatibilityChecks().run_c(source)

    def block(self, source):
        match = re.search(r'/\* darling-lol reconfiguration: begin \*/\n(.*?)/\* darling-lol reconfiguration: end \*/',
                          source, re.S)
        self.assertIsNotNone(match, 'reconfiguration block markers missing')
        return match.group(1)

    def test_registry_matches_macos_results(self):
        self.run_c(REGISTRY_HARNESS % self.block(self.patched(CONFIGURATION)))

    def test_public_functions_use_the_registry(self):
        source = self.patched(CONFIGURATION)
        self.assertNotIn('STUB', source)
        register = runtime.function(source, 'CGDisplayRegisterReconfigurationCallback')
        self.assertIn('return cg_reconfig_add(&g_reconfigRegistry, callback, userInfo);', register)
        remove = runtime.function(source, 'CGDisplayRemoveReconfigurationCallback')
        self.assertIn('return cg_reconfig_remove(&g_reconfigRegistry, callback, userInfo);', remove)
        notify = runtime.function(source, '_CGDisplayReconfigurationNotify')
        self.assertIn('cg_reconfig_notify(&g_reconfigRegistry, display, flags);', notify)
        # Callbacks run outside the lock so they can change the registry.
        body = runtime.function(source, 'cg_reconfig_notify')
        call = body.index('copy[i].callback(display, flags, copy[i].userInfo)')
        self.assertGreater(call, body.rindex('pthread_mutex_unlock(&r->lock);', 0, call))

    def test_header_flags_keep_macos_values(self):
        header = self.patched(CONFIGURATION_HEADER)
        for name, bit in (('BeginConfiguration', 0), ('Moved', 1), ('SetMain', 2), ('SetMode', 3), ('Add', 4),
                          ('Remove', 5), ('Enabled', 8), ('Disabled', 9), ('DesktopShapeChanged', 12)):
            self.assertRegex(header, r'kCGDisplay%sFlag\s*= \(1 << %d\)' % (name, bit))

    def test_layout_changes_become_macos_flags(self):
        self.run_c(CHANGES_HARNESS % self.block(self.patched(DISPLAY)))

    def test_xrandr_events_notify_on_the_main_thread(self):
        source = self.patched(DISPLAY)
        handler = source[source.index('ev->type == _rrEventBase + RRScreenChangeNotify'):]
        handler = handler[:handler.index('break;')]
        self.assertIn('[self _invalidateRRCache];', handler)
        self.assertIn('_reconfigDirty = YES;', handler)
        pending = source[source.index('- (void) processPendingEvents {'):]
        pending = pending[:pending.index('\n}\n')]
        self.assertIn('if (_reconfigDirty && pthread_main_np())\n        [self _notifyDisplayReconfiguration];',
                      pending)

        notify = source[source.index('- (void) _notifyDisplayReconfiguration {'):]
        notify = notify[:notify.index('\n}\n')]
        # Begin for every affected display first, then the change flags.
        begin = notify.index('_CGDisplayReconfigurationNotify(ids[i], kCGDisplayBeginConfigurationFlag);')
        self.assertLess(begin, notify.index('_CGDisplayReconfigurationNotify(ids[i], flags[i]);'))
        self.assertIn('_CGDisplayReconfigurationHasCallbacks != NULL', notify)
        self.assertIn('_reconfigBaseline = [cur retain];', notify)
        # Weak imports keep the backend loadable with an older CoreGraphics.
        self.assertRegex(source, r'_CGDisplayReconfigurationHasCallbacks\(void\) __attribute__\(\(weak_import\)\)')
        self.assertRegex(source, r'CGDisplayChangeSummaryFlags flags\)\s*__attribute__\(\(weak_import\)\)')

    def test_physical_frames_are_compared(self):
        source = self.patched(DISPLAY)
        snapshot = source[source.index('- (NSData *) _reconfigSnapshot: (NSArray *) screens {'):]
        snapshot = snapshot[:snapshot.index('\n}\n')]
        # An exclusive mode emulated for the game changes [NSScreen frame] only.
        self.assertIn('[_physicalScreenFrames objectForKey:', snapshot)
        screens = source[source.index('- (NSArray *) screens {'):]
        screens = screens[:screens.index('\n}\n')]
        self.assertIn('if (_reconfigBaseline == nil)', screens)
        header = self.patched(DISPLAY_HEADER)
        self.assertIn('NSData *_reconfigBaseline;', header)
        self.assertIn('BOOL _reconfigDirty;', header)
        dealloc = source[source.index('- (void) dealloc {'):]
        self.assertIn('[_reconfigBaseline release];', dealloc[:dealloc.index('\n}\n')])



@unittest.skipUnless(runtime.shutil.which('patch'), 'patch required')
class ScreenParametersNotification(unittest.TestCase):
    """NSApplicationDidChangeScreenParametersNotification follows the CG callbacks."""

    def patched(self, path):
        return runtime.CompatibilityChecks().patched('cocotron', path)

    def notify(self):
        source = self.patched(DISPLAY)
        body = source[source.index('- (void) _notifyDisplayReconfiguration {'):]
        return body[:body.index('\n}\n')]

    def test_posted_once_after_the_callbacks(self):
        notify = self.notify()
        post = notify.index('postNotificationName: NSApplicationDidChangeScreenParametersNotification')
        self.assertIn('object: NSApp]', notify[post:])
        # macOS order: every CoreGraphics callback first, then the AppKit notification.
        self.assertGreater(post, notify.rindex('_CGDisplayReconfigurationNotify(ids[i], flags[i]);'))
        self.assertEqual(notify.count('NSApplicationDidChangeScreenParametersNotification'), 1)
        # Only a real layout change posts it, and only with an application object.
        self.assertIn('if (n && NSApp != nil)', notify[:post])

    def test_layout_is_compared_without_registered_callbacks(self):
        notify = self.notify()
        compare = notify.index('X11ReconfigChanges(')
        # The comparison does not depend on CoreGraphics having callbacks.
        self.assertNotIn('_CGDisplayReconfigurationHasCallbacks', notify[:compare])
        self.assertGreater(notify.index('_CGDisplayReconfigurationHasCallbacks()'), compare)

    def test_screen_cache_is_rebuilt_before_the_notification(self):
        notify = self.notify()
        # The XRandR event dropped the cache; the snapshot rebuilds it, so
        # +[NSScreen screens], mainScreen and the frames already describe the
        # new layout when observers run.
        rebuild = notify.index('[self _reconfigSnapshot: [self _screensLocked]]')
        self.assertLess(rebuild, notify.index('NSApplicationDidChangeScreenParametersNotification'))
        screen = self.patched('AppKit/NSScreen.m')
        self.assertIn('return [[NSDisplay currentDisplay] screens];', screen)

    def test_delegate_receives_the_notification(self):
        source = self.patched('AppKit/NSApplication.m')
        for method, call in (('registerDelegate', 'addObserver: _delegate'),
                             ('unregisterDelegate', 'removeObserver: _delegate')):
            body = source[source.index('- (void) %s {' % method):]
            body = body[:body.index('\n}\n')]
            self.assertIn('@selector\n                   (applicationDidChangeScreenParameters:)', body)
            block = body[body.index('(applicationDidChangeScreenParameters:)'):]
            self.assertIn(call, block)
            self.assertIn('name: NSApplicationDidChangeScreenParametersNotification', block)
            self.assertIn('object: self];', block)


if __name__ == '__main__':
    unittest.main()


@unittest.skipUnless(runtime.shutil.which('patch'), 'patch required')
class ClamshellDisplays(unittest.TestCase):
    """The presented MacBookPro16,1 runs lid closed: no CoreGraphics display is built in."""

    def test_no_display_is_builtin(self):
        source = runtime.CompatibilityChecks().patched('cocotron', 'CoreGraphics/CGDirectDisplay.m')
        body = runtime.function(source, 'CGDisplayIsBuiltin')
        # Agrees with the root domain's AppleClamshellState = Yes and with
        # system_profiler, which lists every display as an external one.
        self.assertIn('return false;', body)
        self.assertNotIn('return true;', body)
