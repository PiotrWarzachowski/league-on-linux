"""listxattr/flistxattr show a Darwin caller only the names it can address.

On the reference Mac (macOS 15.5) `ls -la /Volumes` shows no "@" on . and ..
In the guest, overlayfs had marked copied-up directories with
user.overlay.impure and user.overlay.origin, and listxattr passed every Linux
name through (flistxattr did not even remove the "user." prefix), so `ls`
printed "@" while `xattr` printed nothing. The listing now keeps only the
"user." names minus overlayfs bookkeeping, removes the prefix, and answers a
size query with the filtered length.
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
NAME_H = BASE + 'include/conversion/xattr/name.h'
LIST_C = BASE + 'src/xnu_syscall/bsd/impl/xattr/listxattr.c'
FLIST_C = BASE + 'src/xnu_syscall/bsd/impl/xattr/flistxattr.c'


def section(path):
    match = re.search(r'^diff --git a/%s b/%s\n(.*?)(?=^diff --git |\Z)' % (re.escape(path), re.escape(path)),
                      PATCH, re.S | re.M)
    if not match:
        raise AssertionError('%s is not in xnu.patch' % path)
    return match.group(1)


def added(path):
    return '\n'.join(line[1:] for line in section(path).splitlines()
                     if line.startswith('+') and not line.startswith('+++'))


def new_file(path):
    # name.h is a new file in the patch, so its added lines are the whole file.
    return added(path) + '\n'


HARNESS = r'''
#include <stdio.h>
#include <string.h>
static long errno_linux_to_bsd(long e) { return e; }
#include "name.h"

static void show(const char* buf, unsigned long len)
{
	unsigned long i;
	for (i = 0; i < len; i++)
		putchar(buf[i] ? buf[i] : '|');
	putchar('\n');
}

int main(void)
{
	char a[] = "user.overlay.impure\0user.overlay.origin\0security.selinux\0";
	show(a, xattr_names_to_bsd(a, sizeof(a) - 1));

	char b[] = "user.com.apple.quarantine\0trusted.x\0user.overlay.redirect\0user.org.chromium.crashpad\0";
	show(b, xattr_names_to_bsd(b, sizeof(b) - 1));

	char c[] = "user.com.apple.FinderInfo\0";
	char out[64];
	printf("%ld\n", xattr_list_copy_out(c, sizeof(c) - 1, 0, 0));
	char d[] = "user.com.apple.FinderInfo\0";
	printf("%ld\n", xattr_list_copy_out(d, sizeof(d) - 1, out, 4));
	char e[] = "user.com.apple.FinderInfo\0";
	long n = xattr_list_copy_out(e, sizeof(e) - 1, out, sizeof(out));
	printf("%ld ", n);
	show(out, (unsigned long) n);
	return 0;
}
'''


class XattrListingTests(unittest.TestCase):
    def test_filter_keeps_only_addressable_user_names(self):
        cc = shutil.which('cc') or shutil.which('clang') or shutil.which('gcc')
        if not cc:
            self.skipTest('no C compiler')
        header = new_file(NAME_H).replace('#include <darling/emulation/conversion/errno.h>\n', '')
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, 'name.h').write_text(header)
            Path(tmp, 'main.c').write_text(HARNESS)
            exe = Path(tmp, 'main')
            subprocess.run([cc, '-std=c99', '-o', str(exe), str(Path(tmp, 'main.c'))], check=True,
                           capture_output=True)
            lines = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout.splitlines()
        self.assertEqual(lines, [
            '',                                          # overlayfs and security names only: nothing to show
            'com.apple.quarantine|org.chromium.crashpad|',
            '21',                                        # size query gets the filtered length
            '-34',                                       # ERANGE when the filtered list does not fit
            '21 com.apple.FinderInfo|',
        ])

    def test_both_list_calls_filter_through_a_scratch_buffer(self):
        for path in (LIST_C, FLIST_C):
            text = added(path)
            with self.subTest(path=path):
                self.assertIn('char tmp[XATTR_LIST_TMP];', text)
                self.assertIn('return xattr_list_copy_out(tmp, lret, namebuf, size);', text)
                # A list longer than the scratch buffer is still filtered in place.
                self.assertIn('if (lret == -LINUX_ERANGE) {', text)
                self.assertIn('lret = (long) xattr_names_to_bsd(namebuf, (unsigned long) lret);', text)
                self.assertIn('#include <darling/emulation/conversion/xattr/name.h>', PATCH)

    def test_names_are_still_mapped_into_user_on_the_way_in(self):
        self.assertIn('out[0] = \'u\'; out[1] = \'s\'; out[2] = \'e\'; out[3] = \'r\'; out[4] = \'.\';',
                      new_file(NAME_H))


if __name__ == '__main__':
    unittest.main()
