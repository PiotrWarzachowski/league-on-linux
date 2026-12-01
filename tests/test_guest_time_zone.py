"""The guest's /etc/localtime names its zone the way macOS does.

On macOS 15.5 (measured on the reference Mac) /etc/localtime links to
/var/db/timezone/zoneinfo/<Region/City>, /var/db/timezone/zoneinfo is a
directory link and /usr/share/zoneinfo links to /var/db/timezone/zoneinfo.
CoreFoundation strips "/var/db/timezone/zoneinfo/" from the /etc/localtime
link to name the system time zone, and ICU (also Chromium's copy) takes the
text after "/zoneinfo/".

Darling linked /etc/localtime to /Volumes/SystemRoot/etc/localtime. libc still
read the right offset through it, but the link held no zone name and the guest
had no /var/db/timezone, where CoreFoundation also loads zone files from, so
CFTimeZoneCopySystem fell back to GMT and ICU to an abbreviation. darling now
writes the macOS link into the prefix each time the container starts.
"""
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import test_runtime_compatibility as compat

function = compat.function

DARLING_C = 'src/startup/darling.c'
CMAKE = 'CMakeLists.txt'
GUEST_ZONEINFO = '/var/db/timezone/zoneinfo/'
DEFAULT_LINK = '/Volumes/SystemRoot/etc/localtime'

HEADERS = r'''
#include <assert.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <unistd.h>
'''


def zone_from_link(link):
    if '/zoneinfo/' not in link:
        return None
    name = link.rsplit('/zoneinfo/', 1)[1]
    for root in ('posix/', 'right/'):
        if name.startswith(root):
            name = name[len(root):]
    if name and '..' not in name and not name.startswith('/') and not name.endswith('/'):
        return name
    return None


def host_zone():
    """The zone darling should find on this host with TZ unset, or None."""
    candidates = []
    for link in ('/etc/localtime', '/run/host/etc/localtime'):
        try:
            candidates.append(os.readlink(link))
        except OSError:
            pass
        candidates.append(os.path.realpath(link))
    try:
        candidates.append('/zoneinfo/' + Path('/etc/timezone').read_text().split()[0])
    except (OSError, IndexError):
        pass
    for link in candidates:
        zone = zone_from_link(link)
        if zone and os.access('/usr/share/zoneinfo/' + zone, os.R_OK):
            return zone
    try:
        content = Path('/etc/localtime').read_bytes()
    except OSError:
        return None
    for root, dirs, files in os.walk('/usr/share/zoneinfo'):
        dirs.sort()
        if root == '/usr/share/zoneinfo':
            dirs[:] = [d for d in dirs if d not in ('posix', 'right')]
            continue
        for name in sorted(files):
            path = os.path.join(root, name)
            if os.path.getsize(path) == len(content) and Path(path).read_bytes() == content:
                return os.path.relpath(path, '/usr/share/zoneinfo')
    return None


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class GuestTimeZoneTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched
    run_c = compat.CompatibilityChecks.run_c

    def source(self):
        return self.patched('darling', DARLING_C)

    def test_zone_name_is_read_from_linux_links(self):
        parse = function(self.source(), 'timeZoneNameFromLink')
        self.run_c(HEADERS + parse + r'''
static void expect(const char* link, const char* name) {
	char out[256];
	if (name == NULL) {
		assert(timeZoneNameFromLink(link, out, sizeof(out)) == -1);
		return;
	}
	assert(timeZoneNameFromLink(link, out, sizeof(out)) == 0);
	assert(strcmp(out, name) == 0);
}
int main(void) {
	expect("/usr/share/zoneinfo/Europe/Warsaw", "Europe/Warsaw");
	expect("../usr/share/zoneinfo/America/New_York", "America/New_York");
	expect("/etc/zoneinfo/Asia/Tokyo", "Asia/Tokyo");                       /* NixOS */
	expect("/nix/store/abc-tzdata/share/zoneinfo/Asia/Tokyo", "Asia/Tokyo");
	expect("/usr/share/zoneinfo/posix/Europe/Berlin", "Europe/Berlin");
	expect("/usr/share/zoneinfo/right/UTC", "UTC");
	expect("/usr/share/zoneinfo/Etc/GMT+5", "Etc/GMT+5");
	expect("/usr/share/zoneinfo/America/Port-au-Prince", "America/Port-au-Prince");
	expect("/run/host/etc/localtime", NULL);
	expect("/usr/share/zoneinfo/", NULL);
	expect("/usr/share/zoneinfo/../../etc/passwd", NULL);
	expect("/usr/share/zoneinfo/Europe/", NULL);
	expect("/usr/share/zoneinfo/Bad Zone", NULL);
	char small[8];
	assert(timeZoneNameFromLink("/usr/share/zoneinfo/Europe/Warsaw", small, sizeof(small)) == -1);
	return 0;
}
''')

    def write_link(self, folder, tz=None):
        source = self.source()
        writer = ''.join(function(source, name) for name in
                         ('timeZoneNameFromLink', 'zoneFromLink', 'matchZoneFile', 'hostTimeZoneName', 'writeTimeZoneLink'))
        set_tz = 'setenv("TZ", "%s", 1);' % tz if tz else 'unsetenv("TZ");'
        self.run_c('#define _GNU_SOURCE\n#include <ftw.h>\n#include <sys/stat.h>\n' + HEADERS + r'''
#define GUEST_ZONEINFO "''' + GUEST_ZONEINFO + r'''"
#define GUEST_DEFAULT_LOCALTIME "''' + DEFAULT_LINK + r'''"
static uid_t g_originalUid;
static gid_t g_originalGid;
static const char* prefix = "''' + folder + r'''";
static const char* g_zoneMatchContent;
static size_t g_zoneMatchSize;
static char g_zoneMatch[256];
''' + writer + r'''
int main(void) {
	g_originalUid = geteuid();
	g_originalGid = getegid();
	''' + set_tz + r'''
	writeTimeZoneLink();
	return 0;
}
''')
        return os.readlink(Path(folder) / 'private/etc/localtime')

    def expected_link(self):
        zone = host_zone()
        if zone and os.access('/usr/share/zoneinfo/' + zone, os.R_OK):
            return GUEST_ZONEINFO + zone
        return DEFAULT_LINK

    def test_prefix_link_follows_the_host_zone(self):
        with tempfile.TemporaryDirectory() as folder:
            etc = Path(folder) / 'private/etc'
            etc.mkdir(parents=True)
            (etc / 'localtime').symlink_to(DEFAULT_LINK)
            self.assertEqual(self.write_link(folder), self.expected_link())
            first = os.lstat(etc / 'localtime').st_ino
            self.assertEqual(self.write_link(folder), self.expected_link())
            # An unchanged link is left in place, and no temporary link is left.
            self.assertEqual(os.lstat(etc / 'localtime').st_ino, first)
            self.assertEqual([p.name for p in etc.iterdir()], ['localtime'])

    def test_tz_names_the_zone_first(self):
        zone = next((z for z in ('Asia/Tokyo', 'America/New_York', 'Etc/UTC')
                     if os.access('/usr/share/zoneinfo/' + z, os.R_OK)), None)
        if zone is None:
            self.skipTest('no zone files on this host')
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'private/etc').mkdir(parents=True)
            self.assertEqual(self.write_link(folder, ':' + zone), GUEST_ZONEINFO + zone)
            # A POSIX rule names no zone file; the host link is used instead.
            self.assertEqual(self.write_link(folder, 'CET-1CEST'), self.expected_link())

    def test_link_is_created_in_a_new_prefix(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'private/etc').mkdir(parents=True)
            self.assertEqual(self.write_link(folder), self.expected_link())

    def test_link_is_written_when_the_container_starts(self):
        source = self.source()
        self.assertIn('#define GUEST_ZONEINFO "/var/db/timezone/zoneinfo/"', source)
        self.assertIn('writeTimeZoneLink();', function(source, 'setupPrefix'))
        main = function(source, 'main')
        start = main.index('if (pidInit == 0)')
        self.assertLess(start, main.index('writeTimeZoneLink();'))
        self.assertLess(main.index('writeTimeZoneLink();'), main.index('spawnInitProcess();'))
        writer = function(source, 'writeTimeZoneLink')
        self.assertLess(writer.index('seteuid(g_originalUid);'), writer.index('symlink('))
        self.assertIn('rename(tmp, path)', writer)
        # The guest reads the zone files through /Volumes/SystemRoot, so only a
        # zone the host has gets named.
        self.assertIn('access(host, R_OK) == 0', writer)

    def test_guest_root_has_the_macos_zoneinfo_links(self):
        cmake = self.patched('darling', CMAKE)
        self.assertIn('/libexec/darling/private/var/db/timezone', cmake)
        self.assertIn('/Volumes/SystemRoot/usr/share/zoneinfo \\"\\${_darling_timezone}/zoneinfo\\"', cmake)
        self.assertIn('InstallSymlink(/var/db/timezone/zoneinfo '
                      '${CMAKE_INSTALL_PREFIX}/libexec/darling/usr/share/zoneinfo)', cmake)


if __name__ == '__main__':
    unittest.main()
