"""Language preferences live in the global domain, as on macOS 15.5; never starts Darling."""
import importlib.util
from pathlib import Path
import plistlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location('user_locale', ROOT / 'tools/provision-user-locale.py')
locale_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(locale_tool)


class UserLocaleTests(unittest.TestCase):
    # The User Template's and first login's global keys of a new macOS 15.5 account.
    ACCOUNT = {'AppleAntiAliasingThreshold': 4, 'AppleMiniaturizeOnDoubleClick': False,
               'com.apple.springing.enabled': True, 'com.apple.springing.delay': 0.5,
               'com.apple.sound.beep.flash': 0, 'com.apple.trackpad.forceClick': True}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.prefix = Path(self.tmp.name).resolve()
        self.prefs = self.prefix / 'Users/pedro/Library/Preferences'
        self.prefs.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, name, data):
        (self.prefs / name).write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))

    def get(self, name):
        return plistlib.loads((self.prefs / name).read_bytes())

    def run_tool(self, *extra):
        return locale_tool.main(['--prefix', str(self.prefix), '--guest-user', 'pedro',
                                 '--locale', 'en_GB', *extra])

    def test_global_domain_gets_macos_language_keys_and_app_copies_go(self):
        self.put('.GlobalPreferences.plist', {'AppleMiniaturizeOnDoubleClick': False})
        self.put('com.riotgames.LeagueofLegends.GameClient.plist', {'AppleLanguages': []})
        self.put('com.riotgames.RiotGames.RiotClient.plist',
                 {'AppleLanguages': [], 'AppleTextDirection': True})
        self.put('com.example.kept.plist', {'AppleLanguages': ['fr-FR'], 'Other': 1})
        self.assertEqual(self.run_tool('--check'), 1)
        self.assertEqual(self.run_tool('--write'), 0)
        self.assertEqual(self.get('.GlobalPreferences.plist'), {
            'AppleMiniaturizeOnDoubleClick': False, 'AppleLanguages': ['en-GB'], 'AppleLocale': 'en_GB',
            'AppleLanguagesSchemaVersion': 5400, 'AppleLanguagesDidMigrate': '15.5', **self.ACCOUNT})
        self.assertFalse((self.prefs / 'com.riotgames.LeagueofLegends.GameClient.plist').exists())
        self.assertEqual(self.get('com.riotgames.RiotGames.RiotClient.plist'), {'AppleTextDirection': True})
        # A real per-application language choice is the user's, not a Darling artifact.
        self.assertEqual(self.get('com.example.kept.plist'), {'AppleLanguages': ['fr-FR'], 'Other': 1})
        self.assertEqual((self.prefs / '.GlobalPreferences.plist').stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.run_tool('--check'), 0)

    def test_existing_user_languages_are_kept(self):
        self.put('.GlobalPreferences.plist', {'AppleLanguages': ['pl-PL'], 'AppleLocale': 'pl_PL',
                                              'AppleMiniaturizeOnDoubleClick': True,
                                              'com.apple.springing.delay': 1.0})
        self.assertEqual(self.run_tool('--write'), 0)
        # Missing account keys are added; every value the user set stays.
        self.assertEqual(self.get('.GlobalPreferences.plist'), {
            **self.ACCOUNT, 'AppleLanguages': ['pl-PL'], 'AppleLocale': 'pl_PL',
            'AppleMiniaturizeOnDoubleClick': True, 'com.apple.springing.delay': 1.0})
        self.assertEqual(self.run_tool('--check'), 0)

    def test_system_global_domain_gets_language_locale_and_country(self):
        self.assertEqual(self.run_tool('--write'), 0)
        system = self.prefix / 'Library/Preferences/.GlobalPreferences.plist'
        self.assertEqual(plistlib.loads(system.read_bytes()),
                         {'AppleLanguages': ['en-GB'], 'AppleLocale': 'en_GB', 'Country': 'GB'})
        # Root's world-readable file on macOS 15.5.
        self.assertEqual(system.stat().st_mode & 0o777, 0o644)
        system.write_bytes(plistlib.dumps({'AppleLanguages': ['de'], 'Other': True}))
        self.assertEqual(self.run_tool('--write'), 0)
        self.assertEqual(plistlib.loads(system.read_bytes()), {'AppleLanguages': ['de'], 'Other': True})

    def test_language_tags_follow_macos(self):
        self.assertEqual(locale_tool.language_tag('zh_CN'), 'zh-Hans-CN')
        self.assertEqual(locale_tool.language_tag('zh_MY'), 'zh-Hans-MY')
        self.assertEqual(locale_tool.language_tag('zh_TW'), 'zh-Hant-TW')
        self.assertEqual(locale_tool.language_tag('pt_BR'), 'pt-BR')

    def test_right_to_left_locale_gets_the_template_text_direction(self):
        self.assertEqual(locale_tool.account_defaults('ar_AE'), {
            **self.ACCOUNT, 'AppleTextDirection': True, 'NSFont': 'GeezaPro', 'NSFixedPitchFont': 'GeezaPro'})
        self.assertEqual(locale_tool.account_defaults('en_US'), self.ACCOUNT)

    def test_preview_changes_nothing_and_running_prefix_is_refused(self):
        self.put('com.riotgames.LeagueofLegends.GameClient.plist', {'AppleLanguages': []})
        self.assertEqual(self.run_tool(), 0)
        self.assertTrue((self.prefs / 'com.riotgames.LeagueofLegends.GameClient.plist').exists())
        self.assertFalse((self.prefs / '.GlobalPreferences.plist').exists())
        (self.prefix / '.init.pid').write_text('%d\n' % __import__('os').getpid())
        with self.assertRaises(ValueError):
            self.run_tool('--write')

    def test_invalid_locale_is_rejected(self):
        with self.assertRaises(ValueError):
            locale_tool.global_values('en_GB.UTF-8')

    def test_foundation_no_longer_copies_languages_into_app_domains(self):
        patch = (ROOT / 'patches/foundation.patch').read_text()
        self.assertIn('-        [standardDefaults setObject:[NSLocale preferredLanguages] forKey:@"AppleLanguages"];', patch)
        self.assertIn('-        [standardDefaults setObject:[[NSLocale systemLocale] languageCode] forKey:@"AppleLocale"];', patch)

    # configd's preferences file, which kern.hostname and scutil read.
    SC = 'Library/Preferences/SystemConfiguration/preferences.plist'

    def names(self):
        data = plistlib.loads((self.prefix / self.SC).read_bytes())
        return data['System']['System'], data['System']['Network']['HostNames']

    def test_new_prefix_gets_setup_assistant_computer_name_and_local_host_name(self):
        self.assertEqual(self.run_tool('--check'), 1)
        self.assertEqual(self.run_tool('--write'), 0)
        path = self.prefix / self.SC
        # XML, as configd writes it: the kernel's kern.hostname reader parses only XML.
        self.assertTrue(path.read_bytes().startswith(b'<?xml'))
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        system, hostnames = self.names()
        # Darling's guest passwd names the account after its login, capitalized;
        # the default identity is a MacBookPro16,1.
        self.assertEqual(system, {'ComputerName': 'Pedro\u2019s MacBook Pro', 'ComputerNameEncoding': 0})
        self.assertEqual(hostnames, {'LocalHostName': 'Pedros-MacBook-Pro'})
        self.assertEqual(self.run_tool('--check'), 0)

    def test_names_follow_the_guest_account_and_the_presented_model(self):
        etc = self.prefix / 'private/etc'
        etc.mkdir(parents=True)
        (etc / 'passwd').write_text('root:*:0:0:System Administrator:/var/root:/bin/sh\n'
                                    'pedro:*:501:20:Ann Marie:/Users/pedro:/bin/zsh\n')
        (etc / 'darling-platform.plist').write_bytes(plistlib.dumps(
            {'schema': 1, 'properties': {'model': 'MacBookAir10,1'}}))
        self.assertEqual(self.run_tool('--write'), 0)
        system, hostnames = self.names()
        self.assertEqual(system['ComputerName'], 'Ann\u2019s MacBook Air')
        self.assertEqual(hostnames['LocalHostName'], 'Anns-MacBook-Air')

    def test_existing_names_are_kept_and_binary_file_becomes_xml(self):
        path = self.prefix / self.SC
        path.parent.mkdir(parents=True)
        other = {'CurrentSet': '/Sets/0', 'System': {'System': {'ComputerName': 'Studio Mac 2',
                                                                'ComputerNameEncoding': 0}}}
        path.write_bytes(plistlib.dumps(other, fmt=plistlib.FMT_BINARY))
        self.assertEqual(self.run_tool('--write'), 0)
        data = plistlib.loads(path.read_bytes())
        self.assertTrue(path.read_bytes().startswith(b'<?xml'))
        # The ComputerName someone set is the source of the LocalHostName.
        self.assertEqual(data['System']['System'], other['System']['System'])
        self.assertEqual(data['System']['Network']['HostNames'], {'LocalHostName': 'Studio-Mac-2'})
        self.assertEqual(data['CurrentSet'], '/Sets/0')
        # A LocalHostName someone set is never replaced, even when it differs.
        data['System']['Network']['HostNames']['LocalHostName'] = 'Workshop'
        path.write_bytes(plistlib.dumps(data, fmt=plistlib.FMT_BINARY))
        self.assertEqual(self.run_tool('--write'), 0)
        self.assertEqual(plistlib.loads(path.read_bytes()), data)
        self.assertTrue(path.read_bytes().startswith(b'<?xml'))
        self.assertEqual(self.run_tool('--check'), 0)

    def test_unrecognized_preferences_file_is_left_alone(self):
        path = self.prefix / self.SC
        path.parent.mkdir(parents=True)
        path.write_bytes(plistlib.dumps({'System': 'not a dictionary'}))
        before = path.read_bytes()
        self.assertEqual(self.run_tool('--write'), 0)
        self.assertEqual(path.read_bytes(), before)
        path.write_bytes(b'not a plist')
        self.assertEqual(self.run_tool('--write'), 0)
        self.assertEqual(path.read_bytes(), b'not a plist')

    def test_local_host_name_derivation_matches_macos(self):
        derive = locale_tool.local_host_name
        # Setup Assistant's apostrophe is U+2019; an ASCII one is dropped too.
        self.assertEqual(derive('Pedro\u2019s MacBook Pro'), 'Pedros-MacBook-Pro')
        self.assertEqual(derive("Jo's iMac"), 'Jos-iMac')
        self.assertEqual(derive('Kitchen Mac mini (2)'), 'Kitchen-Mac-mini-2')
        self.assertEqual(derive('A' * 70), 'A' * 63)
        # Always a DNS label: no leading or trailing hyphen, never empty.
        self.assertEqual(derive(' Mac '), 'Mac')
        self.assertEqual(derive('x' * 62 + ' y'), 'x' * 62)
        self.assertIsNone(derive('\u2019 \u2019'))
        self.assertEqual(locale_tool.name_encoding('Pedro\u2019s MacBook Pro'), 0)
        self.assertEqual(locale_tool.name_encoding('\u738b\u2019s MacBook Pro'), 0x08000100)

    @unittest.skipUnless(shutil.which('cc'), 'C compiler required')
    def test_kernel_hostname_reader_reads_the_written_file(self):
        self.assertEqual(self.run_tool('--write'), 0)
        patch = (ROOT / 'patches/xnu.patch').read_text()
        name = 'darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/helper/misc/sysctl_kern.c'
        section = patch.split(f'diff --git a/{name} b/{name}\n', 1)[1].split('\ndiff --git ', 1)[0]
        source = '\n'.join(line[1:] for line in section.splitlines()
                           if line.startswith(('+', ' ')) and not line.startswith('+++')) + '\n'

        def function(signature):
            start = source.index(signature)
            return source[start:source.index('\n}\n', start) + 3]

        helpers = '\n'.join(function(signature) for signature in (
            'static int hostname_tag_is(', 'static const char* hostname_element_text(',
            'static int darling_plist_local_host_name('))
        harness = """
#include <stdio.h>
#include <string.h>
#define HOSTNAME_LABEL_MAX 63
%s
int main(int argc, char** argv)
{
    static char xml[1 << 20];
    char out[64];
    FILE* f = fopen(argv[1], "rb");
    unsigned long size = f ? fread(xml, 1, sizeof(xml), f) : 0;
    if (!darling_plist_local_host_name(xml, size, out, sizeof(out)))
        return 1;
    puts(out);
    return 0;
}
""" % helpers
        with tempfile.TemporaryDirectory() as folder:
            source_path = Path(folder) / 'reader.c'
            binary = Path(folder) / 'reader'
            source_path.write_text(harness)
            subprocess.run(['cc', '-Wall', str(source_path), '-o', str(binary)], check=True)
            result = subprocess.run([str(binary), str(self.prefix / self.SC)],
                                    capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), self.names()[1]['LocalHostName'])

    def test_systemconfiguration_reads_the_names_from_the_preferences_file(self):
        patch = (ROOT / 'patches/configd.patch').read_text()
        name = 'darling/src/SystemConfiguration.fproj/stubs.cpp'
        section = patch.split(f'diff --git a/{name} b/{name}\n', 1)[1].split('\ndiff --git ', 1)[0]
        added = '\n'.join(line[1:] for line in section.splitlines()
                          if line.startswith('+') and not line.startswith('+++'))
        self.assertIn('#define SC_PREFERENCES_PATH "/Library/Preferences/SystemConfiguration/preferences.plist"',
                      added)
        self.assertIn('copyPreferencesString(kSCCompSystem, nullptr, kSCPropSystemComputerName, nameEncoding)',
                      added)
        self.assertIn('copyPreferencesString(kSCCompNetwork, kSCCompHostNames, kSCPropNetLocalHostName, nullptr)',
                      added)
        # The file may be XML or binary for CoreFoundation; only the kernel needs XML.
        self.assertIn('CFPropertyListCreateWithData(', added)
        self.assertIn('kSCPropSystemComputerNameEncoding', added)

    def test_install_provisions_language_preferences(self):
        script = (ROOT / 'scripts/install-runtime.sh').read_text()
        self.assertIn('tools/provision-user-locale.py" --prefix "$prefix_dir" --write', script)
        self.assertLess(script.index('provision-framework-info.py'), script.index('provision-user-locale.py'))


if __name__ == '__main__':
    unittest.main()
