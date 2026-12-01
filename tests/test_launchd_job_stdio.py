"""launchd gives a job /dev/null for any standard stream its plist leaves unset.

macOS launchd does this; measured on the reference Mac, an agent without
StandardInPath reads /dev/null and can write to stdout and stderr. Darling's
launchd let such jobs inherit its own streams, pipes nobody reads, so a job
that printed anything died of SIGPIPE: the Riot Client's checkinstalls agent
exited with status -13 the first time it ran.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / 'patches/darling.patch').read_text()


def core_section():
    match = re.search(r'^diff --git a/src/launchd/src/core\.c b/src/launchd/src/core\.c\n(.*?)(?=^diff --git |\Z)',
                      PATCH, re.S | re.M)
    if not match:
        raise AssertionError('launchd core.c is not in darling.patch')
    return match.group(1)


def new_lines(section):
    return [line[1:] for line in section.splitlines() if line[:1] in '+ ' and not line.startswith('+++')]


class LaunchdJobStdioTests(unittest.TestCase):
    def test_unset_streams_open_dev_null(self):
        section = core_section()
        self.assertIn('+\t\tjob_setup_fd(j, STDIN_FILENO, _PATH_DEVNULL, O_RDONLY);', section)
        self.assertIn('+\tjob_setup_fd(j, STDOUT_FILENO, j->stdoutpath ? j->stdoutpath : _PATH_DEVNULL,', section)
        self.assertIn('+\tjob_setup_fd(j, STDERR_FILENO, j->stderrpath ? j->stderrpath : _PATH_DEVNULL,', section)

    def test_configured_paths_keep_their_flags(self):
        text = '\n'.join(new_lines(core_section()))
        self.assertIn('job_setup_fd(j, STDIN_FILENO, j->stdinpath, O_RDONLY|O_CREAT);', text)
        self.assertIn('j->stdoutpath ? O_WRONLY|O_CREAT|O_APPEND : O_WRONLY);', text)
        self.assertIn('j->stderrpath ? O_WRONLY|O_CREAT|O_APPEND : O_WRONLY);', text)
        # A stdin socket handed over by launchctl submit still wins.
        self.assertLess(text.index('dup2(j->stdin_fd, STDIN_FILENO)'),
                        text.index('_PATH_DEVNULL, O_RDONLY'))

    def test_old_inherit_lines_are_gone(self):
        section = core_section()
        self.assertIn('-\tjob_setup_fd(j, STDOUT_FILENO, j->stdoutpath, O_WRONLY|O_CREAT|O_APPEND);', section)
        self.assertIn('-\tjob_setup_fd(j, STDERR_FILENO, j->stderrpath, O_WRONLY|O_CREAT|O_APPEND);', section)


if __name__ == '__main__':
    unittest.main()
