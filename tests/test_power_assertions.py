"""IOPMAssertionCreate succeeds the way it does on macOS.

On the reference Mac IOPMAssertionCreate never fails for a valid
PreventUserIdleSystemSleep or PreventUserIdleDisplaySleep request. LeagueClientUx
(Chromium) logged "IOPMAssertionCreate: -536870184" (kIOReturnNotReady) about
once a minute: iokitd's host backend asked logind for an idle inhibitor on
/run/dbus/system_bus_socket, which does not exist in a distrobox container.
The host's system bus is at /run/host/run/dbus/system_bus_socket there.

iokitd now tries DBUS_SYSTEM_BUS_ADDRESS when set, else the standard socket and
then the /run/host one, and grants the assertion even when no host inhibitor
can be taken, logging one warning. The backend is compiled here against a fake
sd-bus; nothing touches the real bus or starts Darling.
"""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import test_runtime_compatibility as compat

STANDARD = 'unix:path=/run/dbus/system_bus_socket'
CONTAINER = 'unix:path=/run/host/run/dbus/system_bus_socket'

FAKE_SD_BUS = r'''
#define _GNU_SOURCE
#define STANDARD "unix:path=/run/dbus/system_bus_socket"
#define CONTAINER "unix:path=/run/host/run/dbus/system_bus_socket"
#include "LogindSleep.h"
#include "HostPowerInhibit.h"
#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

struct fake_bus { char address[256]; };
static const char* reachable;      /* the one address that accepts connections */
static char started[8][256];       /* addresses passed to sd_bus_start, in order */
static int starts, inhibits, open_fds, closed_fds;
static char env_system_bus[256];
static int env_set;
static char last_mode[32];

static int f_new(void** ret) { *ret = calloc(1, sizeof(struct fake_bus)); return 0; }
static int f_set_address(void* bus, const char* a)
{ snprintf(((struct fake_bus*)bus)->address, 256, "%s", a); return 0; }
static int f_set_client(void* bus, int b) { (void)bus; (void)b; return 0; }
static int f_timeout(void* bus, uint64_t t) { (void)bus; (void)t; return 0; }
static int f_start(void* bus)
{
	const char* a = ((struct fake_bus*)bus)->address;
	if (starts < 8) snprintf(started[starts], 256, "%s", a);
	starts++;
	return reachable && strcmp(a, reachable) == 0 ? 1 : -2; /* ENOENT */
}
static void* f_close(void* bus) { free(bus); return NULL; }
static int f_match(void* bus, void** slot, const char* s, const char* p, const char* i,
	const char* m, iokitd_bus_handler cb, void* u)
{ (void)bus; (void)s; (void)p; (void)i; (void)m; (void)cb; (void)u; *slot = (void*)1; return 0; }
static int f_call(void* bus, const char* d, const char* p, const char* i, const char* m,
	struct iokitd_bus_error* e, void** reply, const char* types, ...)
{
	(void)bus; (void)d; (void)p; (void)i; (void)e; (void)types;
	if (strcmp(m, "Inhibit") != 0) return -95; /* EOPNOTSUPP: no ScreenSaver */
	va_list ap; va_start(ap, types);
	const char* what = va_arg(ap, const char*);
	(void)va_arg(ap, const char*); (void)va_arg(ap, const char*);
	snprintf(last_mode, sizeof(last_mode), "%s:%s", what, va_arg(ap, const char*));
	va_end(ap);
	inhibits++;
	*reply = (void*)1;
	return 1;
}
static int f_property(void* bus, const char* d, const char* p, const char* i, const char* m,
	struct iokitd_bus_error* e, char t, void* r)
{ (void)bus; (void)d; (void)p; (void)i; (void)m; (void)e; (void)t; (void)r; return -95; }
static int f_read(void* m, const char* types, ...)
{
	(void)m; (void)types;
	va_list ap; va_start(ap, types); *va_arg(ap, int*) = 7; va_end(ap);
	return 1;
}
static void* f_unref(void* m) { (void)m; return NULL; }
static void f_error_free(struct iokitd_bus_error* e) { (void)e; }
static int f_process(void* bus, void** r) { (void)bus; if (r) *r = NULL; return 0; }
static int f_wait(void* bus, uint64_t t) { (void)bus; usleep(t > 5000 ? 5000 : t); return 0; }
static int f_fcntl(int fd, int cmd, ...) { (void)fd; (void)cmd; open_fds++; return 100 + open_fds; }
static int f_close_fd(int fd) { (void)fd; closed_fds++; return 0; }
static char* f_getenv(const char* name)
{
	if (strcmp(name, "DBUS_SYSTEM_BUS_ADDRESS") == 0) return env_set ? env_system_bus : NULL;
	return NULL;
}
static void cb(void* c, uint64_t cycle) { (void)c; (void)cycle; }

static struct iokitd_logind_api api(void)
{
	struct iokitd_logind_api a = {
		f_new, f_set_address, f_set_client, f_start, f_timeout, f_close, f_match, f_call,
		f_property, f_read, f_unref, f_unref, f_error_free, f_process, f_wait,
		f_fcntl, f_close_fd, f_getenv, NULL, 0,
	};
	return a;
}

static void reset(const char* bus, const char* env)
{
	reachable = bus;
	starts = inhibits = open_fds = closed_fds = 0;
	memset(started, 0, sizeof(started));
	env_set = env != NULL;
	snprintf(env_system_bus, sizeof(env_system_bus), "%s", env ? env : "");
}

int main(void)
{
	struct iokitd_logind_api a = api();
	const char* list[IOKITD_SYSTEM_BUS_CANDIDATES];
	struct iokitd_power_inhibit* held = NULL;

	/* Candidate order. */
	reset(NULL, NULL);
	assert(iokitd_system_bus_addresses(&a, list) == 2);
	assert(strcmp(list[0], STANDARD) == 0 && strcmp(list[1], CONTAINER) == 0);
	reset(NULL, "");
	assert(iokitd_system_bus_addresses(&a, list) == 2);
	reset(NULL, "unix:path=/custom");
	assert(iokitd_system_bus_addresses(&a, list) == 1 && strcmp(list[0], "unix:path=/custom") == 0);

	/* distrobox: only the /run/host socket exists. */
	reset(CONTAINER, NULL);
	assert(iokitd_power_inhibit_create(&a, 0, &held) == 0 && held);
	assert(starts == 2 && strcmp(started[0], STANDARD) == 0 && strcmp(started[1], CONTAINER) == 0);
	assert(inhibits == 1 && strcmp(last_mode, "idle:block") == 0);
	iokitd_power_inhibit_destroy(held);
	assert(closed_fds == 1);

	/* Ordinary host: the standard socket wins and nothing else is tried. */
	reset(STANDARD, NULL);
	held = NULL;
	assert(iokitd_power_inhibit_create(&a, 0, &held) == 0 && held);
	assert(starts == 1);
	iokitd_power_inhibit_destroy(held);

	/* An explicit address is authoritative, as for sd-bus itself. */
	reset(CONTAINER, "unix:path=/custom");
	held = NULL;
	assert(iokitd_power_inhibit_create(&a, 0, &held) < 0 && !held);
	assert(starts == 1 && strcmp(started[0], "unix:path=/custom") == 0);

	/* No bus at all: an error the caller turns into a granted assertion. */
	reset(NULL, NULL);
	held = NULL;
	assert(iokitd_power_inhibit_create(&a, 0, &held) < 0 && !held && starts == 2);

	/* The sleep monitor uses the same candidates and reconnects to the winner. */
	struct iokitd_logind_callbacks callbacks = { cb, cb };
	struct iokitd_logind* logind = NULL;
	reset(CONTAINER, NULL);
	assert(iokitd_logind_start(&a, &callbacks, NULL, &logind) == 0 && logind);
	assert(strcmp(started[0], STANDARD) == 0 && strcmp(started[1], CONTAINER) == 0);
	assert(iokitd_logind_holds_inhibitor(logind));
	assert(strcmp(last_mode, "sleep:delay") == 0);
	iokitd_logind_stop(logind);
	reset(NULL, NULL);
	logind = NULL;
	assert(iokitd_logind_start(&a, &callbacks, NULL, &logind) < 0 && !logind && starts == 2);
	puts("OK");
	return 0;
}
'''

ADD_REF_HARNESS = r'''
#include <cassert>
#include <cstdio>
typedef int IOReturn;
static const IOReturn kIOReturnSuccess = 0;
static const IOReturn kIOReturnNotReady = (IOReturn)0xe00002d8;
static int warnings;
#define OS_LOG_DEFAULT 0
#define os_log(log, ...) (warnings++)

%(declaration)s

struct Fake : PowerAssertion
{
	IOReturn next = kIOReturnNotReady;
	int activations = 0, deactivations = 0;
	IOReturn activate() override { activations++; return next; }
	void deactivate() override { deactivations++; }
	const char* name() const override { return "system idle sleep"; }
};

%(add_ref)s
%(del_ref)s

int main()
{
	Fake idle;
	// No host inhibitor: macOS still grants the assertion.
	assert(idle.addRef() == kIOReturnSuccess);
	assert(idle.addRef() == kIOReturnSuccess);
	assert(idle.activations == 1 && warnings == 1);
	idle.delRef();
	assert(idle.deactivations == 0);
	idle.delRef();
	assert(idle.deactivations == 1);
	idle.delRef(); // unbalanced release is ignored
	assert(idle.deactivations == 1);
	// The next first holder retries the host; one warning per failure streak.
	assert(idle.addRef() == kIOReturnSuccess && idle.activations == 2 && warnings == 1);
	idle.delRef();
	idle.next = kIOReturnSuccess;
	assert(idle.addRef() == kIOReturnSuccess && warnings == 1);
	idle.delRef();
	idle.next = kIOReturnNotReady;
	assert(idle.addRef() == kIOReturnSuccess && warnings == 2);
	idle.delRef();
	assert(idle.deactivations == 4);
	std::puts("OK");
	return 0;
}
'''


@unittest.skipUnless(shutil.which('cc') and shutil.which('c++') and shutil.which('patch'),
                     'C/C++ compiler and patch required')
class PowerAssertionChecks(unittest.TestCase):
    def patched(self, path):
        return compat.CompatibilityChecks.patched(self, 'iokitd', path)

    def build_and_run(self, compiler, sources, flags=()):
        with tempfile.TemporaryDirectory() as folder:
            names = []
            for name, text in sources.items():
                (Path(folder) / name).write_text(text)
                if not name.endswith('.h'):
                    names.append(str(Path(folder) / name))
            binary = Path(folder) / 'check'
            result = subprocess.run([compiler, *flags, '-Wall', '-Wextra', '-Werror', '-pthread',
                                     '-I', folder, *names, '-o', str(binary)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('OK', result.stdout)

    def test_backend_finds_the_container_system_bus(self):
        sources = {name: self.patched('src/' + name) for name in
                   ('LogindSleep.h', 'LogindSleep.c', 'HostPowerInhibit.h', 'HostPowerInhibit.c')}
        self.assertIn('"' + STANDARD + '"', sources['LogindSleep.h'])
        self.assertIn('"' + CONTAINER + '"', sources['LogindSleep.h'])
        sources['check.c'] = FAKE_SD_BUS
        self.build_and_run('cc', sources, ['-std=gnu11', '-O0'])

    def test_assertions_are_granted_without_a_host_inhibitor(self):
        header = self.patched('src/PowerAssertions.h')
        declaration = re.search(r'^class PowerAssertion\n\{.*?^\};\n', header, re.M | re.S).group(0)
        # Expose the protected hooks to the fake subclass and harness.
        declaration = declaration.replace('protected:', 'public:').replace('private:', 'public:')
        source = self.patched('src/PowerAssertions.mm')
        add_ref = compat.function(source, 'PowerAssertion::addRef')
        del_ref = compat.function(source, 'PowerAssertion::delRef')
        self.assertNotIn('return result', add_ref)
        harness = ADD_REF_HARNESS % {'declaration': declaration, 'add_ref': add_ref, 'del_ref': del_ref}
        self.build_and_run('c++', {'check.cpp': harness}, ['-std=c++17', '-O0'])

    def test_display_assertion_keeps_the_system_awake_without_dpms(self):
        source = self.patched('src/PowerAssertionsX11.mm')
        body = compat.function(source, 'PowerAssertionPreventDisplaySleep::activate')
        idle_lock = body.index('iokitd_power_inhibit_create(api, 0, &m_host)')
        self.assertLess(idle_lock, body.index('return kIOReturnNotReady'),
                        'the idle lock must be taken before the DPMS check can give up')


if __name__ == '__main__':
    unittest.main()
