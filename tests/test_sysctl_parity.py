"""The emulated sysctl tree has the keys and values macOS 15.5 (24F74) reports on
an Intel MacBookPro16,1; source-only, reads patches/xnu.patch, never starts Darling."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / 'patches/xnu.patch'
MISC = 'darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/helper/misc/'
EMULATION = 'darling/src/libsystem_kernel/emulation/'


def added_file(path):
    """Return the added/kept lines of every hunk for path in patches/xnu.patch."""
    text = PATCH.read_text()
    marker = '+++ b/' + path + '\n'
    sections = []
    start = text.find(marker)
    while start != -1:
        end = text.find('\ndiff --git ', start)
        section = text[start:end if end != -1 else len(text)]
        sections.append('\n'.join(line[1:] for line in section.splitlines()[1:]
                                  if line[:1] in ('+', ' ') and not line.startswith('+++')))
        start = text.find(marker, start + 1)
    if not sections:
        raise AssertionError(path + ' has no section in patches/xnu.patch')
    return '\n'.join(sections)


def table_entry(source, name):
    match = re.search(r'\{ \.oid = (\w+), \.type = (\w+), \.exttype = "([^"]*)", '
                      r'\.name = "' + re.escape(name) + r'", \.(?:handler|subctls) = (\w+)'
                      r'(?:, \.flags = (\w+))? \}', source)
    if match is None:
        raise AssertionError('no table entry for ' + name)
    return match.groups()[:4]


def table_flags(source, name):
    """The .flags of a table entry, or None when it keeps the read-only default."""
    match = re.search(r'\.name = "' + re.escape(name) + r'", \.(?:handler|subctls) = \w+'
                      r'(?:, \.flags = (\w+))? \}', source)
    if match is None:
        raise AssertionError('no table entry for ' + name)
    return match.group(1)


class XnuScaledLimits:
    """XNU's scale_setup() / bsd_scale_setup() for a non-server x86_64 Mac."""

    def __init__(self, memory):
        gib = 1024 ** 3
        scale = 0
        if memory >= 3 * gib:
            scale = 2 if memory < 8 * gib else min(16, memory // (4 * gib))
        self.maxproc, self.maxprocperuid = 20 + 32 * 32, (20 + 32 * 32) // 2
        self.maxfiles, self.maxfilesperproc = 10240 + 2048, 10240
        self.num_tasks, self.num_threads, self.num_taskthreads = 1024, 2560, 2560
        if scale:
            self.maxproc *= scale
            self.maxprocperuid = self.maxproc * 2 // 3
            if scale > 2:
                self.maxfiles *= scale
                self.maxfilesperproc = self.maxfiles // 2
            self.num_tasks = self.num_taskthreads = 1024 * scale
            self.num_threads = self.num_tasks * 5


class KernSysctlTests(unittest.TestCase):
    def setUp(self):
        self.source = added_file(MISC + 'sysctl_kern.c')

    def test_measured_keys_are_registered(self):
        expected = {
            'osproductversioncompat': ('CTLTYPE_STRING', 'handle_osproductversioncompat'),
            'iossupportversion': ('CTLTYPE_STRING', 'handle_iossupportversion'),
            'bootargs': ('CTLTYPE_STRING', 'handle_bootargs'),
            'hv_support': ('CTLTYPE_INT', 'handle_hv_support'),
            'secure_kernel': ('CTLTYPE_INT', 'handle_secure_kernel'),
            'securelevel': ('CTLTYPE_INT', 'handle_securelevel'),
            'ngroups': ('CTLTYPE_INT', 'handle_ngroups'),
            'development': ('CTLTYPE_INT', 'handle_development'),
            # maxproc keeps its upstream table line (only its handler changed), so it is not in the patch.
            'maxprocperuid': ('CTLTYPE_INT', 'handle_maxprocperuid'),
            'maxfiles': ('CTLTYPE_INT', 'handle_maxfiles'),
            'maxfilesperproc': ('CTLTYPE_INT', 'handle_maxfilesperproc'),
            'num_tasks': ('CTLTYPE_INT', 'handle_num_tasks'),
            'num_threads': ('CTLTYPE_INT', 'handle_num_threads'),
            'num_taskthreads': ('CTLTYPE_INT', 'handle_num_taskthreads'),
        }
        for name, (ctltype, handler) in expected.items():
            _, actual_type, _, actual_handler = table_entry(self.source, name)
            self.assertEqual((actual_type, actual_handler), (ctltype, handler), name)

    def test_xnu_mibs_where_macos_has_fixed_oids(self):
        for name, oid in (('maxfiles', 'KERN_MAXFILES'), ('maxfilesperproc', 'KERN_MAXFILESPERPROC'),
                          ('maxprocperuid', 'KERN_MAXPROCPERUID'), ('ngroups', 'KERN_NGROUPS'),
                          ('securelevel', 'KERN_SECURELVL')):
            self.assertEqual(table_entry(self.source, name)[0], oid, name)

    def test_measured_values(self):
        self.assertIn('copyout_string("10.16", (char*) old, oldlen);', self.source)
        self.assertIn('copyout_string("18.5", (char*) old, oldlen);', self.source)
        self.assertIn('copyout_string("", (char*) old, oldlen);', self.source)
        self.assertIn('handle_ngroups) { return copyout_int(16, old, oldlen); }', self.source)
        self.assertIn('handle_hv_support) { return copyout_int(1, old, oldlen); }', self.source)
        for name in ('securelevel', 'secure_kernel', 'development'):
            self.assertIn('handle_%s) { return copyout_int(0, old, oldlen); }' % name, self.source)

    def test_release_type_and_arg_max_match_macos(self):
        self.assertIn('copyout_string("User", (char*)old, oldlen);', self.source)
        self.assertNotIn('copyout_string("RELEASE"', self.source)
        # macOS has a fixed 1 MiB ARG_MAX; a quarter of RLIMIT_STACK is the Linux rule.
        self.assertIn('#define XNU_ARG_MAX (1024 * 1024)', self.source)
        self.assertNotIn('lim.rlim_cur / 4', self.source)

    def test_keys_chromium_and_network_code_read(self):
        self.assertEqual(table_entry(self.source, 'posix1version')[:2], ('KERN_POSIX1', 'CTLTYPE_INT'))
        self.assertIn('handle_posix1version) { return copyout_int(200112, old, oldlen); }', self.source)
        self.assertEqual(table_entry(self.source, 'memorystatus_vm_pressure_level')[1], 'CTLTYPE_INT')
        self.assertIn('handle_memorystatus_vm_pressure_level) { return copyout_int(1, old, oldlen); }',
                      self.source)
        self.assertIn('.oid = KERN_IPC, .type = CTLTYPE_NODE, .exttype = "", .name = "ipc", '
                      '.subctls = sysctls_kern_ipc }', self.source)
        self.assertEqual(table_entry(self.source, 'somaxconn')[0], 'KIPC_SOMAXCONN')
        self.assertEqual(table_entry(self.source, 'maxsockbuf')[0], 'KIPC_MAXSOCKBUF')
        self.assertIn('handle_ipc_somaxconn) { return copyout_int(128, old, oldlen); }', self.source)
        self.assertIn('handle_ipc_maxsockbuf) { return copyout_int(8 * 1024 * 1024, old, oldlen); }',
                      self.source)

    def test_nis_domain_name_is_the_macos_key_and_empty(self):
        self.assertEqual(table_entry(self.source, 'nisdomainname')[:2], ('KERN_DOMAINNAME', 'CTLTYPE_STRING'))
        self.assertNotIn('.name = "domainname"', self.source)
        self.assertIn('if (strcmp(lu.domainname, "(none)") == 0)\n\t\tcopyout_string("", (char*) old, oldlen);',
                      self.source)

    def test_osvariant_status_matches_macos_15_5(self):
        self.assertIn('0x70010000f388828aULL', self.source)
        self.assertNotIn('0x70000000f288828aULL', self.source)

    def test_limits_follow_xnu_memory_scaling_not_host_pid_max(self):
        self.assertNotIn('/proc/sys/kernel/pid_max', self.source)
        self.assertIn('darling_hw_memsize(&memory, &host_real);', self.source)
        for constant in ('#define XNU_X86_64_NPROC (20 + 32 * 32)', '#define XNU_OPEN_MAX 10240',
                         '#define XNU_CONFIG_TASK_MAX 1024', '#define XNU_CONFIG_THREAD_MAX 2560'):
            self.assertIn(constant, self.source)
        limits = XnuScaledLimits(16 * 1024 ** 3)
        # The values the comment documents for the emulated 16 GB MacBookPro16,1.
        self.assertEqual((limits.maxproc, limits.maxprocperuid, limits.maxfiles, limits.maxfilesperproc,
                          limits.num_tasks, limits.num_threads, limits.num_taskthreads),
                         (4176, 2784, 49152, 24576, 4096, 20480, 4096))
        self.assertIn('maxproc 4176, maxprocperuid 2784,\n * maxfiles 49152, maxfilesperproc 24576, '
                      'num_tasks 4096, num_threads 20480,\n * num_taskthreads 4096.', self.source)


class HwSysctlTests(unittest.TestCase):
    def setUp(self):
        self.source = added_file(MISC + 'sysctl_hw.c')

    def test_intel_keys(self):
        self.assertEqual(table_entry(self.source, 'byteorder')[0], 'HW_BYTEORDER')
        self.assertEqual(table_entry(self.source, 'cachelinesize')[1:3], ('CTLTYPE_QUAD', 'Q'))
        self.assertEqual(table_entry(self.source, 'cachelinesize_compat')[0], 'HW_CACHELINE')
        self.assertEqual(table_entry(self.source, 'cpufamily')[1], 'CTLTYPE_INT')
        self.assertIn('*((int*) old) = 1234;', self.source)
        self.assertIn('#define INTEL_CACHE_LINE_SIZE 64', self.source)
        self.assertIn('*((unsigned int*) old) = CPUFAMILY_INTEL_KABYLAKE;', self.source)

    def test_no_arm_only_targettype(self):
        self.assertNotIn('"targettype"', self.source)


class VmSysctlTests(unittest.TestCase):
    def setUp(self):
        self.source = added_file(MISC + 'sysctl_vm.c')

    def test_loadavg_and_swapusage(self):
        self.assertEqual(table_entry(self.source, 'loadavg')[0:3], ('VM_LOADAVG', 'CTLTYPE_STRUCT', 'S,loadavg'))
        self.assertEqual(table_entry(self.source, 'swapusage')[0:3],
                         ('VM_SWAPUSAGE', 'CTLTYPE_STRUCT', 'S,xsw_usage'))
        self.assertIn('#define XNU_FSCALE 2048', self.source)
        self.assertIn('"/proc/loadavg"', self.source)
        self.assertIn('PARSE("SwapTotal:", swap_total)', self.source)
        self.assertIn('PARSE("SwapFree:", swap_free)', self.source)
        self.assertIn('usage->xsu_pagesize = 4096;', self.source)
        self.assertIn('usage->xsu_encrypted = 1;', self.source)


class SysctlNodeTests(unittest.TestCase):
    def test_proc_native(self):
        source = added_file(MISC + 'sysctl_sysctl.c')
        self.assertEqual(table_entry(source, 'proc_native')[3], 'handle_proc_native')

    def test_next_enumerates_the_tree(self):
        source = added_file(MISC + 'sysctl_unspec.c')
        self.assertEqual(table_entry(source, 'next')[0], '_NEXT')
        self.assertIn('_NEXT = 2,', source)
        self.assertIn('next_walk(&sysctls_root, path, 0, &search);', source)
        self.assertIn('return -ENOENT;', source)


class CrashHandlerSysctlTests(unittest.TestCase):
    """kern.num_files, kern.tcsm_available, kern.tcsm_enable and
    machdep.virtual_address_size, which the Riot crash handler and CEF read; macOS 15.5
    reports 6130 (live), 0, 0 and 47 on the reference Mac."""

    def setUp(self):
        self.kern = added_file(MISC + 'sysctl_kern.c')
        self.machdep = added_file(MISC + 'sysctl_machdep.c')

    def test_table_entries(self):
        self.assertEqual(table_entry(self.kern, 'num_files'),
                         ('_KERN_NUM_FILES', 'CTLTYPE_INT', 'I', 'handle_num_files'))
        self.assertEqual(table_entry(self.kern, 'tcsm_available'),
                         ('_KERN_TCSM_AVAILABLE', 'CTLTYPE_INT', 'I', 'handle_tcsm_available'))
        self.assertEqual(table_entry(self.kern, 'tcsm_enable'),
                         ('_KERN_TCSM_ENABLE', 'CTLTYPE_INT', 'I', 'handle_tcsm_enable'))
        self.assertEqual(table_entry(self.machdep, 'virtual_address_size'),
                         ('_MACHDEP_VIRTUAL_ADDRESS_SIZE', 'CTLTYPE_INT', 'I', 'handle_virtual_address_size'))
        # The coordinator's keys stay next to them.
        for name in ('posix1version', 'memorystatus_vm_pressure_level'):
            table_entry(self.kern, name)

    def test_values(self):
        self.assertIn('static sysctl_handler(handle_tcsm_available) { return copyout_int(0, old, oldlen); }',
                      self.kern)
        self.assertIn('static sysctl_handler(handle_tcsm_enable) { return copyout_int(0, old, oldlen); }',
                      self.kern)
        self.assertIn('#define XNU_X86_64_VIRTUAL_ADDRESS_SIZE 47', self.machdep)
        self.assertIn('return copyout_int32(XNU_X86_64_VIRTUAL_ADDRESS_SIZE, old, oldlen);', self.machdep)
        self.assertIn('fd = sys_open_nocancel("/proc/sys/fs/file-nr", BSD_O_RDONLY, 0);', self.kern)
        self.assertIn('*((int*) old) = num_files_value(allocated, limits.maxfiles);', self.kern)

    @staticmethod
    def c_function(source, name):
        match = re.search(r'^(?:static )?[\w ]+?\**\s*\b' + name + r'\([^;]*?\)\n\{\n', source, re.M)
        if not match:
            raise AssertionError(name + ' not found')
        return source[match.start():source.index('\n}\n', match.start()) + 3]

    def test_num_files_reads_the_open_file_count(self):
        import shutil
        import subprocess
        import tempfile
        if not shutil.which('cc'):
            self.skipTest('needs a C compiler')
        functions = [self.c_function(self.kern, name) for name in ('parse_file_nr', 'num_files_value')]
        harness = r"""
#include <assert.h>
@FUNCTIONS@
int main(void)
{
	assert(parse_file_nr("6130\t0\t9223372036854775807\n") == 6130);
	assert(parse_file_nr("  42 0 100") == 42);
	assert(parse_file_nr("") == -1 && parse_file_nr("x 1") == -1);
	assert(num_files_value(6130, 49152) == 6130);
	/* XNU never counts more open files than kern.maxfiles allows. */
	assert(num_files_value(120000, 49152) == 49152);
	/* Unreadable: the reading process itself has files open. */
	assert(num_files_value(-1, 49152) == 1 && num_files_value(0, 49152) == 1);
	return 0;
}
""".replace('@FUNCTIONS@', '\n'.join(functions))
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 'harness.c'
            binary = Path(tmp) / 'harness'
            src.write_text(harness)
            subprocess.run(['cc', '-std=gnu11', '-w', '-o', str(binary), str(src)], check=True)
            subprocess.run([str(binary)], check=True, timeout=10)


def c_function(source, name):
    """The text of the C function name in source, from its signature to its closing brace."""
    match = re.search(r'^(?:static )?[\w ]+?\**\s*\b' + name + r'\([^;{]*?\)\s*\{\n', source, re.M)
    if not match:
        raise AssertionError(name + ' not found')
    return source[match.start():source.index('\n}\n', match.start()) + 3]


def run_harness(test, harness):
    """Compile harness with the host C compiler and run it; skip without one."""
    import shutil
    import subprocess
    import tempfile
    if not shutil.which('cc'):
        test.skipTest('needs a C compiler')
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / 'harness.c'
        binary = Path(tmp) / 'harness'
        src.write_text(harness)
        subprocess.run(['cc', '-std=gnu11', '-w', '-o', str(binary), str(src)], check=True)
        subprocess.run([str(binary)], check=True, timeout=10)


class ProcargsTests(unittest.TestCase):
    """KERN_PROCARGS2 / KERN_PROCARGS laid out as XNU's sysctl_procargsx() does.
    The layout and sizes were measured on the reference Mac (macOS 15.5): a
    child `/bin/sleep 5` gives a KERN_PROCARGS2 size of 28 for a NULL buffer,
    KERN_PROCARGS 1072, and 52 bytes from KERN_PROCARGS with that buffer."""

    def setUp(self):
        self.source = added_file(MISC + 'sysctl_proc.c') + '\n'
        start = self.source.index('#define PROCARGS_ARG_MAX')
        end = self.source.index('\n}\n', self.source.index('int _sysctl_procargs(')) + 3
        self.procargs = self.source[start:end]

    def test_handlers_pass_the_pid_and_the_argc_word(self):
        kern = added_file(MISC + 'sysctl_kern.c')
        self.assertEqual(table_entry(kern, 'procargs'), ('KERN_PROCARGS', 'CTLTYPE_STRUCT', '', 'handle_procargs'))
        self.assertEqual(table_entry(kern, 'procargs2'),
                         ('KERN_PROCARGS2', 'CTLTYPE_STRUCT', '', 'handle_procargs2'))
        self.assertIn('return _sysctl_procargs(name[2], (char*) old, oldlen, 1);', kern)
        self.assertIn('return _sysctl_procargs(name[2], (char*) old, oldlen, 0);', kern)
        self.assertIn('if (nlen < 3)\n\t\treturn -EINVAL;', kern)
        self.assertNotIn('handle_procargs32', kern)

    def test_layout_on_fixture_cmdlines(self):
        harness = r"""
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define BSD_O_RDONLY 0
#define __simple_sprintf sprintf
struct vchroot_unexpand_args { char path[4096]; };

/* One fake process: its /proc files, its uid and the executable path
 * darlingserver recorded (NULL: none). */
static const char* fx_cmdline; static unsigned long fx_cmdline_len;
static const char* fx_comm;
static const char* fx_env; static unsigned long fx_env_len;
static const char* fx_exec;
static int fx_exists = 1, fx_uid = 501, caller_uid = 501, opened_env;

static const char* file_data[16]; static unsigned long file_len[16], file_pos[16]; static int files;
static int sys_open(const char* path, int flags, int mode)
{
	const char* data; unsigned long len;
	if (!fx_exists) return -ENOENT;
	if (strstr(path, "/cmdline")) { data = fx_cmdline; len = fx_cmdline_len; }
	else if (strstr(path, "/comm")) { data = fx_comm; len = fx_comm ? strlen(fx_comm) : 0; }
	else if (strstr(path, "/environ")) { data = fx_env; len = fx_env_len; opened_env = 1; }
	else return -ENOENT;
	file_data[files] = data; file_len[files] = len; file_pos[files] = 0;
	return files++;
}
static long sys_read(int fd, char* buf, unsigned long n)
{
	unsigned long left = file_len[fd] - file_pos[fd];
	if (n > left) n = left;
	memcpy(buf, file_data[fd] + file_pos[fd], n);
	file_pos[fd] += n;
	return (long) n;
}
static void close_internal(int fd) { (void) fd; }
static int dserver_rpc_get_executable_path(int pid, char* path, unsigned long size, uint64_t* full)
{
	if (fx_exec == NULL) return -1;
	snprintf(path, size, "%s", fx_exec); *full = strlen(fx_exec);
	return 0;
}
static int vchroot_unexpand(struct vchroot_unexpand_args* args) { return 0; }
static void darling_process_uidgid(int pid, int* uid, int* gid) { *uid = fx_uid; *gid = 20; }
static int sys_getuid(void) { return caller_uid; }

@PROCARGS@

#define FX(lit) lit, sizeof(lit) - 1
static void process(const char* cmdline, unsigned long len, const char* env, unsigned long env_len, const char* exec)
{
	fx_cmdline = cmdline; fx_cmdline_len = len; fx_env = env; fx_env_len = env_len; fx_exec = exec;
	fx_comm = NULL; fx_exists = 1; fx_uid = 501; caller_uid = 501; files = 0; opened_env = 0;
}
static unsigned long need(int argc_yes)
{
	unsigned long len = 12345;
	assert(_sysctl_procargs(77, NULL, &len, argc_yes) == 0);
	return len;
}
static int argc_of(const char* buf) { int argc; memcpy(&argc, buf, sizeof(argc)); return argc; }
#define EXPECT(buf, size, lit) assert((size) == sizeof(lit) - 1 && memcmp(buf, lit, sizeof(lit) - 1) == 0)

int main(void)
{
	char buf[4096] __attribute__((aligned(8)));
	unsigned long len;

	/* notifyd: one argument, so argc 1 and no trailing empty argument; the
	 * caller's own process shows its environment, ended by an empty string. */
	process(FX("/usr/sbin/notifyd\0"), FX("A=1\0"), "/usr/sbin/notifyd");
	assert(need(1) == 52);
	len = sizeof(buf);
	assert(_sysctl_procargs(77, buf, &len, 1) == 0);
	assert(argc_of(buf) == 1);
	EXPECT(buf + 4, len - 4, "/usr/sbin/notifyd\0\0\0\0\0\0\0" "/usr/sbin/notifyd\0" "A=1\0" "\0");

	/* The Mac's numbers for /bin/sleep 5 of another uid: argv, no envp. */
	process(FX("sleep\0" "5\0"), FX("SECRET=1\0"), "/bin/sleep");
	fx_uid = 0;
	assert(need(1) == 28 && need(0) == 1072 && !opened_env);
	len = 28;
	assert(_sysctl_procargs(77, buf, &len, 1) == 0 && len == 28 && argc_of(buf) == 2);
	EXPECT(buf + 4, len - 4, "/bin/sleep\0\0\0\0\0\0" "sleep\0" "5\0");
	/* KERN_PROCARGS: the area, then 0, 0xBFFF0000, 0, the path and 0 */
	memset(buf, 0x55, sizeof(buf));
	len = 1072;
	assert(_sysctl_procargs(77, buf, &len, 0) == 0 && len == 52);
	assert(memcmp(buf, "/bin/sleep\0\0\0\0\0\0" "sleep\0" "5\0", 24) == 0);
	{
		unsigned int words[3];
		memcpy(words, buf + 24, sizeof(words));
		assert(words[0] == 0 && words[1] == 0xBFFF0000u && words[2] == 0);
	}
	assert(memcmp(buf + 36, "/bin/sleep\0" "\0\0\0\0", 15) == 0);
	/* without room for the path, KERN_PROCARGS is the area alone */
	len = 24;
	assert(_sysctl_procargs(77, buf, &len, 0) == 0 && len == 24);
	/* a buffer smaller than the area: argc, then zeros, as XNU keeps it */
	memset(buf, 0x55, sizeof(buf));
	len = 16;
	assert(_sysctl_procargs(77, buf, &len, 1) == 0 && len == 16 && argc_of(buf) == 2);
	for (int i = 4; i < 16; i++)
		assert(buf[i] == 0);
	/* no room for anything but argc, an empty buffer, more than ARG_MAX */
	len = 4;
	assert(_sysctl_procargs(77, buf, &len, 1) == -EINVAL);
	len = 0;
	assert(_sysctl_procargs(77, buf, &len, 0) == -EINVAL);
	len = 2 * 1024 * 1024;
	assert(_sysctl_procargs(77, buf, &len, 1) == -EINVAL);
	/* root sees another uid's environment */
	caller_uid = 0;
	len = sizeof(buf);
	assert(_sysctl_procargs(77, buf, &len, 1) == 0 && opened_env);
	EXPECT(buf + 4, len - 4, "/bin/sleep\0\0\0\0\0\0" "sleep\0" "5\0" "SECRET=1\0" "\0");

	/* several arguments, one of them empty: the empty one is an argument */
	process(FX("prog\0" "-a\0" "\0" "b\0"), "", 0, "/usr/bin/prog");
	len = sizeof(buf);
	assert(_sysctl_procargs(77, buf, &len, 1) == 0 && argc_of(buf) == 4);
	EXPECT(buf + 4, len - 4, "/usr/bin/prog\0\0\0" "prog\0" "-a\0" "\0" "b\0");

	/* mldr rewrote argv in place: the old area's length stays, NUL-padded.
	 * The trailing run of NULs is padding, not empty arguments. */
	process(FX("/usr/sbin/notifyd\0\0\0\0\0\0\0\0\0\0"), "", 0, "/usr/sbin/notifyd");
	len = sizeof(buf);
	assert(_sysctl_procargs(77, buf, &len, 1) == 0 && argc_of(buf) == 1);
	EXPECT(buf + 4, len - 4, "/usr/sbin/notifyd\0\0\0\0\0\0\0" "/usr/sbin/notifyd\0");

	/* a cmdline without its last NUL still ends with one; no recorded
	 * executable path: argv[0] stands in */
	process(FX("prog\0" "abc"), NULL, 0, NULL);
	len = sizeof(buf);
	assert(_sysctl_procargs(77, buf, &len, 1) == 0 && argc_of(buf) == 2);
	EXPECT(buf + 4, len - 4, "prog\0\0\0\0" "prog\0" "abc\0");

	/* a kernel thread: empty cmdline, its comm as argv[0] */
	process("", 0, NULL, 0, NULL);
	fx_comm = "kworker/0:1\n";
	len = sizeof(buf);
	assert(_sysctl_procargs(77, buf, &len, 1) == 0 && argc_of(buf) == 1);
	EXPECT(buf + 4, len - 4, "kworker/0:1\0\0\0\0\0" "kworker/0:1\0");

	/* a cmdline larger than the first read buffer fills it and keeps reading */
	{
		static char big[6001], out[8192];
		memset(big, 'x', 6000);
		process(big, sizeof(big), NULL, 0, "/x");
		assert(need(1) == 8 + 6001 + 4 + 3);
		len = sizeof(out);
		assert(_sysctl_procargs(77, out, &len, 1) == 0 && len == 4 + 8 + 6001 && argc_of(out) == 1);
		assert(out[4 + 8] == 'x' && out[4 + 8 + 5999] == 'x' && out[4 + 8 + 6000] == 0);
	}

	/* no such process */
	process(FX("x\0"), NULL, 0, NULL);
	fx_exists = 0;
	len = sizeof(buf);
	assert(_sysctl_procargs(77, buf, &len, 1) == -EINVAL);
	return 0;
}
""".replace('@PROCARGS@', self.procargs)
        run_harness(self, harness)


class SysctlCopyoutTests(unittest.TestCase):
    def setUp(self):
        self.header = added_file('darling/src/libsystem_kernel/emulation/include/xnu_syscall/bsd/impl/misc/sysctl.h')
        self.source = added_file('darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/misc/sysctl.c')

    def test_short_buffer_is_enomem_and_flags_are_reported(self):
        self.assertIn('return -ENOMEM; \\', self.header)
        self.assertIn('\tint flags;', self.header)
        unspec = added_file(MISC + 'sysctl_unspec.c')
        self.assertIn('*((int*)old) = current->type | (current->flags ? current->flags : CTLFLAG_RD);', unspec)

    def test_copyout_number_follows_sysctl_io_number(self):
        harness = r"""
#include <assert.h>
#include <errno.h>
#include <string.h>
@FUNCTION@
int main(void)
{
	long long q = 0; int i = 0; unsigned long len = 0;
	assert(sysctl_copyout_number(4096, 8, NULL, &len) == 0 && len == 8);
	assert(sysctl_copyout_number(4096, 4, NULL, &len) == 0 && len == 4);
	assert(sysctl_copyout_number(1, 8, &q, NULL) == -EFAULT);
	len = 8; assert(sysctl_copyout_number(1000000000LL, 8, &q, &len) == 0 && q == 1000000000LL && len == 8);
	/* a 4-byte buffer gets an 8-byte value as an int */
	len = 4; assert(sysctl_copyout_number(4096, 8, &i, &len) == 0 && i == 4096 && len == 4);
	len = 4; assert(sysctl_copyout_number(1LL << 40, 8, &i, &len) == -ERANGE);
	len = 6; assert(sysctl_copyout_number(1, 8, &q, &len) == -ENOMEM);
	len = 2; assert(sysctl_copyout_number(1, 4, &i, &len) == -ENOMEM);
	len = 8; i = 0; assert(sysctl_copyout_number(87381, 4, &q, &len) == 0 && len == 4 && (int) q == 87381);
	return 0;
}
""".replace('@FUNCTION@', c_function(self.source, 'sysctl_copyout_number'))
        run_harness(self, harness)


# `ipcs -T` on the reference Mac (macOS 15.5): the configuration ipcs reads
# with kern.sysv.ipcs.{msg,shm,sem}'s *_CONF commands.
MAC_IPCS_T = """msginfo:
	msgmax:  16384	(max characters in a message)
	msgmni:     40	(# of message queues)
	msgmnb:   2048	(max characters in a message queue)
	msgtql:     40	(max # of messages in system)
	msgssz:      8	(size of a message segment)
	msgseg:   2048	(# of message segments in system)

shminfo:
	shmmax: 4194304	(max shared memory segment size)
	shmmin:       1	(min shared memory segment size)
	shmmni:      32	(max number of shared memory identifiers)
	shmseg:       8	(max shared memory segments per process)
	shmall:    1024	(max amount of shared memory in pages)

seminfo:
	semmap:     30	(# of entries in semaphore map)
	semmni:     32	(# of semaphore identifiers)
	semmns:    320	(# of semaphores in system)
	semmnu:      0	(# of undo structures in system)
	semmsl:  87381	(max # of semaphores per id)
	semopm:      5	(max # of operations per semop call)
	semume:     10	(max # of undo entries per process)
	semusz:     32	(size in bytes of undo structure)
	semvmx:  32767	(semaphore maximum value)
	semaem:  16384	(adjust on exit max value)
"""


def ds_header():
    """conversion/sysv_ipc/ds.h without its emulation includes (the harness stubs them)."""
    text = added_file(EMULATION + 'include/conversion/sysv_ipc/ds.h')
    return re.sub(r'^#include <darling/emulation/[^>]+>\n', '', text, flags=re.M)


class SysvIpcsCommandTests(unittest.TestCase):
    """kern.sysv.ipcs.*, the command interface of ipcs(1), as XNU's IPCS_*_sysctl answer it."""

    def setUp(self):
        source = added_file(MISC + 'sysctl_kern.c')
        start = source.index('/* darling-lol: kern.sysv.ipcs.{shm,sem,msg}, as XNU')
        end = source.index('\n}\n', source.index('static sysctl_handler(handle_sysv_ipcs_msg)\n{')) + 3
        self.block = source[start:end]

    def test_commands_follow_xnu(self):
        values = re.findall(r'^\t(\w+):\s+(\d+)\t', MAC_IPCS_T, re.M)
        fields = {'msg': [], 'shm': [], 'sem': []}
        for name, value in values:
            fields[name[:3]].append('\tassert(%s.%s == %s);' % (name[:3], name, value))
        harness = r"""
#include <assert.h>
#include <errno.h>
#include <stdarg.h>
#include <string.h>
#define sysctl_handler(_hname) long _hname(const int* name, int nlen, void* old, unsigned long* oldlen, void* _new, unsigned long newlen)
#define CTLFLAG_RW 0
#define __NR_getuid 102
#define __NR_getgid 104
#define __NR_shmctl 31
#define __NR_semctl 66
#define __NR_msgctl 71
/* A fake Linux IPC namespace: one shared memory segment in slot FAKE_SHM_SLOT
 * (sequence 0), no semaphore sets or queues. */
static int fake_shm_slot = -1;
static long fake_syscall(long nr, ...);
#define LINUX_SYSCALL(...) fake_syscall(__VA_ARGS__, 0L, 0L, 0L, 0L)
static long sys_getuid(void) { return 501; }
static long sys_getgid(void) { return 20; }
@DS_H@
static long fake_syscall(long nr, ...)
{
	va_list ap;
	va_start(ap, nr);
	long a = va_arg(ap, long), b = va_arg(ap, long), c = va_arg(ap, long);
	va_end(ap);
	switch (nr)
	{
	case __NR_getuid: case __NR_getgid: return 1000;
	case __NR_shmctl:
		if (b == 14) /* SHM_INFO: highest used slot */
			return fake_shm_slot < 0 ? 0 : fake_shm_slot;
		if ((b == 15 || b == 13) && a == fake_shm_slot)
		{
			struct linux_shmid64_ds* l = (struct linux_shmid64_ds*) c;
			memset(l, 0, sizeof(*l));
			l->shm_perm.uid = 1000; l->shm_perm.mode = 0600; l->shm_segsz = 4096;
			return a;
		}
		return -22;
	case __NR_semctl: return c == 19 ? 0 : -22;
	case __NR_msgctl: return b == 12 ? 0 : -22;
	}
	return -38;
}
@BLOCK@
struct cmd { int magic, op, cursor, datalen; void* data; };
static long call(long (*h)(const int*, int, void*, unsigned long*, void*, unsigned long), struct cmd* c)
{
	struct cmd out = *c; unsigned long outlen = sizeof(out);
	return h(NULL, 0, &out, &outlen, c, sizeof(*c));
}
int main(void)
{
	struct darling_msginfo msg; struct darling_shminfo shm; struct darling_seminfo sem;
	struct cmd c = { 1, 0x100, 0, sizeof(msg), &msg };
	assert(call(handle_sysv_ipcs_msg, &c) == 0);
	c = (struct cmd) { 1, 0x1, 0, sizeof(shm), &shm };
	assert(call(handle_sysv_ipcs_shm, &c) == 0);
	c = (struct cmd) { 1, 0x10, 0, sizeof(sem), &sem };
	assert(call(handle_sysv_ipcs_sem, &c) == 0);
@ASSERTS@
	/* no identifiers: iteration ends at once */
	char ds[256];
	c = (struct cmd) { 1, 0x2, 0, 76, ds };
	assert(call(handle_sysv_ipcs_shm, &c) == -ENOENT);
	c = (struct cmd) { 1, 0x20, 31, 72, ds };
	assert(call(handle_sysv_ipcs_sem, &c) == -ENOENT);
	c = (struct cmd) { 1, 0x200, 0, 116, ds };
	assert(call(handle_sysv_ipcs_msg, &c) == -ENOENT);
	/* one segment in slot 2: found from cursor 0, copied out in the macOS
	 * layout with XNU's sequence, the cursor past it; then the end */
	fake_shm_slot = 2;
	struct bsd_shmid_ds seg;
	struct cmd it = { 1, 0x2, 0, sizeof(seg), &seg }, back = it;
	unsigned long backlen = sizeof(back);
	assert(handle_sysv_ipcs_shm(NULL, 0, &back, &backlen, &it, sizeof(it)) == 0);
	assert(backlen == sizeof(back) && back.cursor == 3 && back.data == &seg);
	assert(seg.shm_perm.mode == 04600 && seg.shm_perm._seq == 1 && seg.shm_perm.uid == 501 && seg.shm_segsz == 4096);
	assert(((seg.shm_perm._seq << 16) | (back.cursor - 1)) == 65538);
	it.cursor = 3;
	assert(call(handle_sysv_ipcs_shm, &it) == -ENOENT);
	/* XNU's errors: a cursor past the table, a wrong length, a bad magic or op */
	c = (struct cmd) { 1, 0x20, 32, 72, ds };
	assert(call(handle_sysv_ipcs_sem, &c) == -ERANGE);
	c = (struct cmd) { 1, 0x2, 0, 100, ds };
	assert(call(handle_sysv_ipcs_shm, &c) == -EINVAL);
	c = (struct cmd) { 1, 0x100, 0, 4, &msg };
	assert(call(handle_sysv_ipcs_msg, &c) == -ERANGE);
	c = (struct cmd) { 1, 0x100, 1, 4, &msg };
	assert(call(handle_sysv_ipcs_msg, &c) == -ENOMEM);
	c = (struct cmd) { 2, 0x100, 0, sizeof(msg), &msg };
	assert(call(handle_sysv_ipcs_msg, &c) == -EINVAL);
	c = (struct cmd) { 1, 0x1, 0, sizeof(shm), &shm };
	assert(call(handle_sysv_ipcs_msg, &c) == -EINVAL);
	/* `sysctl kern.sysv.ipcs.shm` reads without a command: EINVAL, nothing printed */
	unsigned long len = 64;
	assert(handle_sysv_ipcs_shm(NULL, 0, ds, &len, NULL, 0) == -EINVAL && len == 0);
	c = (struct cmd) { 1, 0x1, 0, sizeof(shm), &shm };
	assert(handle_sysv_ipcs_shm(NULL, 0, NULL, NULL, &c, 8) == -EINVAL);
	return 0;
}
""".replace('@BLOCK@', self.block).replace('@ASSERTS@', '\n'.join(sum(fields.values(), [])))
        harness = harness.replace('@DS_H@', ds_header())
        self.assertEqual(len(values), 21)
        run_harness(self, harness)

    def test_iteration_walks_linux_slots(self):
        self.assertIn("Iteration walks Linux's slots", self.block)
        self.assertIn('return -ENOENT;', self.block)
        self.assertIn('#include <darling/emulation/conversion/sysv_ipc/ds.h>', added_file(MISC + 'sysctl_kern.c'))


class IntelHwMibTests(unittest.TestCase):
    """hw.* as kern_mib.c registers it for x86_64 on macOS 15.5."""

    def setUp(self):
        source = added_file(MISC + 'sysctl_hw.c')
        # the hw table itself: hw.perflevel0 repeats some of its names
        self.source = source[source.index('const struct known_sysctl sysctls_hw[] = {'):]
        self.file = source

    def test_masked_compat_keys_keep_their_numbers(self):
        masked = {
            'pagesize_compat': 'HW_PAGESIZE', 'machine': 'HW_MACHINE', 'model': 'HW_MODEL',
            'cpufrequency_compat': '_HW_CPUFREQUENCY_COMPAT', 'busfrequency_compat': 'HW_BUS_FREQ',
            'tbfrequency_compat': 'HW_TB_FREQ', 'cachelinesize_compat': 'HW_CACHELINE',
            'l1icachesize_compat': 'HW_L1ICACHESIZE', 'l1dcachesize_compat': 'HW_L1DCACHESIZE',
            'l2cachesize_compat': 'HW_L2CACHESIZE', 'l3cachesize_compat': 'HW_L3CACHESIZE',
            'vectorunit': 'HW_VECTORUNIT',
        }
        self.assertIn('#define MASKED (CTLFLAG_RD | CTLFLAG_MASKED)', self.file)
        for name, oid in masked.items():
            self.assertEqual(table_entry(self.source, name)[0], oid, name)
            self.assertEqual(table_flags(self.source, name), 'MASKED', name)
        for name in ('memsize', 'pagesize', 'ncpu', 'cpufrequency', 'tbfrequency', 'l2cachesize'):
            self.assertIsNone(table_flags(self.source, name), name)

    def test_formats_and_widths(self):
        expected = {
            'activecpu': ('HW_AVAILCPU', 'CTLTYPE_INT', 'I'),
            'memsize': ('HW_MEMSIZE', 'CTLTYPE_QUAD', 'Q'),
            'memsize_usable': ('_HW_MEMSIZE_USABLE', 'CTLTYPE_QUAD', 'Q'),
            'pagesize': ('_HW_PAGESIZE64', 'CTLTYPE_QUAD', 'Q'),
            'pagesize32': ('_HW_PAGESIZE32', 'CTLTYPE_QUAD', 'Q'),
            'machine': ('HW_MACHINE', 'CTLTYPE_STRING', 'A'),
            'cpufrequency_min': ('_HW_CPUFREQUENCY_MIN', 'CTLTYPE_QUAD', 'Q'),
            'cpufrequency_max': ('_HW_CPUFREQUENCY_MAX', 'CTLTYPE_QUAD', 'Q'),
            'busfrequency': ('_HW_BUSFREQUENCY', 'CTLTYPE_QUAD', 'Q'),
            'busfrequency_max': ('_HW_BUSFREQUENCY_MAX', 'CTLTYPE_QUAD', 'Q'),
            'tbfrequency': ('_HW_TBFREQUENCY', 'CTLTYPE_QUAD', 'Q'),
            'l1icachesize': ('_HW_L1ICACHESIZE', 'CTLTYPE_QUAD', 'Q'),
            'l1dcachesize': ('_HW_L1DCACHESIZE', 'CTLTYPE_QUAD', 'Q'),
            'cpusubfamily': ('_HW_CPUSUBFAMILY', 'CTLTYPE_INT', 'I'),
            'nperflevels': ('_HW_NPERFLEVELS', 'CTLTYPE_INT', 'I'),
            'use_kernelmanagerd': ('_HW_USE_KERNELMANAGERD', 'CTLTYPE_INT', 'I'),
            'serialdebugmode': ('_HW_SERIALDEBUGMODE', 'CTLTYPE_INT', 'I'),
        }
        for name, want in expected.items():
            self.assertEqual(table_entry(self.source, name)[:3], want, name)
        self.assertNotIn('"availcpu"', self.file)
        self.assertEqual(table_entry(self.source, 'perflevel0')[1:], ('CTLTYPE_NODE', '', 'sysctls_hw_perflevel0'))
        self.assertEqual(table_entry(self.file, 'cpusperl3')[0], '1009')
        self.assertIn('copyout_string("Standard", (char*) old, oldlen);', self.file)
        self.assertIn('#define INTEL_MAC_BUS_FREQUENCY 100000000ULL', self.file)
        self.assertIn('#define INTEL_MAC_TB_FREQUENCY 1000000000ULL', self.file)
        self.assertIn('return sysctl_copyout_number(4096, sizeof(long long), old, oldlen);', self.file)
        self.assertIn('return (unsigned long long) darling_compat_cpu_identity()->l1d_kb << 10;', self.file)

    def test_cputhreadtype_only_with_smt(self):
        self.assertIn('if (hinfo->logical_cpu_max <= hinfo->physical_cpu_max)\n\t\treturn -ENOENT;', self.file)
        self.assertIn('*((int*) old) = CPU_THREADTYPE_INTEL_HTT;', self.file)

    def test_optional_keys_of_the_intel_part(self):
        bits = {
            'enfstrg': (1, 9), 'rtm': (1, 11), 'hle': (1, 4), 'adx': (1, 19), 'mpx': (1, 14), 'sgx': (1, 2),
            'avx512cd': (1, 28), 'avx512dq': (1, 17), 'avx512bw': (1, 30), 'avx512vl': (1, 31),
            'avx512ifma': (1, 21), 'avx512vbmi': (2, 1),
        }
        for name, (reg, bit) in bits.items():
            self.assertIn('optional_handler(%s, 7, %d, %d)' % (name, reg, bit), self.file)
            self.assertEqual(table_entry(self.file, name)[1:], ('CTLTYPE_INT', 'I', 'handle_optional_' + name))
        self.assertIn('darling_sysctl_cpuid(7, 0, regs);', self.file)
        self.assertNotIn('"arm64"', self.file)


class MachdepCpuTests(unittest.TestCase):
    def setUp(self):
        self.source = added_file(MISC + 'sysctl_machdep.c')

    def test_entries(self):
        expected = {
            'max_basic': ('CTLTYPE_INT', 'IU'), 'max_ext': ('CTLTYPE_INT', 'IU'),
            'vendor': ('CTLTYPE_STRING', 'A'), 'brand_string': ('CTLTYPE_STRING', 'A'),
            'features': ('CTLTYPE_STRING', 'A'), 'signature': ('CTLTYPE_INT', 'I'),
            'feature_bits': ('CTLTYPE_QUAD', 'IU'), 'extfeature_bits': ('CTLTYPE_QUAD', 'IU'),
            'leaf7_feature_bits': ('CTLTYPE_INT', 'IU'), 'leaf7_features': ('CTLTYPE_STRING', 'A'),
            'extfeatures': ('CTLTYPE_STRING', 'A'), 'cores_per_package': ('CTLTYPE_INT', 'I'),
            'logical_per_package': ('CTLTYPE_INT', 'I'), 'extended_state': ('CTLTYPE_INT', 'IU'),
            'frequency': ('CTLTYPE_QUAD', 'Q'),
        }
        for name, want in expected.items():
            self.assertEqual(table_entry(self.source, name)[1:3], want, name)
        for node in ('mwait', 'thermal', 'xsave', 'arch_perf', 'cache', 'address_bits', 'tsc_ccc', 'tsc'):
            self.assertEqual(table_entry(self.source, node)[1], 'CTLTYPE_NODE', node)

    def test_cpuid_keys_follow_the_compat_cpuid_transform(self):
        function = c_function(self.source, 'darling_sysctl_cpuid')
        self.assertIn('if (darling_compat_profile_enabled())\n\t\trclol_cpuid_trace_spoof(leaf, subleaf, &a, &b, &c, &d);',
                      function)
        self.assertIn('return copyout_u64(CPUID_QUAD(regs[2], regs[3]), old, oldlen);', self.source)
        self.assertIn('bits |= regs[3] & (1u << 8);', self.source)

    def test_leaf7_feature_names_of_the_compat_part(self):
        start = self.source.index('struct cpuid_name\n{')
        end = self.source.index('\n}\n', self.source.index('static int cpuid_names(')) + 3
        harness = r"""
#include <assert.h>
#include <string.h>
@NAMES@
int main(void)
{
	char buf[512];
	/* cpuid leaf 7 ECX:EBX and EDX of the compat i7-9750H: the words and the
	 * names of a real i7-9750H MacBook Pro (macOS 15.5 microcode: SRBDS_CTRL
	 * and RTM_ALWAYS_ABORT have no XNU name, ACAPMSR is not set) */
	cpuid_names(leaf7_feature_names, (0x40000000ULL << 32) | 0x029c67afULL, buf, 0, sizeof(buf));
	assert(strcmp(buf, "RDWRFSGS TSC_THREAD_OFFSET SGX BMI1 AVX2 SMEP BMI2 ERMS INVPCID "
	                   "FPU_CSDS MPX RDSEED ADX SMAP CLFSOPT IPT SGXLC") == 0);
	cpuid_names(leaf7_extfeature_names, 0x9c002e00ULL, buf, 0, sizeof(buf));
	assert(strcmp(buf, "MDCLEAR TSXFA IBRS STIBP L1DF SSBD") == 0);
	cpuid_names(extfeature_names, (1ULL << 11) | (1ULL << 20) | (1ULL << 26) | (1ULL << 27) | (1ULL << 29)
	            | (1ULL << 32) | (1ULL << 37) | (1ULL << 40) | (1ULL << 8), buf, 0, sizeof(buf));
	assert(strcmp(buf, "SYSCALL XD 1GBPAGE EM64T LAHF LZCNT PREFETCHW RDTSCP TSCI") == 0);
	cpuid_names(leaf7_feature_names, 0, buf, 0, sizeof(buf));
	assert(buf[0] == 0);
	/* never past the buffer */
	assert(cpuid_names(leaf7_feature_names, 0x029c67afULL, buf, 0, 8) == 7 && strlen(buf) == 7);
	return 0;
}
""".replace('@NAMES@', self.source[start:end])
        run_harness(self, harness)

    def test_tsc_frequency_is_the_shared_host_rate(self):
        # machdep.tsc.frequency and the compat leaf 0x15 ratio (tsc_ccc) both
        # come from darling_host_tsc_hz(), so they cannot disagree.
        start = self.source.index('sysctl_handler(handle_tsc_frequency)\n{')
        handler = self.source[start:(self.source + '\n').index('\n}\n', start)]
        self.assertIn('frequency = darling_host_tsc_hz();', handler)
        self.assertIn('return -ENOENT;', handler)
        self.assertNotIn('__asm__ volatile ("rdtsc"', self.source)
        trace = added_file(EMULATION + 'src/linux_premigration/signal/cpuid_trace.c')
        self.assertIn('rclol_tsc_leaf(darling_host_tsc_hz(), eax, ebx, ecx, edx);', trace)
        self.assertNotIn('*ebx = 216u;', trace)

    def test_host_tsc_rate_helpers_and_real_host(self):
        """The real cpu_identity.c, host-compiled with Linux syscalls: the helpers
        on fixtures, then darling_host_tsc_hz() on this machine."""
        import platform
        if platform.machine() not in ('x86_64', 'AMD64'):
            self.skipTest('needs an x86-64 host')
        header = added_file(EMULATION + 'include/common/cpu_identity.h')
        source = added_file(EMULATION + 'src/common/cpu_identity.c')
        source = source.replace('#include <darling/emulation/common/cpu_identity.h>', header)
        source = source.replace('#include <darling/emulation/linux_premigration/linux-syscalls/linux.h>',
                                '#include <sys/syscall.h>')
        harness = r"""
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <unistd.h>
long linux_syscall(long a1, long a2, long a3, long a4, long a5, long a6, int nr)
{
	long rv = syscall(nr, a1, a2, a3, a4, a5, a6);
	return rv == -1 ? -errno : rv;
}
@SOURCE@
/* Linux's clocks_calc_mult_shift(from = khz, to = NSEC_PER_MSEC, maxsec = 0),
 * the cyc2ns scale it publishes in the perf user page */
static void linux_cyc2ns(unsigned long long khz, uint32_t* mult, uint32_t* shift)
{
	uint32_t sft;
	unsigned long long tmp = 0;
	for (sft = 32; sft > 0; sft--) {
		tmp = ((unsigned long long) 1000000 << sft) + khz / 2;
		tmp /= khz;
		if ((tmp >> 32) == 0)
			break;
	}
	*mult = (uint32_t) tmp;
	*shift = sft;
}
int main(void)
{
	static const unsigned long long rates[] = { 1000000, 2592000, 3187200, 3792882, 4999999, 5800000 };
	for (unsigned i = 0; i < sizeof(rates) / sizeof(rates[0]); ++i) {
		uint32_t mult, shift;
		linux_cyc2ns(rates[i], &mult, &shift);
		assert(darling_tsc_khz_from_scale(mult, shift) == rates[i]);
	}
	assert(darling_tsc_khz_from_scale(0, 32) == 0 && darling_tsc_khz_from_scale(1, 44) == 0);

	assert(darling_tsc_hz_from_sample(25920000ULL, 10000000LL) == 2592000000ULL);
	assert(darling_tsc_hz_from_sample(25920004ULL, 10000000LL) == 2592000000ULL);
	assert(darling_tsc_hz_from_sample(25920006ULL, 10000000LL) == 2592001000ULL);
	assert(darling_tsc_hz_from_sample(1, 0) == 0 && darling_tsc_hz_from_sample(1, -5) == 0);

	/* GenuineIntel, leaf 0x15 with a 38.4 MHz crystal (Alder Lake: 166/2) */
	uint32_t intel[4] = { 0x20, 0x756e6547u, 0x6c65746eu, 0x49656e69u };
	uint32_t alder[4] = { 2, 166, 38400000, 0 };
	assert(darling_tsc_hz_from_leaf15(intel, alder) == 3187200000ULL);
	uint32_t coffee[4] = { 2, 216, 0, 0 }; /* crystal not enumerated: Linux recalibrates */
	assert(darling_tsc_hz_from_leaf15(intel, coffee) == 0);
	uint32_t amd[4] = { 0x10, 0x68747541u, 0x444d4163u, 0x69746e65u };
	assert(darling_tsc_hz_from_leaf15(amd, alder) == 0);
	uint32_t old_intel[4] = { 0x14, 0x756e6547u, 0x6c65746eu, 0x49656e69u };
	assert(darling_tsc_hz_from_leaf15(old_intel, alder) == 0);

	unsigned long long hz = darling_host_tsc_hz();
	assert(hz >= 100000000ULL && hz <= 10000000000ULL && hz % 1000 == 0);
	assert(darling_host_tsc_hz() == hz);
	/* every source agrees with the measurement within 100 ppm */
	unsigned long long measured = darling_tsc_hz_measured();
	unsigned long long diff = measured > hz ? measured - hz : hz - measured;
	assert(measured != 0 && diff * 10000ULL < hz);
	unsigned long long perf = darling_tsc_khz_from_perf() * 1000ULL;
	if (perf) {
		diff = perf > measured ? perf - measured : measured - perf;
		assert(diff * 10000ULL < perf);
	}
	unsigned long long cpuid = darling_tsc_hz_from_host_cpuid();
	if (cpuid)
		assert(cpuid == hz);
	return 0;
}
""".replace('@SOURCE@', source)
        run_harness(self, harness)


class KernHostnameTests(unittest.TestCase):
    """kern.hostname (gethostname(), uname -n, hostname) is LocalHostName + ".local",
    as configd sets it on a Mac where no HostName is set: on the reference Mac
    (macOS 15.5) hostname, uname -n and kern.hostname all equal
    `scutil --get LocalHostName` + ".local", HostName is not set, and a
    non-root `hostname NAME` fails with EPERM. Never the Linux host's name."""

    HELPERS = ('hostname_tag_is', 'hostname_element_text', 'darling_plist_local_host_name',
               'configured_hostname', 'session_hostname', 'set_session_hostname')

    def setUp(self):
        self.source = added_file(MISC + 'sysctl_kern.c')
        start = self.source.index('sysctl_handler(handle_hostname)\n{')
        self.handler = self.source[start:self.source.index('\n}\n', start) + 3]

    def test_never_the_linux_host_name(self):
        for linux in ('need_uname', 'nodename', '__NR_sethostname', '__NR_uname'):
            self.assertNotIn(linux, self.handler)
            for name in self.HELPERS:
                self.assertNotIn(linux, c_function(self.source, name))
        self.assertEqual(table_flags(self.source, 'hostname'), 'CTLFLAG_RW')
        self.assertIn('#define HOSTNAME_PREFERENCES "/Library/Preferences/SystemConfiguration/preferences.plist"',
                      self.source)
        self.assertIn('#define HOSTNAME_DEFAULT "localhost"', self.source)

    def harness(self, body):
        prelude = r"""
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>
#define sysctl_handler(_hname) long _hname(const int* name, int nlen, void* old, unsigned long* oldlen, void* _new, unsigned long newlen)
#define LINUX_SYSCALL(nr, ...) syscall(nr, __VA_ARGS__)
#define BSD_O_RDONLY 0
#define BSD_O_WRONLY 1
#define BSD_O_CREAT 0x200
#define BSD_O_TRUNC 0x400
#define BSD_O_CLOEXEC 0x1000000
/* The guest file system is a temporary directory; errors are negative errno. */
static char g_root[256];
static int g_euid;
static void guest_path(const char* path, char* out) { snprintf(out, 512, "%s%s", g_root, path); }
static long sys_open_nocancel(const char* path, int flags, unsigned int mode)
{
	char full[512];
	int linux_flags = ((flags & 3) == BSD_O_WRONLY ? O_WRONLY : O_RDONLY)
		| (flags & BSD_O_CREAT ? O_CREAT : 0) | (flags & BSD_O_TRUNC ? O_TRUNC : 0)
		| (flags & BSD_O_CLOEXEC ? O_CLOEXEC : 0);
	guest_path(path, full);
	int fd = open(full, linux_flags, mode);
	return fd < 0 ? -errno : fd;
}
static long sys_read_nocancel(int fd, void* mem, int len) { long r = read(fd, mem, len); return r < 0 ? -errno : r; }
static long sys_write_nocancel(int fd, const void* mem, int len) { long r = write(fd, mem, len); return r < 0 ? -errno : r; }
static long close_internal(int fd) { return close(fd); }
static long sys_rename(const char* a, const char* b)
{
	char fa[512], fb[512];
	guest_path(a, fa); guest_path(b, fb);
	return rename(fa, fb) < 0 ? -errno : 0;
}
static long sys_geteuid(void) { return g_euid; }
/* BSD strlcpy, which older glibc lacks */
static unsigned long harness_strlcpy(char* dst, const char* src, unsigned long size)
{
	unsigned long length = strlen(src);
	if (size) {
		unsigned long n = length < size - 1 ? length : size - 1;
		memcpy(dst, src, n);
		dst[n] = '\0';
	}
	return length;
}
#define strlcpy harness_strlcpy
@COPYOUT@
@DEFINES@
@HELPERS@
@HANDLER@
static void write_guest(const char* path, const char* text)
{
	char full[512];
	guest_path(path, full);
	FILE* f = fopen(full, "w");
	assert(f);
	fputs(text, f);
	fclose(f);
}
static void read_name(char* buf, unsigned long size, unsigned long* length)
{
	*length = size;
	assert(handle_hostname(NULL, 0, buf, length, NULL, 0) == 0);
}
"""
        sysctl = added_file('darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/misc/sysctl.c')
        start = self.source.index('#define HOSTNAME_MAX 256')
        defines = self.source[start:self.source.index('\n\n', start)]
        helpers = '\n'.join(c_function(self.source, name) for name in self.HELPERS)
        return (prelude.replace('@COPYOUT@', c_function(sysctl, 'copyout_string'))
                .replace('@DEFINES@', defines).replace('@HELPERS@', helpers)
                .replace('@HANDLER@', self.handler) + body)

    def test_local_host_name_from_systemconfiguration_preferences(self):
        body = r"""
static const char* PLIST_HEAD =
	"<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
	"<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
	"<plist version=\"1.0\">\n<dict>\n";
static int parse(const char* body, char* out)
{
	char xml[8192];
	snprintf(xml, sizeof(xml), "%s%s</dict>\n</plist>\n", PLIST_HEAD, body);
	return darling_plist_local_host_name(xml, strlen(xml), out, 64);
}
int main(void)
{
	char out[64];
	/* configd's layout, with the decoys a real file has before it */
	const char* real =
		"\t<key>CurrentSet</key>\n\t<string>/Sets/0</string>\n"
		"\t<key>NetworkServices</key>\n\t<dict>\n\t\t<key>0</key>\n\t\t<dict>\n"
		"\t\t\t<key>LocalHostName</key>\n\t\t\t<string>Decoy-1</string>\n"
		"\t\t\t<key>Proxies</key>\n\t\t\t<dict>\n\t\t\t\t<key>ExceptionsList</key>\n"
		"\t\t\t\t<array>\n\t\t\t\t\t<string>*.local</string>\n\t\t\t\t\t<dict/>\n\t\t\t\t</array>\n"
		"\t\t\t\t<key>FTPPassive</key>\n\t\t\t\t<integer>1</integer>\n\t\t\t</dict>\n\t\t</dict>\n\t</dict>\n"
		"\t<!-- <key>LocalHostName</key><string>Decoy-2</string> -->\n"
		"\t<key>System</key>\n\t<dict>\n"
		"\t\t<key>Network</key>\n\t\t<dict>\n"
		"\t\t\t<key>Interface</key>\n\t\t\t<dict/>\n"
		"\t\t\t<key>HostNames</key>\n\t\t\t<dict>\n"
		"\t\t\t\t<key>LocalHostName</key>\n\t\t\t\t<string>MacBook-Pro</string>\n"
		"\t\t\t</dict>\n\t\t</dict>\n"
		"\t\t<key>System</key>\n\t\t<dict>\n"
		"\t\t\t<key>ComputerName</key>\n\t\t\t<string>MacBook Pro</string>\n"
		"\t\t\t<key>ComputerNameEncoding</key>\n\t\t\t<integer>0</integer>\n"
		"\t\t</dict>\n\t</dict>\n";
	assert(parse(real, out) && strcmp(out, "MacBook-Pro") == 0);

	/* only System > Network > HostNames counts */
	assert(!parse("<key>System</key><dict><key>System</key><dict>"
		"<key>LocalHostName</key><string>Decoy</string></dict></dict>", out));
	assert(!parse("<key>Network</key><dict><key>HostNames</key><dict>"
		"<key>LocalHostName</key><string>Decoy</string></dict></dict>", out));
	assert(!parse("<key>System</key><dict><key>Network</key><dict><key>HostNames</key><dict/>"
		"<key>LocalHostName</key><string>Decoy</string></dict></dict>", out));
	/* not a DNS label: empty, spaces, entities, over 63 characters */
	const char* bad[] = { "<string></string>", "<string/>", "<string>My Mac</string>",
		"<string>a&amp;b</string>", "<string>a.b</string>",
		"<string>a123456789012345678901234567890123456789012345678901234567890123</string>",
		"<integer>5</integer>" };
	for (unsigned i = 0; i < sizeof(bad) / sizeof(bad[0]); ++i) {
		char body[512];
		snprintf(body, sizeof(body), "<key>System</key><dict><key>Network</key><dict><key>HostNames</key>"
			"<dict><key>LocalHostName</key>%s</dict></dict></dict>", bad[i]);
		assert(!parse(body, out));
	}
	/* a 63-character label is fine */
	assert(parse("<key>System</key><dict><key>Network</key><dict><key>HostNames</key><dict>"
		"<key>LocalHostName</key><string>a12345678901234567890123456789012345678901234567890123456789012</string>"
		"</dict></dict></dict>", out) && strlen(out) == 63);
	/* binary or truncated plists give nothing */
	assert(!darling_plist_local_host_name("bplist00\xd1\x01\x02", 11, out, 64));
	assert(!darling_plist_local_host_name("<plist><dict><key>Sys", 21, out, 64));
	return 0;
}
"""
        run_harness(self, self.harness(body))

    def test_reads_writes_and_permissions(self):
        body = r"""
static void scenario(int (*run)(void))
{
	pid_t child = fork();
	assert(child >= 0);
	if (child == 0)
		_exit(run());
	int status;
	assert(waitpid(child, &status, 0) == child && WIFEXITED(status) && WEXITSTATUS(status) == 0);
}
static int no_preferences(void)
{
	char buf[256];
	unsigned long length = 0;
	/* configd's last resort, never the Linux host name */
	assert(handle_hostname(NULL, 0, NULL, &length, NULL, 0) == 0 && length == sizeof("localhost"));
	read_name(buf, sizeof(buf), &length);
	assert(strcmp(buf, "localhost") == 0 && length == sizeof("localhost"));
	return 0;
}
static int with_preferences(void)
{
	char buf[256];
	unsigned long length;
	write_guest("/Library/Preferences/SystemConfiguration/preferences.plist",
		"<?xml version=\"1.0\"?><plist version=\"1.0\"><dict><key>System</key><dict>"
		"<key>Network</key><dict><key>HostNames</key><dict><key>LocalHostName</key>"
		"<string>MacBook-Pro</string></dict></dict></dict></dict></plist>");
	read_name(buf, sizeof(buf), &length);
	assert(strcmp(buf, "MacBook-Pro.local") == 0 && length == sizeof("MacBook-Pro.local"));
	/* gethostname() into a short buffer truncates, as sysctl_io_string() does */
	length = 5;
	assert(handle_hostname(NULL, 0, buf, &length, NULL, 0) == 0 && strcmp(buf, "MacB") == 0 && length == 5);
	/* resolved once per process */
	write_guest("/Library/Preferences/SystemConfiguration/preferences.plist", "<plist/>");
	read_name(buf, sizeof(buf), &length);
	assert(strcmp(buf, "MacBook-Pro.local") == 0);

	/* a user cannot set it: EPERM before anything is copied out */
	g_euid = 501;
	memset(buf, 'x', sizeof(buf));
	length = sizeof(buf);
	assert(handle_hostname(NULL, 0, buf, &length, "other", 5) == -EPERM);
	assert(buf[0] == 'x' && length == sizeof(buf));
	assert(handle_hostname(NULL, 0, NULL, NULL, "other", 5) == -EPERM);
	char full[512];
	guest_path("/private/var/run/darling.kern.hostname", full);
	assert(access(full, F_OK) != 0);

	/* root can, up to MAXHOSTNAMELEN - 1 bytes, for the session */
	g_euid = 0;
	char long_name[257];
	memset(long_name, 'a', sizeof(long_name));
	assert(handle_hostname(NULL, 0, NULL, NULL, long_name, 256) == -EINVAL);
	assert(access(full, F_OK) != 0);
	length = sizeof(buf);
	assert(handle_hostname(NULL, 0, buf, &length, "guest-mac", 9) == 0);
	assert(strcmp(buf, "MacBook-Pro.local") == 0); /* the old value comes back */
	g_euid = 501;
	read_name(buf, sizeof(buf), &length);
	assert(strcmp(buf, "guest-mac") == 0 && length == sizeof("guest-mac"));
	g_euid = 0;
	assert(handle_hostname(NULL, 0, NULL, NULL, long_name, 255) == 0);
	read_name(buf, sizeof(buf), &length);
	assert(strlen(buf) == 255 && length == 256);
	return 0;
}
static int session_name_seen_by_another_process(void)
{
	char buf[256];
	unsigned long length;
	read_name(buf, sizeof(buf), &length);
	assert(strlen(buf) == 255 && buf[0] == 'a');
	return 0;
}
int main(void)
{
	char root[] = "/tmp/hostname-guest-XXXXXX";
	assert(mkdtemp(root));
	snprintf(g_root, sizeof(g_root), "%s", root);
	char cmd[512];
	snprintf(cmd, sizeof(cmd), "mkdir -p %s/Library/Preferences/SystemConfiguration %s/private/var/run", root, root);
	assert(system(cmd) == 0);
	scenario(no_preferences);
	scenario(with_preferences);
	scenario(session_name_seen_by_another_process);
	snprintf(cmd, sizeof(cmd), "rm -rf %s", root);
	assert(system(cmd) == 0);
	return 0;
}
"""
        run_harness(self, self.harness(body))


class KernConstantTests(unittest.TestCase):
    """kern.* keys an Intel Mac on macOS 15.5 reports with fixed values."""

    def setUp(self):
        self.source = added_file(MISC + 'sysctl_kern.c')

    def test_constants(self):
        constants = {
            'handle_hostid': 0, 'handle_job_control': 1, 'handle_saved_ids': 1, 'handle_aiomax': 90,
            'handle_aioprocmax': 16, 'handle_aiothreads': 4, 'handle_coredump': 1, 'handle_sugid_coredump': 0,
            'handle_tfp_policy': 2, 'handle_tty_ptmx_max': 511, 'handle_wq_max_threads': 512,
            'handle_wq_max_constrained_threads': 64, 'handle_slide': 1, 'handle_stack_size': 16384,
            'handle_affinity_sets_enabled': 1, 'handle_ds_supgroups_supported': 1, 'handle_hv_disable': 0,
        }
        for handler, value in constants.items():
            self.assertIn('const_int_handler(%s, %d)\n' % (handler, value), self.source)
        self.assertIn('copyout_string("clutch", (char*) old, oldlen);', self.source)
        self.assertNotIn('copyout_string("edge"', self.source)
        self.assertIn('copyout_string("/cores/core.%P", (char*) old, oldlen);', self.source)
        self.assertIn('info->hz = 100;', self.source)
        self.assertEqual(table_entry(self.source, 'clockrate')[:3], ('KERN_CLOCKRATE', 'CTLTYPE_STRUCT', 'S,clockinfo'))
        self.assertEqual(table_entry(self.source, 'procname')[:3], ('KERN_PROCNAME', 'CTLTYPE_STRING', 'A'))
        self.assertEqual(table_entry(self.source, 'max')[2], 'L')
        self.assertIn('sysctl_handle_size(sizeof(long));\n\t*((long*) old) = 10000;', self.source)
        self.assertEqual(table_flags(self.source, 'hostname'), 'CTLFLAG_RW')
        self.assertEqual(table_entry(self.source, 'maxsockbuf')[2], 'IU')

    def test_sysv_ipc_limits(self):
        quads = {'shmmax': 4194304, 'shmmin': 1, 'shmmni': 32, 'shmseg': 8, 'shmall': 1024}
        ints = {'semmni': 87381, 'semmns': 87381, 'semmnu': 87381, 'semmsl': 87381, 'semume': 10}
        for name, value in quads.items():
            self.assertEqual(table_entry(self.source, name)[1:3], ('CTLTYPE_QUAD', 'Q'), name)
            self.assertIn('sysv_quad_handler(handle_sysv_%s, %d)\n' % (name, value), self.source)
        for name, value in ints.items():
            self.assertEqual(table_entry(self.source, name)[1:3], ('CTLTYPE_INT', 'I'), name)
            self.assertIn('sysv_int_handler(handle_sysv_%s, %d)\n' % (name, value), self.source)
        self.assertIn('_KSYSV_SHMMAX = 101,', self.source)
        self.assertNotIn('_KERN_SEMMNS', self.source)

    def test_sysv_ipcs_command_keys(self):
        # kern.sysv.ipcs.{shm,sem,msg}: 1.42.100.{100,101,102} on the reference Mac
        self.assertIn('_KSYSV_IPCS = 100,', self.source)
        self.assertEqual(table_entry(self.source, 'ipcs'), ('_KSYSV_IPCS', 'CTLTYPE_NODE', 'N', 'sysctls_kern_sysv_ipcs'))
        self.assertIn('_KSYSV_IPCS_SHM = 100,\n\t_KSYSV_IPCS_SEM,\n\t_KSYSV_IPCS_MSG,', self.source)
        for name in ('shm', 'sem', 'msg'):
            self.assertEqual(table_entry(self.source, name)[1:],
                             ('CTLTYPE_STRUCT', 'S,IPCS_%s_command' % name, 'handle_sysv_ipcs_' + name))
            self.assertEqual(table_flags(self.source, name), 'CTLFLAG_RW')

    def test_maxvnodes_and_memorystatus_level(self):
        functions = [c_function(self.source, name)
                     for name in ('maxvnodes_value', 'memorystatus_level_value', 'meminfo_field')]
        harness = r"""
#include <assert.h>
#include <string.h>
#define XNU_CONFIG_VNODES 263168
@FUNCTIONS@
int main(void)
{
	/* desiredvnodes for the emulated 16 GB MacBookPro16,1, and less memory */
	assert(maxvnodes_value(16ULL << 30) == 263168);
	assert(maxvnodes_value(8ULL << 30) == 132096);
	assert(maxvnodes_value(64ULL << 30) == 263168);
	assert(memorystatus_level_value(0, 0) == 100);
	assert(memorystatus_level_value(16000000, 8000000) == 50);
	assert(memorystatus_level_value(16000000, 20000000) == 100);
	const char* meminfo = "MemTotal:       32768000 kB\nMemFree:         1000 kB\nMemAvailable:   16384000 kB\n";
	assert(meminfo_field(meminfo, "MemTotal:") == 32768000ULL);
	assert(meminfo_field(meminfo, "MemAvailable:") == 16384000ULL);
	assert(meminfo_field(meminfo, "SwapTotal:") == 0);
	return 0;
}
""".replace('@FUNCTIONS@', '\n'.join(functions))
        run_harness(self, harness)


class VmKeyTests(unittest.TestCase):
    def setUp(self):
        self.source = added_file(MISC + 'sysctl_vm.c')

    def test_entries_and_values(self):
        expected = {
            'pagesize': ('CTLTYPE_INT', 'I'), 'memory_pressure': ('CTLTYPE_INT', 'I'),
            'page_free_count': ('CTLTYPE_INT', 'IU'), 'pages': ('CTLTYPE_INT', 'IU'),
            'swap_enabled': ('CTLTYPE_INT', 'I'), 'page_free_wanted': ('CTLTYPE_INT', 'I'),
            'compressor_mode': ('CTLTYPE_INT', 'I'),
        }
        for name, want in expected.items():
            self.assertEqual(table_entry(self.source, name)[1:3], want, name)
        self.assertIn('static sysctl_handler(handle_compressor_mode) { return copyout_u32(4, old, oldlen); }',
                      self.source)
        self.assertIn('return memory / XNU_X86_64_PAGE_SIZE;', self.source)

    def test_free_pages_never_exceed_the_reported_pages(self):
        harness = r"""
#include <assert.h>
#include <stdint.h>
#define XNU_X86_64_PAGE_SIZE 4096
@FUNCTION@
int main(void)
{
	assert(free_pages_value(4096, 4194304) == 1024);
	assert(free_pages_value(64ULL << 20, 4194304) == 4194304);
	assert(free_pages_value(0, 4194304) == 0);
	return 0;
}
""".replace('@FUNCTION@', c_function(self.source, 'free_pages_value'))
        run_harness(self, harness)


NSEC_PER_USEC = 1000
NSEC_PER_MSEC = 1000 * 1000


def sysctl_handler_body(source, name):
    """The text of `static sysctl_handler(name)` in source, to its closing brace."""
    start = source.find('sysctl_handler(' + name + ')\n{\n')
    if start == -1:
        raise AssertionError(name + ' not found')
    return source[start:source.index('\n}\n', start) + 3]


def tunable_handlers(source):
    """{handler: (value, size)} from the tunable_handler(...) lines of source."""
    found = {}
    for handler, expr, size in re.findall(r'^tunable_handler\((\w+), ([^,]+), (NUMBER_INT|NUMBER_QUAD)\)$',
                                          source, re.M):
        expr = expr.replace('NSEC_PER_USEC', str(NSEC_PER_USEC)).replace('NSEC_PER_MSEC', str(NSEC_PER_MSEC))
        expr = expr.replace('XNU_MONOTONICCLOCK_RATE_USECS', '30')
        if not re.fullmatch(r'[-0-9 *]+', expr):
            raise AssertionError('unexpected value expression for ' + handler + ': ' + expr)
        found[handler] = (eval(expr), 4 if size == 'NUMBER_INT' else 8)  # digits, spaces, * and - only
    return found


class KernTimerSysctlTests(unittest.TestCase):
    """kern.timer.*, kern.timer_coalesce_* and the Intel-only timer keys, with
    the x86_64 boot defaults of xnu-11417.121.6 (macOS 15.5):
    tcoal_prio_params_init (osfmk/i386/i386_timer.c), TIMER_LONGTERM_* and the
    timer_scan_*_us tunables (osfmk/kern/timer_call.c), the deadline tracking
    bins (osfmk/kern/sched_prim.c), interrupt_timer_coalescing_enabled
    (osfmk/i386/trap.c) and idle_entry_timer_processing_hdeadline_threshold
    (osfmk/i386/pmCPU.c). On Intel an abstime unit is a nanosecond."""

    # name: (handler, CTLTYPE, exttype, writable, value)
    TIMER = {
        'coalescing_enabled': ('handle_timer_coalescing_enabled', 'CTLTYPE_INT', 'I', True, 1),
        'deadline_tracking_bin_1': ('handle_timer_deadline_tracking_bin_1', 'CTLTYPE_QUAD', 'Q', True, 2000000),
        'deadline_tracking_bin_2': ('handle_timer_deadline_tracking_bin_2', 'CTLTYPE_QUAD', 'Q', True, 5000000),
        'scan_limit': ('handle_timer_scan_limit', 'CTLTYPE_QUAD', 'Q', True, 400000),
        'scan_interval': ('handle_timer_scan_interval', 'CTLTYPE_QUAD', 'Q', True, 40000),
        'scan_pauses': ('handle_timer_scan_pauses', 'CTLTYPE_QUAD', 'Q', False, 0),
        'scan_postpones': ('handle_timer_scan_postpones', 'CTLTYPE_QUAD', 'Q', False, 0),
    }
    LONGTERM = {
        # threshold is in milliseconds; 1 s on x86_64, disabled (0) on arm64
        'threshold': ('handle_timer_longterm_threshold', 'CTLTYPE_QUAD', 'Q', True, 1000),
        'scan_limit': ('handle_timer_longterm_scan_limit', 'CTLTYPE_QUAD', 'Q', True, 100000),
        'scan_interval': ('handle_timer_longterm_scan_interval', 'CTLTYPE_QUAD', 'Q', True, 100000),
        'qlen': ('handle_timer_longterm_qlen', 'CTLTYPE_QUAD', 'Q', False, 0),
        'scan_pauses': ('handle_timer_longterm_scan_pauses', 'CTLTYPE_QUAD', 'Q', False, 0),
    }
    KERN = {
        'timer_resort_threshold_ns': ('CTLTYPE_QUAD', 'Q', 50000000),
        'timer_coalesce_bg_scale': ('CTLTYPE_INT', 'I', -5),
        'timer_coalesce_bg_ns_max': ('CTLTYPE_QUAD', 'Q', 100000000),
        'timer_coalesce_kt_scale': ('CTLTYPE_INT', 'I', 3),
        'timer_coalesce_kt_ns_max': ('CTLTYPE_QUAD', 'Q', 1000000),
        'timer_coalesce_fp_scale': ('CTLTYPE_INT', 'I', 3),
        'timer_coalesce_fp_ns_max': ('CTLTYPE_QUAD', 'Q', 1000000),
        'timer_coalesce_ts_scale': ('CTLTYPE_INT', 'I', 3),
        'timer_coalesce_ts_ns_max': ('CTLTYPE_QUAD', 'Q', 1000000),
        'timer_coalesce_tier0_scale': ('CTLTYPE_INT', 'I', 3),
        'timer_coalesce_tier0_ns_max': ('CTLTYPE_QUAD', 'Q', 1000000),
        'timer_coalesce_tier1_scale': ('CTLTYPE_INT', 'I', 2),
        'timer_coalesce_tier1_ns_max': ('CTLTYPE_QUAD', 'Q', 5000000),
        'timer_coalesce_tier2_scale': ('CTLTYPE_INT', 'I', 1),
        'timer_coalesce_tier2_ns_max': ('CTLTYPE_QUAD', 'Q', 20000000),
        'timer_coalesce_tier3_scale': ('CTLTYPE_INT', 'I', -2),
        'timer_coalesce_tier3_ns_max': ('CTLTYPE_QUAD', 'Q', 75000000),
        'timer_coalesce_tier4_scale': ('CTLTYPE_INT', 'I', -15),
        'timer_coalesce_tier4_ns_max': ('CTLTYPE_QUAD', 'Q', 10000000000),
        'timer_coalesce_tier5_scale': ('CTLTYPE_INT', 'I', -15),
        'timer_coalesce_tier5_ns_max': ('CTLTYPE_QUAD', 'Q', 10000000000),
        'interrupt_timer_coalescing_enabled': ('CTLTYPE_INT', 'I', 1),
        'timer_coalesce_idle_entry_hard_deadline_max': ('CTLTYPE_INT', 'I', 5000000),
    }

    def setUp(self):
        self.source = added_file(MISC + 'sysctl_kern.c')
        self.values = tunable_handlers(self.source)

    def table(self, name):
        match = re.search(r'known_sysctl ' + name + r'\[\] = \{\n(.*?)\n\};', self.source, re.S)
        self.assertIsNotNone(match, name)
        return match.group(1)

    def check(self, table, name, handler, ctltype, exttype, writable, value):
        self.assertEqual(table_entry(table, name)[1:], (ctltype, exttype, handler), name)
        self.assertEqual(table_flags(table, name), 'CTLFLAG_RW' if writable else None, name)
        self.assertEqual(self.values[handler], (value, 4 if ctltype == 'CTLTYPE_INT' else 8), name)

    def test_kern_timer_node(self):
        self.assertIn('.oid = _KERN_TIMER, .type = CTLTYPE_NODE, .exttype = "", .name = "timer", '
                      '.subctls = sysctls_kern_timer }', self.table('sysctls_kern'))
        timer = self.table('sysctls_kern_timer')
        self.assertIn('.name = "longterm", .subctls = sysctls_kern_timer_longterm }', timer)
        for name, spec in self.TIMER.items():
            self.check(timer, name, *spec)
        longterm = self.table('sysctls_kern_timer_longterm')
        for name, spec in self.LONGTERM.items():
            self.check(longterm, name, *spec)

    def test_timer_coalescing_keys(self):
        kern = self.table('sysctls_kern')
        for name, (ctltype, exttype, value) in self.KERN.items():
            self.check(kern, name, 'handle_' + name, ctltype, exttype, True, value)

    def test_every_tunable_is_registered_once(self):
        for handler in self.values:
            self.assertEqual(len(re.findall(r'\.handler = ' + handler + r'\b', self.source)), 1, handler)


class FixedNumberCopyoutTests(unittest.TestCase):
    """A fixed key reads like XNU's sysctl_io_number() and refuses writes with
    EPERM, as sysctl_root() does before any handler runs."""

    def test_reads_and_refused_writes(self):
        source = added_file('darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/misc/sysctl.c')
        header = added_file('darling/src/libsystem_kernel/emulation/include/xnu_syscall/bsd/impl/misc/sysctl.h')
        self.assertIn('long sysctl_copyout_fixed_number(long long value, unsigned long value_size, void* old, '
                      'unsigned long* oldlen, const void* _new);', header)
        harness = r"""
#include <assert.h>
#include <errno.h>
#include <stddef.h>
@FUNCTIONS@
int main(void)
{
	long long q = 7; int i = 7; unsigned long len = 0; int v = 1;
	/* size queries */
	assert(sysctl_copyout_fixed_number(-5, 4, NULL, &len, NULL) == 0 && len == 4);
	assert(sysctl_copyout_fixed_number(10000000000LL, 8, NULL, &len, NULL) == 0 && len == 8);
	/* a negative int scale and a quad that does not fit in an int */
	len = 4; assert(sysctl_copyout_fixed_number(-15, 4, &i, &len, NULL) == 0 && i == -15 && len == 4);
	len = 8; assert(sysctl_copyout_fixed_number(10000000000LL, 8, &q, &len, NULL) == 0 && q == 10000000000LL);
	len = 4; assert(sysctl_copyout_fixed_number(10000000000LL, 8, &i, &len, NULL) == -ERANGE);
	len = 4; assert(sysctl_copyout_fixed_number(50000000, 8, &i, &len, NULL) == 0 && i == 50000000);
	len = 3; assert(sysctl_copyout_fixed_number(1, 4, &i, &len, NULL) == -ENOMEM);
	/* a write is EPERM and copies nothing out */
	q = 7; len = 8;
	assert(sysctl_copyout_fixed_number(1000, 8, &q, &len, &v) == -EPERM && q == 7 && len == 8);
	assert(sysctl_copyout_fixed_number(1000, 8, NULL, &len, &v) == -EPERM);
	return 0;
}
""".replace('@FUNCTIONS@', c_function(source, 'sysctl_copyout_number') + '\n'
            + c_function(source, 'sysctl_copyout_fixed_number'))
        run_harness(self, harness)


class MonotonicClockSysctlTests(unittest.TestCase):
    """kern.monotonicclock* and IOPMrootDomain's sleep/wake keys, as an Intel
    Mac reports them: kern.monotonicclock 0, kern.monotonicclock_usecs a
    latched { usecs, mach_absolute_time } pair, kern.monotonicclock_rate_usecs
    30 and kern.monotoniclock_offset_usecs (sic) the Unix time of the clock's
    zero, so offset + usecs is the time of day."""

    def setUp(self):
        self.source = added_file(MISC + 'sysctl_kern.c')

    def test_entries(self):
        expected = {
            'monotonicclock': ('CTLTYPE_INT', 'I', 'handle_monotonicclock'),
            'monotonicclock_usecs': ('CTLTYPE_QUAD', 'Q', 'handle_monotonicclock_usecs'),
            'monotonicclock_rate_usecs': ('CTLTYPE_INT', 'I', 'handle_monotonicclock_rate_usecs'),
            'monotoniclock_offset_usecs': ('CTLTYPE_QUAD', 'Q', 'handle_monotoniclock_offset_usecs'),
            'sleeptime': ('CTLTYPE_STRUCT', 'S,timeval', 'handle_sleepwaketime'),
            'waketime': ('CTLTYPE_STRUCT', 'S,timeval', 'handle_sleepwaketime'),
            'wake_abs_time': ('CTLTYPE_QUAD', 'Q', 'handle_wake_abs_time'),
            'sleep_abs_time': ('CTLTYPE_QUAD', 'Q', 'handle_sleep_abs_time'),
            'useractive_abs_time': ('CTLTYPE_QUAD', 'Q', 'handle_useractive_abs_time'),
            'userinactive_abs_time': ('CTLTYPE_QUAD', 'Q', 'handle_userinactive_abs_time'),
        }
        for name, want in expected.items():
            self.assertEqual(table_entry(self.source, name)[1:], want, name)
            self.assertIsNone(table_flags(self.source, name), name + ' is read-only')

    def test_fixed_values(self):
        values = tunable_handlers(self.source)
        self.assertEqual(values['handle_monotonicclock'], (0, 4))
        self.assertEqual(values['handle_monotonicclock_rate_usecs'], (30, 4))
        for name in ('wake_abs_time', 'sleep_abs_time', 'useractive_abs_time', 'userinactive_abs_time'):
            self.assertEqual(values['handle_' + name], (0, 8), name)
        sleepwake = sysctl_handler_body(self.source, 'handle_sleepwaketime')
        self.assertIn('return -EPERM;', sleepwake)
        self.assertIn('sysctl_handle_size(sizeof(*tv));', sleepwake)
        self.assertIn('tv->tv_sec = 0;\n\ttv->tv_usec = 0;', sleepwake)

    def test_clocks_come_from_linux(self):
        self.assertIn('#define DARLING_LINUX_CLOCK_REALTIME 0', self.source)
        self.assertIn('#define DARLING_LINUX_CLOCK_BOOTTIME 7', self.source)
        usecs = sysctl_handler_body(self.source, 'handle_monotonicclock_usecs')
        self.assertIn('return -EPERM;', usecs)
        self.assertIn('sysctl_handle_size(sizeof(latched));', usecs)
        # CLOCK_BOOTTIME is read before mach_absolute_time(), so the pair never
        # shows less time asleep than mach_continuous_time() does.
        self.assertLess(usecs.index('__darling_linux_clock_ns(DARLING_LINUX_CLOCK_BOOTTIME)'),
                        usecs.index('mach_absolute_time()'))
        offset = sysctl_handler_body(self.source, 'handle_monotoniclock_offset_usecs')
        self.assertIn('sysctl_copyout_fixed_number(', offset)
        self.assertIn('NUMBER_QUAD, old, oldlen, _new);', offset)

    def test_latch_and_offset(self):
        harness = r"""
#include <assert.h>
struct darling_latched_time
{
	unsigned long long monotonic_time_usec;
	unsigned long long mach_time;
};
@FUNCTIONS@
int main(void)
{
	struct darling_latched_time t;
	/* 12 days of boot time (3 h of it asleep), mach time stopped while asleep */
	monotonic_clock_latch(1036800123456789ULL, 1026000000000000ULL, &t);
	assert(t.monotonic_time_usec == 1036800123456ULL && t.mach_time == 1026000000000000ULL);
	assert(sizeof(t) == 16);
	/* offset + monotonic usecs is the Unix time in microseconds */
	unsigned long long real_ns = 1764590400123456789ULL, boot_ns = 1036800123456789ULL;
	unsigned long long offset = monotonic_clock_offset_usecs(real_ns, boot_ns);
	assert(offset + boot_ns / 1000 == real_ns / 1000);
	assert(offset == 1763553600000000ULL);
	/* a clock set before the boot time never goes negative */
	assert(monotonic_clock_offset_usecs(5000, 9000000) == 0);
	return 0;
}
""".replace('@FUNCTIONS@', c_function(self.source, 'monotonic_clock_latch') + '\n'
            + c_function(self.source, 'monotonic_clock_offset_usecs'))
        run_harness(self, harness)


class MachdepUserIdleLevelTests(unittest.TestCase):
    def test_entry_and_value(self):
        source = added_file(MISC + 'sysctl_machdep.c')
        self.assertEqual(table_entry(source, 'user_idle_level'),
                         ('_MACHDEP_USER_IDLE_LEVEL', 'CTLTYPE_INT', 'I', 'handle_user_idle_level'))
        self.assertEqual(table_flags(source, 'user_idle_level'), 'CTLFLAG_RW')
        self.assertIn('return sysctl_copyout_fixed_number(0, sizeof(int), old, oldlen, _new);',
                      sysctl_handler_body(source, 'handle_user_idle_level'))


INTEL_KEYS = ROOT / 'tests/fixtures/sysctl-intel-macos-15.5-keys.txt'
SYSCTL_TABLE_FILES = ('sysctl_hw.c', 'sysctl_kern.c', 'sysctl_machdep.c', 'sysctl_net.c', 'sysctl_proc.c',
                      'sysctl_sysctl.c', 'sysctl_unspec.c', 'sysctl_vm.c')
ENTRY_RE = re.compile(r'\{\s*\.oid\s*=\s*[^,]+,\s*\.type\s*=\s*\w+,\s*\.exttype\s*=\s*"[^"]*",\s*'
                      r'\.name\s*=\s*"([^"]+)",\s*\.(handler|subctls)\s*=\s*(\w+)([^}]*)\}')


def sysctl_tables():
    """{table name: [(name, kind, target, rest)]} from the patched sysctl sources."""
    tables = {}
    for source in (added_file(MISC + name) for name in SYSCTL_TABLE_FILES):
        for match in re.finditer(r'known_sysctl\s+(\w+)\[\]\s*=\s*\{(.*?)\n\};', source, re.S):
            tables[match.group(1)] = ENTRY_RE.findall(match.group(2))
    return tables


def listed_sysctl_names():
    """The leaf names `sysctl -a` walks: every table leaf under the top-level
    nodes but CTL_UNSPEC, without CTLFLAG_MASKED leaves."""
    tables = sysctl_tables()
    names = []

    def walk(table, prefix):
        for name, kind, target, rest in tables[table]:
            if kind == 'subctls':
                walk(target, prefix + name + '.')
            elif 'CTLFLAG_MASKED' not in rest:
                names.append(prefix + name)

    # sysctls_global in impl/misc/sysctl.c (upstream, so not in the patch)
    for name in ('hw', 'kern', 'machdep', 'sysctl', 'net', 'vm'):
        walk('sysctls_' + name, name + '.')
    return names


class SysctlKeyListParityTests(unittest.TestCase):
    """The guest's sysctl tree lists exactly the checked-in Intel macOS 15.5 names."""

    def expected(self):
        return [line for line in INTEL_KEYS.read_text().splitlines() if line and not line.startswith('#')]

    def test_tree_lists_the_intel_keys(self):
        listed = listed_sysctl_names()
        self.assertEqual(len(listed), len(set(listed)), 'a key is registered twice')
        expected = self.expected()
        self.assertEqual(expected, sorted(set(expected)), 'keep the fixture sorted and unique')
        self.assertEqual(sorted(set(expected) - set(listed)), [], 'Intel keys the guest lacks')
        self.assertEqual(sorted(set(listed) - set(expected)), [], 'guest keys not in the Intel list')

    def test_added_timer_and_clock_keys_are_listed(self):
        expected = set(self.expected())
        for name in ('kern.timer.coalescing_enabled', 'kern.timer.longterm.threshold', 'kern.timer.scan_postpones',
                     'kern.timer_resort_threshold_ns', 'kern.timer_coalesce_tier5_ns_max',
                     'kern.interrupt_timer_coalescing_enabled', 'kern.timer_coalesce_idle_entry_hard_deadline_max',
                     'kern.monotonicclock', 'kern.monotonicclock_usecs', 'kern.monotonicclock_rate_usecs',
                     'kern.monotoniclock_offset_usecs', 'kern.sleeptime', 'kern.waketime', 'kern.wake_abs_time',
                     'machdep.user_idle_level'):
            self.assertIn(name, expected)

    def test_no_apple_silicon_only_keys(self):
        arm = re.compile(r'^(hw\.optional\.arm|hw\.optional\.(AdvSIMD|neon)|machdep\.ptrauth'
                         r'|kern\.hv\.|kern\.pmcallouttimer|hw\.targettype)')
        self.assertEqual([name for name in self.expected() if arm.match(name)], [])


if __name__ == '__main__':
    unittest.main()
