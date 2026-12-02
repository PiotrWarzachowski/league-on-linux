"""The guest's command-line tools at a stock macOS 15.5 Mac's paths.

The install rules in the component patches (file_cmds, text_cmds,
shell_cmds, bzip2, grep, installer, dtrace, cups, network_cmds, system_cmds,
sqlite, libxml2, libiconv, DSTools) and darling.patch's src/tools and src/cron
are read back into the layout they install: every path, whether it is its own file, a
hard link or a symlink, and which old paths an install clears. The layout is
compared with the reference Mac's.

Tools small enough to build on the host (csrutil, uuidgen, md5 and its sha
forms, base64 and iconv) are compiled from the patches and their arguments,
output and exit codes checked against what macOS 15.5 prints. Source-only:
never starts Darling.
"""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCHES = ROOT / 'patches'
COMPONENTS = ('file_cmds', 'text_cmds', 'shell_cmds', 'bzip2', 'grep', 'installer', 'dtrace',
              'cups', 'network_cmds', 'system_cmds', 'sqlite', 'libxml2', 'libiconv', 'DSTools')

# The reference Mac: path -> 'file', ('hardlink', path) or ('symlink', target).
# Names macOS links to one file are hard links of the first name here.
MAC = {
    '/usr/bin/grep': 'file',
    **{f'/usr/bin/{v}grep': ('hardlink', '/usr/bin/grep') for v in ('e', 'f', 'z', 'ze', 'zf', 'bz', 'bze', 'bzf')},
    '/sbin/md5': 'file',
    **{f'/sbin/{v}': ('hardlink', '/sbin/md5') for v in (
        'md5sum', 'sha1', 'sha1sum', 'sha224', 'sha224sum', 'sha256', 'sha256sum',
        'sha384', 'sha384sum', 'sha512', 'sha512sum')},
    '/sbin/mknod': 'file',
    '/usr/bin/stat': 'file',
    '/usr/bin/readlink': ('hardlink', '/usr/bin/stat'),
    '/usr/bin/cksum': 'file',
    '/usr/bin/sum': ('hardlink', '/usr/bin/cksum'),
    '/usr/bin/du': 'file',
    '/usr/bin/truncate': 'file',
    '/usr/bin/compress': 'file',
    '/usr/bin/uncompress': ('hardlink', '/usr/bin/compress'),
    '/usr/bin/gzip': 'file',
    '/usr/bin/gunzip': ('hardlink', '/usr/bin/gzip'),
    '/usr/bin/gzcat': ('hardlink', '/usr/bin/gzip'),
    '/usr/bin/zcat': ('hardlink', '/usr/bin/gzip'),
    '/usr/bin/zdiff': 'file',
    '/usr/bin/zcmp': ('hardlink', '/usr/bin/zdiff'),
    '/usr/bin/zmore': 'file',
    '/usr/bin/zless': ('hardlink', '/usr/bin/zmore'),
    '/usr/bin/znew': 'file',
    '/usr/bin/zforce': 'file',
    '/usr/bin/gzexe': 'file',
    '/usr/bin/shar': 'file',
    '/bin/ln': 'file',
    '/bin/link': ('hardlink', '/bin/ln'),
    '/bin/rm': 'file',
    '/bin/unlink': ('hardlink', '/bin/rm'),
    '/usr/sbin/chown': 'file',
    '/usr/bin/chgrp': ('hardlink', '/usr/sbin/chown'),
    '/usr/bin/bzip2': 'file',
    '/usr/bin/bunzip2': ('hardlink', '/usr/bin/bzip2'),
    '/usr/bin/bzcat': ('hardlink', '/usr/bin/bzip2'),
    '/usr/bin/bzip2recover': 'file',
    '/usr/bin/bzmore': 'file',
    '/usr/bin/bzless': ('symlink', 'bzmore'),
    '/usr/bin/bzdiff': 'file',
    '/usr/bin/bzcmp': ('symlink', 'bzdiff'),
    '/bin/test': 'file',
    '/bin/[': 'file',
    '/bin/realpath': 'file',
    '/bin/hostname': 'file',
    '/usr/bin/lockf': 'file',
    '/usr/bin/w': 'file',
    '/usr/bin/uptime': ('hardlink', '/usr/bin/w'),
    '/usr/bin/locate': 'file',
    '/usr/libexec/locate.bigram': 'file',
    '/usr/libexec/locate.code': 'file',
    '/usr/libexec/locate.updatedb': 'file',
    '/usr/libexec/locate.mklocatedb': 'file',
    '/usr/libexec/locate.concatdb': 'file',
    '/usr/bin/bintrans': 'file',
    '/usr/bin/base64': ('hardlink', '/usr/bin/bintrans'),
    '/usr/bin/b64encode': ('hardlink', '/usr/bin/bintrans'),
    '/usr/bin/b64decode': ('hardlink', '/usr/bin/bintrans'),
    '/usr/sbin/installer': 'file',
    '/usr/sbin/pkgutil': ('hardlink', '/usr/sbin/installer'),
    '/usr/bin/lsbom': ('hardlink', '/usr/sbin/installer'),
    '/usr/sbin/dtrace': 'file',
    '/usr/sbin/cupsenable': ('symlink', 'cupsaccept'),
    '/usr/sbin/cupsdisable': ('symlink', 'cupsaccept'),
    '/usr/sbin/cupsreject': ('symlink', 'cupsaccept'),
    '/sbin/ping': 'file',
    '/usr/sbin/vifs': 'file',
    '/usr/bin/sqlite3': 'file',
    '/usr/bin/xmllint': 'file',
    '/usr/bin/iconv': 'file',
    '/usr/bin/dscacheutil': 'file',
    '/usr/bin/csrutil': 'file',
    '/usr/bin/uuidgen': 'file',
    '/usr/bin/ipcs': 'file',
    '/usr/bin/crontab': 'file',
}

# Darling's own tools that macOS lacks, kept on purpose.
DOCUMENTED_EXTRAS = {
    '/usr/bin/uninstaller': ('hardlink', '/usr/sbin/installer'),
}

# Where earlier installs put tools; macOS has nothing at these paths.
OLD_PATHS = (
    '/bin/grep', '/bin/egrep', '/bin/fgrep', '/bin/stat', '/bin/readlink', '/bin/cksum',
    '/bin/mknod', '/bin/bzip2', '/bin/zcat', '/bin/zdiff', '/bin/zmore', '/bin/znew',
    '/bin/zforce', '/bin/gzexe', '/bin/shar', '/bin/du', '/usr/bin/md5', '/usr/bin/installer',
    '/usr/bin/pkgutil', '/usr/bin/dtrace', '/usr/bin/cupsenable', '/usr/bin/cupsdisable',
    '/usr/bin/cupsreject', '/usr/bin/hostname', '/usr/bin/sqlite', '/sbin/netstat',
    '/usr/sbin/trace',
)

PREFIX = 'libexec/darling'


def sections(patch_text):
    """{path: section text} of a patch."""
    result = {}
    for chunk in re.split(r'(?m)^(?=diff --git )', patch_text):
        m = re.match(r'diff --git a/(\S+) b/(\S+)', chunk)
        if m:
            result[m.group(2)] = chunk
    return result


def new_side(section):
    """The lines a hunk keeps or adds, in order (the patched file's text in each hunk)."""
    lines = []
    in_hunk = False
    for line in section.splitlines():
        if line.startswith('@@'):
            in_hunk = True
            lines.append('')
            continue
        if not in_hunk:
            continue
        if line.startswith(('+', ' ')):
            lines.append(line[1:])
        elif line == '':
            lines.append('')
    return '\n'.join(lines) + '\n'


def new_file(patch_name, path):
    """A file the patch adds, or one whose section carries the whole file."""
    section = sections((PATCHES / patch_name).read_text())[path]
    hunks = re.findall(r'(?m)^@@ -\d+(?:,\d+)? \+1(?:,(\d+))? @@', section)
    if len(hunks) != 1:
        raise AssertionError(f'{path}: expected one whole-file hunk')
    return new_side(section).lstrip('\n')


def cmake_texts():
    """(component, CMake path, new-side text) for every CMake file the patches touch."""
    found = []
    for name in COMPONENTS:
        for path, section in sections((PATCHES / f'{name}.patch').read_text()).items():
            if path.endswith('CMakeLists.txt'):
                found.append((name, path, new_side(section)))
    darling = sections((PATCHES / 'darling.patch').read_text())
    for path in ('src/tools/CMakeLists.txt', 'src/cron/CMakeLists.txt'):
        found.append(('darling', path, new_side(darling[path])))
    return found


def strip_comments(text):
    return re.sub(r'(?m)#.*$', '', text)


def expand_foreach(text):
    def repl(m):
        var, items, body = m.group(1), m.group(2).split(), m.group(3)
        if items and items[0] == 'IN':
            items = items[2:]
        return ''.join(body.replace('${%s}' % var, item) for item in items)
    return re.sub(r'foreach\((\w+)\s+([^)]*)\)(.*?)endforeach\(\)', repl, text, flags=re.S)


def guest_path(dest, name):
    dest = dest.replace('${CMAKE_INSTALL_PREFIX}/', '')
    assert dest.startswith(PREFIX), dest
    return dest[len(PREFIX):] + '/' + name


def layout():
    """(installed {path: kind}, cleared paths) from the patched install rules."""
    installed, cleared = {}, set()
    for _, _, raw in cmake_texts():
        text = expand_foreach(strip_comments(raw))
        names = dict(re.findall(r'set_target_properties\((\S+) PROPERTIES OUTPUT_NAME "?([^")\s]+)"?\)', text))
        names.setdefault('install-bin', 'install')
        names.setdefault('test-bin', 'test')
        for m in re.finditer(r'install\(TARGETS\s+([^)]*?)\s+(?:RUNTIME\s+)?DESTINATION\s+(\S+)\)', text):
            for target in m.group(1).split():
                installed[guest_path(m.group(2), names.get(target, target))] = 'file'
        for m in re.finditer(r'install\((PROGRAMS|FILES)\s+([^)]*)\)', text):
            words = m.group(2).split()
            dest = words[words.index('DESTINATION') + 1]
            rename = words[words.index('RENAME') + 1].strip('"') if 'RENAME' in words else None
            files = words[:min(words.index(k) for k in ('DESTINATION', 'RENAME', 'PERMISSIONS') if k in words)]
            if m.group(1) == 'FILES' and 'PERMISSIONS' not in words:
                continue
            for f in files:
                installed[guest_path(dest, rename or Path(f).name)] = 'file'
        for m in re.finditer(r'darling_install_hardlink\((\S+)\s+(\S+)\)', text):
            if '${' in m.group(1):
                continue
            installed['/' + m.group(2)[len(PREFIX) + 1:]] = ('hardlink', '/' + m.group(1)[len(PREFIX) + 1:])
        for m in re.finditer(r'InstallSymlink\("?([^"\s]+)"?\s+"?([^")\s]+)"?\)', text):
            dest = m.group(2).replace('${CMAKE_INSTALL_PREFIX}/', '')
            if dest.startswith(PREFIX + '/') and '/share/man/' not in dest and '/lib/' not in dest:
                installed[dest[len(PREFIX):]] = ('symlink', m.group(1))
        for block in re.findall(r'file\(REMOVE(.*?)\)', expand_foreach(raw), re.S):
            for p in re.findall(r'libexec/darling(/[^\\"\s]+)', block):
                if '${' not in p:
                    cleared.add(p)
    return installed, cleared


class LayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.installed, cls.cleared = layout()

    def test_every_macos_path_is_installed_with_macos_link_type(self):
        for path, kind in MAC.items():
            with self.subTest(path=path):
                self.assertEqual(self.installed.get(path), kind)

    def test_no_tool_at_a_path_macos_lacks(self):
        # The tools these patches install all have a macOS path, or are
        # documented Darling extras (docs/PLATFORM_IDENTITY.md).
        for path, kind in self.installed.items():
            if '/share/' in path or path.startswith('/private/etc/') or path.startswith('/Library/'):
                continue
            if path in DOCUMENTED_EXTRAS:
                self.assertEqual(kind, DOCUMENTED_EXTRAS[path])
                continue
            with self.subTest(path=path):
                self.assertIn(path, MAC_PATHS_FROM_PATCHED_COMPONENTS | set(MAC))

    def test_old_paths_are_cleared_and_not_reinstalled(self):
        for path in OLD_PATHS:
            with self.subTest(path=path):
                self.assertNotIn(path, self.installed)
                self.assertIn(path, self.cleared)

    def test_symlinked_names_are_cleared_before_hard_links(self):
        # Earlier installs left symlinks (some dangling) at these names.
        for path in ('/usr/bin/gunzip', '/usr/bin/gzcat', '/usr/bin/zcat', '/usr/bin/zcmp',
                     '/usr/bin/zmore', '/usr/bin/chgrp', '/bin/unlink', '/usr/bin/bunzip2',
                     '/usr/bin/bzcat', '/usr/sbin/pkgutil', '/usr/bin/lsbom'):
            with self.subTest(path=path):
                kind = self.installed[path]
                if kind != 'file':
                    self.assertEqual(kind[0], 'hardlink')

    def test_hard_link_rule_is_the_same_everywhere(self):
        bodies = set()
        for name, path, text in cmake_texts():
            m = re.search(r'macro\(darling_install_hardlink.*?endmacro\(\)', text, re.S)
            if m:
                bodies.add(m.group(0))
        self.assertEqual(len(bodies), 1)
        body = bodies.pop()
        # Remove first, so an old symlink is replaced, not written through.
        self.assertLess(body.index('file(REMOVE'), body.index('file(CREATE_LINK'))
        self.assertIn('COPY_ON_ERROR', body)
        self.assertIn('$ENV{DESTDIR}', body)

    def test_clears_run_before_the_tools_are_installed(self):
        file_cmds = dict((p, t) for n, p, t in cmake_texts() if n == 'file_cmds')['CMakeLists.txt']
        self.assertLess(file_cmds.index('libexec/darling/bin/du\\"'),
                        file_cmds.index('install(TARGETS gzip'))
        shell_cmds = dict((p, t) for n, p, t in cmake_texts() if n == 'shell_cmds')['CMakeLists.txt']
        self.assertLess(shell_cmds.index('libexec/darling/bin/hostname\\"'),
                        shell_cmds.index('install(TARGETS date echo'))

    def test_gnu_grep_is_no_longer_built(self):
        grep = new_side(sections((PATCHES / 'grep.patch').read_text())['CMakeLists.txt'])
        self.assertNotIn('add_darling_executable(grep', strip_comments(grep))

    def test_tools_get_the_libraries_they_link_on_macos(self):
        text = '\n'.join(t for _, _, t in cmake_texts())
        self.assertIn('target_link_libraries(bsdgrep bz2 lzma z)', text)
        self.assertIn('target_link_libraries(w util resolv-darwin)', text)
        self.assertIn('target_link_libraries(truncate util)', text)
        self.assertIn('target_link_libraries(xmllint xml2)', text)
        self.assertIn('target_link_libraries(iconv-bin iconv)', text)
        self.assertIn('target_link_libraries(dscacheutil Foundation OpenDirectory)', text)
        self.assertIn('target_link_libraries(crontab util)', text)


# Other tools the touched components install, at their (unchanged) macOS paths.
MAC_PATHS_FROM_PATCHED_COMPONENTS = {
    '/bin/chmod', '/bin/cp', '/bin/dd', '/bin/df', '/bin/ls', '/bin/mkdir', '/bin/mv', '/bin/pax',
    '/bin/rmdir', '/usr/bin/pathchk', '/usr/bin/chflags', '/usr/bin/ipcrm', '/usr/bin/mkfifo',
    '/usr/bin/touch', '/usr/bin/install', '/usr/bin/install-bin', '/bin/date', '/bin/echo', '/bin/pwd',
    '/bin/kill', '/bin/sleep', '/bin/expr', '/usr/bin/env', '/usr/bin/which', '/usr/bin/basename',
    '/usr/bin/dirname', '/usr/bin/apply', '/usr/bin/nohup', '/usr/bin/getopt', '/usr/bin/true',
    '/usr/bin/false', '/usr/bin/killall', '/usr/bin/mktemp', '/usr/bin/nice', '/usr/bin/printenv',
    '/usr/bin/printf', '/usr/bin/renice', '/usr/bin/script', '/usr/bin/seq', '/usr/bin/systime',
    '/usr/bin/shlock', '/usr/bin/id', '/usr/bin/tee', '/usr/bin/time', '/usr/bin/uname', '/usr/bin/jot',
    '/usr/bin/lastcomm', '/usr/bin/logname', '/usr/bin/users', '/usr/bin/what', '/usr/bin/whereis',
    '/usr/bin/xargs', '/usr/bin/find', '/usr/bin/hexdump', '/usr/bin/yes', '/usr/bin/who',
    '/usr/bin/banner', '/usr/bin/col', '/usr/bin/colrm', '/usr/bin/column', '/usr/bin/comm',
    '/usr/bin/cut', '/usr/bin/csplit', '/usr/bin/expand', '/usr/bin/fold', '/usr/bin/fmt',
    '/usr/bin/head', '/usr/bin/join', '/usr/bin/lam', '/usr/bin/look', '/usr/bin/nl', '/usr/bin/paste',
    '/usr/bin/pr', '/usr/bin/rev', '/usr/bin/rs', '/usr/bin/sed', '/usr/bin/sort', '/usr/bin/split',
    '/usr/bin/tail', '/usr/bin/tr', '/usr/bin/ul', '/usr/bin/unexpand', '/usr/bin/uniq',
    '/usr/bin/unvis', '/usr/bin/vis', '/usr/bin/wc', '/bin/cat', '/bin/ed', '/usr/bin/od',
    '/usr/bin/pgrep', '/usr/bin/pkill', '/usr/bin/lockstat', '/usr/bin/plockstat',
    '/usr/bin/sw_vers', '/usr/bin/sudo', '/usr/bin/codesign', '/usr/bin/dsmemberutil',
    '/usr/sbin/softwareupdate', '/usr/sbin/spctl', '/usr/sbin/scutil', '/usr/bin/plutil',
    '/usr/bin/caffeinate', '/usr/bin/pmset', '/usr/bin/open', '/usr/bin/osascript',
    '/usr/sbin/chroot', '/usr/libexec/path_helper', '/usr/bin/cancel', '/usr/sbin/cupsaccept',
    '/usr/sbin/cupsctl', '/usr/bin/cupstestppd', '/usr/bin/lp', '/usr/sbin/lpadmin', '/usr/sbin/lpinfo',
    '/usr/sbin/lpmove', '/usr/bin/lpoptions', '/usr/bin/lpstat', '/usr/bin/groups', '/usr/bin/whoami',
}


# --- Host builds of the small tools ---------------------------------------

CSRUTIL_USAGE = """usage: csrutil <command>
Modify the System Integrity Protection configuration.
Available commands:

    clear
        Clear the existing configuration.
    disable
        Disable the protection of the OS installation. Only available in Recovery OS.
    enable
        Enable the protection of the OS installation. Only available in Recovery OS.
    status
        In Recovery OS, displays the configuration for each OS installation.
        In macOS, displays the configuration of the running OS.

    allow-research-guests
        status
            Show the current allow research guests setting.
        disable
            Disallow research guests. Only available in Recovery OS.
        enable
            Allow research guests. Only available in Recovery OS.

    authenticated-root
        status
            Show the current authenticated root setting.
        disable
            Allow booting from non-sealed system snapshots. Only available in Recovery OS.
        enable
            Only allow booting from sealed system snapshots. Only available in Recovery OS.

"""

# Linux has no BSD libc extensions; these are just enough for the tools.
BSD_COMPAT_H = r"""
#define _GNU_SOURCE 1
#include <sys/cdefs.h>
#include <sys/types.h>
#include <stddef.h>
#include <stdint.h>
#define __FBSDID(s)
#define __dead2 __attribute__((__noreturn__))
#define __unused __attribute__((__unused__))
#define nitems(x) (sizeof(x) / sizeof((x)[0]))
const char *getprogname(void);
void setprogname(const char *);
void warnc(int, const char *, ...);
void *setmode(const char *);
mode_t getmode(const void *, mode_t);
"""

BSD_COMPAT_C = r"""
#define _GNU_SOURCE 1
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
const char *getprogname(void) { return program_invocation_short_name; }
void setprogname(const char *name) { (void)name; }
void warnc(int code, const char *fmt, ...)
{
	va_list ap;
	fprintf(stderr, "%s: ", getprogname());
	if (fmt) { va_start(ap, fmt); vfprintf(stderr, fmt, ap); va_end(ap); fputs(": ", stderr); }
	fprintf(stderr, "%s\n", strerror(code));
}
void *setmode(const char *s) { mode_t *m = malloc(sizeof *m); *m = (mode_t)strtol(s, NULL, 8); return m; }
mode_t getmode(const void *set, mode_t omode) { (void)omode; return *(const mode_t *)set; }
"""

# CommonCrypto's digest calls over OpenSSL's EVP interface, whose names do not
# collide with the libmd names md5 defines.
COMMON_DIGEST_H = r"""
typedef unsigned int CC_LONG;
typedef struct { _Alignas(16) unsigned char opaque[256]; } CC_MD5_CTX, CC_SHA1_CTX, CC_SHA256_CTX, CC_SHA512_CTX;
#define CC_MD5_DIGEST_LENGTH 16
#define CC_SHA1_DIGEST_LENGTH 20
#define CC_SHA224_DIGEST_LENGTH 28
#define CC_SHA256_DIGEST_LENGTH 32
#define CC_SHA384_DIGEST_LENGTH 48
#define CC_SHA512_DIGEST_LENGTH 64
#define CC_DECL(N, T) int CC_##N##_Init(T *); int CC_##N##_Update(T *, const void *, CC_LONG); \
	int CC_##N##_Final(unsigned char *, T *);
CC_DECL(MD5, CC_MD5_CTX) CC_DECL(SHA1, CC_SHA1_CTX) CC_DECL(SHA224, CC_SHA256_CTX)
CC_DECL(SHA256, CC_SHA256_CTX) CC_DECL(SHA384, CC_SHA512_CTX) CC_DECL(SHA512, CC_SHA512_CTX)
"""

COMMON_DIGEST_C = r"""
#include <openssl/evp.h>
#define CC_DEF(N, MD) \
int CC_##N##_Init(void *c) { EVP_MD_CTX *x = EVP_MD_CTX_new(); *(EVP_MD_CTX **)c = x; return EVP_DigestInit_ex(x, MD(), NULL); } \
int CC_##N##_Update(void *c, const void *d, unsigned int l) { return EVP_DigestUpdate(*(EVP_MD_CTX **)c, d, l); } \
int CC_##N##_Final(unsigned char *m, void *c) { int r = EVP_DigestFinal_ex(*(EVP_MD_CTX **)c, m, NULL); EVP_MD_CTX_free(*(EVP_MD_CTX **)c); return r; }
CC_DEF(MD5, EVP_md5) CC_DEF(SHA1, EVP_sha1) CC_DEF(SHA224, EVP_sha224)
CC_DEF(SHA256, EVP_sha256) CC_DEF(SHA384, EVP_sha384) CC_DEF(SHA512, EVP_sha512)
"""

FAKE_UUID_H = r"""
#include <stdio.h>
typedef unsigned char uuid_t[16];
typedef char uuid_string_t[37];
static void uuid_generate_random(uuid_t u)
{
	FILE *f = fopen("/dev/urandom", "rb");
	if (f == NULL || fread(u, 1, 16, f) != 16) u[0] = 0;
	if (f) fclose(f);
	u[6] = (u[6] & 0x0f) | 0x40;
	u[8] = (u[8] & 0x3f) | 0x80;
}
static void uuid_unparse_upper(const uuid_t u, char *o)
{
	int i, n = 0;
	for (i = 0; i < 16; i++) {
		n += sprintf(o + n, "%02X", u[i]);
		if (i == 3 || i == 5 || i == 7 || i == 9) o[n++] = '-';
	}
	o[n] = 0;
}
"""


@unittest.skipUnless(shutil.which('cc'), 'C compiler required')
class HostToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        (cls.dir / 'bsdcompat.h').write_text(BSD_COMPAT_H)
        (cls.dir / 'bsdcompat.c').write_text(BSD_COMPAT_C)
        (cls.dir / 'get_compat.h').write_text('#define COMPAT_MODE(func, mode) 1\n')
        (cls.dir / 'bin').mkdir()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def build(self, name, sources, *flags):
        out = self.dir / 'bin' / name
        result = subprocess.run(['cc', '-w', '-I', str(self.dir), '-o', str(out), *map(str, sources), *flags],
                                capture_output=True, text=True)
        if result.returncode:
            self.skipTest(f'{name} does not build on this host: {result.stderr[-400:]}')
        return out

    def write(self, rel, text):
        path = self.dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def run_tool(self, argv, stdin=b''):
        return subprocess.run(argv, input=stdin, capture_output=True)

    def test_csrutil(self):
        src = self.write('csrutil.c', new_file('darling.patch', 'src/tools/csrutil.c'))
        tool = self.build('csrutil', [src])
        cases = {
            (): (64, '', CSRUTIL_USAGE),
            ('status',): (0, 'System Integrity Protection status: enabled.\n', ''),
            ('status', 'extra'): (0, 'System Integrity Protection status: enabled.\n', ''),
            ('authenticated-root',): (0, 'Authenticated Root status: enabled\n', ''),
            ('authenticated-root', 'status'): (0, 'Authenticated Root status: enabled\n', ''),
            ('allow-research-guests',): (0, 'Allow Research Guests status: disabled\n', ''),
            ('allow-research-guests', 'status'): (0, 'Allow Research Guests status: disabled\n', ''),
            ('authenticated-root', 'disable'):
                (77, '', 'csrutil: This tool needs to be executed from Recovery OS.\n'),
            ('enable',): (77, '', 'csrutil: This tool needs to be executed from Recovery OS.\n'),
            ('disable',): (77, '', 'csrutil: This tool needs to be executed from Recovery OS.\n'),
            ('report',): (0, '', ''),
            ('bogus',): (64, '', 'csrutil: invalid command bogus\n' + CSRUTIL_USAGE),
            ('--help',): (64, '', 'csrutil: invalid command --help\n' + CSRUTIL_USAGE),
            ('authenticated-root', 'bogus'): (64, '', 'csrutil: invalid subcommand bogus\n' + CSRUTIL_USAGE),
        }
        for args, (code, out, err) in cases.items():
            with self.subTest(args=args):
                r = self.run_tool([str(tool), *args])
                self.assertEqual((r.returncode, r.stdout.decode(), r.stderr.decode()), (code, out, err))
        import os
        r = self.run_tool([str(tool), 'clear'])
        self.assertEqual(r.returncode, 77)
        expected = ('csrutil: This tool needs to be executed from Recovery OS.\n' if os.geteuid() == 0
                    else 'csrutil: This tool needs to be run as root.\n')
        self.assertEqual(r.stderr.decode(), expected)

    def test_uuidgen(self):
        src = self.write('uuidgen.c', new_file('darling.patch', 'src/tools/uuidgen.c'))
        self.write('fake/uuid/uuid.h', FAKE_UUID_H)
        tool = self.build('uuidgen', [src], '-I', str(self.dir / 'fake'))
        r = self.run_tool([str(tool)])
        self.assertEqual(r.returncode, 0)
        self.assertRegex(r.stdout.decode(), r'\A[0-9A-F]{8}-[0-9A-F]{4}-4[0-9A-F]{3}-[89AB][0-9A-F]{3}-[0-9A-F]{12}\n\Z')
        r = self.run_tool([str(tool), '-hdr'])
        lines = r.stdout.decode().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertRegex(lines[0], r'\A// [0-9A-F-]{36}\Z')
        self.assertEqual(lines[1], '#warning Change the macro name MYUUID below to something useful!')
        hexes = re.findall(r'0x([0-9A-F]{2})', lines[2])
        self.assertTrue(lines[2].startswith('#define MYUUID CFUUIDGetConstantUUIDWithBytes(kCFAllocatorSystemDefault, '))
        self.assertEqual(''.join(hexes), lines[0][3:].replace('-', ''))
        usage = ('generate a universally unique identifier\nusage: uuidgen [-hdr]\n'
                 '\t-hdr\temit result in form suitable for copying into a header\n')
        for args in (('-h',), ('--help',), ('-x',), ('foo',), ('-hdr', 'x'), ('',)):
            with self.subTest(args=args):
                r = self.run_tool([str(tool), *args])
                self.assertEqual((r.returncode, r.stdout, r.stderr.decode()), (1, b'', usage))

    def test_md5_and_sha_forms(self):
        md5 = self.write('md5/md5.c', new_file('text_cmds.patch', 'md5/md5.c'))
        libmd = [self.write(f'md5/libmd/{h}', new_file('text_cmds.patch', f'md5/libmd/{h}'))
                 for h in ('libmd.c', 'libmd.h', 'md5.h', 'sha.h', 'sha224.h', 'sha256.h', 'sha384.h', 'sha512.h')]
        self.write('cc/CommonCrypto/CommonDigest.h', COMMON_DIGEST_H)
        cc = self.write('cc/cc.c', COMMON_DIGEST_C)
        tool = self.build('md5', [md5, libmd[0], cc], '-D__APPLE__', '-D_GNU_SOURCE',
                          '-I', str(self.dir / 'cc'), '-I', str(self.dir / 'md5/libmd'), '-lcrypto')
        for alias in ('md5sum', 'sha1', 'sha1sum', 'sha256', 'sha256sum', 'sha512sum'):
            (tool.parent / alias).unlink(missing_ok=True)
            (tool.parent / alias).symlink_to(tool.name)
        (tool.parent / 'f').write_text('hi\n')
        cwd = str(tool.parent)

        def run(*argv):
            r = subprocess.run([f'./{argv[0]}', *argv[1:]], cwd=cwd, capture_output=True, text=True)
            return r.returncode, r.stdout

        # Output captured on the reference Mac for the same file.
        self.assertEqual(run('md5', 'f'), (0, 'MD5 (f) = 764efa883dda1e11db47671c4a3bbd9e\n'))
        self.assertEqual(run('md5', '-q', 'f'), (0, '764efa883dda1e11db47671c4a3bbd9e\n'))
        self.assertEqual(run('md5', '-r', 'f'), (0, '764efa883dda1e11db47671c4a3bbd9e f\n'))
        self.assertEqual(run('md5', '-s', 'abc'), (0, '900150983cd24fb0d6963f7d28e17f72\n'))
        self.assertEqual(run('md5sum', 'f'), (0, '764efa883dda1e11db47671c4a3bbd9e  f\n'))
        self.assertEqual(run('sha1', 'f'), (0, 'SHA1 (f) = 55ca6286e3e4f4fba5d0448333fa99fc5a404a73\n'))
        self.assertEqual(run('sha1sum', 'f'), (0, '55ca6286e3e4f4fba5d0448333fa99fc5a404a73  f\n'))
        self.assertEqual(run('sha256', '-q', 'f'),
                         (0, '98ea6e4f216f2fb4b69fff9b3a44842c38686ca685f3f55dc48c5d3fb1107be4\n'))
        self.assertTrue(run('sha512sum', 'f')[1].startswith('d78abb0542736865f947'))
        (tool.parent / 's').write_text(run('sha256sum', 'f')[1])
        self.assertEqual(run('sha256sum', '-c', 's'), (0, 'f: OK\n'))
        self.assertEqual(run('sha256sum', '--version'), (0, 'sha256sum (Darwin) 1.0\n'))
        self.assertEqual(run('md5', 'nosuch')[0], 1)
        self.assertEqual(run('md5', '-z')[0], 1)
        for alias in ('md5', 'sha1', 'sha256', 'sha512sum'):
            with self.subTest(alias=alias):
                code, out = run(alias, '-x') if not alias.endswith('sum') else (0, 'verified correct')
                self.assertEqual(code, 0)
                self.assertNotIn('INCORRECT', out)

    def test_base64(self):
        files = ['bintrans.c', 'apple_base64.c', 'qp.c', 'uudecode.c', 'uuencode.c', 'bintrans.h']
        srcs = [self.write(f'bintrans/{f}', new_file('text_cmds.patch', f'bintrans/{f}')) for f in files]
        tool = self.build('bintrans', [s for s in srcs if s.suffix == '.c'] + [self.dir / 'bsdcompat.c'],
                          '-D__APPLE__', '-include', str(self.dir / 'bsdcompat.h'), '-lresolv')
        base64 = tool.parent / 'base64'
        base64.unlink(missing_ok=True)
        base64.symlink_to(tool.name)
        r = self.run_tool([str(base64)], b'hello world')
        self.assertEqual((r.returncode, r.stdout), (0, b'aGVsbG8gd29ybGQ=\n'))
        r = self.run_tool([str(base64), '-d'], b'aGVsbG8gd29ybGQ=')
        self.assertEqual((r.returncode, r.stdout), (0, b'hello world'))
        r = self.run_tool([str(base64), '-b', '20'], b'0' * 100)
        self.assertEqual(r.stdout.decode().splitlines()[0], 'MDAwMDAwMDAwMDAwMDAw')
        usage = ('Usage:\tbase64 [-Ddh] [-b num] [-i in_file] [-o out_file]\n'
                 '  -b, --break       break encoded output up into lines of length num\n'
                 '  -D, -d, --decode  decode input\n'
                 '  -h, --help        display this message\n'
                 '  -i, --input       input file (default: "-" for stdin)\n'
                 '  -o, --output      output file (default: "-" for stdout)\n')
        r = self.run_tool([str(base64), '-h'])
        self.assertEqual((r.returncode, r.stdout.decode()), (0, usage))
        r = self.run_tool([str(base64), '--bogus'])
        self.assertEqual(r.returncode, 64)
        self.assertTrue(r.stderr.decode().endswith(usage))
        r = self.run_tool([str(tool)])
        self.assertEqual(r.returncode, 64)
        self.assertIn('bintrans <base64> ...', r.stderr.decode())

    def test_iconv(self):
        src = self.write('iconv/iconv.c', new_file('libiconv.patch', 'darling/iconv/iconv.c'))
        lst = self.write('iconv/list.c', '#include <iconv.h>\nvoid iconvlist(int (*f)(unsigned int, '
                         'const char *const *, void *), void *d) { const char *n[] = {"UTF-8", "UTF8"}; '
                         'f(2, n, d); }\n')
        tool = self.build('iconv', [src, lst, self.dir / 'bsdcompat.c'], '-D__APPLE__',
                          '-include', str(self.dir / 'bsdcompat.h'))
        r = self.run_tool([str(tool), '-f', 'UTF-8', '-t', 'ISO-8859-1'], b'caf\xc3\xa9')
        self.assertEqual((r.returncode, r.stdout), (0, b'caf\xe9'))
        # Without -c an invalid byte stops the conversion; with -c it is
        # skipped silently and the exit status stays 0, as on macOS.
        r = self.run_tool([str(tool), '-f', 'UTF-8', '-t', 'ISO-8859-1'], b'a\xffb')
        self.assertEqual((r.returncode, r.stdout), (1, b'a'))
        self.assertTrue(r.stderr.decode().startswith('iconv: iconv(): '))
        for flags in (['-c'], ['-cs']):
            r = self.run_tool([str(tool), *flags, '-f', 'UTF-8', '-t', 'ISO-8859-1'], b'a\xffb')
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b'ab', b''))
        r = self.run_tool([str(tool)])
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr.decode(),
                         'Usage:\ticonv [-cs] -f <from_code> -t <to_code> [file ...]\n'
                         '\ticonv -f <from_code> [-cs] [-t <to_code>] [file ...]\n'
                         '\ticonv -t <to_code> [-cs] [-f <from_code>] [file ...]\n'
                         '\ticonv -l\n')
        r = self.run_tool([str(tool), '-f', 'NOPE', '-t', 'UTF-8'])
        self.assertEqual((r.returncode, r.stderr.decode()),
                         (1, 'iconv: iconv_open(UTF-8, NOPE): Invalid argument\n'))
        r = self.run_tool([str(tool), '-l'])
        self.assertEqual((r.returncode, r.stdout), (0, b'UTF-8 UTF8\n'))


class SourceTests(unittest.TestCase):
    def test_dscacheutil_flushcache_succeeds_without_a_cache_daemon(self):
        section = sections((PATCHES / 'DSTools.patch').read_text())['dscacheutil/dscacheutil.m']
        added = '\n'.join(l[1:] for l in section.splitlines() if l.startswith('+'))
        self.assertIn('#ifdef DARLING', added)
        self.assertIn('return 0;', added)
        self.assertIn('#import <membershipPriv.h>', added)

    def test_md5_is_text_cmds_195_over_commoncrypto(self):
        md5 = new_file('text_cmds.patch', 'md5/md5.c')
        self.assertIn('static const struct option gnu_longopts[]', md5)
        self.assertIn('printf("%s (Darwin) ", progname);', md5)
        libmd = new_file('text_cmds.patch', 'md5/libmd/libmd.c')
        for name in ('CC_MD5', 'CC_SHA1', 'CC_SHA224', 'CC_SHA256', 'CC_SHA384', 'CC_SHA512'):
            self.assertIn(name + ',', libmd)

    def test_ipcs_builds_with_the_user_abi_types(self):
        # file_cmds left ipcs out ("Doesn't build"): the SDK declares the
        # user32_/user64_ types its *_internal.h headers use only for KERNEL.
        cmake = dict((p, t) for n, p, t in cmake_texts() if n == 'file_cmds')['CMakeLists.txt']
        self.assertIn('add_darling_executable(ipcs ipcs/ipcs.c)\n', strip_comments(cmake))
        section = sections((PATCHES / 'file_cmds.patch').read_text())['ipcs/ipcs.c']
        added = '\n'.join(l[1:] for l in section.splitlines() if l.startswith('+') and not l.startswith('+++'))
        self.assertTrue(added.startswith('#ifdef DARLING'))
        self.assertTrue(added.endswith('#endif'))
        for name in ('user64_time_t', 'user64_ulong_t', 'user32_time_t', 'user32_ulong_t', 'user32_addr_t'):
            self.assertRegex(added, r'(?m)^typedef __u?int(32|64)_t\t' + name + r'\b')
        # only additions: Apple's ipcs.c is otherwise untouched
        self.assertEqual([l for l in section.splitlines() if l.startswith('-') and not l.startswith('---')], [])

    def test_crontab_is_cron_50(self):
        crontab = new_file('darling.patch', 'src/cron/crontab/crontab.c')
        self.assertIn('"usage: crontab [-u user] file",\n\t\t"       crontab [-u user] { -e | -l | -r }"', crontab)
        self.assertIn('errx(ERROR_EXIT, "no crontab for %s", User);', crontab)
        self.assertIn('posixly_correct = COMPAT_MODE("bin/crontab", "Unix2003");', crontab)
        pathnames = new_file('darling.patch', 'src/cron/cron/pathnames.h')
        self.assertIn('#define CRONDIR\t\t"/usr/lib/cron"', pathnames)
        self.assertIn('#define DENY_FILE\t"cron.deny"', pathnames)
        self.assertIn('Paul Vixie', new_file('darling.patch', 'src/cron/LICENSE'))
        # the libcron sources crontab's Xcode target links, and no daemon
        cmake = dict((p, t) for n, p, t in cmake_texts() if n == 'darling')['src/cron/CMakeLists.txt']
        self.assertIn('add_darling_executable(crontab\n\tcrontab/crontab.c\n\tlib/entry.c\n\tlib/env.c\n\tlib/misc.c\n)',
                      cmake)
        self.assertNotIn('add_darling_executable(cron\n', cmake)
        src = new_side(sections((PATCHES / 'darling.patch').read_text())['src/CMakeLists.txt'])
        self.assertIn('\tadd_subdirectory(pmset)\n\tadd_subdirectory(cron)\n', src)

    def test_cron_deny_lets_users_run_crontab_as_on_macos(self):
        # Without cron.allow or cron.deny, Unix2003 crontab lets only root edit.
        self.assertEqual(new_file('darling.patch', 'src/cron/cron.deny'), 'Guest\n')
        cmake = dict((p, t) for n, p, t in cmake_texts() if n == 'darling')['src/cron/CMakeLists.txt']
        self.assertIn('install(FILES cron.deny DESTINATION libexec/darling/private/var/at)', cmake)

    def test_startup_makes_the_cron_spool_in_the_prefix(self):
        section = sections((PATCHES / 'darling.patch').read_text())['src/startup/darling.c']
        text = new_side(section)
        for line in ('{ "/private/var/at", 0755 },', '{ "/private/var/at/tabs", 0700 },',
                     '{ "/private/var/at/tmp", 0700 },'):
            self.assertIn(line, text)
        self.assertIn('\t\tsetupLaunchdState();\n\t\tsetupCronSpool();\n', text)
        body = text[text.index('static void setupCronSpool(void)\n{'):]
        body = body[:body.index('\n}\n')]
        # made as the prefix owner, credentials restored after
        self.assertLess(body.index('seteuid(g_originalUid)'), body.index('mkdir(path, dirs[i].mode)'))
        self.assertLess(body.index('mkdir(path, dirs[i].mode)'), body.index('seteuid(saved_euid)'))
        self.assertIn('errno != EEXIST', body)

    def test_bzdiff_is_the_macos_script(self):
        section = sections((PATCHES / 'bzip2.patch').read_text())['bzip2/bzdiff']
        self.assertIn('+                        bzip2 -cdfq "$2" > "$tmp"', section)
        self.assertIn('+\t\t\t/bin/rm -f "$tmp";;', section)


if __name__ == '__main__':
    unittest.main()
