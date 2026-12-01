"""A `#!` script's argv[0] is the interpreter the shebang names, as XNU sets it.

sys_execve used to pass mldr the interpreter's vchroot-expanded host path as
argv[1], which mldr makes the program's argv[0]: `ps` and KERN_PROCARGS2 showed
every guest script as /home/<user>/.darling/bin/bash (measured in the guest,
2026-12-01). The interpreter now goes to mldr in the "mldr!<host path>" form a
Mach-O already uses, and argv[0] is the shebang's own path.
"""
import shutil
import unittest

import test_runtime_compatibility as compat

EXECVE = 'darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/process/execve.c'
MLDR = 'src/startup/mldr/mldr.c'


class ScriptArgvTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched

    def setUp(self):
        self.source = self.patched('xnu', EXECVE)

    def test_interpreter_reaches_mldr_in_the_bang_form(self):
        self.assertIn('strcat(interp_argv0, "!");', self.source)
        self.assertIn('strcat(interp_argv0, vc.path);', self.source)
        self.assertIn('modargvp[i++] = interp_argv0;\n\t\t\tmodargvp[i++] = interp;', self.source)
        self.assertNotIn('modargvp[i++] = vc.path; // expanded later', self.source)
        # The interpreter is expanded before argv is built, so vc.path holds its host path.
        self.assertLess(self.source.index('strcpy(vc.path, interp);'),
                        self.source.index('modargvp[i++] = interp_argv0;'))

    def test_mldr_takes_the_program_from_the_bang_form_and_keeps_argv(self):
        mldr = self.patched('darling', MLDR)
        self.assertIn("p = strchr(argv[0], '!');", mldr)
        self.assertIn('strcpy(filename, p + 1);', mldr)


@unittest.skipUnless(shutil.which('cc'), 'C compiler required')
class ScriptArgvBehaviourTests(unittest.TestCase):
    run_c = compat.CompatibilityChecks.run_c

    def test_argv_layout(self):
        # The argv construction from the patched branch, with the shebang parsed as execve.c does.
        self.run_c(r'''
#include <assert.h>
#include <alloca.h>
#include <string.h>
int main(void) {
	const char* mldr_path = "/usr/libexec/darling/mldr";
	struct { char path[4096]; } vc;
	const char* fname = "/tmp/s.sh";
	const char* argvp[] = { "/tmp/s.sh", "one", NULL };
	char interp[] = "/bin/sh";
	const char* arg = NULL;
	const char** modargvp = alloca(sizeof(void*) * 6);
	int i, j, len = 0;
	while (argvp[len++]);
	strcpy(vc.path, "/home/u/.darling/bin/sh");
	char* interp_argv0 = alloca(strlen(mldr_path) + 2 + strlen(vc.path));
	strcpy(interp_argv0, mldr_path);
	strcat(interp_argv0, "!");
	strcat(interp_argv0, vc.path);
	i = 0;
	modargvp[i++] = interp_argv0;
	modargvp[i++] = interp;
	if (arg != NULL)
		modargvp[i++] = arg;
	modargvp[i] = fname;
	for (j = 1; j < len+1; j++)
		modargvp[i+j] = argvp[j];
	assert(strcmp(modargvp[0], "/usr/libexec/darling/mldr!/home/u/.darling/bin/sh") == 0);
	/* mldr drops argv[0]; the program sees: */
	assert(strcmp(modargvp[1], "/bin/sh") == 0);
	assert(strcmp(modargvp[2], "/tmp/s.sh") == 0);
	assert(strcmp(modargvp[3], "one") == 0);
	assert(modargvp[4] == NULL);
	return 0;
}
''')


if __name__ == '__main__':
    unittest.main()
