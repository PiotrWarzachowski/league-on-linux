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
                      r'\.name = "' + re.escape(name) + r'", \.handler = (\w+) \}', source)
    if match is None:
        raise AssertionError('no table entry for ' + name)
    return match.groups()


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


if __name__ == '__main__':
    unittest.main()
