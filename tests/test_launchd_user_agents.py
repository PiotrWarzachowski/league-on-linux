"""Per-user LaunchAgents and ServiceManagement behave as on macOS 15.5.

Measured on the reference Mac with throwaway com.example.rclol.test.* agents:

- At login launchd loads ~/Library/LaunchAgents into gui/<uid>, skipping the
  disabled ones. Darling's launchd only bootstrapped the system daemons, so
  an agent an application registered (Riot Client writes a WatchPaths agent)
  was gone in the next session. darling now runs `launchctl load -D user` as
  the guest user once per container start, before the session's program.
- A user's agent runs as that user (launchd ignores UserName/GroupName outside
  the system domain). Darling's single launchd is root, so it ran as uid 0.
- `bootstrap|bootout gui/<uid>`, `enable|disable`, `print gui/<uid>/<label>`,
  `print-disabled` and `kickstart` exist with these exit codes: 64 usage,
  112 unknown domain, 113 unknown service, 5 bootstrap/bootout of paths that
  failed, 3 bootout of a label that is not loaded. Darling's launchctl only
  had the pre-10.10 subcommands.
- A plist that limits itself to the Aqua session loads into a user's session;
  Darling skipped it because its only manager is named System.
- SMJobSubmit/SMJobRemove/SMJobCopyDictionary/SMCopyAllJobDictionaries work
  in kSMDomainUserLaunchd; submitting a loaded label and removing an unloaded
  one return true; the system domain as a user fails with
  CFErrorDomainLaunchd 4, a job without a program with 10;
  SMLoginItemSetEnabled of an unknown helper returns false. Darling's
  framework printed STUB on stdout and returned true for all of them.

These checks never start Darling or a client.
"""
from pathlib import Path
import shutil
import unittest

import test_runtime_compatibility as compat

function = compat.function
ROOT = Path(__file__).resolve().parents[1]
LAUNCHCTL = 'src/launchd/support/launchctl.c'
STARTUP = 'src/startup/darling.c'
SM = 'src/frameworks/ServiceManagement/ServiceManagement.c'


def section(path):
    sections = (ROOT / 'patches/darling.patch').read_text().split('diff --git ')
    return next((s for s in sections if s.startswith('a/' + path + ' b/')), '')


def added(path):
    return '\n'.join(line[1:] for line in section(path).splitlines()
                     if line.startswith('+') and not line.startswith('+++'))


def between(text, start, end):
    return text.split(start, 1)[1].split(end, 1)[0]


TARGET_MAIN = r'''
static uid_t fake_uid = 501;
static uid_t getuid_stub(void) { return fake_uid; }

static void parses(const char *spec, enum darling_domain_kind kind, unsigned uid, const char *service) {
	struct darling_target t;
	if (darling_parse_target(spec, &t) != 0) { fprintf(stderr, "rejected %s\n", spec); abort(); }
	assert(t.kind == kind);
	assert(t.uid == uid);
	if (service) assert(t.service && strcmp(t.service, service) == 0);
	else assert(t.service == NULL);
}

static void rejects(const char *spec) {
	struct darling_target t;
	if (darling_parse_target(spec, &t) == 0) { fprintf(stderr, "accepted %s\n", spec); abort(); }
}

int main(void) {
	parses("gui/501", DARLING_DOMAIN_GUI, 501, NULL);
	parses("gui/501/com.example.rclol.test.a", DARLING_DOMAIN_GUI, 501, "com.example.rclol.test.a");
	parses("user/501/com.example.rclol.test.a", DARLING_DOMAIN_USER, 501, "com.example.rclol.test.a");
	parses("system", DARLING_DOMAIN_SYSTEM, 0, NULL);
	parses("system/com.example.rclol.test.a", DARLING_DOMAIN_SYSTEM, 0, "com.example.rclol.test.a");
	rejects("foo");
	rejects("gui/");
	rejects("gui/abc");
	rejects("gui/501x");
	rejects("gui/501/");
	rejects("systemx");
	rejects("pid/1/x");
	rejects("gui/99999999999");
	return 0;
}
'''

SESSION_HARNESS = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/types.h>
#define LAUNCH_DATA_STRING 1
#define LAUNCH_DATA_ARRAY 2
#define LAUNCH_JOBKEY_LIMITLOADTOSESSIONTYPE "LimitLoadToSessionType"
#define VPROCMGR_SESSION_AQUA "Aqua"
#define VPROCMGR_SESSION_BACKGROUND "Background"
typedef struct data { int type; const char *string; struct data *items[4]; size_t count; } *launch_data_t;
static uid_t fake_uid = 501;
#define getuid() fake_uid
static launch_data_t job_value;
static bool removed;
static launch_data_t launch_data_dict_lookup(launch_data_t d, const char *key) {
	(void) d; assert(strcmp(key, LAUNCH_JOBKEY_LIMITLOADTOSESSIONTYPE) == 0);
	return removed ? NULL : job_value;
}
static bool launch_data_dict_remove(launch_data_t d, const char *key) {
	(void) d; assert(strcmp(key, LAUNCH_JOBKEY_LIMITLOADTOSESSIONTYPE) == 0);
	removed = true; return true;
}
static int launch_data_get_type(launch_data_t d) { return d->type; }
static const char *launch_data_get_string(launch_data_t d) { return d->string; }
static size_t launch_data_array_get_count(launch_data_t d) { return d->count; }
static launch_data_t launch_data_array_get_index(launch_data_t d, size_t i) { return d->items[i]; }
'''

SESSION_MAIN = r'''
static struct data s_aqua = { LAUNCH_DATA_STRING, "Aqua" };
static struct data s_bg = { LAUNCH_DATA_STRING, "Background" };
static struct data s_lw = { LAUNCH_DATA_STRING, "LoginWindow" };
static struct data s_sys = { LAUNCH_DATA_STRING, "System" };
static struct data job = { 0 };

static int run(launch_data_t value) { job_value = value; removed = false; return darling_agent_session(&job); }

int main(void) {
	/* No key: the job loads unchanged. */
	assert(run(NULL) == -1 && !removed);
	/* Aqua or Background: loads, and the key launchd cannot honour is dropped. */
	assert(run(&s_aqua) == 1 && removed);
	assert(run(&s_bg) == 1 && removed);
	struct data mixed = { LAUNCH_DATA_ARRAY, NULL, { &s_lw, &s_aqua }, 2 };
	assert(run(&mixed) == 1 && removed);
	/* Only other sessions: not loaded into the user's session. */
	assert(run(&s_lw) == 0 && !removed);
	assert(run(&s_sys) == 0 && !removed);
	struct data others = { LAUNCH_DATA_ARRAY, NULL, { &s_lw, &s_sys }, 2 };
	assert(run(&others) == 0 && !removed);
	/* Root (launchd's own system bootstrap) keeps the legacy rules. */
	fake_uid = 0;
	assert(run(&s_aqua) == -1 && !removed);
	return 0;
}
'''


SEARCH_HARNESS = r'''
#define DARLING 1
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>
static uid_t fake_uid = 501;
#define getuid() fake_uid
'''

# NSStartSearchPathEnumeration(NSLibraryDirectory, ...) yields these.
SEARCH_MAIN = r'''
static void folder(const char *library, const char *session_type, const char *expected) {
	char nspath[4096];
	struct { const char *session_type; } lus = { session_type };
	snprintf(nspath, sizeof(nspath), "%s", library);
	{
@LOOP@
	}
	if (strcmp(nspath, expected) != 0) { fprintf(stderr, "%s -> %s\n", library, nspath); assert(0); }
}

int main(void) {
	/* A user's -D user: the user's own agents, as on macOS. */
	folder("~/Library", NULL, "~/Library/LaunchAgents");
	/* Local, network and system folders keep the legacy daemon rule. */
	folder("/Library", NULL, "/Library/LaunchDaemons");
	folder("/System/Library", NULL, "/System/Library/LaunchDaemons");
	/* -S <session> names agents everywhere, as before. */
	folder("/Library", "Aqua", "/Library/LaunchAgents");
	folder("~/Library", "Aqua", "~/Library/LaunchAgents");
	/* launchd's root bootstrap never had a user domain. */
	fake_uid = 0;
	folder("/Library", NULL, "/Library/LaunchDaemons");
	return 0;
}
'''


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class LaunchctlTargetTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched
    run_c = compat.CompatibilityChecks.run_c

    def test_domain_and_service_targets_parse_like_macos(self):
        source = self.patched('darling', LAUNCHCTL)
        types = between(source, 'enum darling_domain_kind {', 'static int\ndarling_parse_target')
        parse = function(source.replace('static int\ndarling_parse_target(', 'static int darling_parse_target('),
                         'darling_parse_target')
        prelude = ('#include <assert.h>\n#include <errno.h>\n#include <stdint.h>\n#include <stdio.h>\n'
                   '#include <stdlib.h>\n#include <string.h>\n#include <sys/types.h>\n')
        self.run_c(prelude + 'enum darling_domain_kind {' + types + parse + TARGET_MAIN)

    def test_session_limited_agents_load_into_the_user_session(self):
        source = self.patched('darling', LAUNCHCTL)
        login = function(source.replace('static bool\ndarling_login_session(', 'static bool darling_login_session('),
                         'darling_login_session')
        session = function(source.replace('static int\ndarling_agent_session(', 'static int darling_agent_session('),
                           'darling_agent_session')
        self.run_c(SESSION_HARNESS + login + session + SESSION_MAIN)

    def test_user_domain_names_launch_agents_without_a_session_type(self):
        # `launchctl load -D user` from a user's shell: the manager is
        # "System", so no session type is known before the jobs are read.
        # It searched ~/Library/LaunchDaemons, found nothing and printed
        # "Load failed: 5: Input/output error"; a direct `load <plist>`
        # worked because it never builds a folder name.
        source = self.patched('darling', LAUNCHCTL)
        helper = function(source.replace('static bool\ndarling_user_domain_path(',
                                         'static bool darling_user_domain_path('),
                          'darling_user_domain_path')
        command = between(source, '\nload_and_unload_cmd(int argc, char *const argv[])\n{', '\nvoid\nsubmit_job_pass')
        loop = between(command, 'while ((es = NSGetNextSearchPathEnumeration(es, nspath))) {',
                       '\t\tbool should_glob')
        self.run_c(SEARCH_HARNESS + helper + SEARCH_MAIN.replace('@LOOP@', loop))


class LaunchctlSubcommandTests(unittest.TestCase):
    def setUp(self):
        self.code = added(LAUNCHCTL)

    def test_modern_subcommands_are_registered(self):
        for name, func in (('bootout', 'darling_bootout_cmd'), ('enable', 'darling_enable_cmd'),
                           ('disable', 'darling_enable_cmd'), ('kickstart', 'darling_kickstart_cmd'),
                           ('print', 'darling_print_cmd'), ('print-disabled', 'darling_print_disabled_cmd')):
            self.assertRegex(self.code, r'\{ "%s",\s+%s,' % (name, func))

    def test_launchd_keeps_its_legacy_session_bootstrap(self):
        dispatch = between(self.code, 'if (argc < 2 || argv[1][0] != \'-\') {', '}')
        self.assertIn('return darling_bootstrap_cmd(argc, argv);', dispatch)

    def test_exit_codes_and_messages_match_macos(self):
        bootstrap = between(self.code, 'darling_bootstrap_cmd(int argc, char *const argv[])\n{', '\nstatic int\n')
        self.assertIn('Usage: launchctl bootstrap <domain-target> [service-path, service-path2, ...]', bootstrap)
        self.assertIn('return 64;', bootstrap)
        self.assertIn('Bootstrap failed: 5: Input/output error', bootstrap)
        self.assertIn('Try re-running the command as root for richer errors.', bootstrap)
        self.assertIn('return 5;', bootstrap)
        bootout = between(self.code, 'darling_bootout_cmd(int argc, char *const argv[])\n{', '\n/* Opens')
        self.assertIn('Boot-out failed: %d: %s', bootout)
        self.assertIn('Boot-out failed: 1: Operation not permitted', bootout)
        self.assertIn('Boot-out failed: 5: Input/output error', bootout)
        self.assertIn('LAUNCH_KEY_REMOVEJOB', bootout)
        self.assertIn('fprintf(stderr, "Could not find domain for %s\\n", what);\n\treturn 112;', self.code)
        self.assertIn('Could not find service \\"%s\\" in domain for %s\\n", t->service, what);\n\treturn 113;',
                      self.code)
        self.assertIn('snprintf(buf, len, "user gui: %u", t->uid);', self.code)

    def test_a_bare_domain_is_never_torn_down(self):
        bootout = between(self.code, 'darling_bootout_cmd(int argc, char *const argv[])\n{', '\n/* Opens')
        usage = between(bootout, 'darling_parse_target(argv[1], &t) != 0 ||', 'return 64;')
        self.assertIn('(!t.service && argc == 2)', usage)

    def test_print_disabled_uses_the_macos_layout(self):
        printer = between(self.code, 'darling_print_disabled_cmd(int argc, char *const argv[])\n{', '\n/* The plist')
        self.assertIn('"\\n\\tdisabled services = {\\n"', printer)
        self.assertIn('"\\t}\\n"', printer)
        self.assertIn('"\\t\\t\\"%s\\" => %s\\n", label, CFBooleanGetValue(disabled) ? "disabled" : "enabled"',
                      self.code)

    def test_enable_and_disable_write_the_overrides_database(self):
        enable = between(self.code, 'darling_enable_cmd(int argc, char *const argv[])\n{', '\nstatic void\n')
        self.assertIn('CFSTR(LAUNCH_JOBKEY_DISABLED), disable ? kCFBooleanTrue : kCFBooleanFalse', enable)
        self.assertIn('WriteMyPropertyListToFile(db, _launchctl_job_overrides_db_path);', enable)
        self.assertNotIn('LAUNCH_KEY_STOPJOB', enable)
        self.assertNotIn('LAUNCH_KEY_REMOVEJOB', enable)

    def test_modern_mode_silences_the_legacy_messages(self):
        self.assertIn('if (_launchctl_modern && level < LOG_NOTICE) {\n\t\treturn;', self.code)
        self.assertIn('_launchctl_modern_jobs = launch_data_array_get_count(lus.pass1);', self.code)
        self.assertIn('_launchctl_modern_failures++;', self.code)

    def test_user_agents_run_as_the_user(self):
        user = between(self.code, 'darling_agent_user(launch_data_t job)\n{', '\n}\n')
        self.assertIn('getuid() == 0', user)
        self.assertIn('LAUNCH_JOBKEY_GROUPNAME', user)
        self.assertIn('launch_data_new_string(pw->pw_name), LAUNCH_JOBKEY_USERNAME', user)
        self.assertIn('if (lus->load) {\n\t\tdarling_agent_user(thejob);', self.code)

    def test_user_domain_search_path_for_a_user(self):
        self.assertIn('if (lus.session_type == NULL && getuid() == 0) {', self.code)
        self.assertIn('if (lus.session_type || darling_user_domain_path(nspath)) {', self.code)


@unittest.skipUnless(shutil.which('patch'), 'patch required')
class SessionStartTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched

    def setUp(self):
        self.code = self.patched('darling', STARTUP)

    def test_agents_load_once_as_the_user_before_the_program(self):
        main = function(self.code, 'main')
        started = between(main, 'if (pidInit == 0)\n\t{', '\n\t}\n')
        self.assertIn('sessionStarted = true;', started)
        # After darling drops to the caller's uid, before the shell or program.
        after_drop = main.split('seteuid(g_originalUid);', 1)[1]
        self.assertTrue(after_drop.index('if (sessionStarted)\n\t\tloadUserLaunchAgents();')
                        < after_drop.index('spawnShell('))
        loader = between(self.code, 'static void loadUserLaunchAgents(void)\n{', '\nstatic void setupLaunchdState')
        self.assertIn('{ "/bin/launchctl", "load", "-D", "user", NULL }', loader)
        # spawnBinary runs it as GUEST_UID through shellspawn (setupIDs).
        self.assertIn('spawnBinary(argv[0], argv);', loader)
        self.assertIn('open("/dev/null", O_RDWR)', loader)
        self.assertIn('LAUNCH_AGENTS_TIMEOUT_SECONDS', loader)


@unittest.skipUnless(shutil.which('patch'), 'patch required')
class ServiceManagementTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched

    def setUp(self):
        self.code = self.patched('darling', SM)

    def test_job_calls_talk_to_launchd(self):
        for key in ('LAUNCH_KEY_SUBMITJOB', 'LAUNCH_KEY_REMOVEJOB', 'LAUNCH_KEY_GETJOB', 'LAUNCH_KEY_GETJOBS'):
            self.assertIn(key, self.code)
        for name in ('SMJobSubmit', 'SMJobRemove', 'SMJobCopyDictionary', 'SMCopyAllJobDictionaries'):
            body = between(self.code, name + '(', '\n}\n')
            self.assertNotIn('STUB()', body)

    def test_errors_and_results_match_macos(self):
        self.assertIn('CFErrorCreate(NULL, CFSTR("CFErrorDomainLaunchd"), code, NULL)', self.code)
        submit = between(self.code, 'Boolean SMJobSubmit(', '\n}\n')
        self.assertIn('sm_set_error(outError, kSMErrorAuthorizationFailure);', submit)
        self.assertIn('sm_set_error(outError, kSMErrorInvalidPlist);', submit)
        self.assertIn('error != 0 && error != EEXIST', submit)
        self.assertIn('LAUNCH_JOBKEY_USERNAME', submit)
        remove = between(self.code, 'Boolean SMJobRemove(', '\n}\n')
        self.assertIn('error != 0 && error != ESRCH', remove)
        self.assertIn('return getuid() == 0;', self.code)

    def test_login_items_need_a_bundled_helper(self):
        login = between(self.code, 'Boolean SMLoginItemSetEnabled(', '\n}\n')
        self.assertIn('Contents/Library/LoginItems', login)
        self.assertIn('return found;', login)

    def test_stubs_do_not_write_to_stdout(self):
        self.assertIn('#define STUB() (fprintf(stderr,', self.code)


if __name__ == '__main__':
    unittest.main()
