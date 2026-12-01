"""Riot Client's CheckInstalls LaunchAgent can be replaced the way macOS does.

On macOS 15.5 (reference Mac) the Riot Client agent writes
~/Library/LaunchAgents/com.riot.riotclient.checkinstalls.plist (Label,
ProgramArguments `RiotClientServices --agent --agent-check-installs`, and
WatchPaths for /Applications and each install), then runs
`/bin/launchctl list <label>` and, when the label is already loaded,
`stop`, `unload <plist>`; then `load <plist>` and `start <label>`. launchd runs
the job once for the first registration, and that run creates
/Users/Shared/Riot Games/com.riot.riotclient.checkinstalls-lock.

Riot writes the plist with -[NSDictionary writeToFile:atomically:] and ignores
the result, so with no LaunchAgents folder (before the launcher created it)
nothing was written and the client only logged `start` exiting 3. The client
registers its watch paths when it records an install path, so a prefix that
went through that step before the folder existed has no plist until the
client registers again.

The next registration of an already loaded agent then hit two launchd gaps:

- Darling runs one launchd as root for the whole prefix and its unload request
  (VPROC_MAGIC_UNLOAD_SIGNAL) rejects a caller whose EUID is not launchd's, so
  `launchctl unload` printed "Error unloading" and left the old job loaded; the
  following `load` reported "Already loaded" and kept the old WatchPaths.
  launchctl now falls back to the launchd socket's remove request, which the
  same user may already send with `launchctl remove`.
- `launchctl remove` of a loaded job removed it but exited 2 (ENOENT left in
  errno by job_remove); macOS exits 0.

Also covered: /System/Library/CoreServices/.SystemVersionPlatform.plist, a
relative link to SystemVersion.plist on macOS, and `lsregister -h`, which exits
255 on macOS. These checks never start Darling or a client.
"""
from pathlib import Path
import shutil
import unittest

import test_runtime_compatibility as compat

function = compat.function
ROOT = Path(__file__).resolve().parents[1]
LAUNCHCTL = 'src/launchd/support/launchctl.c'
IPC = 'src/launchd/src/ipc.c'
CORESERVICES = 'src/frameworks/CoreServices/CMakeLists.txt'
LSREGISTER = 'src/frameworks/CoreServices/src/LaunchServices/launchservicesd/lsregister.m'


def section(path):
    sections = (ROOT / 'patches/darling.patch').read_text().split('diff --git ')
    return next((s for s in sections if s.startswith('a/' + path + ' b/')), '')


def added(path):
    return '\n'.join(line[1:] for line in section(path).splitlines()
                     if line.startswith('+') and not line.startswith('+++'))


UNLOAD_HARNESS = r'''
#include <assert.h>
#include <errno.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#define DARLING 1
#define LOG_ERR 3
#define LAUNCH_DATA_DICTIONARY 1
#define LAUNCH_DATA_STRING 2
#define LAUNCH_DATA_ERRNO 3
#define LAUNCH_JOBKEY_LABEL "Label"
#define LAUNCH_KEY_REMOVEJOB "RemoveJob"
#define VPROC_MAGIC_UNLOAD_SIGNAL 0x4141504C
typedef struct data { int type; const char *string; int err; } *launch_data_t;
typedef void *vproc_err_t;

static struct data job = { LAUNCH_DATA_DICTIONARY, NULL, 0 };
static struct data label = { LAUNCH_DATA_STRING, "com.example.rclol-test", 0 };
static struct data message = { LAUNCH_DATA_DICTIONARY, NULL, 0 };
static struct data name = { LAUNCH_DATA_STRING, NULL, 0 };
static struct data reply = { LAUNCH_DATA_ERRNO, NULL, 0 };
static bool _launchctl_is_managed;
static size_t _launchctl_modern_failures;
static int signal_result, remove_errno, removes;
static char logged[1024], removed_key[64], removed_label[64];

static const char *getprogname(void) { return "launchctl"; }
static void launchctl_log(int level, const char *format, ...) {
	va_list ap;
	(void) level;
	va_start(ap, format);
	vsnprintf(logged + strlen(logged), sizeof(logged) - strlen(logged), format, ap);
	va_end(ap);
	strncat(logged, "\n", sizeof(logged) - strlen(logged) - 1);
}
static launch_data_t launch_data_dict_lookup(launch_data_t d, const char *key) {
	return d == &job && strcmp(key, LAUNCH_JOBKEY_LABEL) == 0 ? &label : NULL;
}
static const char *launch_data_get_string(launch_data_t d) { return d->string; }
static vproc_err_t _vproc_send_signal_by_label(const char *l, int sig) {
	assert(strcmp(l, "com.example.rclol-test") == 0 && sig == VPROC_MAGIC_UNLOAD_SIGNAL);
	return signal_result ? (vproc_err_t) _vproc_send_signal_by_label : NULL;
}
static launch_data_t launch_data_alloc(int type) { assert(type == LAUNCH_DATA_DICTIONARY); return &message; }
static launch_data_t launch_data_new_string(const char *s) { name.string = s; return &name; }
static bool launch_data_dict_insert(launch_data_t d, launch_data_t v, const char *key) {
	assert(d == &message && v == &name);
	snprintf(removed_key, sizeof(removed_key), "%s", key);
	snprintf(removed_label, sizeof(removed_label), "%s", v->string);
	return true;
}
static launch_data_t launch_msg(launch_data_t m) {
	assert(m == &message);
	removes++;
	reply.err = remove_errno;
	return &reply;
}
static void launch_data_free(launch_data_t d) { (void) d; }
static int launch_data_get_type(launch_data_t d) { return d->type; }
static int launch_data_get_errno(launch_data_t d) { return d->err; }
'''

UNLOAD_MAIN = r'''
static void run(int signal, int remove) {
	logged[0] = removed_key[0] = removed_label[0] = '\0';
	removes = 0;
	signal_result = signal;
	remove_errno = remove;
	unloadjob(&job);
}

int main(void) {
	/* launchd accepted the unload: nothing else is sent or printed. */
	run(0, 0);
	assert(removes == 0 && logged[0] == '\0');

	/* Rejected unload of a loaded job: removed over the socket, silently. */
	_launchctl_modern_failures = 0;
	run(1, 0);
	assert(removes == 1 && _launchctl_modern_failures == 0);
	assert(strcmp(removed_key, LAUNCH_KEY_REMOVEJOB) == 0);
	assert(strcmp(removed_label, "com.example.rclol-test") == 0);
	assert(logged[0] == '\0');

	/* Not loaded: the macOS message (and bootout of the path fails). */
	run(1, ESRCH);
	assert(_launchctl_modern_failures == 1);
	assert(strcmp(logged, "Unload failed: 5: Input/output error\n"
		"Try running `launchctl bootout` as root for richer errors.\n") == 0);

	/* Anything else keeps the legacy message. */
	run(1, EPERM);
	assert(strcmp(logged, "launchctl: Error unloading: com.example.rclol-test\n") == 0);
	return 0;
}
'''


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class LaunchctlUnloadTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched
    run_c = compat.CompatibilityChecks.run_c

    def test_rejected_unload_removes_the_job_over_the_launchd_socket(self):
        # launchd puts the return type on its own line.
        source = self.patched('darling', LAUNCHCTL)
        unload = function(source.replace('void\nunloadjob(', 'static void unloadjob('), 'unloadjob')
        self.run_c(UNLOAD_HARNESS + unload + UNLOAD_MAIN)


@unittest.skipUnless(shutil.which('patch'), 'patch required')
class LaunchdRemoveTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched

    def test_remove_of_a_loaded_job_reports_success(self):
        source = self.patched('darling', IPC)
        block = source.split('LAUNCH_KEY_REMOVEJOB)) {', 1)[1].split('LAUNCH_KEY_SUBMITJOB', 1)[0]
        after_remove = block.split('job_remove(j);', 1)[1].split('resp = launch_data_new_errno(errno);', 1)[0]
        self.assertIn('#ifdef DARLING', after_remove)
        self.assertIn('errno = 0;', after_remove)


class SystemVersionPlatformTests(unittest.TestCase):
    def test_installed_as_a_relative_link_to_system_version(self):
        self.assertIn(
            'InstallSymlink(SystemVersion.plist ${CMAKE_INSTALL_PREFIX}/libexec/darling/'
            'System/Library/CoreServices/.SystemVersionPlatform.plist)',
            added(CORESERVICES))


class LsregisterHelpTests(unittest.TestCase):
    def test_help_prints_usage_on_stderr_and_exits_255(self):
        tool = added(LSREGISTER)
        branch = tool.split('strcmp(arg, "--help") == 0)', 1)[1].split('}', 1)[0]
        self.assertIn('usage(stderr);', branch)
        self.assertIn('return 255;', branch)
        self.assertNotIn('return 0;', branch)


if __name__ == '__main__':
    unittest.main()
