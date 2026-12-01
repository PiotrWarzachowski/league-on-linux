"""The launcher gives ~/Library the folders and modes of a new macOS 15.5 account; never starts Darling.

tools/riot-launcher-offline-check.py runs the step itself; these checks keep the
folder lists in run-riot-client.sh consistent with the measured macOS layout.
"""
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (ROOT / 'tools/run-riot-client.sh').read_text()


def folder_list(name):
    match = re.search(r"^%s='([^']*)'$" % name, SCRIPT, re.M)
    if not match:
        raise AssertionError('%s is missing from run-riot-client.sh' % name)
    return match.group(1).split('\n')


class GuestLibraryTests(unittest.TestCase):
    def test_lists_are_sorted_and_disjoint(self):
        private, shared, audio = (folder_list(n) for n in ('library_700', 'library_755', 'library_audio'))
        for names in (private, shared, audio):
            self.assertEqual(names, sorted(names, key=str.lower))
            self.assertEqual(len(names), len(set(names)))
        self.assertFalse(set(private) & set(shared))

    def test_user_template_folders_are_private(self):
        # /System/Library/User Template/Non_localized/Library and *.lproj/Library on macOS 15.5.
        template = {'Application Support', 'Assistants', 'Audio', 'Autosave Information', 'Caches',
                    'ColorPickers', 'Colors', 'Compositions', 'Favorites', 'FontCollections', 'Fonts',
                    'Input Methods', 'Internet Plug-Ins', 'Keyboard Layouts', 'Logs', 'PreferencePanes',
                    'Preferences', 'Printers', 'Screen Savers', 'Services', 'Sounds', 'Spelling'}
        self.assertLessEqual(template, set(folder_list('library_700')))
        self.assertEqual(set(folder_list('library_audio')), {
            'Audio/MIDI Drivers', 'Audio/Plug-Ins', 'Audio/Plug-Ins/Components', 'Audio/Plug-Ins/Digidesign',
            'Audio/Plug-Ins/VST', 'Audio/Sounds', 'Audio/Sounds/Alerts', 'Audio/Sounds/Banks'})

    def test_first_login_service_folders_are_755(self):
        shared = set(folder_list('library_755'))
        self.assertLessEqual({'Keychains', 'Cookies', 'WebKit', 'Calendars', 'Accounts', 'IdentityServices'}, shared)
        for name in ('Containers', 'Group Containers', 'Daemon Containers', 'Application Scripts'):
            self.assertIn(name, folder_list('library_700'))
        # Folders that need an Apple Account, iCloud or a particular application are not created.
        for name in ('Mobile Documents', 'CloudStorage', 'Mail', 'Messages', 'Developer', 'Documentation'):
            self.assertNotIn(name, shared | set(folder_list('library_700')))

    def test_step_runs_before_the_client_and_shell_is_valid(self):
        subprocess.run(['sh', '-n', str(ROOT / 'tools/run-riot-client.sh')], check=True)
        self.assertLess(SCRIPT.index("library_700='"), SCRIPT.index('exec python3 "$runner_dir/session-supervisor.py"'))
        self.assertIn('rmdir "$library/Documentation"', SCRIPT)

    def test_case_pattern_matches_whole_names_only(self):
        # The exclusion test is a newline-delimited case pattern: "Keychains" must not
        # keep a "Keychains Backup" folder at 755.
        with tempfile.TemporaryDirectory() as directory:
            script = (
                "library_755='Keychains\nWebKit'\n"
                'for name in Keychains "Keychains Backup" Web; do\n'
                ' case "\n$library_755\nDeveloper\n" in\n'
                '  *"\n$name\n"*) echo keep ;;\n'
                '  *) echo tighten ;;\n'
                ' esac\n'
                'done\n')
            path = Path(directory) / 'case.sh'
            path.write_text(script)
            result = subprocess.run(['sh', str(path)], check=True, capture_output=True, text=True)
        self.assertEqual(result.stdout.split(), ['keep', 'tighten', 'tighten'])


if __name__ == '__main__':
    unittest.main()
