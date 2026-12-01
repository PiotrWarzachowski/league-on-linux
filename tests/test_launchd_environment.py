"""`launchctl getenv` no longer crashes launchd.

launchctl getenv/export asks launchd for its environment
(VPROC_GSK_ENVIRONMENT), and jobmgr_export_env_from_other_jobs split each
environ entry with strchr(entry, '=') + 1. An entry without "=" made that
NULL + 1: launchd took SIGSEGV at address 0x1 (seen in the guest's
dserver.log) and every later `darling shell` failed until the container was
restarted. A name longer than the 1024-byte key buffer was not terminated
either. Such entries are now skipped.
"""
import shutil
import unittest

import test_runtime_compatibility as compat

function = compat.function


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class LaunchdEnvironmentTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched
    run_c = compat.CompatibilityChecks.run_c

    def test_malformed_entries_are_skipped(self):
        # launchd puts the return type on its own line.
        source = self.patched('darling', 'src/launchd/src/core.c')
        export = function(source.replace('void\njobmgr_export_env_from_other_jobs(',
                                         'void jobmgr_export_env_from_other_jobs('),
                          'jobmgr_export_env_from_other_jobs')
        self.run_c(r'''
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <sys/queue.h>

struct envitem { SLIST_ENTRY(envitem) sle; const char* key; const char* value; };
typedef struct job_s { LIST_ENTRY(job_s) sle; SLIST_HEAD(, envitem) global_env; } *job_t;
typedef struct jobmgr_s { struct jobmgr_s* parentmgr; LIST_HEAD(, job_s) jobs; } *jobmgr_t;
typedef const char* launch_data_t;
#define LAUNCH_DATA_STRING 1

static char inserted[4096];
static const char* pending;
static launch_data_t launch_data_alloc(int type) { (void) type; return "string"; }
static bool launch_data_set_string(launch_data_t d, const char* value) { (void) d; pending = value; return true; }
static launch_data_t launch_data_new_string(const char* value) { pending = value; return "string"; }
static bool launch_data_dict_insert(launch_data_t dict, launch_data_t value, const char* key) {
	(void) dict; (void) value;
	snprintf(inserted + strlen(inserted), sizeof(inserted) - strlen(inserted), "%s=%s;", key, pending);
	return true;
}
static char** environ_for_test;
#define environ environ_for_test
''' + export + r'''
int main(void) {
	static char longname[1100];
	memset(longname, 'A', 1050);
	strcpy(longname + 1050, "=x");
	char* env[] = { "PATH=/usr/bin:/bin", "__mldr_sockpath", "=empty-name", longname, "A=b=c", "EMPTY=", NULL };
	struct jobmgr_s root = { NULL, { NULL } };
	environ_for_test = env;
	jobmgr_export_env_from_other_jobs(&root, "dict");
	assert(strcmp(inserted, "PATH=/usr/bin:/bin;A=b=c;EMPTY=;") == 0);
	return 0;
}
''')



class LaunchdInheritedEnvironmentTests(unittest.TestCase):
    """darlingserver starts launchd with the guest home, macOS PATH and the account shell.

    `launchctl getenv HOME` printed the host's /home/<user>, which does not exist in the
    guest, and PATH named Linux directories; every launchd job inherited both."""
    patched = compat.CompatibilityChecks.patched

    def setUp(self):
        source = self.patched('darlingserver', 'src/darlingserver.cpp')
        self.spawn = source[source.index('void spawnLaunchd('):]
        self.spawn = self.spawn[:self.spawn.index('\n}\n')]
        self.home = source[source.index('void setupUserHome('):source.index('void spawnLaunchd(')]

    def test_guest_values_are_set_before_launchd_starts(self):
        execl = self.spawn.index('execl(')
        for line in ('setenv("HOME", guestHome.c_str(), 1);',
                     'setenv("PATH", "/usr/bin:/bin:/usr/sbin:/sbin", 1);',
                     'setenv("SHELL", "/bin/zsh", 1);'):
            self.assertIn(line, self.spawn)
            self.assertLess(self.spawn.index(line), execl)
        self.assertIn('guestHome = std::string("/Users/") + login;', self.home)

    def test_shared_and_home_modes_match_macos(self):
        self.assertIn('chmod(buf, 01777);', self.home)
        self.assertIn('mkdir(buf, 0750) != 0', self.home)
        self.assertIn('(homeStat.st_mode & 07777) == 0755', self.home)


if __name__ == '__main__':
    unittest.main()
