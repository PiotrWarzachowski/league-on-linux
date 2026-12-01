"""`launchctl list`, `start`, `stop` and `remove` print what macOS 15.5 prints.

Measured on the reference Mac:
- `list <label>` shows only a fixed set of keys, in a fixed order, always
  with Program (ProgramArguments[0] when the plist has none) and the login
  session ("Aqua" for an agent the user loaded). TimeOut, KeepAlive,
  WorkingDirectory and EnvironmentVariables never appear.
- the `list` table always has a numeric status: "123\t0\tlabel" while a job
  runs, "-\t0\tlabel" before its first exit.
- `start`, `stop` and `remove` of an unknown label print nothing and exit 3.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / 'patches/darling.patch').read_text()

MAC_ORDER = [
    'ENABLETRANSACTIONS', 'SOCKETS', 'STANDARDOUTPATH', 'LIMITLOADTOSESSIONTYPE',
    'STANDARDERRORPATH', 'MACHSERVICES', 'LABEL', 'ONDEMAND', 'LASTEXITSTATUS',
    'PID', 'PROGRAM', 'PROGRAMARGUMENTS', 'PERJOBMACHSERVICES',
]


def launchctl_section():
    match = re.search(r'^diff --git a/src/launchd/support/launchctl\.c b/src/launchd/support/launchctl\.c\n(.*?)(?=^diff --git |\Z)',
                      PATCH, re.S | re.M)
    if not match:
        raise AssertionError('launchctl.c is not in darling.patch')
    return match.group(1)


def added_text():
    return '\n'.join(line[1:] for line in launchctl_section().splitlines()
                     if line.startswith('+') and not line.startswith('+++'))


class LaunchctlListOutputTests(unittest.TestCase):
    def test_list_label_keys_follow_the_mac_order(self):
        text = added_text()
        block = re.search(r'darling_list_keys\[\] = \{(.*?)\};', text, re.S)
        self.assertIsNotNone(block)
        keys = re.findall(r'LAUNCH_JOBKEY_(\w+)', block.group(1))
        self.assertEqual(keys, MAC_ORDER)
        for hidden in ('TIMEOUT', 'KEEPALIVE', 'WORKINGDIRECTORY', 'ENVIRONMENTVARIABLES'):
            self.assertNotIn(hidden, keys)

    def test_list_label_uses_the_mac_printer(self):
        text = added_text()
        self.assertIn('darling_print_list_job(resp);', text)
        # Program falls back to ProgramArguments[0]; a user's job is in Aqua.
        self.assertIn('value = launch_data_array_get_index(args, 0);', text)
        self.assertIn('if (getuid() != 0 && strcasecmp(session, "System") == 0) {', text)
        self.assertIn('session = "Aqua";', text)

    def test_table_status_is_always_numeric(self):
        text = added_text()
        self.assertIn('int wstatus = stato ? (int)launch_data_get_integer(stato) : 0;', text)
        self.assertIn('fprintf(stdout, "%s\\t%d\\t%s\\n", pid, WEXITSTATUS(wstatus), label);', text)
        self.assertIn('fprintf(stdout, "%s\\t-%d\\t%s\\n", pid, WTERMSIG(wstatus), label);', text)

    def test_start_stop_remove_errors_are_silent(self):
        section = launchctl_section()
        self.assertRegex(section, r'\+#ifndef DARLING\n \t\t\tlaunchctl_log\(LOG_ERR, "%s %s error: %s"')
        self.assertIn('+\t\t\t * error number (3 for an unknown label). */', section)


if __name__ == '__main__':
    unittest.main()
