"""shellspawn runs a program on a terminal in its own foreground process group
and takes the terminal back before it exits.

shellspawn leads the guest session and owns the terminal. When it exits, Linux
hangs up the terminal's foreground process group. With the program in
shellspawn's own group, a process the program left behind (the Riot Client
relaunching itself after a self-update) died of that SIGHUP. A macOS shell
keeps the terminal and takes back the foreground when a job ends, so the
relaunched client lives on.
"""
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / 'patches/darling.patch').read_text()


def shellspawn_section():
    match = re.search(r'^diff --git a/src/shellspawn/shellspawn\.c b/src/shellspawn/shellspawn\.c\n(.*?)(?=^diff --git |\Z)',
                      PATCH, re.S | re.M)
    if not match:
        raise AssertionError('shellspawn.c is not in darling.patch')
    return match.group(1)


# The same session steps shellspawn takes, on a fresh pty. The "program" starts
# a grandchild and exits at once; the grandchild reports on a pipe after the
# session leader has exited. FIXED selects the new process-group handling.
HARNESS = textwrap.dedent('''\
    #define _GNU_SOURCE
    #include <fcntl.h>
    #include <signal.h>
    #include <stdio.h>
    #include <stdlib.h>
    #include <string.h>
    #include <sys/ioctl.h>
    #include <sys/wait.h>
    #include <unistd.h>

    int main(int argc, char **argv)
    {
        int fixed = argc > 1 && strcmp(argv[1], "fixed") == 0;
        int report[2];
        int master = posix_openpt(O_RDWR | O_NOCTTY);
        if (master < 0 || grantpt(master) || unlockpt(master) || pipe(report))
            return 2;
        char *slave = ptsname(master);
        pid_t leader = fork();
        if (leader == 0) {
            close(report[0]);
            setsid();
            int tty = open(slave, O_RDWR);
            dup2(tty, STDIN_FILENO);
            int owns_tty = ioctl(STDIN_FILENO, TIOCSCTTY, 0) == 0;
            if (!owns_tty)
                _exit(3);
            pid_t program = fork();
            if (program == 0) {
                if (fixed) {
                    setpgid(0, 0);
                    signal(SIGTTOU, SIG_IGN);
                    tcsetpgrp(STDIN_FILENO, getpid());
                    signal(SIGTTOU, SIG_DFL);
                }
                if (fork() == 0) {
                    usleep(500000);
                    write(report[1], "alive", 5);
                    _exit(0);
                }
                _exit(0);
            }
            close(report[1]);
            if (fixed)
                setpgid(program, program);
            waitpid(program, NULL, 0);
            if (fixed) {
                signal(SIGTTOU, SIG_IGN);
                tcsetpgrp(STDIN_FILENO, getpgrp());
            }
            _exit(0);
        }
        close(report[1]);
        int status;
        waitpid(leader, &status, 0);
        if (!WIFEXITED(status) || WEXITSTATUS(status) != 0)
            return 4;
        char buf[8] = {0};
        ssize_t n = read(report[0], buf, 5);
        puts(n == 5 ? buf : "hung-up");
        close(master);
        return 0;
    }
    ''')


class ShellspawnTerminalSessionTests(unittest.TestCase):
    def test_patch_moves_the_program_to_its_own_foreground_group(self):
        section = shellspawn_section()
        self.assertIn('+\towns_tty = ioctl(STDIN_FILENO, TIOCSCTTY, STDIN_FILENO) == 0;', section)
        self.assertIn('-\tioctl(STDIN_FILENO, TIOCSCTTY, STDIN_FILENO);', section)
        self.assertIn('+\t\t\tsetpgid(0, 0);', section)
        self.assertIn('+\t\t\ttcsetpgrp(STDIN_FILENO, getpid());', section)
        self.assertIn('+\t\tsetpgid(shell_pid, shell_pid);', section)
        self.assertIn('+\t\ttcsetpgrp(STDIN_FILENO, getpgrp());', section)

    def test_terminal_is_taken_back_before_the_program_is_reaped(self):
        added = '\n'.join(line[1:] for line in shellspawn_section().splitlines()
                          if line[:1] in '+ ')
        give_back = added.index('tcsetpgrp(STDIN_FILENO, getpgrp());')
        self.assertLess(give_back, added.index('kill(shell_pid, SIGKILL);'))
        self.assertLess(added.index('if (shell_pid == 0)'), added.index('setpgid(0, 0);'))

    @unittest.skipUnless(shutil.which('cc'), 'needs a C compiler')
    def test_left_behind_process_survives_the_session_leader(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'session.c'
            source.write_text(HARNESS)
            binary = Path(tmp) / 'session'
            subprocess.run(['cc', '-o', str(binary), str(source)], check=True)

            def run(mode):
                result = subprocess.run([str(binary), mode], capture_output=True,
                                        text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout.strip()

            # The old handling: the hangup reaches what the program left behind.
            self.assertEqual(run('old'), 'hung-up')
            self.assertEqual(run('fixed'), 'alive')


if __name__ == '__main__':
    unittest.main()
