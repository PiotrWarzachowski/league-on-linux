"""Command-line tools a stock macOS 15.5 has, at its paths, answering like it.

- `launchctl managername` / `manageruid`: Darling's one launchd runs as root
  with a single "System" bootstrap, so every user saw "System" and 0. A user
  in a macOS login session sees "Aqua" and its own UID; root keeps "System".
- pgrep/pkill (adv_cmds) need libsysmon, which was a stub.
- caffeinate is Apple's PowerManagement source; pmset and scutil answer their
  read-only queries in Apple's output format.
- od is installed at its macOS path.

Source-only: reads patches/darling.patch and compiles the patched launchctl
commands against small fakes. Never starts Darling.
"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import test_runtime_compatibility as compat

ROOT = Path(__file__).resolve().parents[1]
DARLING_PATCH = ROOT / 'patches/darling.patch'


def patched_file(path):
    """The added and kept lines of path's hunks in darling.patch."""
    text = DARLING_PATCH.read_text()
    start = text.index('+++ b/' + path + '\n')
    end = text.find('\ndiff --git ', start)
    section = text[start:end if end != -1 else len(text)]
    return '\n'.join(line[1:] for line in section.splitlines()[1:]
                     if line[:1] in ('+', ' ') and not line.startswith('+++'))


def definition(source, signature):
    """The C function that starts with signature (return type on its own line)."""
    start = source.index(signature)
    opening = source.index('{', start)
    depth, end = 1, opening + 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end] + '\n'


LAUNCHCTL_HARNESS = r'''
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <syslog.h>
#include <sys/types.h>

#define DARLING 1
typedef void *vproc_err_t;
enum { VPROC_GSK_MGR_UID = 1, VPROC_GSK_MGR_PID, VPROC_GSK_MGR_NAME };

static uid_t fake_uid;
#define getuid() fake_uid

static vproc_err_t vproc_swap_string(void *vp, int key, const char *in, char **out)
{
	(void) vp; (void) key; (void) in;
	*out = strdup("System");
	return NULL;
}

static vproc_err_t vproc_swap_integer(void *vp, int key, int64_t *in, int64_t *out)
{
	(void) vp; (void) in;
	*out = key == VPROC_GSK_MGR_PID ? 1 : 0; /* launchd: pid 1, uid 0 */
	return NULL;
}

static void launchctl_log(int level, const char *format, ...)
{
	va_list ap;
	(void) level;
	va_start(ap, format);
	vprintf(format, ap);
	va_end(ap);
	putchar('\n');
}

%(functions)s

int main(int argc, char **argv)
{
	fake_uid = (uid_t) atoi(argv[1]);
	managername_cmd(0, NULL);
	manageruid_cmd(0, NULL);
	managerpid_cmd(0, NULL);
	return 0;
}
'''


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class LaunchctlManagerTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched

    @classmethod
    def setUpClass(cls):
        checks = cls('test_user_session_is_aqua')
        source = checks.patched('darling', 'src/launchd/support/launchctl.c')
        functions = ''.join(definition(source, '\nint\n' + name + '(')
                            for name in ('managerpid_cmd', 'manageruid_cmd', 'managername_cmd'))
        cls.folder = tempfile.TemporaryDirectory()
        folder = Path(cls.folder.name)
        (folder / 'check.c').write_text(LAUNCHCTL_HARNESS % {'functions': functions})
        cls.binary = folder / 'check'
        result = subprocess.run(['cc', '-std=gnu11', '-O0', '-Wall', '-Werror', '-Wno-unused-function',
                                 str(folder / 'check.c'), '-o', str(cls.binary)],
                                capture_output=True, text=True)
        if result.returncode != 0:
            raise AssertionError(result.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def run_as(self, uid):
        return subprocess.run([str(self.binary), str(uid)], capture_output=True, text=True,
                              check=True, timeout=10).stdout.splitlines()

    def test_user_session_is_aqua(self):
        # macOS 15.5, a user's Terminal: Aqua, the user's UID, launchd's pid 1.
        self.assertEqual(self.run_as(501), ['Aqua', '501', '1'])

    def test_root_sees_the_system_domain(self):
        self.assertEqual(self.run_as(0), ['System', '0', '1'])

    def test_load_still_uses_the_real_manager_name(self):
        source = patched_file('src/launchd/support/launchctl.c')
        self.assertNotIn('_launchctl_managername = strdup("Aqua")', source)
        self.assertIn('Only the printed name changes', source)


class ProcessToolsTests(unittest.TestCase):
    def test_pkill_and_pgrep_are_built_from_adv_cmds(self):
        cmake = patched_file('src/tools/CMakeLists.txt')
        self.assertIn('add_darling_executable(pkill ${CMAKE_SOURCE_DIR}/src/external/adv_cmds/pkill/pkill.c)',
                      cmake)
        self.assertIn('target_link_libraries(pkill sysmon)', cmake)
        self.assertIn('install(TARGETS pkill DESTINATION libexec/darling/usr/bin)', cmake)
        self.assertIn('InstallSymlink(pkill ${CMAKE_INSTALL_PREFIX}/libexec/darling/usr/bin/pgrep)', cmake)

    def test_sysmon_header_is_plain_c(self):
        # pkill.c is C and includes <sysmon.h>; the stub header imported Foundation.
        header = patched_file('src/libsysmon/include/sysmon/sysmon.h')
        foundation = header.index('#import <Foundation/Foundation.h>')
        self.assertLess(header.index('#ifdef __OBJC__'), foundation)
        for name in ('sysmon_request_create_with_error', 'sysmon_request_add_attribute',
                     'sysmon_request_execute', 'sysmon_table_get_count', 'sysmon_table_get_row',
                     'sysmon_row_get_value', 'sysmon_retain', 'sysmon_release'):
            self.assertRegex(header, r'\b' + name + r'\(')

    def test_sysmon_fills_every_attribute_pkill_reads(self):
        source = patched_file('src/libsysmon/src/sysmon.c')
        header = patched_file('src/libsysmon/include/sysmon/sysmon.h')
        for attribute in ('PID', 'PPID', 'PGID', 'UID', 'RUID', 'RGID', 'TDEV', 'FLAGS', 'COMM',
                          'ARGUMENTS', 'START'):
            self.assertIn('#define SYSMON_ATTR_PROC_' + attribute + '\t', header)
            self.assertIn('SYSMON_ATTR_PROC_' + attribute + ',', source)
        self.assertIn('KERN_PROC_ALL', source)
        self.assertIn('KERN_PROCARGS2', source)
        # pkill's PSKIP and -t use the PROC_FLAG_* bits, not kinfo_proc's P_* bits.
        self.assertIn('flags |= PROC_FLAG_SYSTEM;', source)
        self.assertIn('flags |= PROC_FLAG_CONTROLT;', source)

    def test_sysmon_comm_is_not_proc_name(self):
        source = patched_file('src/libsysmon/src/sysmon.c')
        comm = definition(source, 'if (attributes & (1ULL << SYSMON_ATTR_PROC_COMM))')
        self.assertIn('strlcpy(name, kp->kp_proc.p_comm, MAXCOMLEN);', comm)
        self.assertNotIn('proc_name(pid, name, sizeof(name)) <= 0', comm)

    def test_sysmon_answers_asynchronously_once(self):
        source = patched_file('src/libsysmon/src/sysmon.c')
        execute = definition(source, '\nvoid\nsysmon_request_execute(')
        self.assertIn('dispatch_async(', execute)
        self.assertIn('request->request.executed = true;', execute)
        self.assertIn('table != NULL ? NULL : error', execute)


SYSMON_COMM_HARNESS = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAXCOMLEN 16
#define SYSMON_ATTR_PROC_COMM 3
#define strlcpy test_strlcpy

static size_t test_strlcpy(char *dst, const char *src, size_t size)
{
	size_t len = strlen(src);
	if (size > 0) {
		size_t n = len < size - 1 ? len : size - 1;
		memcpy(dst, src, n);
		dst[n] = '\0';
	}
	return len;
}

static const char *fake_proc_name;
static int proc_name(int pid, void *buffer, uint32_t size)
{
	(void)pid;
	if (fake_proc_name == NULL)
		return 0;
	return (int)test_strlcpy(buffer, fake_proc_name, size);
}

typedef struct { struct { char p_comm[MAXCOMLEN + 1]; } kp_proc; } fake_kinfo;

static const char *result;
#define xpc_string_create(s) strdup(s)
#define sysmon_row_set(row, attributes, attribute, value) (result = (value))

int main(int argc, char **argv)
{
	fake_kinfo kinfo;
	const fake_kinfo *kp = &kinfo;
	char name[2 * MAXCOMLEN + 1];
	uint64_t attributes = 1ULL << SYSMON_ATTR_PROC_COMM;
	int pid = 1;
	void *row = NULL;

	(void)argc; (void)row;
	memset(&kinfo, 0, sizeof(kinfo));
	strncpy(kinfo.kp_proc.p_comm, argv[1], MAXCOMLEN);
	fake_proc_name = argv[2][0] != '\0' ? argv[2] : NULL;
	%(block)s
	puts(result);
	return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'C compiler required')
class SysmonCommTests(unittest.TestCase):
    """pgrep -l prints sysmon's COMM: at most 15 characters on macOS 15.5."""

    @classmethod
    def setUpClass(cls):
        source = patched_file('src/libsysmon/src/sysmon.c')
        block = definition(source, 'if (attributes & (1ULL << SYSMON_ATTR_PROC_COMM))')
        cls.folder = tempfile.TemporaryDirectory()
        folder = Path(cls.folder.name)
        (folder / 'comm.c').write_text(SYSMON_COMM_HARNESS % {'block': block})
        cls.binary = folder / 'comm'
        result = subprocess.run(['cc', '-std=gnu11', '-O0', '-Wall', '-Werror', '-Wno-unused-function',
                                 str(folder / 'comm.c'), '-o', str(cls.binary)],
                                capture_output=True, text=True)
        if result.returncode != 0:
            raise AssertionError(result.stderr)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def comm(self, p_comm, proc_name=''):
        return subprocess.run([str(self.binary), p_comm, proc_name], capture_output=True,
                              text=True, check=True, timeout=10).stdout.rstrip('\n')

    def test_short_names_are_kept(self):
        self.assertEqual(self.comm('notifyd', 'notifyd'), 'notifyd')

    def test_long_names_stop_at_fifteen_characters(self):
        # The reference Mac: `pgrep -l mDNSResponderHelper` prints "mDNSResponderHe"
        # while `ps -o ucomm=` shows p_comm's 16 "mDNSResponderHel".
        self.assertEqual(self.comm('mDNSResponderHel', 'mDNSResponderHelper'), 'mDNSResponderHe')
        self.assertEqual(self.comm('AirPlayXPCHelper', 'AirPlayXPCHelper'), 'AirPlayXPCHelpe')

    def test_proc_name_is_only_a_fallback(self):
        self.assertEqual(self.comm('', 'opendirectorydHelperTool'), 'opendirectorydH')
        self.assertEqual(self.comm('', ''), '')


class PowerToolsTests(unittest.TestCase):
    def test_tools_are_built_with_the_command_line_component(self):
        cmake = patched_file('src/CMakeLists.txt')
        self.assertIn('\tadd_subdirectory(diskdev_cmds)\n\tadd_subdirectory(caffeinate)\n'
                      '\tadd_subdirectory(pmset)\n', cmake)

    def test_caffeinate_is_apples_source(self):
        source = patched_file('src/caffeinate/caffeinate.c')
        self.assertIn('@APPLE_LICENSE_HEADER_START@', source)
        self.assertIn('#define kAssertionNameString    "caffeinate command-line tool"', source)
        self.assertIn('"usage: caffeinate [-disu] [-t timeout] [-w Process ID] [command arguments...]\\n"',
                      source)
        cmake = patched_file('src/caffeinate/CMakeLists.txt')
        self.assertIn('install(TARGETS caffeinate DESTINATION libexec/darling/usr/bin)', cmake)
        self.assertIn('target_link_libraries(caffeinate IOKit CoreFoundation)', cmake)

    def test_pmset_queries_use_pmsets_format(self):
        source = patched_file('src/pmset/pmset.c')
        cmake = patched_file('src/pmset/CMakeLists.txt')
        self.assertIn('install(TARGETS pmset DESTINATION libexec/darling/usr/bin)', cmake)
        for text in ('Now drawing from \'%s\'\\n', 'Assertion status system-wide:',
                     'Listed by owning process:', 'System-wide power settings:\\n',
                     'Currently in use:\\n', ' present: true', 'AC attached; not charging'):
            self.assertIn(text, source)
        self.assertIn('return "ps";', definition(source, '\nstatic const char* canonical_getter('))

    def test_pmset_changes_no_setting(self):
        source = patched_file('src/pmset/pmset.c')
        for setter in ('IOPMSetPMPreferences', 'IOPMSchedulePowerEvent', 'IOPMSetSystemPowerSetting'):
            self.assertNotIn(setter + '(', source)
        main = definition(source, '\nint main(')
        # The getters do not depend on an energy-preferences store Darling lacks.
        self.assertNotIn('IOPMCopyActivePMPreferences', main)
        # Like Apple's pmset, the preferences are loaded before any getter, so
        # "-g cap" sees the root domain's overrides (hibernatemode); nothing
        # stops when they cannot be loaded.
        load = main.index('IOPMCopyPMPreferences();')
        self.assertLess(load, main.index('return run_getter('))
        self.assertNotIn('internal error', main[load:])


class ScutilTests(unittest.TestCase):
    def test_scutil_installs_at_usr_sbin(self):
        cmake = patched_file('src/tools/CMakeLists.txt')
        self.assertIn('add_darling_executable(scutil scutil.c)', cmake)
        self.assertIn('install(TARGETS scutil DESTINATION libexec/darling/usr/sbin)', cmake)

    def test_names_come_from_systemconfiguration(self):
        # scutil reports the names the guest already presents; it never reads the host.
        source = patched_file('src/tools/scutil.c')
        get_pref = definition(source, '\nstatic int\nget_pref(')
        self.assertIn('SCDynamicStoreCopyComputerName(NULL, NULL)', get_pref)
        self.assertIn('SCDynamicStoreCopyLocalHostName(NULL)', get_pref)
        self.assertIn('fprintf(stderr, "%s: not set\\n", pref);', get_pref)
        for host_source in ('gethostname', 'uname(', '/etc/hostname', 'getenv('):
            self.assertNotIn(host_source, source)

    def test_dns_and_proxy_use_configds_format(self):
        source = patched_file('src/tools/scutil.c')
        for text in ('printf("DNS configuration\\n");', 'printf("\\nresolver #%d\\n", index);',
                     '"  nameserver[%d] : %s\\n"', '"  search domain[%d] : %s\\n"',
                     '"  reach    : 0x%08x ("', 'printf("No DNS configuration available\\n");',
                     'CFSTR("%@<dictionary> {")', 'CFSTR("%@<array> {")', 'CFSTR("%@  %@ : ")'):
            self.assertIn(text, source)
        self.assertIn('SCDynamicStoreCopyProxies(NULL)', source)
        self.assertIn('dns_configuration_copy()', source)


class InstallPathTests(unittest.TestCase):
    def test_macos_paths(self):
        cmake = patched_file('src/tools/CMakeLists.txt')
        self.assertIn('InstallSymlink(hexdump ${CMAKE_INSTALL_PREFIX}/libexec/darling/usr/bin/od)', cmake)
        # hostname and du are installed at their macOS paths by shell_cmds
        # and file_cmds (tests/test_macos_command_line_layout.py); the old
        # links pointing at Darling's paths are gone.
        self.assertNotIn('libexec/darling/bin/hostname)', cmake)
        self.assertNotIn('libexec/darling/usr/bin/du)', cmake)


if __name__ == '__main__':
    unittest.main()
