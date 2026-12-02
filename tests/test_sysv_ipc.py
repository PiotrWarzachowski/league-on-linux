"""SysV shared memory and message queues work, and *_ds structures convert.

macOS provides shmget/shmat/shmdt/shmctl (262-265) and msgget/msgsnd/msgrcv/
msgctl (258-261, nocancel 418/419). Darling had no entries for them, so every
call failed. semctl(IPC_STAT) also let Linux write its 104-byte semid64_ds into
the caller's 72-byte macOS semid_ds.

The macOS offsets below were read from the reference Mac (macOS 15.5,
sys/ipc.h, sys/sem.h, sys/shm.h, sys/msg.h); the Linux ones are checked
against the host's linux/ headers.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / 'patches/xnu.patch').read_text()
BASE = 'darling/src/libsystem_kernel/emulation/'
DS_H = BASE + 'include/conversion/sysv_ipc/ds.h'

MAC = {
    'sizeof(struct bsd_ipc_perm)': 24,
    'sizeof(struct bsd_semid_ds)': 72,
    'sizeof(struct bsd_shmid_ds)': 76,
    'sizeof(struct bsd_msqid_ds)': 116,
    'offsetof(struct bsd_ipc_perm, mode)': 16,
    'offsetof(struct bsd_ipc_perm, _key)': 20,
    'offsetof(struct bsd_semid_ds, sem_nsems)': 28,
    'offsetof(struct bsd_semid_ds, sem_otime)': 32,
    'offsetof(struct bsd_semid_ds, sem_ctime)': 44,
    'offsetof(struct bsd_shmid_ds, shm_segsz)': 24,
    'offsetof(struct bsd_shmid_ds, shm_lpid)': 32,
    'offsetof(struct bsd_shmid_ds, shm_cpid)': 36,
    'offsetof(struct bsd_shmid_ds, shm_nattch)': 40,
    'offsetof(struct bsd_shmid_ds, shm_atime)': 44,
    'offsetof(struct bsd_shmid_ds, shm_dtime)': 52,
    'offsetof(struct bsd_shmid_ds, shm_ctime)': 60,
    'offsetof(struct bsd_shmid_ds, shm_internal)': 68,
    'offsetof(struct bsd_msqid_ds, msg_cbytes)': 32,
    'offsetof(struct bsd_msqid_ds, msg_qnum)': 40,
    'offsetof(struct bsd_msqid_ds, msg_qbytes)': 48,
    'offsetof(struct bsd_msqid_ds, msg_lspid)': 56,
    'offsetof(struct bsd_msqid_ds, msg_lrpid)': 60,
    'offsetof(struct bsd_msqid_ds, msg_stime)': 64,
    'offsetof(struct bsd_msqid_ds, msg_rtime)': 76,
    'offsetof(struct bsd_msqid_ds, msg_ctime)': 88,
}

LINUX_PAIRS = [
    ('linux_ipc64_perm', 'ipc64_perm', ['key', 'uid', 'gid', 'cuid', 'cgid', 'mode', 'seq']),
    ('linux_semid64_ds', 'semid64_ds', ['sem_otime', 'sem_ctime', 'sem_nsems']),
    ('linux_shmid64_ds', 'shmid64_ds', ['shm_segsz', 'shm_atime', 'shm_dtime', 'shm_ctime', 'shm_cpid',
                                        'shm_lpid', 'shm_nattch']),
    ('linux_msqid64_ds', 'msqid64_ds', ['msg_stime', 'msg_rtime', 'msg_ctime', 'msg_cbytes', 'msg_qnum',
                                        'msg_qbytes', 'msg_lspid', 'msg_lrpid']),
]


def section(path):
    match = re.search(r'^diff --git a/%s b/%s\n(.*?)(?=^diff --git |\Z)' % (re.escape(path), re.escape(path)),
                      PATCH, re.S | re.M)
    if not match:
        raise AssertionError('%s is not in xnu.patch' % path)
    return match.group(1)


def added(path):
    return '\n'.join(line[1:] for line in section(path).splitlines()
                     if line.startswith('+') and not line.startswith('+++'))


STUBS = r'''
#define __NR_getuid 102
#define __NR_getgid 104
#define LINUX_SYSCALL(nr) ((nr) == __NR_getuid ? 1000L : 1000L)
static long sys_getuid(void) { return 501; }
static long sys_getgid(void) { return 20; }
'''


def host_header():
    """ds.h with the emulation headers replaced by stubs: the guest runs as
    Linux uid/gid 1000 and macOS uid 501, gid 20."""
    text = added(DS_H) + '\n'
    text = re.sub(r'^#include <darling/emulation/[^>]+>\n', '', text, flags=re.M)
    return text.replace('#include <stdint.h>\n', '#include <stdint.h>\n' + STUBS, 1)


def compiler():
    return shutil.which('cc') or shutil.which('clang') or shutil.which('gcc')


class SysvIpcLayoutTests(unittest.TestCase):
    def run_c(self, body, extra_includes=''):
        cc = compiler()
        if not cc:
            self.skipTest('no C compiler')
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'ds.h').write_text(host_header())
            src = ('#include <stdio.h>\n#include <stddef.h>\n' + extra_includes + '#include "ds.h"\n'
                   'int main(void)\n{\n' + body + '\treturn 0;\n}\n')
            Path(tmp, 'main.c').write_text(src)
            exe = Path(tmp, 'main')
            built = subprocess.run([cc, '-std=c11', '-o', str(exe), str(Path(tmp, 'main.c'))],
                                   capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr)
            return subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout

    def test_macos_layouts_match_the_reference_mac(self):
        body = ''.join('\tprintf("%%zu\\n", (size_t) (%s));\n' % expr for expr in MAC)
        values = [int(v) for v in self.run_c(body).split()]
        self.assertEqual(dict(zip(MAC, values)), MAC)

    def test_linux_layouts_match_the_kernel_headers(self):
        if not Path('/usr/include/linux/shm.h').exists():
            self.skipTest('no Linux kernel headers')
        body = ''
        for ours, theirs, fields in LINUX_PAIRS:
            body += '\tprintf("%%s %%d\\n", "%s", sizeof(struct %s) == sizeof(struct %s));\n' % (ours, ours, theirs)
            for field in fields:
                body += ('\tprintf("%%s %%d\\n", "%s.%s", offsetof(struct %s, %s) == offsetof(struct %s, %s));\n'
                         % (ours, field, ours, field, theirs, field))
        out = self.run_c(body, '#include <linux/ipc.h>\n#include <linux/sem.h>\n'
                               '#include <linux/shm.h>\n#include <linux/msg.h>\n')
        mismatched = [line.split()[0] for line in out.splitlines() if not line.endswith(' 1')]
        self.assertEqual(mismatched, [])

    def test_stat_conversion_copies_the_fields(self):
        body = r'''
	struct linux_shmid64_ds l = {0};
	struct bsd_shmid_ds b;
	l.shm_perm.key = 77; l.shm_perm.uid = 1000; l.shm_perm.cuid = 0; l.shm_perm.gid = 1000;
	l.shm_perm.mode = 0600; l.shm_perm.seq = 3;
	l.shm_segsz = 8192; l.shm_cpid = 10; l.shm_lpid = 11; l.shm_nattch = 2; l.shm_ctime = 1700000000;
	__builtin_memset(&b, 0xff, sizeof(b));
	shmid_ds_linux_to_bsd(&l, &b);
	printf("%d %u %u %u %o %u %llu %d %d %u %lld %llu\n", b.shm_perm._key, b.shm_perm.uid, b.shm_perm.cuid,
	       b.shm_perm.gid, b.shm_perm.mode,
	       b.shm_perm._seq, (unsigned long long) b.shm_segsz, b.shm_cpid, b.shm_lpid, b.shm_nattch,
	       (long long) b.shm_ctime, (unsigned long long) b.shm_internal);
'''
        self.assertEqual(self.run_c(body).split(),
                         # SHMSEG_ALLOCATED is set as XNU reports it; _seq is XNU's (Linux's + 1)
                         ['77', '501', '0', '20', '4600', '4', '8192', '10', '11', '2', '1700000000', '0'])

    def test_ids_take_the_xnu_form(self):
        # Linux: seq * 32768 + slot from seq 0; XNU: seq << 16 | slot from seq 1,
        # so the first id after boot is 65536 as on the reference Mac.
        body = r'''
	long linux_ids[] = { 0, 1, 31, 32768, 32769, 5 * 32768 + 7 };
	for (unsigned i = 0; i < sizeof(linux_ids) / sizeof(linux_ids[0]); i++) {
		long bsd = ipc_id_linux_to_bsd(linux_ids[i]);
		printf("%ld %d\n", bsd, ipc_id_bsd_to_linux((int) bsd));
	}
	printf("%d %d %d %ld\n", ipc_id_bsd_to_linux(0), ipc_id_bsd_to_linux(12345), ipc_id_bsd_to_linux(0x18000),
	       ipc_id_linux_to_bsd(-22));
'''
        self.assertEqual(self.run_c(body).splitlines(), [
            '65536 0', '65537 1', '65567 31', '131072 32768', '131073 32769', '393223 163847',
            '-1 -1 -1 -22',
        ])

    def test_semaphore_stat_reports_sem_alloc(self):
        body = r'''
	struct linux_semid64_ds l = {0};
	struct bsd_semid_ds b;
	l.sem_perm.mode = 0600; l.sem_nsems = 3;
	semid_ds_linux_to_bsd(&l, &b);
	printf("%o %u\n", b.sem_perm.mode, b.sem_nsems);
'''
        self.assertEqual(self.run_c(body).split(), ['1600', '3'])

    def test_ipc_set_maps_the_owner_back(self):
        body = r'''
	struct bsd_ipc_perm b = {0};
	struct linux_ipc64_perm l;
	b.uid = 501; b.gid = 0; b.mode = 0640;
	ipc_perm_bsd_to_linux(&b, &l);
	printf("%u %u %o\n", l.uid, l.gid, l.mode);
'''
        self.assertEqual(self.run_c(body).split(), ['1000', '0', '640'])


class LegacyLibcWrapperTests(unittest.TestCase):
    """x86_64 shmctl/msgctl/semctl are libsystem_kernel's system call stubs.

    On the reference Mac an x86_64 program's shmctl, msgctl and semctl resolve
    to __shmctl, __msgctl and __semctl in libsystem_kernel (dladdr). Darling's
    libsystem_c also exported Libc's legacy wrappers, which libSystem found
    first; they convert to the pre-UNIX03 structures (16-byte ipc_perm), so
    IPC_STAT returned the old layout to UNIX03 callers.
    """
    LIBC = (ROOT / 'patches/libc.patch').read_text()

    def test_legacy_wrappers_are_i386_only(self):
        for name in ('shmctl.c', 'msgctl.c', 'semctl.c'):
            match = re.search(r'^diff --git a/sys/%s b/sys/%s\n(.*?)(?=^diff --git |\Z)'
                              % (re.escape(name), re.escape(name)), self.LIBC, re.S | re.M)
            self.assertIsNotNone(match, name)
            text = match.group(1)
            with self.subTest(name=name):
                self.assertIn('+#if defined(__i386__)', text)
                self.assertIn('+#endif /* __i386__ */', text)
                # The guard comes before the code it hides.
                self.assertLess(text.index('+#if defined(__i386__)'), text.index(' #include'))

    def test_libc_is_pinned(self):
        manifest = (ROOT / 'upstream/manifest.json').read_text()
        self.assertIn('"path": "src/external/libc"', manifest)
        self.assertIn('"patch": "patches/libc.patch"', manifest)


class SysvIpcSyscallTests(unittest.TestCase):
    def test_syscall_table_has_the_macos_numbers(self):
        text = added(BASE + 'src/xnu_syscall/bsd/bsd_syscall_table.c')
        for number, name in ((258, 'msgctl'), (259, 'msgget'), (260, 'msgsnd'), (261, 'msgrcv'),
                             (262, 'shmat'), (263, 'shmctl'), (264, 'shmdt'), (265, 'shmget'),
                             (418, 'msgsnd_nocancel'), (419, 'msgrcv_nocancel')):
            self.assertIn('[%d] = sys_%s,' % (number, name), text)

    def test_sources_are_built(self):
        text = added(BASE + 'CMakeLists.txt')
        self.assertIn('src/xnu_syscall/bsd/impl/sysv_shm/shm.c', text)
        self.assertIn('src/xnu_syscall/bsd/impl/sysv_msg/msg.c', text)

    def test_ctl_calls_convert_through_a_linux_sized_buffer(self):
        for path, linux in (('src/xnu_syscall/bsd/impl/sysv_shm/shm.c', 'linux_shmid64_ds'),
                            ('src/xnu_syscall/bsd/impl/sysv_msg/msg.c', 'linux_msqid64_ds'),
                            ('src/xnu_syscall/bsd/impl/sysv_sem/semctl.c', 'linux_semid64_ds')):
            text = added(BASE + path)
            with self.subTest(path=path):
                self.assertIn('struct %s lds;' % linux, text)
                self.assertIn('_ds_linux_to_bsd(&lds, ', text)

    def test_only_the_macos_ctl_commands_are_accepted(self):
        for path in ('src/xnu_syscall/bsd/impl/sysv_shm/shm.c', 'src/xnu_syscall/bsd/impl/sysv_msg/msg.c'):
            self.assertIn('if (cmd != BSD_IPC_RMID && cmd != BSD_IPC_SET && cmd != BSD_IPC_STAT)\n'
                          '\t\treturn errno_linux_to_bsd(-LINUX_EINVAL);', added(BASE + path))

    def test_shared_memory_keeps_the_macos_limits(self):
        # The reference Mac: shmget(4 MiB + 1) fails with EINVAL and the ninth
        # shmat() of a process with EMFILE (kern.sysv.shmmax / shmseg).
        text = added(BASE + 'src/xnu_syscall/bsd/impl/sysv_shm/shm.c')
        self.assertIn('#define BSD_SHMMAX 4194304UL', text)
        self.assertIn('#define BSD_SHMSEG 8', text)
        self.assertIn('if (size > BSD_SHMMAX)\n\t\treturn errno_linux_to_bsd(-LINUX_EINVAL);', text)
        self.assertIn('return -BSD_EMFILE;', text)
        # A failed attach and a detach give the slot back.
        self.assertEqual(text.count('__atomic_sub_fetch(&shm_attached, 1, __ATOMIC_RELAXED);'), 3)
        sysctl = PATCH[PATCH.index('sysv_quad_handler(handle_sysv_shmmax'):][:80]
        self.assertIn('4194304', sysctl)

    def test_every_call_uses_the_xnu_id_form(self):
        calls = {
            'src/xnu_syscall/bsd/impl/sysv_shm/shm.c': ['return ipc_id_linux_to_bsd(ret);',
                                                        'LINUX_SYSCALL(__NR_shmat, ipc_id_bsd_to_linux(shmid),',
                                                        'LINUX_SYSCALL(__NR_shmctl, ipc_id_bsd_to_linux(shmid),'],
            'src/xnu_syscall/bsd/impl/sysv_msg/msg.c': ['return ipc_id_linux_to_bsd(ret);',
                                                        'LINUX_SYSCALL(__NR_msgsnd, ipc_id_bsd_to_linux(msqid),',
                                                        'LINUX_SYSCALL(__NR_msgrcv, ipc_id_bsd_to_linux(msqid),',
                                                        'LINUX_SYSCALL(__NR_msgctl, ipc_id_bsd_to_linux(msqid),'],
            'src/xnu_syscall/bsd/impl/sysv_sem/semop.c': ['semid = ipc_id_bsd_to_linux(semid);'],
            'src/xnu_syscall/bsd/impl/sysv_sem/semctl.c': ['semid = ipc_id_bsd_to_linux(semid);'],
        }
        for path, needles in calls.items():
            text = added(BASE + path)
            for needle in needles:
                with self.subTest(path=path, needle=needle):
                    self.assertIn(needle, text)

    def test_new_queues_hold_msgmnb(self):
        # A new queue on the reference Mac reports msg_qbytes 2048.
        text = added(BASE + 'src/xnu_syscall/bsd/impl/sysv_msg/msg.c')
        self.assertIn('#define BSD_MSGMNB 2048', text)
        self.assertIn('lds.msg_qbytes = BSD_MSGMNB;', text)
        self.assertIn('lds.msg_qnum == 0 && lds.msg_stime == 0 && lds.msg_rtime == 0', text)

    def test_ipcs_iterates_linux_slots(self):
        text = added(BASE + 'src/xnu_syscall/bsd/helper/misc/sysctl_kern.c')
        for stat_any, stat in (('15 /* SHM_STAT_ANY */', '13 /* SHM_STAT */'),
                               ('20 /* SEM_STAT_ANY */', '18 /* SEM_STAT */'),
                               ('13 /* MSG_STAT_ANY */', '11 /* MSG_STAT */')):
            self.assertIn(stat_any, text)
            self.assertIn(stat, text)
        self.assertIn('ipcs.ipcs_cursor = cursor + 1;', text)
        self.assertIn('if (cursor > last)\n\t\t\treturn -ENOENT;', text)
        for facility in ('&ipcs_shm);', '&ipcs_sem);', '&ipcs_msg);'):
            self.assertIn(facility, text)

    def test_message_calls_are_cancellation_points(self):
        text = added(BASE + 'src/xnu_syscall/bsd/impl/sysv_msg/msg.c')
        self.assertEqual(text.count('CANCELATION_POINT();'), 2)


if __name__ == '__main__':
    unittest.main()
