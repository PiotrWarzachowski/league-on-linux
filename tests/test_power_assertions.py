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

iokitd also refused PreventSystemSleep (and its legacy DenySystemSleep
spelling) and every assertion with a TimeoutSeconds, and
IOPMAssertionDeclareUserActivity reached a stub. On the reference Mac all of
them succeed: PreventSystemSleep is now a logind "sleep" block lock (best
effort, granted anyway), timed assertions run a one-shot timer on iokitd's
queue and are turned off (TurnOff, Log, unknown actions), released or have
their owner signalled when it fires, and DeclareUserActivity holds a
UserIsActive assertion released after 600 s and restarts the desktop's idle
timer. The timer tests drive the bookkeeping with a fake clock.

iokitd also refused every other type macOS grants an ordinary user, so
`caffeinate -m` (PreventDiskIdle) and `caffeinate -u` (UserIsActive) printed
"Failed to create ... assertion". It now grants all 23 types the reference
Mac grants, reports the AssertionTrueType the Mac reports for each, answers
kIOReturnNotPrivileged for the two entitled types and kIOReturnBadArgument
for unknown ones, as powerd does.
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
static int starts, inhibits, open_fds, closed_fds, bus_closes, activities, screensaver;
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
static void* f_close(void* bus) { bus_closes++; free(bus); return NULL; }
static int f_match(void* bus, void** slot, const char* s, const char* p, const char* i,
	const char* m, iokitd_bus_handler cb, void* u)
{ (void)bus; (void)s; (void)p; (void)i; (void)m; (void)cb; (void)u; *slot = (void*)1; return 0; }
static int f_call(void* bus, const char* d, const char* p, const char* i, const char* m,
	struct iokitd_bus_error* e, void** reply, const char* types, ...)
{
	(void)bus; (void)d; (void)p; (void)i; (void)e; (void)types;
	if (strcmp(m, "SimulateUserActivity") == 0) {
		assert(strcmp(d, "org.freedesktop.ScreenSaver") == 0 && strcmp(types, "") == 0);
		activities++;
		if (!screensaver) return -95;
		*reply = (void*)1;
		return 1;
	}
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
	starts = inhibits = open_fds = closed_fds = bus_closes = activities = screensaver = 0;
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

	/* PreventSystemSleep: a logind sleep block lock on the same candidates. */
	assert(IOKITD_INHIBIT_IDLE == 0 && IOKITD_INHIBIT_DISPLAY == 1);
	reset(CONTAINER, NULL);
	held = NULL;
	assert(iokitd_power_inhibit_create(&a, IOKITD_INHIBIT_SLEEP, &held) == 0 && held);
	assert(starts == 2 && strcmp(started[1], CONTAINER) == 0);
	assert(inhibits == 1 && strcmp(last_mode, "sleep:block") == 0);
	iokitd_power_inhibit_destroy(held);
	assert(closed_fds == 1);
	reset(NULL, NULL);
	held = NULL;
	assert(iokitd_power_inhibit_create(&a, IOKITD_INHIBIT_SLEEP, &held) < 0 && !held && starts == 2);

	/* DeclareUserActivity: one SimulateUserActivity call on the session bus;
	 * the bus is closed whether or not the desktop offers it. */
	char session[64];
	snprintf(session, sizeof(session), "unix:path=/run/user/%u/bus", (unsigned)getuid());
	reset(session, NULL);
	assert(iokitd_host_user_activity(&a) < 0 && activities == 1 && bus_closes == 1 && inhibits == 0);
	assert(starts == 1 && strcmp(started[0], session) == 0);
	reset(NULL, NULL);
	assert(iokitd_host_user_activity(&a) < 0 && activities == 0 && bus_closes == 1);
	reset(session, NULL);
	screensaver = 1;
	assert(iokitd_host_user_activity(&a) >= 0 && activities == 1 && bus_closes == 1);
	assert(iokitd_host_user_activity(NULL) < 0);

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

# Every type IOPMAssertionCreateWithName grants an ordinary user on the
# reference Mac, with the AssertionTrueType IOPMCopyAssertionsByProcess
# reports for it, and whether AllowsDeviceRestart is reported true when the
# client sets none.
REFERENCE_GRANTED_TYPES = {
    'PreventUserIdleSystemSleep': ('PreventUserIdleSystemSleep', True),
    'NoIdleSleepAssertion': ('PreventUserIdleSystemSleep', True),
    'AwakeOnReservePower': ('PreventUserIdleSystemSleep', False),
    'SystemIsActive': ('SystemIsActive', True),
    'NetworkClientActive': ('NetworkClientActive', False),
    'BackgroundTask': ('BackgroundTask', False),
    'ApplePushServiceTask': ('BackgroundTask', False),
    'InternalPreventSleep': ('InternalPreventSleep', False),
    'MaintenanceWake': ('InternalPreventSleep', False),
    'PreventUserIdleDisplaySleep': ('PreventUserIdleDisplaySleep', False),
    'NoDisplaySleepAssertion': ('PreventUserIdleDisplaySleep', False),
    'InternalPreventDisplaySleep': ('InternalPreventDisplaySleep', False),
    'RequiresDisplayAudio': ('InternalPreventDisplaySleep', False),
    'PreventSystemSleep': ('PreventSystemSleep', False),
    'DenySystemSleep': ('PreventSystemSleep', False),
    'UserIsActive': ('UserIsActive', False),
    'PreventDiskIdle': ('PreventDiskIdle', False),
    'ExternalMedia': ('ExternalMedia', False),
    'CPUBoundAssertion': ('CPUBoundAssertion', False),
    'DisableInflow': ('DisableInflow', False),
    'ChargeInhibit': ('ChargeInhibit', False),
    'DisableLowPowerBatteryWarnings': ('DisableLowPowerBatteryWarnings', False),
    'EnableIdleSleep': ('EnableIdleSleep', False),
}

# Refused on the reference Mac: 0xe00002c1 (kIOReturnNotPrivileged) for the
# entitled types, 0xe00002c2 (kIOReturnBadArgument) for PreventDisplaySleep,
# RemoteAccess and made-up names.
REFERENCE_PRIVILEGED_TYPES = ['DisplayWake', 'InteractivePushServiceTask']

# What each type asks of the host. caffeinate -m and -u map to
# PreventDiskIdle (nothing to inhibit) and UserIsActive (idle-timer reset).
EXPECTED_HOLDS = {
    'IdleSleep': ['PreventUserIdleSystemSleep', 'NoIdleSleepAssertion', 'AwakeOnReservePower',
                  'SystemIsActive', 'NetworkClientActive', 'BackgroundTask', 'ApplePushServiceTask',
                  'InternalPreventSleep', 'MaintenanceWake'],
    'DisplaySleep': ['PreventUserIdleDisplaySleep', 'NoDisplaySleepAssertion',
                     'InternalPreventDisplaySleep', 'RequiresDisplayAudio'],
    'SystemSleep': ['PreventSystemSleep', 'DenySystemSleep'],
    'UserActivity': ['UserIsActive'],
    'Nothing': ['PreventDiskIdle', 'ExternalMedia', 'CPUBoundAssertion', 'DisableInflow',
                'ChargeInhibit', 'DisableLowPowerBatteryWarnings', 'EnableIdleSleep'],
}

# Keys of one assertion in IOPMCopyAssertionsByProcess on the reference Mac.
# Details is echoed only when the client set it, AllowsDeviceRestart when the
# client set it or the type defaults it to true.
REFERENCE_ASSERTION_KEYS = [
    'kIOPMAssertionTypeKey', 'kIOPMAssertionTrueTypeKey', 'kIOPMAssertionNameKey',
    'kIOPMAssertionLevelKey', 'kIOPMAssertionPIDKey', 'kIOPMAssertionIdKey',
    'kIOPMAssertionGlobalUniqueIDKey', 'kIOPMAssertionCreateDateKey',
    'CFSTR("Process Name")', 'kIOPMAssertionDetailsKey', 'kIOPMAssertionAllowsDeviceRestart',
]

# Timeout keys of a timed assertion on the reference Mac. TimeoutAction only
# when the client set one; TimeoutSeconds echoes the client's own value.
REFERENCE_TIMEOUT_KEYS = [
    'kIOPMAssertionTimeoutKey', 'kIOPMAssertionTimeoutActionKey',
    'kIOPMAssertionTimeoutTimeLeftKey', 'kIOPMAssertionTimeoutUpdateTimeKey',
    'kIOPMAssertionTimedOutDateKey',
]

REPORT_HARNESS = r'''
#include "PowerAssertionReport.h"
#include <cassert>
#include <cstdint>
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
	assert(std::string(canonicalType("DenySystemSleep")) == "PreventSystemSleep");
	assert(std::string(canonicalType("PreventSystemSleep")) == "PreventSystemSleep");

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

	// DenySystemSleep is listed under PreventSystemSleep, as on the Mac.
	AssertionRecord deny = record("DenySystemSleep");
	std::vector<AssertionView> sleepViews = {{9, 1, true, &deny}};
	assert(status(sleepViews, "PreventSystemSleep") == 1);
	assert(selectByType(sleepViews, "PreventSystemSleep").size() == 1);
	assert(selectByType(sleepViews, "DenySystemSleep").size() == 1);

	// A 2 s timeout armed at creation: TimeLeft is the whole interval, the
	// update and start dates are the arming time.
	AssertionRecord timed = record("PreventUserIdleSystemSleep");
	timed.timeoutValue = TimeoutValue::Real;
	timed.timeoutSeconds = 2;
	TimerPlan plan = armTimeout(timed, 100);
	assert(plan.step == TimerStep::Schedule && plan.seconds == 2);
	assert(timed.hasTimeLeft && timed.timeLeft == 2 && timed.hasUpdateTime && timed.updateTime == 100);
	assert(timed.createdAt == 100 && !timed.timedOut && !timed.hasTimedOutAt);
	// Expiry: no action means TurnOff; TimeLeft is kept, TimedOutWhen added.
	assert(expireTimeout(timed, 102) == TimeoutEffect::TurnOff);
	assert(timed.timedOut && timed.hasTimedOutAt && timed.timedOutAt == 102 && timed.timeLeft == 2);
	// A new timeout re-arms it with a fresh start date.
	plan = setTimeout(timed, TimeoutValue::Real, 30, std::string(), true, 103);
	assert(plan.step == TimerStep::Schedule && plan.seconds == 30);
	assert(!timed.timedOut && !timed.hasTimedOutAt && timed.timeLeft == 30);
	assert(timed.createdAt == 103 && timed.updateTime == 103);
	// TimeoutSeconds 0 clears the timer but keeps an update date.
	plan = setTimeout(timed, TimeoutValue::Real, 0, std::string(), true, 104);
	assert(plan.step == TimerStep::Cancel && !timed.hasTimeLeft && timed.updateTime == 104);
	assert(timed.timeoutValue == TimeoutValue::Real && timed.timeoutSeconds == 0);
	// Level off stops the timer and drops TimeLeft, nothing else.
	setTimeout(timed, TimeoutValue::Integer, 4, std::string(), true, 105);
	plan = disarmTimeout(timed);
	assert(plan.step == TimerStep::Cancel && !timed.hasTimeLeft && timed.updateTime == 105);
	// A timeout set while off is only armed when the level comes back on.
	plan = setTimeout(timed, TimeoutValue::Integer, 1, std::string(), false, 106);
	assert(plan.step == TimerStep::Cancel && !timed.hasTimeLeft && timed.updateTime == 106);
	plan = armTimeout(timed, 110);
	assert(plan.step == TimerStep::Schedule && timed.timeLeft == 1 && timed.createdAt == 110);
	// Whole seconds, clamped; a negative timeout expires at once without dates.
	assert(wholeSeconds(1.5) == 1 && wholeSeconds(1e12) == 1000000000000LL);
	assert(wholeSeconds(1e300) == INT64_MAX && wholeSeconds(-5) == 0);
	AssertionRecord negative = record("PreventUserIdleSystemSleep");
	negative.timeoutValue = TimeoutValue::Real;
	negative.timeoutSeconds = -5;
	assert(armTimeout(negative, 100).step == TimerStep::ExpireNow);
	assert(!negative.hasTimeLeft && !negative.hasUpdateTime);
	// A string is echoed but arms nothing; no timeout at all arms nothing.
	AssertionRecord text = record("PreventUserIdleSystemSleep");
	plan = setTimeout(text, TimeoutValue::Text, 0, "5", true, 100);
	assert(plan.step == TimerStep::Cancel && text.timeoutText == "5" && !text.hasTimeLeft);
	assert(armTimeout(deny, 100).step == TimerStep::Cancel && !deny.hasUpdateTime);
	// Actions: Release and KillProcess act; Log, unknown and none turn off.
	AssertionRecord action = record("PreventUserIdleSystemSleep");
	assert(timeoutEffect(action) == TimeoutEffect::TurnOff);
	action.hasTimeoutAction = true;
	action.timeoutAction = "TimeoutActionRelease";
	assert(timeoutEffect(action) == TimeoutEffect::Release);
	action.timeoutAction = "TimeoutActionKillProcess";
	assert(timeoutEffect(action) == TimeoutEffect::KillProcess);
	action.timeoutAction = "TimeoutActionLog";
	assert(timeoutEffect(action) == TimeoutEffect::TurnOff);
	action.timeoutAction = "Bogus";
	assert(timeoutEffect(action) == TimeoutEffect::TurnOff);
	// Every type the reference Mac grants, with its reported true type.
	assert(std::string(canonicalType("PreventDiskIdle")) == "PreventDiskIdle");
	assert(std::string(canonicalType("UserIsActive")) == "UserIsActive");
	assert(std::string(canonicalType("ApplePushServiceTask")) == "BackgroundTask");
	assert(std::string(canonicalType("MaintenanceWake")) == "InternalPreventSleep");
	assert(std::string(canonicalType("RequiresDisplayAudio")) == "InternalPreventDisplaySleep");
	assert(std::string(canonicalType("AwakeOnReservePower")) == "PreventUserIdleSystemSleep");
	assert(findType("PreventDiskIdle") && findType("PreventDiskIdle")->hold == HostHold::Nothing);
	assert(findType("UserIsActive")->hold == HostHold::UserActivity);
	assert(findType("PreventUserIdleSystemSleep")->allowsDeviceRestart);
	assert(!findType("PreventUserIdleDisplaySleep")->allowsDeviceRestart);
	assert(!findType("DisplayWake") && isPrivilegedType("DisplayWake"));
	assert(!findType("InteractivePushServiceTask") && isPrivilegedType("InteractivePushServiceTask"));
	assert(!findType("PreventDisplaySleep") && !isPrivilegedType("PreventDisplaySleep"));
	assert(!findType("RemoteAccess") && !findType(nullptr) && !isPrivilegedType(nullptr));
	// Each granted type raises its true type's status key (caffeinate -m, -u).
	for (const auto& type : kGrantedTypes)
	{
		bool listed = false;
		for (size_t i = 0; i < kStatusTypeCount; i++)
			listed = listed || std::string(kStatusTypes[i]) == type.trueType;
		assert(listed);
	}
	AssertionRecord disk = record("PreventDiskIdle");
	AssertionRecord user = record("UserIsActive");
	AssertionRecord push = record("ApplePushServiceTask");
	AssertionRecord enableIdle = record("EnableIdleSleep");
	std::vector<AssertionView> typed = {{5, 1, true, &disk}, {5, 2, true, &user}, {5, 3, true, &push},
		{5, 4, true, &enableIdle}};
	assert(status(typed, "PreventDiskIdle") == 1 && status(typed, "UserIsActive") == 1);
	assert(status(typed, "BackgroundTask") == 1 && status(typed, "ApplePushServiceTask") == 0);
	assert(selectByType(typed, "ApplePushServiceTask").size() == 1);
	// EnableIdleSleep is left out of the per-process lists, kept by type.
	auto perProcess = groupByProcess(typed, true);
	assert(perProcess.size() == 1 && perProcess[0].second.size() == 3);
	assert(selectByType(typed, "EnableIdleSleep").size() == 1);
	typed[3].enabled = false;
	assert(groupByProcess(typed, false).empty());

	// DeclareUserActivity's assertion, as the reference Mac reports it.
	assert(std::string(kUserActivityType) == "UserIsActive");
	assert(std::string(kUserActivityTimeoutAction) == "TimeoutActionRelease");
	assert(kUserActivityTimeoutSeconds == 600);
	std::puts("OK");
	return 0;
}
'''

BOOKKEEPING_HARNESS = r'''
#include <cassert>
#include <climits>
#include <cstdio>
#include <string>
#include <unordered_map>
#include <vector>
#include "PowerAssertionReport.h"
typedef int IOReturn;
typedef void* dispatch_source_t;
static const IOReturn kIOReturnSuccess = 0;
static const IOReturn kIOReturnBadArgument = (IOReturn)0xe00002c2;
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

// The main queue's timers, driven by a fake clock.
struct FakeTimer
{
	double due;
	int pid;
	int id;
	bool cancelled;
};
static double fakeNow = 1000;
static std::vector<FakeTimer*> timers;
static std::vector<int> signalled;
void* pmArmTimer(double seconds, int pid, int assertionId)
{
	timers.push_back(new FakeTimer{fakeNow + seconds, pid, assertionId, false});
	return timers.back();
}
void pmCancelTimer(void* timer)
{
	if (timer) static_cast<FakeTimer*>(timer)->cancelled = true;
}
double pmNow() { return fakeNow; }
void pmKillProcess(int pid) { signalled.push_back(pid); }
static int armed()
{
	int count = 0;
	for (FakeTimer* timer : timers) count += !timer->cancelled;
	return count;
}
static void advance(double seconds)
{
	fakeNow += seconds;
	for (size_t i = 0; i < timers.size(); i++)
	{
		FakeTimer* timer = timers[i];
		if (timer->cancelled || timer->due > fakeNow) continue;
		timer->cancelled = true; // one shot
		AppAssertions::timeoutExpired(timer->pid, timer->id);
	}
}

std::unordered_map<int, AppAssertions*> AppAssertions::m_instances;
AppAssertions::AppAssertions(int pid) : m_pid(pid), m_processSource(nullptr) {}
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
%(update_hold)s
%(create)s
%(set_enabled)s
%(set_timeout)s
%(apply_timer)s
%(expire)s
%(timeout_expired)s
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

static iokitd_pm::AssertionRecord timed(const char* type, double seconds, const char* action = nullptr)
{
	iokitd_pm::AssertionRecord r = named(type, "timed");
	r.timeoutValue = iokitd_pm::TimeoutValue::Real;
	r.timeoutSeconds = seconds;
	r.hasTimeoutAction = action != nullptr;
	if (action) r.timeoutAction = action;
	return r;
}

static const iokitd_pm::AssertionView* find(int pid, int id)
{
	static std::vector<iokitd_pm::AssertionView> views;
	AppAssertions::snapshot(views);
	for (const auto& view : views)
		if (view.pid == pid && view.id == id) return &view;
	return nullptr;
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
	assert(client->setEnabled(second, true) == kIOReturnSuccess);
	AppAssertions::snapshot(views);
	assert(views[2].enabled && display.active == 1);
	assert(iokitd_pm::groupByProcess(views, false).empty());

	client->killAssertion(first);
	AppAssertions::snapshot(views);
	assert(views.size() == 2 && views[1].id == 2);
	assert(idle.active == 1); // still held by the helper
	helper->killAssertion(other);
	client->killAssertion(second);
	assert(idle.active == 0 && display.active == 0 && armed() == 0);

	// TurnOff (no action): the timer fires once, the hold goes, the
	// assertion stays listed as inactive with its level on.
	Fake sleep;
	int id = 0;
	assert(client->createAssertion(&idle, true, timed("PreventUserIdleSystemSleep", 2), &id) == kIOReturnSuccess);
	assert(idle.active == 1 && armed() == 1);
	const iokitd_pm::AssertionView* view = find(500, id);
	assert(view->enabled && view->record->hasTimeLeft && view->record->timeLeft == 2);
	assert(view->record->updateTime == fakeNow && view->record->createdAt == fakeNow);
	advance(1);
	assert(idle.active == 1);
	advance(1.5);
	assert(idle.active == 0 && armed() == 0);
	view = find(500, id);
	assert(view && !view->enabled && view->record->timedOut && view->record->hasTimedOutAt);
	assert(client->getAssertion(id)->enabled); // AssertLevel stays on
	// Setting the level on again re-arms the full interval.
	assert(client->setEnabled(id, true) == kIOReturnSuccess);
	assert(idle.active == 1 && armed() == 1 && find(500, id)->enabled && !find(500, id)->record->hasTimedOutAt);
	// IOPMAssertionSetTimeout re-arms; 0 clears the timer and keeps the hold.
	assert(client->setTimeout(id, iokitd_pm::TimeoutValue::Integer, 30, std::string()) == kIOReturnSuccess);
	assert(armed() == 1 && find(500, id)->record->timeLeft == 30);
	assert(client->setTimeout(id, iokitd_pm::TimeoutValue::Real, 0, std::string()) == kIOReturnSuccess);
	assert(armed() == 0 && idle.active == 1 && !find(500, id)->record->hasTimeLeft);
	advance(60);
	assert(idle.active == 1 && find(500, id)->enabled);
	// Level off stops a running timer; nothing fires while off.
	client->setTimeout(id, iokitd_pm::TimeoutValue::Real, 4, std::string());
	assert(client->setEnabled(id, false) == kIOReturnSuccess);
	assert(armed() == 0 && idle.active == 0);
	advance(10);
	assert(!find(500, id)->record->timedOut);
	// Killing a timed assertion cancels its timer.
	client->setEnabled(id, true);
	assert(armed() == 1);
	client->killAssertion(id);
	assert(armed() == 0 && idle.active == 0);

	// TimeoutActionRelease: gone when the timer fires.
	assert(client->createAssertion(&sleep, true, timed("PreventSystemSleep", 1, "TimeoutActionRelease"), &id) == kIOReturnSuccess);
	assert(sleep.active == 1);
	advance(1);
	assert(!client->getAssertion(id) && sleep.active == 0 && !find(500, id));
	// TimeoutActionLog behaves like TurnOff on macOS 15.5.
	assert(client->createAssertion(&sleep, true, timed("PreventSystemSleep", 1, "TimeoutActionLog"), &id) == kIOReturnSuccess);
	advance(1);
	assert(client->getAssertion(id) && sleep.active == 0 && !find(500, id)->enabled);
	client->killAssertion(id);
	// TimeoutActionKillProcess: turned off, then the owner is signalled.
	assert(client->createAssertion(&sleep, true, timed("PreventSystemSleep", 1, "TimeoutActionKillProcess"), &id) == kIOReturnSuccess);
	advance(1);
	assert(signalled.size() == 1 && signalled[0] == 500 && sleep.active == 0);
	client->killAssertion(id);

	// Created off: nothing is armed until the level comes on.
	assert(client->createAssertion(&idle, false, timed("PreventUserIdleSystemSleep", 2), &id) == kIOReturnSuccess);
	assert(armed() == 0 && !find(500, id)->record->hasTimeLeft);
	advance(5);
	assert(!find(500, id)->record->timedOut);
	client->setEnabled(id, true);
	assert(armed() == 1 && idle.active == 1);
	advance(2);
	assert(idle.active == 0);
	client->killAssertion(id);

	// A negative timeout expires at once; with Release the ID is already gone.
	assert(client->createAssertion(&idle, true, timed("PreventUserIdleSystemSleep", -5), &id) == kIOReturnSuccess);
	assert(armed() == 0 && idle.active == 0 && find(500, id)->record->timedOut);
	client->killAssertion(id);
	assert(client->createAssertion(&idle, true, timed("PreventUserIdleSystemSleep", -5, "TimeoutActionRelease"), &id) == kIOReturnSuccess);
	assert(id > 0 && !client->getAssertion(id) && idle.active == 0);

	// Unknown IDs are bad arguments, as on powerd.
	assert(client->setEnabled(9999, true) != kIOReturnSuccess);
	assert(client->setTimeout(9999, iokitd_pm::TimeoutValue::Real, 1, std::string()) != kIOReturnSuccess);
	for (FakeTimer* timer : timers) delete timer;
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
        # The timer hooks are declared after the class; the harness fakes them.
        self.assertIn('void* pmArmTimer(double seconds, int pid, int assertionId);', header)
        parts = {
            'power_assertion': power_assertion,
            'app_assertions': app_assertions,
            'add_ref': compat.function(source, 'PowerAssertion::addRef'),
            'del_ref': compat.function(source, 'PowerAssertion::delRef'),
            'get_assertion': function(source, 'AppAssertions::getAssertion'),
            'update_hold': function(source, 'AppAssertions::updateHold'),
            'create': compat.function(source, 'AppAssertions::createAssertion'),
            'set_enabled': compat.function(source, 'AppAssertions::setEnabled'),
            'set_timeout': compat.function(source, 'AppAssertions::setTimeout'),
            'apply_timer': function(source, 'AppAssertions::applyTimer'),
            'expire': function(source, 'AppAssertions::expire'),
            'timeout_expired': function(source, 'AppAssertions::timeoutExpired'),
            'kill': compat.function(source, 'AppAssertions::killAssertion'),
            'snapshot': compat.function(source, 'AppAssertions::snapshot'),
        }
        for name in ('add_ref', 'expire'):
            parts[name] = parts[name].replace('os_log(OS_LOG_DEFAULT,', '((void)')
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
        # An expired (TurnOff) assertion is listed as inactive with AssertLevel on.
        self.assertIn('view.enabled || record.timedOut ?', properties)
        for key in REFERENCE_TIMEOUT_KEYS:
            self.assertIn(key, properties)
        self.assertIn('kIOPMAssertionTimeoutTimeLeftKey, kCFNumberSInt64Type', properties)
        self.assertIn('kIOPMAssertionTimeoutKey, kCFNumberFloat64Type', properties)
        # Client strings are stored sanitized and bounded, never raw.
        record = function(source, 'assertionRecord')
        self.assertIn('sanitizedString(CFDictionaryGetValue(properties, kIOPMAssertionNameKey))', record)
        self.assertIn('iokitd_pm::sanitizeString(processName)', record)
        self.assertIn('assertionRecord(properties, typeName, callerPid)',
                      compat.function(source, '_io_pm_assertion_create'))

    def test_report_names_survive_x11_macros(self):
        # PowerAssertions.h reaches main.mm after X11/X.h, which defines None,
        # Status, Bool, True, False, Success and Always as macros.
        import re
        header = self.patched('src/PowerAssertionReport.h')
        code = re.sub(r'//[^\n]*', '', header)
        for macro in ('None', 'Status', 'Bool', 'True', 'False', 'Success', 'Always'):
            self.assertIsNone(re.search(r'\b%s\b' % macro, code), macro)

    def granted_types(self):
        header = self.patched('src/PowerAssertionReport.h')
        block = re.search(r'kGrantedTypes\[\] = \{(.*?)\n\};', header, re.S).group(1)
        return {m.group(1): (m.group(2), m.group(3), m.group(4) == 'true') for m in re.finditer(
            r'\{"(\w+)", "(\w+)", HostHold::(\w+), (true|false)\}', block)}

    def test_every_type_macos_grants_is_granted(self):
        granted = self.granted_types()
        self.assertEqual({name: (true_type, restart) for name, (true_type, _, restart) in granted.items()},
                         REFERENCE_GRANTED_TYPES)
        holds = {}
        for name, (_, hold, _) in granted.items():
            holds.setdefault(hold, []).append(name)
        self.assertEqual({hold: sorted(names) for hold, names in holds.items()},
                         {hold: sorted(names) for hold, names in EXPECTED_HOLDS.items()})
        header = self.patched('src/PowerAssertionReport.h')
        privileged = re.search(r'kPrivilegedTypes\[\] = \{(.*?)\};', header, re.S).group(1)
        self.assertEqual(re.findall(r'"(\w+)"', privileged), REFERENCE_PRIVILEGED_TYPES)
        # The table drives the backends: one shared backend per host hold.
        source = self.patched('src/PowerAssertions.mm')
        init = compat.function(source, 'initPM')
        self.assertIn('for (const auto& type : iokitd_pm::kGrantedTypes)', init)
        for hold, backend in (('IdleSleep', '&idle'), ('DisplaySleep', '&display'),
                              ('SystemSleep', '&systemSleep'), ('UserActivity', '&g_userActivity')):
            self.assertIn('case iokitd_pm::HostHold::%s: backend = %s; break;' % (hold, backend), init)
        self.assertIn('PowerAssertion* backend = &reportOnly;', init)
        report_only = source[source.index('class PowerAssertionReportOnly'):]
        report_only = report_only[:report_only.index('};')]
        self.assertIn('IOReturn activate() override { return kIOReturnSuccess; }', report_only)
        # Refusals answer what powerd answers, not kIOReturnUnsupported.
        create = compat.function(source, '_io_pm_assertion_create')
        self.assertIn('iokitd_pm::isPrivilegedType(typeName) ? kIOReturnNotPrivileged : kIOReturnBadArgument',
                      create)
        self.assertNotIn('kIOReturnUnsupported', create)
        # caffeinate -u: a UserIsActive assertion restarts the host's idle timer.
        self.assertIn('it->second == &g_userActivity)\n\t\t\t\tdeclareHostUserActivity();', create)
        self.assertIn('held->assertion == &g_userActivity)\n\t\t\t\tdeclareHostUserActivity();',
                      compat.function(source, '_io_pm_assertion_set_properties'))
        # AllowsDeviceRestart: the client's value, else the type's default.
        record = function(source, 'assertionRecord')
        self.assertIn('record.hasAllowsDeviceRestart = known->allowsDeviceRestart;', record)
        self.assertIn('record.allowsDeviceRestart = CFBooleanGetValue((CFBooleanRef)restart);', record)
        properties = compat.function(source, 'copyAssertionProperties')
        self.assertIn('record.allowsDeviceRestart ? kCFBooleanTrue : kCFBooleanFalse', properties)

    def test_system_sleep_and_timed_assertions_are_granted(self):
        source = self.patched('src/PowerAssertions.mm')
        for type_name in ('PreventSystemSleep', 'DenySystemSleep'):
            self.assertEqual(self.granted_types()[type_name][1], 'SystemSleep')
        activate = source[source.index('class PowerAssertionPreventSystemSleep'):]
        activate = activate[:activate.index('};')]
        self.assertIn('iokitd_power_inhibit_create(api, IOKITD_INHIBIT_SLEEP, &m_host)', activate)
        # A timeout is no longer a reason to refuse the assertion.
        create = compat.function(source, '_io_pm_assertion_create')
        self.assertNotIn('kIOReturnUnsupported;\n\telse if (type', create)
        self.assertNotIn('kIOPMAssertionTimeoutKey', create)
        record = function(source, 'assertionRecord')
        self.assertIn('CFDictionaryGetValue(properties, kIOPMAssertionTimeoutKey)', record)
        self.assertIn('CFDictionaryGetValue(properties, kIOPMAssertionTimeoutActionKey)', record)
        # IOPMAssertionSetTimeout and TimeoutAction changes are honoured.
        set_properties = compat.function(source, '_io_pm_assertion_set_properties')
        self.assertIn('app->setTimeout(assertion_id, kind, seconds, text)', set_properties)
        self.assertIn('setTimeoutAction(held->record', set_properties)
        self.assertNotIn('kIOReturnUnsupported', set_properties)
        # Unknown or released IDs: kIOReturnBadArgument, as powerd answers.
        for routine in ('_io_pm_assertion_set_properties', '_io_pm_assertion_retain_release'):
            body = compat.function(source, routine)
            self.assertIn('*return_code = kIOReturnBadArgument;', body)
            self.assertNotIn('kIOReturnNotFound', body)
        # One-shot timers on the main queue, where the MIG requests run; the
        # cancel handler frees the context exactly once.
        arm = compat.function(source, 'pmArmTimer')
        self.assertIn('DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue()', arm)
        self.assertIn('dispatch_source_set_cancel_handler_f(timer, timerCancelled)', arm)
        self.assertIn('DISPATCH_TIME_FOREVER, NSEC_PER_SEC / 100', arm)
        self.assertIn('dispatch_source_cancel(source)', compat.function(source, 'pmCancelTimer'))
        self.assertIn('kill(pid, SIGTERM)', compat.function(source, 'pmKillProcess'))
        destructor = source[source.index('AppAssertions::~AppAssertions()'):]
        self.assertIn('pmCancelTimer(item.second.timer);', destructor[:destructor.index('\n}\n')])

    def test_declare_user_activity_is_served_by_iokitd(self):
        stubs = self.patched('src/stubs-powermanagement.c')
        self.assertNotIn('_io_pm_declare_user_active', stubs)
        source = self.patched('src/PowerAssertions.mm')
        declare = compat.function(source, '_io_pm_declare_user_active')
        self.assertIn('iokitd_pm::kUserActivityTimeoutSeconds', declare)
        self.assertIn('iokitd_pm::kUserActivityTimeoutAction', declare)
        self.assertIn('assertionRecord(properties, iokitd_pm::kUserActivityType, callerPid)', declare)
        # The caller's own live UserIsActive ID is re-armed and returned again.
        self.assertIn('held->record.trueType == iokitd_pm::kUserActivityType', declare)
        self.assertIn('*assertion_id = previous;', declare)
        self.assertIn('user_type == kIOPMUserActiveLocal', declare)
        self.assertIn('return KERN_SUCCESS;', declare)
        self.assertNotIn('KERN_NOT_SUPPORTED', declare)
        # The host's idle timer is restarted at most every 10 s.
        host = compat.function(source, 'declareHostUserActivity')
        self.assertIn('now - last < 10', host)
        self.assertIn('iokitd_host_user_activity(api)', host)

    def test_display_assertion_keeps_the_system_awake_without_dpms(self):
        source = self.patched('src/PowerAssertionsX11.mm')
        body = compat.function(source, 'PowerAssertionPreventDisplaySleep::activate')
        idle_lock = body.index('iokitd_power_inhibit_create(api, 0, &m_host)')
        self.assertLess(idle_lock, body.index('return kIOReturnNotReady'),
                        'the idle lock must be taken before the DPMS check can give up')


if __name__ == '__main__':
    unittest.main()
