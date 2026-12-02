"""semget() returns the set's id and semctl() returns its GET* answers.

On macOS semget() returns the semaphore set's id and semctl(GETVAL),
semctl(GETPID), semctl(GETNCNT) and semctl(GETZCNT) return their value.
Darling returned 0 from both whenever the Linux call succeeded, so every set
looked like id 0 and every semaphore read 0.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / 'patches/xnu.patch').read_text()
BASE = 'darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/sysv_sem/'


def section(name):
    path = BASE + name
    match = re.search(r'^diff --git a/%s b/%s\n(.*?)(?=^diff --git |\Z)' % (re.escape(path), re.escape(path)),
                      PATCH, re.S | re.M)
    if not match:
        raise AssertionError('%s is not in xnu.patch' % name)
    return match.group(1)


class SysvSemResultTests(unittest.TestCase):
    def test_semget_returns_the_id(self):
        text = section('semget.c')
        self.assertIn('-\treturn 0;', text)
        # in the XNU id form, see test_sysv_ipc
        self.assertIn('+\treturn ipc_id_linux_to_bsd(ret);', text)

    def test_semctl_returns_the_linux_result(self):
        text = section('semctl.c')
        self.assertIn('-\treturn 0;', text)
        self.assertIn('+\treturn ret;', text)


if __name__ == '__main__':
    unittest.main()
