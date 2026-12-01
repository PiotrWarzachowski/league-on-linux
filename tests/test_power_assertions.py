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

The status queries (IOPMCopyAssertionsStatus, IOPMCopyAssertionsByProcess,
IOPMCopyAssertionsByType, IOPMCopyInactiveAssertionsByProcess and
IOPMAssertionCopyProperties) all reach io_pm_assertion_copy_details, which was
a KERN_NOT_SUPPORTED stub. iokitd now answers them from its own bookkeeping
with the keys the reference Mac (macOS 15.5) reports.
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


def function(source, name):
    """Like compat.function, also for return types such as AppAssertions::HeldAssertion*."""
    start = re.search(r'^[\w*:<>, ]+[\s*]' + re.escape(name) + r'\([^;]*?\)\s*\{', source, re.M).start()
    end = source.index('{', start) + 1
    depth = 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end] + '\n'


# IOPMCopyAssertionsStatus keys on the reference Mac (macOS 15.5, 24F74).
REFERENCE_STATUS_KEYS = [
    'ApplePushServiceTask', 'AwakeOnReservePower', 'BackgroundTask', 'CPUBoundAssertion',
    'ChargeInhibit', 'DisableInflow', 'DisableLowPowerBatteryWarnings', 'DisplayWake',
    'EnableIdleSleep', 'ExternalMedia', 'InteractivePushServiceTask',
    'InternalPreventDisplaySleep', 'InternalPreventSleep', 'NetworkClientActive',
    'PreventDiskIdle', 'PreventSystemSleep', 'PreventUserIdleDisplaySleep',
    'PreventUserIdleSystemSleep', 'SystemIsActive', 'UserIsActive',
]

# Keys of one assertion in IOPMCopyAssertionsByProcess on the reference Mac.
# Details and AllowsDeviceRestart are echoed only when the client set them.
REFERENCE_ASSERTION_KEYS = [
    'kIOPMAssertionTypeKey', 'kIOPMAssertionTrueTypeKey', 'kIOPMAssertionNameKey',
    'kIOPMAssertionLevelKey', 'kIOPMAssertionPIDKey', 'kIOPMAssertionIdKey',
    'kIOPMAssertionGlobalUniqueIDKey', 'kIOPMAssertionCreateDateKey',
    'CFSTR("Process Name")', 'kIOPMAssertionDetailsKey', 'kIOPMAssertionAllowsDeviceRestart',
]

REPORT_HARNESS = r'''
#include "PowerAssertionReport.h"
#include <cassert>
#include <cstdio>
#include <string>
using namespace iokitd_pm;

static AssertionRecord record(const char* type)
{
	AssertionRecord r;
	r.type = type;
	r.trueType = canonicalType(type);
	return r;
}

static int status(const std::vector<AssertionView>& views, const char* key)
{
	int values[kStatusTypeCount];
	statusValues(views, values);
	for (size_t i = 0; i < kStatusTypeCount; i++)
		if (std::string(kStatusTypes[i]) == key) return values[i];
	assert(!"unknown status key");
	return -1;
}

int main()
{
	// Names are bounded and cleaned before they are stored.
	assert(sanitizeString(nullptr).empty());
	assert(sanitizeString("Playing video") == "Playing video");
	assert(sanitizeString("a\tb\nc\x7f") == "a b c ");
	assert(sanitizeString(std::string(300, 'x').c_str()).size() == kMaxAssertionStringBytes);
	assert(kMaxAssertionStringBytes == 128);
	std::string accented = std::string(127, 'a') + "\xc3\xa9";
	assert(sanitizeString(accented.c_str()) == std::string(127, 'a'));
	assert(sanitizeString("\xc3\xa9t\xc3\xa9") == "\xc3\xa9t\xc3\xa9");
	assert(sanitizeString("bad\xff" "byte") == "bad byte");
	assert(sanitizeString("cut\xc3") == "cut ");
	assert(sanitizeString("\xe2\x82") == "  ");

	assert(std::string(canonicalType("NoIdleSleepAssertion")) == "PreventUserIdleSystemSleep");
	assert(std::string(canonicalType("NoDisplaySleepAssertion")) == "PreventUserIdleDisplaySleep");
	assert(std::string(canonicalType("PreventUserIdleSystemSleep")) == "PreventUserIdleSystemSleep");

	// No assertions: everything 0 except EnableIdleSleep, as on the Mac.
	std::vector<AssertionView> views;
	assert(status(views, "PreventUserIdleSystemSleep") == 0);
	assert(status(views, "EnableIdleSleep") == 1);
	assert(groupByProcess(views, true).empty());

	AssertionRecord legacyIdle = record("NoIdleSleepAssertion");
	AssertionRecord display = record("PreventUserIdleDisplaySleep");
	AssertionRecord idle = record("PreventUserIdleSystemSleep");
	views = {
		{42, 2, false, &display},
		{42, 1, true, &legacyIdle},
		{7, 1, true, &idle},
	};
	sortViews(views);
	assert(views[0].pid == 7 && views[1].pid == 42 && views[1].id == 1 && views[2].id == 2);

	// Only enabled assertions count; a disabled one is listed as inactive.
	assert(status(views, "PreventUserIdleSystemSleep") == 1);
	assert(status(views, "PreventUserIdleDisplaySleep") == 0);
	assert(status(views, "PreventSystemSleep") == 0);
	auto active = groupByProcess(views, true);
	assert(active.size() == 2 && active[0].first == 7 && active[1].first == 42);
	assert(active[1].second.size() == 1 && active[1].second[0].id == 1);
	auto inactive = groupByProcess(views, false);
	assert(inactive.size() == 1 && inactive[0].first == 42 && inactive[0].second[0].id == 2);

	// By type: legacy and modern spellings select the same holders.
	assert(selectByType(views, "PreventUserIdleSystemSleep").size() == 2);
	assert(selectByType(views, "NoIdleSleepAssertion").size() == 2);
	assert(selectByType(views, "PreventUserIdleDisplaySleep").empty());
	assert(selectByType(views, "Bogus").empty());

	views[2].enabled = true;
	assert(status(views, "PreventUserIdleDisplaySleep") == 1);
	std::puts("OK");
	return 0;
}
'''

BOOKKEEPING_HARNESS = r'''
#include <cassert>
#include <climits>
#include <cstdio>
#include <unordered_map>
#include <vector>
#include "PowerAssertionReport.h"
typedef int IOReturn;
typedef void* dispatch_source_t;
static const IOReturn kIOReturnSuccess = 0;
static const IOReturn kIOReturnNoMemory = (IOReturn)0xe00002bd;
static const IOReturn kIOReturnNoResources = (IOReturn)0xe00002be;

%(power_assertion)s
%(app_assertions)s

struct Fake : PowerAssertion
{
	int active = 0;
	IOReturn activate() override { active++; return kIOReturnSuccess; }
	void deactivate() override { active--; }
	const char* name() const override { return "fake"; }
};

std::unordered_map<int, AppAssertions*> AppAssertions::m_instances;
AppAssertions::AppAssertions(int) : m_processSource(nullptr) {}
AppAssertions::~AppAssertions() {}
AppAssertions* AppAssertions::get(int pid, bool create)
{
	auto it = m_instances.find(pid);
	if (it != m_instances.end()) return it->second;
	if (!create) return nullptr;
	return m_instances[pid] = new AppAssertions(pid);
}

%(add_ref)s
%(del_ref)s
%(get_assertion)s
%(create)s
%(set_enabled)s
%(kill)s
%(snapshot)s

static iokitd_pm::AssertionRecord named(const char* type, const char* name)
{
	iokitd_pm::AssertionRecord r;
	r.type = type;
	r.trueType = iokitd_pm::canonicalType(type);
	r.name = iokitd_pm::sanitizeString(name);
	return r;
}

int main()
{
	Fake idle, display;
	int first = 0, second = 0, other = 0;
	AppAssertions* client = AppAssertions::get(500);
	AppAssertions* helper = AppAssertions::get(20);
	assert(client->createAssertion(&idle, true, named("NoIdleSleepAssertion", "Playing video"), &first) == kIOReturnSuccess);
	assert(client->createAssertion(&display, false, named("PreventUserIdleDisplaySleep", "Video Wake Lock"), &second) == kIOReturnSuccess);
	assert(helper->createAssertion(&idle, true, named("PreventUserIdleSystemSleep", "download"), &other) == kIOReturnSuccess);
	assert(first == 1 && second == 2 && other == 1);
	assert(idle.active == 1 && display.active == 0);

	std::vector<iokitd_pm::AssertionView> views;
	AppAssertions::snapshot(views);
	assert(views.size() == 3);
	assert(views[0].pid == 20 && views[1].pid == 500 && views[1].id == 1 && views[2].id == 2);
	assert(views[1].enabled && !views[2].enabled);
	assert(views[1].record->type == "NoIdleSleepAssertion");
	assert(views[1].record->trueType == "PreventUserIdleSystemSleep");
	assert(views[2].record->name == "Video Wake Lock");
	// GlobalUniqueID: daemon-wide serial above, the assertion ID below.
	assert((views[1].record->globalId & 0xffffffffu) == 1);
	assert((views[2].record->globalId & 0xffffffffu) == 2);
	assert(views[0].record->globalId >> 32 == 3);
	assert(views[1].record->globalId != views[0].record->globalId);

	// Turning the level on or off moves an assertion between the lists.
	assert(client->setEnabled(client->getAssertion(second), true) == kIOReturnSuccess);
	AppAssertions::snapshot(views);
	assert(views[2].enabled && display.active == 1);
	assert(iokitd_pm::groupByProcess(views, false).empty());

	client->killAssertion(first);
	AppAssertions::snapshot(views);
	assert(views.size() == 2 && views[1].id == 2);
	assert(idle.active == 1); // still held by the helper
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

    def test_status_queries_report_like_macos(self):
        header = self.patched('src/PowerAssertionReport.h')
        block = re.search(r'kStatusTypes\[\] = \{(.*?)\};', header, re.S).group(1)
        self.assertEqual(re.findall(r'"(\w+)"', block), REFERENCE_STATUS_KEYS)
        self.build_and_run('c++', {'PowerAssertionReport.h': header, 'check.cpp': REPORT_HARNESS},
                           ['-std=c++17', '-O0'])

    def test_bookkeeping_keeps_what_the_reports_need(self):
        header = self.patched('src/PowerAssertions.h')
        power_assertion = re.search(r'^class PowerAssertion\n\{.*?^\};\n', header, re.M | re.S).group(0)
        app_assertions = re.search(r'^class AppAssertions\n\{.*?^\};\n', header, re.M | re.S).group(0)
        self.assertIn('iokitd_pm::AssertionRecord record;', app_assertions)
        power_assertion = power_assertion.replace('protected:', 'public:')
        source = self.patched('src/PowerAssertions.mm')
        parts = {
            'power_assertion': power_assertion,
            'app_assertions': app_assertions,
            'add_ref': compat.function(source, 'PowerAssertion::addRef'),
            'del_ref': compat.function(source, 'PowerAssertion::delRef'),
            'get_assertion': function(source, 'AppAssertions::getAssertion'),
            'create': compat.function(source, 'AppAssertions::createAssertion'),
            'set_enabled': compat.function(source, 'AppAssertions::setEnabled'),
            'kill': compat.function(source, 'AppAssertions::killAssertion'),
            'snapshot': compat.function(source, 'AppAssertions::snapshot'),
        }
        parts['add_ref'] = parts['add_ref'].replace('os_log(OS_LOG_DEFAULT,', '((void)')
        self.build_and_run('c++', {'PowerAssertionReport.h': self.patched('src/PowerAssertionReport.h'),
                                   'check.cpp': BOOKKEEPING_HARNESS % parts},
                           ['-std=c++17', '-O0', '-Wno-unused-value'])

    def test_copy_details_is_served_by_iokitd(self):
        stubs = self.patched('src/stubs-powermanagement.c')
        self.assertNotIn('_io_pm_assertion_copy_details', stubs)
        source = self.patched('src/PowerAssertions.mm')
        routine = compat.function(source, '_io_pm_assertion_copy_details')
        details = compat.function(source, 'copyDetails')
        for selector in ('kIOPMAssertionMIGCopyOneAssertionProperties', 'kIOPMAssertionMIGCopyStatus',
                         'kIOPMAssertionMIGCopyAll', 'kIOPMAssertionMIGCopyInactive',
                         'kIOPMAssertionMIGCopyByType', 'kIOPMPowerEventsMIGCopyScheduledEvents',
                         'kIOPMPowerEventsMIGCopyRepeatEvents'):
            self.assertIn('case ' + selector + ':', details)
        # IOPMAssertionCopyProperties looks only at the caller's own IDs.
        self.assertIn('view.pid == callerPid && view.id == assertionId', details)
        self.assertIn('return kIOReturnNotFound;', details)
        # IOKitUser parses the reply with CFPropertyListCreateWithData; MIG
        # deallocates the out-of-line copy after sending it.
        self.assertIn('kCFPropertyListBinaryFormat_v1_0', routine)
        self.assertIn('vm_allocate(mach_task_self()', routine)
        self.assertIn('return KERN_SUCCESS;', routine)
        self.assertNotIn('KERN_NOT_SUPPORTED', routine)
        # The request's OOL data is consumed exactly once.
        self.assertIn('copyPropertyList(props, propsCnt)', routine)
        self.assertIn('vm_deallocate(mach_task_self(), props, count)', compat.function(source, 'copyPropertyList'))
        # Per-process lists are flattened the way _copyAssertionsByProcess expects.
        by_process = compat.function(source, 'copyByProcess')
        self.assertIn('CFSTR("PerTaskAssertions")', by_process)
        self.assertIn('kIOPMAssertionPIDKey', by_process)
        properties = compat.function(source, 'copyAssertionProperties')
        for key in REFERENCE_ASSERTION_KEYS:
            self.assertIn(key, properties)
        self.assertIn('kIOPMAssertionLevelOn : kIOPMAssertionLevelOff', properties)
        # Client strings are stored sanitized and bounded, never raw.
        record = function(source, 'assertionRecord')
        self.assertIn('sanitizedString(CFDictionaryGetValue(properties, kIOPMAssertionNameKey))', record)
        self.assertIn('iokitd_pm::sanitizeString(processName)', record)
        self.assertIn('assertionRecord(properties, typeName, callerPid)',
                      compat.function(source, '_io_pm_assertion_create'))

    def test_display_assertion_keeps_the_system_awake_without_dpms(self):
        source = self.patched('src/PowerAssertionsX11.mm')
        body = compat.function(source, 'PowerAssertionPreventDisplaySleep::activate')
        idle_lock = body.index('iokitd_power_inhibit_create(api, 0, &m_host)')
        self.assertLess(idle_lock, body.index('return kIOReturnNotReady'),
                        'the idle lock must be taken before the DPMS check can give up')


if __name__ == '__main__':
    unittest.main()
