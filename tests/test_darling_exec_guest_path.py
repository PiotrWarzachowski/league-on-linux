"""`darling exec` and the working directory use the macOS path of a file inside
the prefix (/Users/..., /Applications/...), not /Volumes/SystemRoot/<host path>,
so a program's argv[0] and executable path read as they do on a Mac."""
import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / 'patches/darling.patch').read_text()


def darling_c_section():
    match = re.search(r'^diff --git a/src/startup/darling\.c b/src/startup/darling\.c\n(.*?)(?=^diff --git |\Z)',
                      PATCH, re.S | re.M)
    if not match:
        raise AssertionError('darling.c is not in darling.patch')
    return match.group(1)


def helper_source():
    added = '\n'.join(line[1:] for line in darling_c_section().splitlines()
                      if line.startswith('+') and not line.startswith('+++'))
    match = re.search(r'static char\* guestPathForHostPath\(const char\* hostPath\)\n\{.*?\n\}\n', added, re.S)
    if not match:
        raise AssertionError('guestPathForHostPath is not in the darling.c section')
    return match.group(0)


class DarlingExecGuestPathTests(unittest.TestCase):
    def test_exec_and_working_directory_use_the_helper(self):
        section = darling_c_section()
        self.assertIn('+\t\tfullPath = guestPathForHostPath(path);', section)
        self.assertIn('+\tchar* guestDir = guestPathForHostPath(g_workingDirectory);', section)
        self.assertIn('-\tsnprintf(buffer2, sizeof(buffer2), SYSTEM_ROOT "%s", g_workingDirectory);', section)

    @unittest.skipUnless(shutil.which('cc'), 'needs a C compiler')
    def test_helper_maps_prefix_paths_to_guest_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / 'prefix'
            (prefix / 'Users/someone/Riot Games').mkdir(parents=True)
            link = Path(tmp) / 'prefix-link'
            link.symlink_to(prefix)
            source = Path(tmp) / 'probe.c'
            source.write_text(textwrap.dedent('''\
                #define _GNU_SOURCE
                #include <limits.h>
                #include <stdio.h>
                #include <stdlib.h>
                #include <string.h>
                #define SYSTEM_ROOT "/Volumes/SystemRoot"
                char *prefix;
                ''') + helper_source() + textwrap.dedent('''\
                int main(int argc, char** argv)
                {
                    prefix = argv[1];
                    for (int i = 2; i < argc; i++) {
                        char* out = guestPathForHostPath(argv[i]);
                        puts(out);
                        free(out);
                    }
                    return 0;
                }
                '''))
            binary = Path(tmp) / 'probe'
            subprocess.run(['cc', '-o', str(binary), str(source)], check=True)
            real = os.path.realpath(prefix)
            inputs = [
                real + '/Users/someone/Riot Games/Riot Client.app/Contents/MacOS/RiotClientServices',
                real,
                real + 'x/Users/other',
                '/home/someone/Desktop',
            ]
            for configured in (str(link), str(prefix) + '/'):
                result = subprocess.run([str(binary), configured, *inputs], check=True,
                                        capture_output=True, text=True).stdout.splitlines()
                self.assertEqual(result, [
                    '/Users/someone/Riot Games/Riot Client.app/Contents/MacOS/RiotClientServices',
                    '/',
                    '/Volumes/SystemRoot' + real + 'x/Users/other',
                    '/Volumes/SystemRoot/home/someone/Desktop',
                ])


if __name__ == '__main__':
    unittest.main()
