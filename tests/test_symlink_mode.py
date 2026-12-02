"""stat() reports a symbolic link as lrwxr-xr-x, as on the reference Mac.

macOS stores a link's mode at creation (0777 & ~umask), so under the usual
022 umask `ls -l` shows lrwxr-xr-x (on the reference Mac /etc, /var and /tmp
and new links alike). Linux keeps no mode for a link and reports 0777, so the
guest showed lrwxrwxrwx everywhere.
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / 'patches/xnu.patch').read_text()
FILE = 'darling/src/libsystem_kernel/emulation/src/conversion/stat/common.c'


def added():
    match = re.search(r'^diff --git a/%s b/%s\n(.*?)(?=^diff --git |\Z)' % (re.escape(FILE), re.escape(FILE)),
                      PATCH, re.S | re.M)
    if not match:
        raise AssertionError('stat/common.c is not in xnu.patch')
    return '\n'.join(line[1:] for line in match.group(1).splitlines()
                     if line.startswith('+') and not line.startswith('+++'))


class SymlinkModeTests(unittest.TestCase):
    def test_both_stat_conversions_use_the_mode_helper(self):
        text = added()
        self.assertEqual(text.count('stat->st_mode = mode_linux_to_bsd(lstat->st_mode);'), 2)

    def test_helper_changes_only_links(self):
        text = added()
        helper = text[text.index('static unsigned int mode_linux_to_bsd'):]
        helper = helper[:helper.index('\n}\n') + 3]
        cc = shutil.which('cc') or shutil.which('clang') or shutil.which('gcc')
        if not cc:
            self.skipTest('no C compiler')
        program = '#include <stdio.h>\n#include <sys/stat.h>\n' + helper + r'''
int main(void)
{
	printf("%o %o %o %o\n", mode_linux_to_bsd(S_IFLNK | 0777), mode_linux_to_bsd(S_IFREG | 0644),
	       mode_linux_to_bsd(S_IFDIR | 0777), mode_linux_to_bsd(S_IFREG | 04755));
	return 0;
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'main.c').write_text(program)
            exe = Path(tmp, 'main')
            subprocess.run([cc, '-o', str(exe), str(Path(tmp, 'main.c'))], check=True, capture_output=True)
            out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout.split()
        self.assertEqual(out, ['120755', '100644', '40777', '104755'])


if __name__ == '__main__':
    unittest.main()
