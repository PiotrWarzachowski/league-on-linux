"""Text Input Sources answer for the host keyboard layout as on macOS 15.5.

TISCopyCurrentKeyboardLayoutInputSource gave only uchr data, the raw XKB group
name ("Polish") and the XKB layout name as its language: no input source ID,
type, category or flags, so TISGetInputSourceProperty(kTISPropertyInputSourceID)
was NULL. The ASCII-capable calls gave NULL and an empty list, and
TISCreateInputSourceList, TISCopyInputSourceForLanguage and TISSelectInputSource
did not exist. LMGetKbdType gave 0, which KBGetLayoutType does not know.

The current source is now the macOS layout com.apple.HIToolbox names
(AppleCurrentKeyboardLayoutInputSourceID, which provision-user-locale.py
writes) or, failing that, the one the live XKB group maps to, with the same
XKB -> macOS mapping as the provisioner. Its name and languages are the ones
TIS reports for that layout on the macOS 15.5 (24F74) reference.

The mapping is a plain C file that compiles here; the rest is read from the
patched sources. Nothing starts Darling.
"""
from pathlib import Path
import importlib.util
import json
import re
import shutil
import subprocess
import tempfile
import unittest

import test_runtime_compatibility as compat

ROOT = Path(__file__).resolve().parents[1]
PATCH = 'patches/darling.patch'
HITOOLBOX = 'src/frameworks/Carbon/HIToolbox/'
NEW_FILES = (HITOOLBOX + 'src/KeyboardLayouts.c', HITOOLBOX + 'src/KeyboardLayouts.h')

_spec = importlib.util.spec_from_file_location('user_locale', ROOT / 'tools/provision-user-locale.py')
locale_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(locale_tool)

# The group name xkeyboard-config gives each (layout, variant) the
# provisioner maps; the X11 backend reports the group name, not the variant.
XKB_GROUP_NAMES = {
    ('us', ''): 'English (US)',
    ('us', 'mac'): 'English (Macintosh)',
    ('us', 'dvorak'): 'English (Dvorak)',
    ('us', 'colemak'): 'English (Colemak)',
    ('gb', ''): 'English (UK)',
    ('gb', 'extd'): 'English (UK, extended, Windows)',
    ('gb', 'mac'): 'English (UK, Macintosh)',
    ('de', ''): 'German',
    ('de', 'nodeadkeys'): 'German (no dead keys)',
    ('de', 'mac'): 'German (Macintosh)',
    ('de', 'mac_nodeadkeys'): 'German (Macintosh, no dead keys)',
    ('fr', ''): 'French',
    ('fr', 'mac'): 'French (Macintosh)',
    ('pl', ''): 'Polish',
}

# kTISPropertyLocalizedName on the reference in an English process. The
# com.apple.HIToolbox "KeyboardLayout Name" of Polish Pro is "Polish Pro", but
# TIS calls it "Polish".
TIS_NAMES = {'US': 'U.S.', 'British': 'British', 'German': 'German', 'French': 'French',
             'PolishPro': 'Polish', 'Dvorak': 'Dvorak', 'Colemak': 'Colemak'}
# Primary language and length of kTISPropertyInputSourceLanguages there.
TIS_LANGUAGES = {'US': ('en', 93), 'British': ('en', 92), 'German': ('de', 92), 'French': ('fr', 92),
                 'PolishPro': ('pl', 54), 'Dvorak': ('en', 92), 'Colemak': ('en', 92)}
ISO_LAYOUTS = {'British', 'German', 'French', 'PolishPro'}

HARNESS = r'''
#include "KeyboardLayouts.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void info(const struct DarlingKeyboardLayout* l)
{
	if (!l) { puts("NULL"); return; }
	printf("%s\t%d\t%s\t%d\t%u\t", l->suffix, l->layoutID, l->localizedName, l->iso,
		(unsigned) DarlingKeyboardType(l));
	for (size_t i = 0; i < l->languageCount; i++)
		printf("%s%s", i ? "," : "", l->languages[i]);
	putchar('\n');
}

int main(void)
{
	char line[512];
	while (fgets(line, sizeof(line), stdin))
	{
		line[strcspn(line, "\n")] = 0;
		char* op = line;
		char* a = strchr(op, '\t');
		char* b = NULL;
		if (a) { *a++ = 0; b = strchr(a, '\t'); if (b) *b++ = 0; }
		if (!strcmp(op, "xkb")) info(DarlingKeyboardLayoutForXKB(a, b));
		else if (!strcmp(op, "id")) info(DarlingKeyboardLayoutForInputSourceID(a));
		else if (!strcmp(op, "nullid")) info(DarlingKeyboardLayoutForInputSourceID(NULL));
		else if (!strcmp(op, "nullxkb")) info(DarlingKeyboardLayoutForXKB(NULL, NULL));
		else if (!strcmp(op, "default")) info(DarlingDefaultKeyboardLayout());
		else if (!strcmp(op, "lang"))
			printf("%d\n", DarlingKeyboardLayoutTypesLanguage(DarlingKeyboardLayoutForInputSourceID(a), b));
		else if (!strcmp(op, "phys"))
		{
			unsigned t = DarlingPhysicalLayoutType(atoi(a));
			printf("%c%c%c%c\n", t >> 24, (t >> 16) & 255, (t >> 8) & 255, t & 255);
		}
		fflush(stdout);
	}
	return 0;
}
'''

_SOURCES = {}


def read_darling_source(case, path):
    """The patched Darling file at path, relative to the Darling checkout."""
    if path not in _SOURCES:
        _SOURCES[path] = compat.CompatibilityChecks.patched(case, 'darling', path)
    return _SOURCES[path]


def function(source, name):
    return compat.function(source, name)


class Sources(unittest.TestCase):
    def source(self, name):
        return read_darling_source(self, HITOOLBOX + name)


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class KeyboardLayoutMappingTests(Sources):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        folder = Path(work.name)
        (folder / 'KeyboardLayouts.h').write_text(self.source('src/KeyboardLayouts.h'))
        (folder / 'KeyboardLayouts.c').write_text(self.source('src/KeyboardLayouts.c'))
        (folder / 'check.c').write_text(HARNESS)
        binary = folder / 'check'
        result = subprocess.run(['cc', '-std=c11', '-O0', '-Wall', '-Wextra', '-Werror', '-I', str(folder),
                                 str(folder / 'check.c'), str(folder / 'KeyboardLayouts.c'), '-o', str(binary)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.binary = binary

    def ask(self, *queries):
        text = ''.join('\t'.join(query) + '\n' for query in queries)
        result = subprocess.run([str(self.binary)], input=text, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def layout(self, line):
        if line == 'NULL':
            return None
        suffix, layout_id, name, iso, kbd_type, languages = line.split('\t')
        return {'suffix': suffix, 'id': int(layout_id), 'name': name, 'iso': iso == '1',
                'kbd_type': int(kbd_type), 'languages': languages.split(',')}

    def test_xkb_groups_map_as_the_provisioner_maps_them(self):
        self.assertEqual(set(XKB_GROUP_NAMES), set(locale_tool.XKB_LAYOUTS))
        keys = sorted(XKB_GROUP_NAMES)
        answers = self.ask(*[('xkb', layout, XKB_GROUP_NAMES[(layout, variant)]) for layout, variant in keys])
        for (layout, variant), line in zip(keys, answers):
            with self.subTest(layout=layout, variant=variant):
                self.assertEqual(self.layout(line)['suffix'], locale_tool.mac_layout((layout, variant)))

    def test_every_provisioned_layout_is_presented_with_its_macos_values(self):
        self.assertEqual(set(TIS_NAMES), set(locale_tool.MAC_LAYOUTS))
        names = sorted(locale_tool.MAC_LAYOUTS)
        answers = self.ask(*[('id', 'com.apple.keylayout.' + name) for name in names])
        for name, line in zip(names, answers):
            with self.subTest(layout=name):
                layout = self.layout(line)
                self.assertEqual(layout['suffix'], name)
                self.assertEqual(layout['id'], locale_tool.MAC_LAYOUTS[name][0])
                self.assertEqual(layout['name'], TIS_NAMES[name])
                first, count = TIS_LANGUAGES[name]
                self.assertEqual((layout['languages'][0], len(layout['languages'])), (first, count))
                self.assertEqual(len(set(layout['languages'])), count)
                self.assertEqual(layout['iso'], name in ISO_LAYOUTS)
                # gestaltThirdPartyANSIKbd / gestaltThirdPartyISOKbd.
                self.assertEqual(layout['kbd_type'], 41 if name in ISO_LAYOUTS else 40)

    def test_language_lists_differ_as_on_the_reference(self):
        lines = self.ask(*[('id', 'com.apple.keylayout.' + name) for name in ('US', 'British', 'PolishPro')])
        us, british, polish = (set(self.layout(line)['languages']) for line in lines)
        self.assertEqual(us - british, {'nl'})
        self.assertEqual(british - us, set())
        self.assertNotIn('fr', polish)
        self.assertTrue({'pl', 'en', 'de', 'hi_Latn'} <= polish)

    def test_other_layouts_and_variants_present_us(self):
        answers = self.ask(('xkb', 'ru', 'Russian'), ('xkb', 'us', 'English (intl., with AltGr dead keys)'),
                           ('xkb', 'gb', 'English (UK, Dvorak)'), ('xkb', 'pl', 'Polish (Dvorak)'),
                           ('xkb', 'de', 'German (Dvorak)'), ('nullxkb',), ('default',))
        self.assertEqual([self.layout(line)['suffix'] for line in answers], ['US'] * 7)
        self.assertEqual(self.layout(answers[-1])['name'], 'U.S.')

    def test_unknown_group_name_uses_the_base_variant(self):
        answers = self.ask(('xkb', 'pl', '?'), ('xkb', 'gb', ''), ('xkb', 'de', '?'), ('xkb', 'cz', '?'))
        self.assertEqual([self.layout(line)['suffix'] for line in answers], ['PolishPro', 'British', 'German', 'US'])

    def test_only_known_input_source_ids_resolve(self):
        answers = self.ask(('id', 'com.apple.keylayout.ABC'), ('id', 'com.apple.keylayout.'),
                           ('id', 'com.apple.keylayout.polishpro'), ('id', 'PolishPro'), ('nullid',))
        self.assertEqual(answers, ['NULL'] * 5)

    def test_languages_match_as_tis_copy_input_source_for_language(self):
        # The reference with Polish Pro answered en, pl, de, en-US, pl-PL, en_GB,
        # EN and hi_Latn, and gave NULL for fr, ja, hi and "".
        queries = [('lang', 'com.apple.keylayout.PolishPro', language)
                   for language in ('en', 'pl', 'de', 'en-US', 'pl-PL', 'en_GB', 'EN', 'hi_Latn',
                                    'fr', 'ja', 'hi', '')]
        queries.append(('lang', 'com.apple.keylayout.US', 'nl'))
        queries.append(('lang', 'com.apple.keylayout.British', 'nl'))
        self.assertEqual(self.ask(*queries), ['1'] * 8 + ['0'] * 4 + ['1', '0'])

    def test_physical_layout_types(self):
        types = (0, 37, 38, 39, 40, 41, 42, 204, 205, 206)
        self.assertEqual(self.ask(*[('phys', str(t)) for t in types]),
                         ['????', 'ANSI', 'ISO ', 'JIS ', 'ANSI', 'ISO ', 'JIS ', 'ANSI', 'ISO ', 'JIS '])


@unittest.skipUnless(shutil.which('patch'), 'patch required')
class TextInputSourcesSourceTests(Sources):
    def setUp(self):
        self.tis = self.source('src/TextInputSources.mm')

    def test_new_files_are_built_and_tracked(self):
        component = next(c for c in json.loads((ROOT / 'upstream/manifest.json').read_text())['components']
                         if c['patch'] == PATCH)
        for path in NEW_FILES:
            self.assertIn(path, component['new_files'])
        self.assertIn('src/KeyboardLayouts.c', self.source('CMakeLists.txt'))
        # The helpers stay internal: macOS HIToolbox exports none of them.
        header = self.source('src/KeyboardLayouts.h')
        self.assertIn('#pragma GCC visibility push(hidden)', header)
        self.assertLess(header.index('push(hidden)'), header.index('struct DarlingKeyboardLayout {'))

    def test_preferences_come_before_the_live_xkb_group(self):
        preferred = function(self.tis, 'preferredLayout')
        self.assertIn('CFPreferencesCopyAppValue(CFSTR("AppleCurrentKeyboardLayoutInputSourceID"),\n'
                      '\t\tCFSTR("com.apple.HIToolbox"))', preferred)
        self.assertIn('CFGetTypeID(value) == CFStringGetTypeID()', preferred)
        self.assertIn('CFRelease(value);', preferred)
        current = function(self.tis, 'TISCopyCurrentKeyboardLayoutInputSource')
        self.assertIn('const struct DarlingKeyboardLayout* layout = preferred;\n\tif (layout == NULL)\n'
                      '\t\tlayout = display ? displayLayout(display) : DarlingDefaultKeyboardLayout();', current)
        self.assertIn('DarlingKeyboardLayoutForXKB([name UTF8String], [fullName UTF8String])',
                      function(self.tis, 'displayLayout'))

    def test_current_source_has_the_macos_properties(self):
        create = function(self.tis, 'createSource')
        keys = re.search(r'const void\* keys\[\] = \{(.*?)\};', create, re.S).group(1).split()
        values = re.search(r'const void\* values\[\] = \{(.*?)\};', create, re.S).group(1).split()
        pairs = dict(zip((k.rstrip(',') for k in keys), (v.rstrip(',') for v in values)))
        self.assertEqual(pairs, {
            'kTISPropertyInputSourceID': 'sourceID',
            'kTISPropertyInputSourceType': 'kTISTypeKeyboardLayout',
            'kTISPropertyInputSourceCategory': 'kTISCategoryKeyboardInputSource',
            'kTISPropertyInputSourceIsASCIICapable': 'kCFBooleanTrue',
            'kTISPropertyInputSourceIsEnableCapable': 'kCFBooleanTrue',
            'kTISPropertyInputSourceIsSelectCapable': 'kCFBooleanTrue',
            'kTISPropertyInputSourceIsEnabled': 'kCFBooleanTrue',
            'kTISPropertyInputSourceIsSelected': 'kCFBooleanTrue',
            'kTISPropertyBundleID': 'CFSTR("com.apple.keyboardlayout.all")',
            'kTISPropertyLocalizedName': 'localizedName',
            'kTISPropertyInputSourceLanguages': 'languages',
            # The uchr data stays, and is last so a source without it drops it.
            'kTISPropertyUnicodeKeyLayoutData': 'uchr',
        })
        self.assertEqual(keys[-1], 'kTISPropertyUnicodeKeyLayoutData,')
        self.assertIn('- (uchr == NULL ? 1 : 0)', create)
        self.assertIn('CFSTR(DARLING_KEYLAYOUT_PREFIX "%s"), layout->suffix', create)
        for name in ('sourceID', 'localizedName', 'languages'):
            self.assertIn('CFRelease(%s);' % name, create)

    def test_cached_source_is_retained_not_over_released(self):
        current = function(self.tis, 'TISCopyCurrentKeyboardLayoutInputSource')
        # A cache hit hands out its own +1 reference.
        self.assertIn('TISInputSourceRef rv = (TISInputSourceRef) CFRetain(g_lastKeyboardLayout);', current)
        # The cache holds one reference of its own and drops the old one.
        self.assertIn('if (g_lastKeyboardLayout != NULL)\n\t\t\tCFRelease(g_lastKeyboardLayout);\n'
                      '\t\tg_lastKeyboardLayout = (CFDictionaryRef) CFRetain(dict);', current)
        self.assertIn('preferred == g_lastPreferredLayout', current)
        self.assertTrue(current.rstrip().endswith('return (TISInputSourceRef) dict;\n}'))
        self.assertEqual(current.count('CFRelease(g_lastKeyboardLayout)'), 1)

    def test_copy_and_create_calls_return_owned_current_source(self):
        for name in ('TISCopyCurrentKeyboardInputSource', 'TISCopyCurrentASCIICapableKeyboardInputSource',
                     'TISCopyCurrentASCIICapableKeyboardLayoutInputSource'):
            self.assertIn('return TISCopyCurrentKeyboardLayoutInputSource();', function(self.tis, name))
        listing = function(self.tis, 'TISCreateInputSourceList')
        self.assertIn('if (sourceMatches(current, properties))\n\t\tlist = CFArrayCreate(NULL, '
                      '(const void**) &current, 1, &kCFTypeArrayCallBacks);', listing)
        self.assertIn('CFRelease(current);\n\treturn list;', listing)
        self.assertIn('CFArrayRef list = NULL;', listing)
        matches = function(self.tis, 'sourceMatches')
        self.assertIn('matches = value != NULL && CFEqual(value, values[i]);', matches)
        ascii = function(self.tis, 'TISCreateASCIICapableInputSourceList')
        self.assertIn('current ? 1 : 0, &kCFTypeArrayCallBacks', ascii)
        self.assertNotIn('return NULL', ascii)
        language = function(self.tis, 'TISCopyInputSourceForLanguage')
        self.assertIn('DarlingKeyboardLayoutTypesLanguage(layoutOfSource(current), text)', language)
        self.assertIn('return current;\n\tCFRelease(current);\n\treturn NULL;', language)

    def test_select_and_enable_answer_for_the_current_source(self):
        for name in ('TISSelectInputSource', 'TISEnableInputSource'):
            self.assertIn('return isCurrentSource(inputSource) ? noErr : kTISParamErr;', function(self.tis, name))
        for name in ('TISDeselectInputSource', 'TISDisableInputSource'):
            self.assertIn('return kTISParamErr;', function(self.tis, name))
        self.assertIn('kTISParamErr = -50', self.tis)
        same = function(self.tis, 'isCurrentSource')
        self.assertIn('CFEqual(wanted, have)', same)
        self.assertIn('CFRelease(current);', same)

    def test_header_declares_apple_signatures(self):
        header = self.source('include/HIToolbox/TextInputSources.h')
        for declaration in (
                'extern CFArrayRef TISCreateInputSourceList(CFDictionaryRef properties, Boolean includeAllInstalled);',
                'extern TISInputSourceRef TISCopyInputSourceForLanguage(CFStringRef language);',
                'extern TISInputSourceRef TISCopyCurrentASCIICapableKeyboardInputSource(void);',
                'extern CFArrayRef TISCreateASCIICapableInputSourceList(void);',
                'extern OSStatus TISSelectInputSource(TISInputSourceRef inputSource);',
                'extern OSStatus TISDeselectInputSource(TISInputSourceRef inputSource);',
                'extern OSStatus TISEnableInputSource(TISInputSourceRef inputSource);',
                'extern OSStatus TISDisableInputSource(TISInputSourceRef inputSource);',
                'extern void* TISGetInputSourceProperty(TISInputSourceRef inputSource, CFStringRef propertyKey);'):
            self.assertIn(declaration, header)

    def test_property_keys_have_the_macos_values(self):
        values = dict(re.findall(r'const CFStringRef (\w+) = CFSTR\("([^"]+)"\);',
                                 self.source('src/constants.c') + self.tis))
        for key, value in {
                'kTISPropertyInputSourceIsEnabled': 'TSMInputSourcePropertyIsEnabled',
                'kTISPropertyInputSourceIsSelected': 'TSMInputSourcePropertyIsSelected',
                'kTISPropertyInputSourceIsEnableCapable': 'TISPropertyInputSourceIsEnableCapable',
                'kTISPropertyInputSourceIsSelectCapable': 'TISPropertyInputSourceIsSelectCapable',
                'kTISPropertyBundleID': 'TSMInputSourcePropertyBundleID',
                'kTISPropertyInputModeID': 'TSMInputSourcePropertyInputMode',
                'kTISPropertyLocalizedName': 'TSMInputSourcePropertyLocalizedName',
                'kTISPropertyInputSourceLanguages': 'TISPropertyInputSourceLanguages',
                'kTISNotifyEnabledKeyboardInputSourcesChanged':
                    'com.apple.Carbon.TISNotifyEnabledKeyboardInputSourcesChanged'}.items():
            self.assertEqual(values.get(key), value, key)

    def test_keyboard_type_follows_the_current_layout(self):
        events = self.source('src/Events.cpp')
        self.assertIn('return DarlingKeyboardType(DarlingCurrentKeyboardLayout());', function(events, 'LMGetKbdType'))
        self.assertIn('return DarlingPhysicalLayoutType(iKeyboardType);',
                      function(self.source('src/Keyboards.cpp'), 'KBGetLayoutType'))
        current = function(self.tis, 'DarlingCurrentKeyboardLayout')
        self.assertIn('CFRelease(source);', current)
        self.assertIn('return layout ? layout : DarlingDefaultKeyboardLayout();', current)


if __name__ == '__main__':
    unittest.main()
