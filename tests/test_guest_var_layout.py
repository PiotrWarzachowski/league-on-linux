"""The prefix's /var is the macOS link to private/var.

On macOS /var, /etc and /tmp link to private/var, private/etc and private/tmp.
The runtime's system layer has those links, but Darling created a /var
directory in every new prefix, and in the overlay that directory hid the link:
the guest's /var held only empty, log, run and tmp, while /private/var held
db and the rest, so /var/db/timezone and /var/folders did not exist. darling
now merges the prefix's /var into private/var and replaces it with the link
each time the container starts, and makes private/var/folders in the prefix
so the guest user can create account folders in it.
"""
import os
from pathlib import Path
import shutil
import socket
import tempfile
import unittest

import test_runtime_compatibility as compat

function = compat.function

DARLING_C = 'src/startup/darling.c'


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class GuestVarLayoutTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched
    run_c = compat.CompatibilityChecks.run_c

    def source(self):
        return self.patched('darling', DARLING_C)

    def link(self, folder):
        source = self.source()
        self.run_c(r'''
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>
#define GUEST_VAR_LINK "private/var"
static uid_t g_originalUid;
static gid_t g_originalGid;
static const char* prefix = "''' + folder + r'''";
''' + function(source, 'mergeVarTree') + function(source, 'linkGuestVar') + r'''
int main(void) {
	g_originalUid = geteuid();
	g_originalGid = getegid();
	linkGuestVar();
	return 0;
}
''')

    def test_old_prefix_is_merged_and_linked(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            var, private = root / 'var', root / 'private/var'
            for path in ('empty/Library/Keychains', 'tmp/launchd', 'run', 'log'):
                (var / path).mkdir(parents=True)
            (var / 'tmp/launchd/sock').write_text('')
            (var / 'run/memberd.pid').write_text('1\n')
            (var / 'run/utmpx').write_text('old')
            listener = socket.socket(socket.AF_UNIX)
            listener.bind(str(var / 'run/shellspawn.sock'))
            listener.close()
            for path in ('db/launchd.db', 'log', 'run'):
                (private / path).mkdir(parents=True)
            (private / 'log/dserver.log').write_text('kept')
            (private / 'run/utmpx').write_text('new')

            self.link(folder)

            self.assertEqual(os.readlink(var), 'private/var')
            self.assertTrue((private / 'empty/Library/Keychains').is_dir())
            self.assertTrue((private / 'tmp/launchd/sock').is_file())
            self.assertEqual((private / 'run/memberd.pid').read_text(), '1\n')
            self.assertTrue((private / 'run/shellspawn.sock').is_socket())
            # Left over from the last container: the private/var copy wins.
            self.assertEqual((private / 'run/utmpx').read_text(), 'new')
            self.assertEqual((private / 'log/dserver.log').read_text(), 'kept')
            self.assertTrue((private / 'db/launchd.db').is_dir())
            self.assertTrue((private / 'folders').is_dir())
            self.assertEqual(sorted(p.name for p in root.iterdir()), ['private', 'var'])

            # Running again changes nothing.
            first = os.lstat(var).st_ino
            self.link(folder)
            self.assertEqual(os.lstat(var).st_ino, first)

    def test_a_clash_outside_run_leaves_everything_in_place(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'var/log').mkdir(parents=True)
            (root / 'var/tmp').mkdir()
            (root / 'var/tmp/a').write_text('a')
            (root / 'var/log/system.log').write_text('var')
            (root / 'private/var/log').mkdir(parents=True)
            (root / 'private/var/log/system.log').write_text('private')
            self.link(folder)
            self.assertTrue((root / 'var').is_dir() and not (root / 'var').is_symlink())
            self.assertEqual((root / 'var/log/system.log').read_text(), 'var')
            self.assertEqual((root / 'var/tmp/a').read_text(), 'a')
            self.assertFalse((root / 'private/var/tmp').exists())

    def test_new_prefix_gets_the_link(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'private').mkdir()
            self.link(folder)
            self.assertEqual(os.readlink(Path(folder) / 'var'), 'private/var')
            self.assertTrue((Path(folder) / 'private/var/folders').is_dir())

    def test_runs_before_the_container_starts(self):
        source = self.source()
        setup = function(source, 'setupPrefix')
        self.assertIn('linkGuestVar();', setup)
        self.assertNotIn('"/var",', setup)
        self.assertIn('"/private/var/run",', setup)
        main = function(source, 'main')
        start = main.index('if (pidInit == 0)')
        self.assertLess(start, main.index('linkGuestVar();'))
        self.assertLess(main.index('linkGuestVar();'), main.index('writeTimeZoneLink();'))
        self.assertLess(main.index('linkGuestVar();'), main.index('spawnInitProcess();'))


if __name__ == '__main__':
    unittest.main()
