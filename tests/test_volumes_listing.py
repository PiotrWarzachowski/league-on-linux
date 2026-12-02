"""/Volumes lists what a Mac's does: "Macintosh HD -> /", not Darling's mounts.

On the reference Mac (macOS 15.5) `ls -la /Volumes` shows only
"Macintosh HD -> /". Darling listed "DarlingEmulatedDrive -> /" and its
host-root mount point "SystemRoot". The boot volume link is renamed (see
test_guest_etc.GuestEtcInstallTests.test_boot_volume_link_is_macintosh_hd);
here getdirentries leaves SystemRoot out of /Volumes, while the path
/Volumes/SystemRoot itself keeps working for Darling and the launcher.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / 'patches/xnu.patch').read_text()
FILE = 'darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/dirent/getdirentries.c'


def section():
    match = re.search(r'^diff --git a/%s b/%s\n(.*?)(?=^diff --git |\Z)' % (re.escape(FILE), re.escape(FILE)),
                      PATCH, re.S | re.M)
    if not match:
        raise AssertionError('getdirentries.c is not in xnu.patch')
    return match.group(1)


def added():
    return '\n'.join(line[1:] for line in section().splitlines()
                     if line.startswith('+') and not line.startswith('+++'))


class VolumesListingTests(unittest.TestCase):
    def test_systemroot_is_left_out_of_volumes_only(self):
        text = added()
        self.assertIn('if (strcmp(name, "SystemRoot") != 0)\n\t\treturn 0;', text)
        self.assertIn('*where = (fdpath(fd, path, sizeof(path)) >= 0 && strcmp(path, "/Volumes") == 0) ? 1 : -1;',
                      text)
        # Both getdirentries and getdirentries64 filter, with the lookup cached per call.
        self.assertEqual(text.count('volumes_entry_hidden(fd, l64->d_name, &volumes_dir)'), 2)
        self.assertEqual(text.count('int volumes_dir = 0;'), 2)

    def test_path_is_looked_up_only_for_that_name(self):
        text = added()
        helper = text[text.index('static int volumes_entry_hidden'):]
        self.assertLess(helper.index('strcmp(name, "SystemRoot")'), helper.index('fdpath('))

    def test_launcher_still_uses_the_path(self):
        # Hiding the entry must not break the launcher's links through the path.
        launcher = (ROOT / 'tools/run-riot-client.sh').read_text()
        self.assertIn('/Volumes/SystemRoot', launcher)


if __name__ == '__main__':
    unittest.main()
