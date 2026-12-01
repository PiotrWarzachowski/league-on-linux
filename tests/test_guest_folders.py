"""The guest's per-account temporary and cache folders follow macOS's /var/folders layout.

On macOS 15.5 (measured on the reference Mac) confstr(_CS_DARWIN_USER_TEMP_DIR)
is /var/folders/<bucket>/<name>/T/, _CS_DARWIN_USER_CACHE_DIR the same folder's
C/ and _CS_DARWIN_USER_DIR its 0/; the folder also holds X. The 32 characters of
<bucket><name> are the account's UUID and big-endian uid in 5-bit characters
from "0123456789_bcdfghjklmnpqrstvwxyz" (checked against the reference account
on the Mac without copying its values). /var/folders and the bucket are
root:wheel 755, the account folder, 0 and X 755, and T and C 700. A login's
TMPDIR is the T folder.

Darling returned $TMPDIR (/private/tmp) for the temporary folder, ~/.cache for
the cache folder and the home folder for the user folder. dirhelper now builds
the macOS path from mbr_uid_to_uuid and creates the folders, and shellspawn
sets TMPDIR from confstr, as launchd does for a login.
"""
import os
from pathlib import Path
import random
import re
import shutil
import struct
import tempfile
import unittest
import uuid

import test_runtime_compatibility as compat

function = compat.function

ROOT = Path(__file__).resolve().parents[1]
DIRHELPER_C = 'src/libsystem_coreservices/dirhelper.c'
ALPHABET = '0123456789_bcdfghjklmnpqrstvwxyz'
COMPAT_PREFIX = bytes.fromhex('FFFFEEEEDDDDCCCCBBBBAAAA')
# The guest user has no UUID of its own, so Libinfo hands out the compatibility one.
GUEST_FOLDER = '/var/folders/zz/zyxvpxvq6csfxvn_n00001ym0000gn'


def encode(account_uuid, uid):
    bits = ''.join('{:08b}'.format(b) for b in account_uuid + struct.pack('>I', uid))
    return ''.join(ALPHABET[int(bits[i:i + 5], 2)] for i in range(0, len(bits), 5))


def folder(account_uuid, uid):
    name = encode(account_uuid, uid)
    return '/var/folders/%s/%s' % (name[:2], name[2:])


def compat_uuid(uid):
    return COMPAT_PREFIX + struct.pack('>I', uid)


class EncodingTests(unittest.TestCase):
    def test_root_gets_its_well_known_macos_folder(self):
        # Root always has the compatibility UUID on macOS.
        self.assertEqual(folder(compat_uuid(0), 0), '/var/folders/zz/zyxvpxvq6csfxvn_n0000000000000')

    def test_uid_501_ends_like_every_first_macos_account(self):
        account = uuid.uuid4().bytes
        self.assertTrue(folder(account, 501).endswith('0000gn'))
        self.assertTrue(folder(account, 502).endswith('0000gp'))

    def test_launcher_uses_the_guest_account_folder(self):
        self.assertEqual(folder(compat_uuid(501), 501), GUEST_FOLDER)
        launcher = (ROOT / 'tools/run-riot-client.sh').read_text()
        self.assertIn('guest_tmpdir=/private%s/T\n' % GUEST_FOLDER, launcher)
        self.assertIn('guest_ipc="$prefix${XDG_RUNTIME_DIR:-$guest_tmpdir}"', launcher)


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class DirhelperTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched
    run_c = compat.CompatibilityChecks.run_c

    def source(self):
        return self.patched('darling', DIRHELPER_C)

    def test_encoding_matches_macos(self):
        samples = [(compat_uuid(0), 0), (compat_uuid(501), 501), (bytes(16), 0xffffffff)]
        rng = random.Random(15)
        samples += [(bytes(rng.randrange(256) for _ in range(16)), rng.choice((0, 501, 502, 65534)))
                    for _ in range(20)]
        checks = ''.join(
            '\t{ static const unsigned char u[16] = {%s}; _dirhelper_encode(u, %du, out);'
            ' assert(strcmp(out, "%s") == 0); }\n'
            % (', '.join(str(b) for b in u), uid, encode(u, uid)) for u, uid in samples)
        self.run_c(r'''
#include <assert.h>
#include <string.h>
#include <sys/types.h>
static const char encode_chars[] = "''' + ALPHABET + '";\n' + function(self.source(), '_dirhelper_encode') + r'''
int main(void) {
	char out[33];
''' + checks + '''	return 0;
}
''')

    def helpers(self, var_folders):
        source = self.source()
        return (r'''
#ifndef PATH_MAX
#define PATH_MAX 4096
#endif
#include <assert.h>
#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>
#define VAR_FOLDERS "''' + var_folders + r'''"
static const char encode_chars[] = "''' + ALPHABET + r'''";
static const char* dir_suffix = NULL;
static int lookups;
static int lookup_fails;
int mbr_uid_to_uuid(uid_t uid, unsigned char uu[16]) {
	if (lookup_fails) { memset(uu, 0x55, 16); return 5; }
	static const unsigned char prefix[12] = {0xff,0xff,0xee,0xee,0xdd,0xdd,0xcc,0xcc,0xbb,0xbb,0xaa,0xaa};
	lookups++;
	memcpy(uu, prefix, 12);
	uu[12] = uid >> 24; uu[13] = uid >> 16; uu[14] = uid >> 8; uu[15] = uid;
	return 0;
}
''' + ''.join(function(source, name) for name in
              ('_dirhelper_encode', 'make_dir', 'user_folder', 'user_subdir')))

    def test_folders_are_made_with_the_macos_layout(self):
        uid = os.geteuid()
        name = encode(compat_uuid(uid), uid)
        with tempfile.TemporaryDirectory() as root:
            var = os.path.join(root, 'folders')
            base = Path(var) / name[:2] / name[2:]
            self.run_c(self.helpers(var) + r'''
int main(void) {
	char p[PATH_MAX];
	umask(077);
	assert(user_subdir("T", p, sizeof(p)) == p);
	assert(strcmp(p, "''' + str(base) + r'''/T/") == 0);
	assert(user_subdir("C", p, sizeof(p)) == p);
	assert(strcmp(p, "''' + str(base) + r'''/C/") == 0);
	dir_suffix = "com.example.app";
	assert(user_subdir("0", p, sizeof(p)) == p);
	assert(strcmp(p, "''' + str(base) + r'''/0/com.example.app/") == 0);
	char tiny[16];
	assert(user_subdir("T", tiny, sizeof(tiny)) == NULL);
	return 0;
}
''')
            modes = {path: (Path(path).stat().st_mode & 0o777) for path in (
                var, base.parent, base, base / '0', base / 'C', base / 'T', base / 'X',
                base / '0/com.example.app')}
            self.assertEqual(modes, {
                var: 0o755, base.parent: 0o755, base: 0o755, base / '0': 0o755,
                base / 'C': 0o700, base / 'T': 0o700, base / 'X': 0o755,
                base / '0/com.example.app': 0o700})

    def test_a_failed_account_lookup_uses_the_compatibility_uuid(self):
        uid = os.geteuid()
        name = encode(compat_uuid(uid), uid)
        with tempfile.TemporaryDirectory() as root:
            var = os.path.join(root, 'folders')
            self.run_c(self.helpers(var) + r'''
int main(void) {
	char p[PATH_MAX];
	lookup_fails = 1;
	assert(user_subdir("T", p, sizeof(p)) == p);
	assert(strcmp(p, "''' + var + '/' + name[:2] + '/' + name[2:] + r'''/T/") == 0);
	return 0;
}
''')

    def test_existing_folders_keep_their_modes(self):
        with tempfile.TemporaryDirectory() as root:
            var = os.path.join(root, 'folders')
            os.mkdir(var, 0o711)
            os.chmod(var, 0o711)
            self.run_c(self.helpers(var) + r'''
int main(void) {
	char p[PATH_MAX];
	assert(user_subdir("T", p, sizeof(p)) == p);
	assert(user_subdir("T", p, sizeof(p)) == p);
	return 0;
}
''')
            self.assertEqual(Path(var).stat().st_mode & 0o777, 0o711)

    def test_dirhelper_answers_with_the_account_folders(self):
        helper = function(self.source(), '_dirhelper')
        first = helper.index('user_subdir(sub, p, limit)')
        self.assertLess(first, helper.index('switch (which)'))
        for which, sub in (('DIRHELPER_USER_LOCAL', '"0"'), ('DIRHELPER_USER_LOCAL_TEMP', '"T"'),
                           ('DIRHELPER_USER_LOCAL_CACHE', '"C"')):
            self.assertRegex(helper, re.escape(which) + r' \? ' + re.escape(sub))
        # The lock is released on the early return too.
        self.assertEqual(helper.count('pthread_mutex_unlock(&dir_suffix_lock);'), 2)
        self.assertIn('mbr_uid_to_uuid(uid, uu)', function(self.source(), 'user_folder'))
        cmake = self.patched('darling', 'src/libsystem_coreservices/CMakeLists.txt')
        self.assertIn('system_kernel system_info)', cmake)
        # The system layer's folders are root's; the prefix gets its own (linkGuestVar).
        self.assertNotIn('libexec/darling/private/var/folders', self.patched('darling', 'CMakeLists.txt'))

    def test_sessions_get_the_account_temporary_folder_as_tmpdir(self):
        shellspawn = self.patched('darling', 'src/shellspawn/shellspawn.c')
        setup = function(shellspawn, 'setupSessionTempDir')
        self.assertIn('confstr(_CS_DARWIN_USER_TEMP_DIR, path, sizeof(path))', setup)
        self.assertIn('if (getenv("TMPDIR") != NULL)', setup)
        main = function(shellspawn, 'spawnShell')
        self.assertLess(main.index('setuid(ids[0]);'), main.index('setupSessionTempDir();'))
        self.assertLess(main.index('setupSessionTempDir();'), main.index('execv('))
        darling = self.patched('darling', 'src/startup/darling.c')
        env = function(darling, 'setupShellspawnEnv')
        self.assertNotIn('TMPDIR=/private/tmp', env)
        self.assertIn('"TMPDIR",', env)  # the host TMPDIR is still not passed in


if __name__ == '__main__':
    unittest.main()
