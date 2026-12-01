"""The emulated sysctl tree has the keys and values macOS 15.5 (24F74) reports on
an Intel MacBookPro16,1; source-only, reads patches/xnu.patch, never starts Darling."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / 'patches/xnu.patch'
MISC = 'darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/helper/misc/'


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
	/* cpuid leaf 7 EBX of the i7-9750H after the compat transform's mask */
	cpuid_names(leaf7_feature_names, 0x029c6fbfULL, buf, 0, sizeof(buf));
	assert(strcmp(buf, "RDWRFSGS TSC_THREAD_OFFSET SGX BMI1 HLE AVX2 SMEP BMI2 ERMS INVPCID RTM "
	                   "FPU_CSDS MPX RDSEED ADX SMAP CLFSOPT IPT") == 0);
	cpuid_names(extfeature_names, (1ULL << 11) | (1ULL << 20) | (1ULL << 26) | (1ULL << 27) | (1ULL << 29)
	            | (1ULL << 32) | (1ULL << 37) | (1ULL << 40) | (1ULL << 8), buf, 0, sizeof(buf));
	assert(strcmp(buf, "SYSCALL XD 1GBPAGE EM64T LAHF LZCNT PREFETCHW RDTSCP TSCI") == 0);
	cpuid_names(leaf7_feature_names, 0, buf, 0, sizeof(buf));
	assert(buf[0] == 0);
	/* never past the buffer */
	assert(cpuid_names(leaf7_feature_names, 0x029c6fbfULL, buf, 0, 8) == 7 && strlen(buf) == 7);
	return 0;
}
""".replace('@NAMES@', self.source[start:end])
        run_harness(self, harness)

    def test_tsc_frequency_rounds_to_khz(self):
        self.assertIn('#define TSC_LINUX_CLOCK_MONOTONIC_RAW 4', self.source)
        harness = r"""
#include <assert.h>
@FUNCTION@
int main(void)
{
	assert(tsc_frequency_hz(25920000ULL, 10000000LL) == 2592000000ULL);
	assert(tsc_frequency_hz(25920004ULL, 10000000LL) == 2592000000ULL);
	assert(tsc_frequency_hz(25920006ULL, 10000000LL) == 2592001000ULL);
	assert(tsc_frequency_hz(4500000000ULL, 1000000000LL) == 4500000000ULL);
	assert(tsc_frequency_hz(1, 0) == 0 && tsc_frequency_hz(1, -5) == 0);
	return 0;
}
""".replace('@FUNCTION@', c_function(self.source, 'tsc_frequency_hz'))
        run_harness(self, harness)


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


if __name__ == '__main__':
    unittest.main()
