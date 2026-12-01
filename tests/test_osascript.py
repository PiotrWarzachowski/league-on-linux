"""osascript and Finder's reveal, for the AppleScript Riot's League client runs.

LeagueClient shows a saved Highlights clip in Finder by running
/usr/bin/osascript with `tell application "Finder"` / `reveal POSIX file
"<path>"` (its strings also name the failures it reports when the process
cannot start, times out or has no exit code). Darling had no osascript, and
NSWorkspace's activateFileViewerSelectingURLs: and selectFile:... (which
Electron's shell.showItemInFolder uses) were unimplemented, as was `open -R`.

LaunchServices now reveals files in the host's file manager through
org.freedesktop.FileManager1.ShowItems, falling back to opening the folder
with xdg-open; osascript, open -R and NSWorkspace all use it. osascript
compiles the whole script before it runs anything, as AppleScript does, and
reports errors in osascript's "<start>:<end>: <kind> error: ... (<number>)"
form with AppleScript's error numbers.
"""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import test_runtime_compatibility as compat

ROOT = Path(__file__).resolve().parents[1]
TOOLS = 'src/tools/'
LS = 'src/frameworks/CoreServices/src/LaunchServices/'

HARNESS = r'''
#include "osa_script.h"
#include <stdio.h>
#include <string.h>

static int perform(const struct osa_action* a, void* context, struct osa_error* e) {
	(void) context; (void) e;
	printf("%s|%s|%s\n", a->command == OSA_REVEAL ? "reveal" : "activate",
		a->application ? a->application : "-", a->path ? a->path : "-");
	return 0;
}

int main(void) {
	static char script[65536];
	struct osa_error error;
	char message[1024];
	size_t n = fread(script, 1, sizeof(script) - 1, stdin);
	script[n] = '\0';
	if (osa_run(script, perform, NULL, &error) < 0) {
		osa_format_error(&error, message, sizeof(message));
		printf("ERROR %s\n", message);
		return 1;
	}
	return 0;
}
'''


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class OsascriptTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        folder = Path(cls.folder.name)
        checks = cls('test_league_reveal_script')
        for name in ('osa_script.c', 'osa_script.h'):
            (folder / name).write_text(checks.patched('darling', TOOLS + 'osascript/' + name))
        (folder / 'harness.c').write_text(HARNESS)
        cls.binary = folder / 'harness'
        subprocess.run(['cc', '-std=c11', '-D_DEFAULT_SOURCE', '-Wall', '-Werror', '-I', str(folder),
                        str(folder / 'harness.c'), str(folder / 'osa_script.c'), '-o', str(cls.binary)],
                       check=True, capture_output=True, text=True)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def run_script(self, script):
        result = subprocess.run([str(self.binary)], input=script, capture_output=True, text=True, timeout=10)
        return result.returncode, result.stdout.splitlines()

    def test_league_reveal_script(self):
        code, out = self.run_script(
            'tell application "Finder"\n'
            'reveal POSIX file "/Users/pedro/Documents/League of Legends/Highlights/clip 1.webm"\n'
            'activate\n'
            'end tell\n')
        self.assertEqual(code, 0)
        self.assertEqual(out, [
            'reveal|Finder|/Users/pedro/Documents/League of Legends/Highlights/clip 1.webm',
            'activate|Finder|-'])

    def test_other_forms_of_the_same_statement(self):
        for script in (
            'tell application "Finder" to reveal POSIX file "/a b"',
            'tell application "Finder" to reveal (POSIX file "/a b") as alias',
            'tell application "Finder" to select "/a b" as POSIX file',
            'tell application "Finder" to reveal POSIX file "/a b" as alias',
            'tell application "Finder"\n  -- a comment\n  REVEAL ¬\n    POSIX file "/a b" # trailing\nend',
            '(* block (* nested *) comment *)\ntell application "Finder"\r\nreveal POSIX file "/a b"\r\nend tell',
        ):
            with self.subTest(script=script):
                self.assertEqual(self.run_script(script), (0, ['reveal|Finder|/a b']))
                self.assertEqual(self.run_script(script.replace('Finder', 'finder')), (0, ['reveal|finder|/a b']))

    def test_string_escapes(self):
        self.assertEqual(self.run_script('tell application "Finder" to reveal POSIX file "/q\\"x\\\\y"'),
                         (0, ['reveal|Finder|/q"x\\y']))

    def test_activate_forms(self):
        self.assertEqual(self.run_script('activate application "Finder"\ntell application "Riot Client" to activate'),
                         (0, ['activate|Finder|-', 'activate|Riot Client|-']))

    def test_a_syntax_error_runs_nothing(self):
        code, out = self.run_script('tell application "Finder"\nreveal POSIX file "/a"\nmake new folder\nend tell')
        self.assertEqual(code, 1)
        self.assertEqual(len(out), 1)
        self.assertRegex(out[0], r'^ERROR \d+:\d+: syntax error: .*“make”.* \(-2741\)$')

    def test_syntax_errors(self):
        for script, text in (
            ('tell application "Finder"\nreveal POSIX file "/a"', 'end tell'),
            ('end tell', 'end of script'),
            ('tell application "Finder" to', 'end of line'),
            ('tell application "Finder" to reveal POSIX file "/a', '"'),
            ('tell application "Finder" to reveal POSIX file "/a" extra', 'extra'),
            ('(* never closed', '*)'),
        ):
            with self.subTest(script=script):
                code, out = self.run_script(script)
                self.assertEqual(code, 1)
                self.assertIn(text, out[0])
                self.assertIn('syntax error', out[0])
                self.assertTrue(out[0].endswith('(-2741)'))

    def test_execution_errors_stop_at_the_failing_statement(self):
        code, out = self.run_script('tell application "Finder" to activate\nreveal POSIX file "/a"')
        self.assertEqual(code, 1)
        self.assertEqual(out[0], 'activate|Finder|-')
        self.assertRegex(out[1], r'^ERROR \d+:\d+: execution error: «script» doesn’t understand '
                                 r'the “reveal” message\. \(-1708\)$')
        code, out = self.run_script('tell application "Safari" to reveal POSIX file "/a"')
        self.assertIn('Safari got an error', out[0])
        code, out = self.run_script('tell application "Finder" to reveal POSIX file "relative"')
        self.assertIn('(-1728)', out[0])

    def test_osascript_program(self):
        main = self.patched('darling', TOOLS + 'osascript/osascript.c')
        # Each -e is a line; without -e the program file or stdin is the script.
        self.assertIn("joined[old++] = '\\n';", main)
        self.assertIn('getopt(argc, argv, "e:l:is:")', main)
        self.assertIn('strcasecmp(optarg, "AppleScript") != 0', main)
        self.assertIn('_LSRevealURLsOnHost(urls)', main)
        # A missing file fails like Finder, before the file manager is asked.
        self.assertLess(main.index('stat(action->path, &st) != 0'), main.index('_LSRevealURLsOnHost(urls)'))
        cmake = self.patched('darling', TOOLS + 'CMakeLists.txt')
        self.assertIn('add_darling_executable(osascript osascript/osascript.c osascript/osa_script.c)', cmake)
        self.assertIn('install(TARGETS osascript DESTINATION libexec/darling/usr/bin)', cmake)
        manifest = json.loads((ROOT / 'upstream/manifest.json').read_text())
        main_component = next(c for c in manifest['components'] if c['path'] == '.')
        for name in ('osascript.c', 'osa_script.c', 'osa_script.h'):
            self.assertIn(TOOLS + 'osascript/' + name, main_component['new_files'])


FAKE_BUS = r'''
#include "LSHostOpenBus.h"
#include <assert.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static char log_text[8192];
static int fail_show_items;
static void note(const char* format, ...) {
	va_list ap;
	size_t used = strlen(log_text);
	va_start(ap, format);
	vsnprintf(log_text + used, sizeof(log_text) - used, format, ap);
	va_end(ap);
}
static int bus_new(void** ret) { *ret = (void*) 1; return 0; }
static int set_address(void* b, const char* a) { (void) b; (void) a; return 0; }
static int set_client(void* b, int c) { (void) b; (void) c; return 0; }
static int start(void* b) { (void) b; return 0; }
static void* close_bus(void* b) { (void) b; return NULL; }
static const char* member;
static int new_call(void* b, void** m, const char* d, const char* p, const char* i, const char* name) {
	(void) b; (void) p; (void) i;
	member = name;
	*m = (void*) 2;
	note("call %s %s\n", d, name);
	return 0;
}
static int append(void* m, const char* types, ...) {
	va_list ap;
	(void) m;
	va_start(ap, types);
	if (strcmp(types, "s") == 0) note("s=%s\n", va_arg(ap, const char*));
	else if (strcmp(types, "ss") == 0) { const char* a = va_arg(ap, const char*); note("ss=%s,%s\n", a, va_arg(ap, const char*)); }
	else if (strcmp(types, "(sv)(sv)(sv)(sv)") == 0) {
		for (int i = 0; i < 3; i++) { va_arg(ap, const char*); va_arg(ap, const char*); va_arg(ap, const char*); }
		va_arg(ap, const char*); va_arg(ap, const char*); va_arg(ap, int);
		const char* exe = va_arg(ap, const char*); va_arg(ap, int);
		const char* argv0 = va_arg(ap, const char*);
		note("exec=%s %s %s\n", exe, argv0, va_arg(ap, const char*));
	}
	va_end(ap);
	return 0;
}
static int append_strv(void* m, char** l) { (void) m; for (; *l; l++) note("uri=%s\n", *l); return 0; }
static int open_container(void* m, char t, const char* c) { (void) m; (void) t; (void) c; return 0; }
static int close_container(void* m) { (void) m; return 0; }
static int call_bus(void* b, void* m, uint64_t u, struct ls_host_bus_error* e, void** r) {
	(void) b; (void) m; (void) u; (void) e;
	*r = NULL;
	if (strcmp(member, "ShowItems") == 0 && fail_show_items) return fail_show_items;
	return 0;
}
static void* unref(void* m) { (void) m; return NULL; }
static void error_free(struct ls_host_bus_error* e) { (void) e; }
static char* get_env(const char* n) { (void) n; return NULL; }
static unsigned int get_uid(void) { return 1000; }
static int host_access(const char* p, int mode) { (void) mode; return strcmp(p, "/usr/bin/xdg-open") == 0 ? 0 : -1; }

int main(void) {
	struct ls_host_api api = {
		bus_new, set_address, set_client, start, close_bus, new_call, append, append_strv,
		open_container, close_container, call_bus, unref, error_free, get_env, get_uid, host_access,
		"/run/user", 0 };
	char uri[256];
	const char* paths[] = { "/home/p/.darling/Users/p/Highlights/a b#1.webm", "/home/p/x" };
	int method = 0;

	assert(_LSHostFileURI("/a b/\xc5\xbc#?%.webm", uri, sizeof(uri)) == 0);
	assert(strcmp(uri, "file:///a%20b/%C5%BC%23%3F%25.webm") == 0);
	assert(_LSHostFileURI("relative", uri, sizeof(uri)) < 0);
	assert(_LSHostFileURI("/bad\nname", uri, sizeof(uri)) < 0);
	assert(_LSHostFileURI("/abcdef", uri, 10) < 0);

	assert(_LSHostRevealPaths(&api, paths, 2, &method) == 0);
	assert(method == LS_HOST_OPEN_VIA_FILE_MANAGER);
	printf("%s--\n", log_text);
	log_text[0] = '\0';

	fail_show_items = -2;
	assert(_LSHostRevealPaths(&api, paths, 1, &method) == 0);
	assert(method == LS_HOST_OPEN_VIA_SYSTEMD);
	printf("%s--\n", log_text);
	log_text[0] = '\0';

	fail_show_items = -110;
	assert(_LSHostRevealPaths(&api, paths, 1, &method) == -110);
	printf("%s--\n", log_text);

	assert(_LSHostRevealPaths(&api, paths, 0, NULL) < 0);
	return 0;
}
'''


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class HostRevealTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched

    def test_file_manager_then_folder_fallback(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            for file in ('LSHostOpenBus.c', 'LSHostOpenBus.h'):
                (folder / file).write_text(self.patched('darling', LS + file))
            (folder / 'check.c').write_text(FAKE_BUS)
            subprocess.run(['cc', '-std=gnu11', '-Wall', '-I', str(folder), str(folder / 'check.c'),
                            str(folder / 'LSHostOpenBus.c'), '-o', str(folder / 'check')],
                           check=True, capture_output=True, text=True)
            result = subprocess.run([str(folder / 'check')], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        shown, fallback, timed_out = result.stdout.split('--\n')[:3]
        self.assertEqual(shown, 'call org.freedesktop.FileManager1 ShowItems\n'
                                'uri=file:///home/p/.darling/Users/p/Highlights/a%20b%231.webm\n'
                                'uri=file:///home/p/x\n'
                                's=\n')
        # No file manager: xdg-open the folder that holds the file.
        self.assertIn('call org.freedesktop.systemd1 StartTransientUnit\n', fallback)
        self.assertIn('exec=/usr/bin/xdg-open xdg-open file:///home/p/.darling/Users/p/Highlights\n', fallback)
        # A file manager that timed out may still show it: nothing else is started.
        self.assertNotIn('systemd1', timed_out)

    def test_guest_paths_become_host_paths(self):
        glue = self.patched('darling', LS + 'LSHostOpen.c')
        self.assertIn('__darling_vchroot_expand(guest, out)', glue)
        self.assertIn('_LSHostRevealPaths(api, list, (unsigned long) count, NULL)', glue)
        self.assertIn('OSStatus _LSRevealURLsOnHost(CFArrayRef urls);', self.patched('darling', LS + 'LSHostOpen.h'))

    def test_open_r_and_nsworkspace_reveal(self):
        open_tool = self.patched('darling', TOOLS + 'open.m')
        self.assertIn('if (header || readStdin)', open_tool)
        self.assertIn('The file %s does not exist.', open_tool)
        self.assertIn('_LSRevealURLsOnHost((CFArrayRef) filenames)', open_tool)
        workspace = self.patched('cocotron', 'AppKit/MacWorkspace.m')
        reveal = workspace.split('- (void) activateFileViewerSelectingURLs:', 1)[1].split('\n}', 1)[0]
        self.assertIn('_LSRevealURLsOnHost((CFArrayRef) fileURLs);', reveal)
        self.assertNotIn('NSUnimplementedMethod', reveal)
        select = workspace.split('- (BOOL) selectFile: (NSString *) path', 1)[1].split('\n}', 1)[0]
        self.assertIn('_LSRevealURLsOnHost((CFArrayRef) urls) == noErr', select)
        self.assertNotIn('NSUnimplementedMethod', select)


if __name__ == '__main__':
    unittest.main()
