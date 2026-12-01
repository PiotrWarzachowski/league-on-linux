"""The guest's boot time and continuous time follow xnu on an Intel Mac.

xnu publishes the boot time in microseconds at _COMM_PAGE_BOOTTIME_USEC
(mach_boottime_usec(), libc's CLOCK_MONOTONIC, kern.boottime) and the time
spent asleep at _COMM_PAGE_CONT_TIMEBASE, so mach_continuous_time() counts
sleep and mach_absolute_time() does not. Darling's loader left both at 0:
mach_boottime_usec() returned 0, every CLOCK_MONOTONIC read fell back to two
kern.boottime sysctls, kern.boottime had whole seconds that could differ by one
between processes, and mach_continuous_time() equalled mach_absolute_time()
after a host suspend. On Linux the boot time is CLOCK_REALTIME - CLOCK_BOOTTIME
and the time asleep is CLOCK_BOOTTIME - CLOCK_MONOTONIC.
"""
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
COMMPAGE = 'src/startup/mldr/commpage.c'
CONTINUOUS = 'libsyscall/wrappers/mach_continuous_time.c'
SYSCTL_KERN = 'darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/helper/misc/sysctl_kern.c'
CLOCK_GETTIME = 'darling/src/libsystem_kernel/emulation/src/linux_premigration/ext/clock_gettime.c'


def section(patch, path):
    text = (ROOT / 'patches' / patch).read_text()
    return text.split(f'diff --git a/{path} b/{path}\n', 1)[1].split('\ndiff --git ', 1)[0]


def patched_lines(path, patch):
    """Added and context lines of one file's section."""
    return '\n'.join(line[1:] for line in section(patch, path).splitlines()
                     if line.startswith(('+', ' ')) and not line.startswith('+++'))


def function(text, signature):
    start = text.index(signature)
    return text[start:text.index('\n}\n', start) + 3]


def run_c(source, *args):
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / 'probe.c'
        exe = Path(tmp) / 'probe'
        src.write_text(source)
        subprocess.run(['cc', '-std=gnu11', '-O1', '-Wall', '-Werror', '-o', str(exe), str(src)],
                       check=True, capture_output=True, text=True)
        return subprocess.run([str(exe), *args], check=True, capture_output=True, text=True).stdout


class BootTimeTests(unittest.TestCase):
    def test_loader_publishes_the_boot_time(self):
        commpage = patched_lines(COMMPAGE, 'darling.patch')
        write = commpage.index('*(uint64_t*)CGET(_COMM_PAGE_BOOTTIME_USEC) = commpage_boottime_usec();')
        # Written in commpage_setup(), after the memory size and before the helper.
        self.assertLess(commpage.index('*memsize = bytes;'), write)
        self.assertLess(write, commpage.index('static uint64_t commpage_boottime_usec(void)\n{'))
        boottime = function(commpage, 'static uint64_t commpage_boottime_usec(void)\n{')
        self.assertIn('clock_gettime(CLOCK_BOOTTIME, &b)', boottime)
        self.assertIn('return boot_ns / 1000;', boottime)

    def test_kern_boottime_reports_the_commpage_value(self):
        text = patched_lines(SYSCTL_KERN, 'xnu.patch')
        start = text.index('darling-lol: like xnu, report the boot time the commpage publishes')
        handler = text[start:text.index('if (boot_sec == 0)', start) + 20]
        published = handler.index('boot_usec = mach_boottime_usec();')
        self.assertIn('tv->tv_usec = boot_usec % 1000000;', handler)
        # The commpage value wins; the old whole-second estimate is only a fallback.
        self.assertLess(published, handler.index('if (boot_sec == 0)'))

    @unittest.skipUnless(shutil.which('cc'), 'C compiler required')
    def test_boot_time_is_realtime_minus_boottime_and_stable(self):
        commpage = patched_lines(COMMPAGE, 'darling.patch')
        code = (function(commpage, 'static uint64_t commpage_timespec_ns(const struct timespec* ts)')
                + function(commpage, 'static uint64_t commpage_boottime_usec(void)\n{'))
        out = run_c('#define _GNU_SOURCE\n#include <stdint.h>\n#include <stdio.h>\n#include <time.h>\n'
                    + code + '\nint main(void)\n{\n\tuint64_t lo = UINT64_MAX, hi = 0;\n'
                    '\tfor (int i = 0; i < 200; ++i) {\n\t\tuint64_t v = commpage_boottime_usec();\n'
                    '\t\tif (v < lo) lo = v;\n\t\tif (v > hi) hi = v;\n\t}\n'
                    '\tprintf("%llu %llu\\n", (unsigned long long) lo, (unsigned long long) hi);\n'
                    '\treturn 0;\n}\n')
        lo, hi = (int(v) for v in out.split())
        expected = (time.clock_gettime_ns(time.CLOCK_REALTIME)
                    - time.clock_gettime_ns(time.CLOCK_BOOTTIME)) // 1000
        # Every process must see the same boot time: allow one microsecond of
        # rounding where the true value sits on a boundary.
        self.assertLessEqual(hi - lo, 1)
        self.assertLess(abs(lo - expected), 1000)


HARNESS = r'''
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
typedef int kern_return_t;
#define KERN_SUCCESS 0
static uint64_t fake_mono, fake_boot;
static int boot_reads;
uint64_t mach_absolute_time(void) { return fake_mono; }
uint64_t __darling_linux_clock_ns(int id) { boot_reads++; return id == 7 ? fake_boot : 0; }
'''

MAIN = r'''
#define CHECK(c) do { if (!(c)) { printf("FAIL line %d: %s\n", __LINE__, #c); return 1; } } while (0)
int main(void)
{
	uint64_t abs, cont, prev;
	/* Never suspended: BOOTTIME and MONOTONIC agree, nothing asleep. */
	fake_mono = fake_boot = 1000000000ull;
	CHECK(_mach_continuous_time_base() == 0);
	CHECK(mach_continuous_time() == 1000000000ull);
	/* Read jitter (the clocks are read one after the other) is not a suspend. */
	fake_boot += 700;
	CHECK(_mach_continuous_time_base() == 0);
	CHECK(mach_continuous_time() == fake_mono);
	/* A 5 s suspend: BOOTTIME runs on, MONOTONIC stops. */
	fake_boot += 5000000000ull;
	fake_mono += 1000;
	prev = mach_continuous_time();
	CHECK(prev == fake_mono + 5000000000ull - 300);
	CHECK(prev <= fake_boot);
	CHECK(_mach_continuous_time_base() == 5000000000ull - 300);
	/* Every continuous reading is absolute time plus the published time
	 * asleep, as with xnu's commpage field. */
	CHECK(_mach_continuous_time(&abs, &cont) == KERN_SUCCESS);
	CHECK(abs == fake_mono && cont == fake_mono + 5000000000ull - 300);
	CHECK(mach_continuous_time() - fake_mono == _mach_continuous_time_base());
	/* The published time asleep never goes back, so neither does the clock:
	 * a late (preempted) BOOTTIME read gives a smaller sample. */
	fake_boot -= 2000000;
	fake_mono += 10;
	CHECK(_mach_continuous_time_base() == 5000000000ull - 300);
	CHECK(mach_continuous_time() >= prev);
	/* Without a readable BOOTTIME, absolute time plus the time asleep. */
	fake_boot = 0;
	CHECK(mach_continuous_time() == fake_mono + 5000000000ull - 300);
	/* One BOOTTIME read and one absolute read per call. */
	boot_reads = 0;
	fake_boot = fake_mono + 5000000000ull;
	mach_continuous_time();
	CHECK(boot_reads == 1);
	printf("ok\n");
	return 0;
}
'''


class ContinuousTimeTests(unittest.TestCase):
    def darling_block(self):
        text = patched_lines(CONTINUOUS, 'xnu.patch')
        return text[text.index('#ifdef DARLING\n') + len('#ifdef DARLING\n'):text.index('#else /* !DARLING */')]

    def test_continuous_time_reads_linux_boottime(self):
        block = self.darling_block()
        self.assertIn('#define DARLING_LINUX_CLOCK_BOOTTIME 7', block)
        self.assertNotIn('_COMM_PAGE_CONT_TIMEBASE', block.split('*/', 1)[1])
        # Like xnu, mach_continuous_time() is mach_absolute_time() plus the
        # published time asleep, so it agrees with mach_get_times().
        cont = function(block, 'uint64_t\nmach_continuous_time(void)\n{')
        self.assertIn('_mach_continuous_time(NULL, &cont_time);', cont)
        self.assertNotIn('__darling_linux_clock_ns', cont)
        # mach_continuous_approximate_time() stays shared and uses the Darling base.
        text = patched_lines(CONTINUOUS, 'xnu.patch')
        self.assertLess(text.index('#endif /* DARLING */'), text.index('mach_continuous_approximate_time(void)'))

    def test_clock_helper_tries_the_vdso_first(self):
        helper = function(patched_lines(CLOCK_GETTIME, 'xnu.patch'),
                          'unsigned long long __darling_linux_clock_ns(int clockid)')
        self.assertLess(helper.index('__darling_vdso_clock_gettime(clockid, &ts)'),
                        helper.index('LINUX_SYSCALL(__NR_clock_gettime, clockid, &ts)'))

    @unittest.skipUnless(shutil.which('cc'), 'C compiler required')
    def test_continuous_time_counts_suspend_and_never_steps_back(self):
        self.assertEqual(run_c(HARNESS + self.darling_block() + MAIN).strip(), 'ok')


if __name__ == '__main__':
    unittest.main()
