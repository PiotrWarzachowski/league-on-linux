"""proc_info call 7 (PROC_INFO_CALL_TERMINATE) sends SIGTERM and reports it.

launchd stops a job with proc_terminate(). Darling answered "Unsupported
callnum: 7", printed that line into launchd's inherited streams (the terminal
of whatever command started the runtime) and then fell back to kill(). xnu
sends SIGTERM, or SIGKILL for a clean dirty-tracked process; Darling does no
dirty tracking (call 8 is a no-op), so SIGTERM is what xnu would send.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / 'patches/xnu.patch').read_text()
FILE = 'darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/misc/proc_info.c'


def proc_info_section():
    match = re.search(r'^diff --git a/%s b/%s\n(.*?)(?=^diff --git |\Z)' % (re.escape(FILE), re.escape(FILE)),
                      PATCH, re.S | re.M)
    if not match:
        raise AssertionError('proc_info.c is not in xnu.patch')
    return match.group(1)


class ProcTerminateTests(unittest.TestCase):
    def test_call_7_sends_sigterm_and_reports_it(self):
        section = proc_info_section()
        self.assertIn('+\t\tcase 7: // proc_terminate', section)
        self.assertIn('+\t\t\tlong ret = sys_kill(pid, SIGTERM, 1);', section)
        self.assertIn('+\t\t\t*(int*) buffer = SIGTERM;', section)
        self.assertIn('+#include <darling/emulation/xnu_syscall/bsd/impl/signal/kill.h>', section)

    def test_bad_arguments_are_rejected_before_any_signal(self):
        added = '\n'.join(line[1:] for line in proc_info_section().splitlines()
                          if line.startswith('+') and not line.startswith('+++'))
        check = added.index('if (pid <= 0 || buffer == NULL || bufsize < (int32_t) sizeof(int))')
        self.assertLess(check, added.index('sys_kill(pid, SIGTERM, 1)'))
        # A failed kill() returns its error and leaves the buffer alone.
        self.assertLess(added.index('if (ret < 0)\n\t\t\t\treturn ret;'), added.index('*(int*) buffer = SIGTERM;'))


if __name__ == '__main__':
    unittest.main()
