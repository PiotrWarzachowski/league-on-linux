"""plutil(1) answers like macOS 15.5; source-only, never starts Darling.

Darling's src/tools/plutil.c (in patches/darling.patch) keeps everything but
the CoreFoundation property list parsing and writing between the BEGIN/END
plutil-core markers. These tests compile that section on the host with
tests/fixtures/plutil_harness.c and compare its output, messages and exit
codes with /usr/bin/plutil on a macOS 15.5 (24F74) reference Mac.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / 'patches/darling.patch'
SOURCE = 'src/tools/plutil.c'
HARNESS = ROOT / 'tests/fixtures/plutil_harness.c'
HELP = (ROOT / 'tests/fixtures/plutil-help.txt').read_text()
BEGIN = '/* BEGIN plutil-core */'
END = '/* END plutil-core */'

HEAD = '''#define _GNU_SOURCE
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <unistd.h>
'''

# Key order of `plutil -p` (and JSON, Swift, Obj-C and raw) for these keys,
# measured on macOS 15.5.
KEY_ORDER = [
    "", "\u0301", "\t", "\n", " ", "  ", "_", "-", "-1", "\u2013", "\u2014", ",", ";", ":",
    "!", "\u00a1", "?", "\u00bf", ".", "\u2026", "\u00b7", "'", "\u2018", "\"", "\u201c", "(",
    ")", "[", "]", "{", "}", "\u00a7", "@", "*", "/", "\\", "&", "#", "%", "`", "^", "\u00b0",
    "\u00a9", "+", "\u00f7", "\u00d7", "<", "=", ">", "|", "~", "\U0001f600", "$", "\u00a3",
    "\u20ac", "0", "00", "000", "1", "\uff11", "1,5", "1.5", "2", "3", "4", "5", "6", "7", "8",
    "9", "a", "\uff41", "A", "\uff21", "\u00e5", "\u00e4", "\u00c4", "a\tb", "a 1", "a b",
    "a\u00a0b", "a_b", "a-b", "a.b", "a1", "a01", "a001", "A1", "a1a", "a1b", "a2", "a9b",
    "a10", "a10b", "ab", "aB", "Ab", "AB", "ae", "\u00e6", "b", "B", "c", "C", "\u00e7", "d",
    "D", "e", "E", "\u00e9", "\u00c9", "\u00ea", "\u00e91", "e2", "f", "F", "fi", "\ufb01",
    "g", "G", "h", "H", "i", "I", "j", "J", "k", "K", "l", "L", "\u0142", "\u0141", "m", "M",
    "n", "N", "\u00f1", "o", "O", "\u00f8", "oe", "\u0153", "p", "P", "q", "Q", "r", "R", "s",
    "S", "ss", "\u00df", "t", "T", "u", "U", "v", "V", "w", "W", "x", "X", "x9", "x09", "x9.5",
    "x10", "y", "Y", "z", "Z", "\u017c", "\u00fe", "\u03b1", "\u03c9", "\u03a9", "\u044f",
    "\u4e2d", "\u65e5\u672c",
]

UNIT = [
    # -p a.plist
    '{\n'
    '  "Alpha" => "he said "hi" \\ back/slash"\n'
    '  "arr" => [\n'
    '    0 => 1\n'
    '    1 => "two"\n'
    '    2 => 0.1\n'
    '    3 => 3\n'
    '    4 => -14.89999389648438\n'
    '    5 => 1\n'
    '    6 => 0\n'
    '    7 => [\n'
    '    ]\n'
    '    8 => {\n'
    '    }\n'
    '  ]\n'
    '  "big" => 9223372036854775807\n'
    '  "data" => {length = 4, bytes = 0x01020304}\n'
    '  "date" => 2026-12-01 10:00:00 +0000\n'
    '  "dict" => {\n'
    '    "empty" => {\n'
    '    }\n'
    '    "inner" => -5\n'
    '    "uni" => "zażółć “q”"\n'
    '  }\n'
    '  "dot.key" => "dotted"\n'
    '  "longdata" => {length = 32, bytes = 0x00010203 04050607 08090a0b 0c0d0e0f ... 18191a1b 1c1d1e1f }\n'
    '  "nl" => "a\nb\tc"\n'
    '  "third" => 0.3333333333333333\n'
    '  "zeta" => "last"\n'
    '}',
    # -p j.plist
    '{\n'
    '  "b" => [\n'
    '    0 => 1\n'
    '    1 => 0.1\n'
    '    2 => 3\n'
    '    3 => 1e+30\n'
    '    4 => 1\n'
    '    5 => [\n'
    '    ]\n'
    '    6 => {\n'
    '    }\n'
    '  ]\n'
    '  "c" => {\n'
    '  }\n'
    '  "d" => -0.5\n'
    '  "uni" => "“x” \U0001f600"\n'
    '  "zeta" => "a/b "q" \\ é\t\n"\n'
    '}',
    # -convert json -r j.plist
    '{\n'
    '  "b" : [\n'
    '    1,\n'
    '    0.10000000000000001,\n'
    '    3,\n'
    '    1e+30,\n'
    '    true,\n'
    '    [\n'
    '\n'
    '    ],\n'
    '    {\n'
    '\n'
    '    }\n'
    '  ],\n'
    '  "c" : {\n'
    '\n'
    '  },\n'
    '  "d" : -0.5,\n'
    '  "uni" : "“x” \U0001f600",\n'
    '  "zeta" : "a\\/b \\"q\\" \\\\ é\\t\\n"\n'
    '}',
    # -convert swift j.plist
    '/// Generated from j.plist\n'
    'let j : [String : Any] = [\n'
    '        "b" : [\n'
    '            1,\n'
    '            0.100000,\n'
    '            3.000000,\n'
    '            1000000000000000019884624838656.000000,\n'
    '            true,\n'
    '            [\n'
    '            ],\n'
    '    [\n'
    '    ],\n'
    '],\n'
    '        "c" : [\n'
    '],\n'
    '        "d" : -0.500000,\n'
    '        "uni" : "“x” \U0001f600",\n'
    '        "zeta" : "a/b \\"q\\" \\ é\t\n",\n'
    '    ]',
    # -convert objc j.plist
    '/// Generated from j.plist\n'
    '__attribute__((visibility("hidden")))\n'
    'NSDictionary * const j = @{\n'
    '    @"b" : @[\n'
    '        @1,\n'
    '        @0.100000,\n'
    '        @3.000000,\n'
    '        @1000000000000000019884624838656.000000,\n'
    '        @YES,\n'
    '        @[\n'
    '        ],\n'
    '        @{\n'
    '        },\n'
    '    ],\n'
    '    @"c" : @{\n'
    '    },\n'
    '    @"d" : @-0.500000,\n'
    '    @"uni" : @"“x” \U0001f600",\n'
    '    @"zeta" : @"a/b \\"q\\" \\ é\t\n",\n'
    '};\n',
    # -convert swift dd.plist
    '/// Generated from dd.plist\n'
    'let dd : [String : Any] = [\n'
    '        "arr" : [\n'
    '            Date(timeIntervalSinceReferenceDate: 817812000.000000),\n'
    '            Data(bytes: [0x1,0x2,]),\n'
    '],\n'
    '        "da" : Data(bytes: [0x0,0x1,0x2,0x3,0x4,0x5,0x6,0x7,0x8,0x9,0xA,0xB,0xC,0xD,0xE,0xF,'
    '0x10,0x11,0x12,0x13,0x14,0x15,0x16,0x17,0x18,0x19,0x1A,0x1B,0x1C,0x1D,0x1E,0x1F,]),\n'
    '        "dt" : Date(timeIntervalSinceReferenceDate: 817812000.000000),\n'
    '    ]',
    # Obj-C cannot hold dates and data, JSON neither; j.plist is valid JSON.
    '1 0 1',
    # -p dt.plist
    '{\n'
    '  "d" => 2026-12-01 10:00:00 +0000\n'
    '  "inf" => inf\n'
    '  "n" => nan\n'
    '  "old" => 1900-01-01 00:00:00 +0000\n'
    '  "r" => -0\n'
    '}',
    '1900-01-01T00:00:00Z',
    # 4-byte real and unsigned integer: -p, JSON, raw
    '{\n  "f" => 0.9792427\n  "u" => 18446744073709551615\n}',
    '{"f":0.97924268245697021,"u":18446744073709551615}',
    '0.979243',
    # raw for each type
    'hello', '42', '1.500000', 'true', 'false', '2026-12-01T10:00:00Z', 'AQIDBA==', '2',
    'a\nB\nz', '10000000000000000.000000',
    # Foundation description in "Value ... already exists"
    '(\n'
    '    "za\\U017c\\U00f3\\U0142\\U0107 \\U201cq\\U201d",\n'
    '    "a b",\n'
    '    "a_b",\n'
    '    "0.5",\n'
    '    3,\n'
    '    1,\n'
    '    "2026-12-01 10:00:00 +0000",\n'
    '        {\n'
    '        "x y" = 1;\n'
    '    },\n'
    '        (\n'
    '    ),\n'
    '    x\n'
    ')',
    'Index 9 out of bounds in array (\n'
    '    first,\n'
    '    x,\n'
    '    y,\n'
    '    appended\n'
    ') of count 4 at keypath 9',
]


def added_file(path):
    """Return the added/kept lines of path's hunks in patches/darling.patch."""
    text = PATCH.read_text()
    start = text.index('+++ b/' + path + '\n')
    end = text.find('\ndiff --git ', start)
    section = text[start:end if end != -1 else len(text)]
    return '\n'.join(line[1:] for line in section.splitlines()[1:]
                     if line[:1] in ('+', ' ') and not line.startswith('+++'))


def compiler():
    for name in ('cc', 'clang', 'gcc'):
        path = shutil.which(name)
        if path:
            return path
    return None


class PlutilSourceTests(unittest.TestCase):
    def setUp(self):
        self.source = added_file(SOURCE)

    def test_installed_as_usr_bin_plutil(self):
        cmake = added_file('src/tools/CMakeLists.txt')
        self.assertIn('add_darling_executable(plutil plutil.c)', cmake)
        self.assertIn('target_link_libraries(plutil CoreFoundation)', cmake)
        self.assertIn('install(TARGETS plutil DESTINATION libexec/darling/usr/bin)', cmake)

    def test_header_and_license(self):
        head = self.source[:600]
        self.assertIn('SPDX-License-Identifier: GPL-3.0-only', head)
        self.assertIn('darling-lol compatibility work', head)

    def test_corefoundation_reads_and_writes_property_lists(self):
        for call in ('CFPropertyListCreateWithData(', 'CFPropertyListCreateData(',
                     'kCFPropertyListBinaryFormat_v1_0', 'kCFPropertyListXMLFormat_v1_0',
                     'kCFErrorDebugDescriptionKey', '_CFKeyedArchiverUIDCreate('):
            self.assertIn(call, self.source)
        core = self.source[self.source.index(BEGIN):self.source.index(END)]
        self.assertNotIn('CFStringRef', core)


class PlutilHost(unittest.TestCase):
    """Builds the plain-C core with the harness once for the classes below."""
    exe = None

    @classmethod
    def setUpClass(cls):
        cc = compiler()
        if cc is None:
            raise unittest.SkipTest('no C compiler')
        source = added_file(SOURCE)
        core = source[source.index(BEGIN):source.index(END) + len(END)]
        cls.build = tempfile.mkdtemp()
        src = os.path.join(cls.build, 'plutil_host.c')
        cls.exe = os.path.join(cls.build, 'plutil')
        Path(src).write_text(HEAD + core + '\n' + HARNESS.read_text())
        subprocess.run([cc, '-std=c99', '-Wall', '-Werror', '-Wno-unused-function',
                        '-o', cls.exe, src], check=True)
        cls.work = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.build, ignore_errors=True)
        shutil.rmtree(cls.work, ignore_errors=True)

    def write(self, name, text):
        path = os.path.join(self.work, name)
        Path(path).write_text(text)
        return name

    def plist(self, name, value):
        """A harness property list: "#plist" and the value as JSON."""
        return self.write(name, '#plist\n' + json.dumps(value))

    def run_plutil(self, *args, stdin=None):
        r = subprocess.run([self.exe, *args], cwd=self.work, input=stdin, capture_output=True,
                           text=True)
        return r.stdout, r.stderr, r.returncode


class PlutilFormatTests(PlutilHost):
    def test_formatters_print_like_macos(self):
        out = subprocess.run([self.exe, '--unit'], check=True, capture_output=True,
                             text=True).stdout
        printed = out.split('\n<<END>>\n')
        self.assertEqual(len(printed), len(UNIT) + 1)
        for i, (got, want) in enumerate(zip(printed, UNIT)):
            with self.subTest(case=i, start=want[:40]):
                self.assertEqual(got, want)

    def test_keys_sort_in_finder_order(self):
        name = self.plist('order.plist', {k: i for i, k in enumerate(KEY_ORDER)})
        out, _, rc = self.run_plutil('-p', name)
        self.assertEqual(rc, 0)
        self.assertEqual([int(n) for n in re.findall(r'=> (\d+)\n', out)],
                         list(range(len(KEY_ORDER))))

    def test_swift_layout_and_type_annotation(self):
        # Measured macOS 15.5 output, indentation quirks included.
        name = self.plist('t5.plist', [{'a': [1, {'b': [2]}]}])
        out, _, rc = self.run_plutil('-convert', 'swift', '-o', '-', name)
        self.assertEqual((out, rc), (
            '/// Generated from t5.plist\nlet t5 = [\n    [\n        "a" : [\n            1,\n'
            '    [\n        "b" : [\n            2,\n],\n    ],\n],\n    ],\n]', 0))
        name = self.plist('top.plist', ['x', 1, {'a': {'b': 'c'}}])
        out, _, _ = self.run_plutil('-convert', 'swift', '-o', '-', name)
        self.assertEqual(out, '/// Generated from top.plist\nlet top : [Any] = [\n    "x",\n    1,\n'
                              '    [\n        "a" : [\n    "b" : "c",\n],\n    ],\n]')
        name = self.plist('h4.plist', {'a': 1, 'b': True})
        out, _, _ = self.run_plutil('-convert', 'swift', '-o', '-', name)
        self.assertEqual(out, '/// Generated from h4.plist\nlet h4 = [\n        "a" : 1,\n'
                              '        "b" : true,\n    ]')

    def test_objc_names_and_header(self):
        name = self.plist('my-file.plist', {'a': 1})
        out, _, _ = self.run_plutil('-convert', 'objc', '-o', '-', name)
        self.assertEqual(out, '/// Generated from my-file.plist\n__attribute__((visibility("hidden")))\n'
                              'NSDictionary * const my_file = @{\n    @"a" : @1,\n};\n')
        name = self.plist('hd.plist', {'a': 1})
        _, _, rc = self.run_plutil('-convert', 'objc', '-header', name)
        self.assertEqual(rc, 0)
        self.assertEqual(Path(self.work, 'hd.h').read_text(),
                         '#import <Foundation/Foundation.h>\n\n/// Generated from hd.plist\n'
                         '__attribute__((visibility("hidden")))\nextern NSDictionary * const hd;\n')
        self.assertEqual(Path(self.work, 'hd.m').read_text(),
                         '#import "hd.h"\n\n/// Generated from hd.plist\n'
                         '__attribute__((visibility("hidden")))\nNSDictionary * const hd = @{\n'
                         '    @"a" : @1,\n};\n')
        self.assertEqual(self.run_plutil('-convert', 'swift', '-header', '-o', '-', name),
                         ('', '-header is only valid for objc literal conversions.\n', 1))

    def test_create(self):
        self.assertEqual(self.run_plutil('-create', 'json', '-'), ('{}', '', 0))
        self.assertEqual(self.run_plutil('-create', 'json', '-r', '-'), ('{\n\n}', '', 0))
        self.assertEqual(self.run_plutil('-create', 'raw', '-'), ('\n', '', 0))
        self.assertEqual(self.run_plutil('-create', 'swift', '-'),
                         ('/// Generated from -\nlet - = [\n    ]', '', 0))
        self.assertEqual(self.run_plutil('-create', 'objc', '-'),
                         ('/// Generated from -\n__attribute__((visibility("hidden")))\n'
                          'NSDictionary * const _ = @{\n};\n', '', 0))


class PlutilCommandTests(PlutilHost):
    def test_help_is_the_macos_usage(self):
        self.assertEqual(self.run_plutil('-help'), (HELP, '', 0))
        self.assertEqual(self.run_plutil('-help', '-bogus'), (HELP, '', 0))

    def test_argument_errors(self):
        cases = [
            ((), '', 'No files specified.\n'),
            (('-bogus', 'a.plist'), '', 'unrecognized option: -bogus\n'),
            (('-o',), '', '-o is not used with -lint.\n'),
            (('-lint', '-r', 'a.plist'), '', 'unrecognized option: -r\n'),
            (('-convert',), '', 'Missing format specifier for command.\n'),
            (('-create',), '', 'Missing format specifier for command.\n'),
            (('-extract',), '', "'Extract' requires a key path and a plist format.\n"),
            (('-type',), '', "'Extract' requires a key path.\n"),
            (('-remove',), '', "'Remove' requires a key path.\n"),
            (('-insert', 'x'), '', "'Insert' and 'Replace' require a key path, a type, and a value.\n"),
            (('-insert', 'x', '-string'), '',
             "'Insert' and 'Replace' require a key path, a type, and a value2.\n"),
            (('-p',), '', 'No files specified.\n' + HELP),
            (('-p', '-o', '-', 'a.plist'), '', '-o is not used with -p.\n' + HELP),
            (('-p', '-r', 'a.plist'), '', 'unrecognized option: -r\n' + HELP),
            (('-convert', 'xml1', '-o'), '', 'Missing argument for -o.\n' + HELP),
            (('-replace', 'z', '-string', 'x', '-append', 'a.plist'), '',
             'unrecognized option: -append\n' + HELP),
            (('-extract', 's', 'raw', '-expect', 'bogus', 'a.plist'), '',
             '-expect type [bogus] not valid.\n'),
            (('-extract', 's', 'b.plist'), '',
             'Unknown format specifier: b.plist\n' + HELP + 'No files specified.\n' + HELP),
        ]
        for args, out, err in cases:
            with self.subTest(args=args):
                self.assertEqual(self.run_plutil(*args), (out, err, 1))

    def test_unknown_format_with_a_file(self):
        name = self.plist('k.plist', {'a': 1})
        self.assertEqual(self.run_plutil('-convert', 'foo', '-o', '-', name),
                         ('k.plist: <unknown error>\n', 'Unknown format specifier: foo\n' + HELP, 1))

    def test_lint_and_print(self):
        good = self.plist('good.plist', {'a': 1})
        bad = self.write('bad.plist', 'garbage {')
        self.assertEqual(self.run_plutil(good), ('good.plist: OK\n', '', 0))
        self.assertEqual(self.run_plutil('-lint', good, bad),
                         ('good.plist: OK\nbad.plist: Unexpected character g at line 1\n', '', 1))
        self.assertEqual(self.run_plutil('-lint', good, '-s'), ('', '', 0))
        self.assertEqual(self.run_plutil('-lint', '-', stdin='#plist\n{}'), ('<stdin>: OK\n', '', 0))
        self.assertEqual(self.run_plutil('-p', '-s', good),
                         ('{\n  "a" => 1\n}\n', "-s doesn't make a lot of sense with -p.\n", 0))
        # -p and -lint do not fall back to JSON.
        self.write('in.json', '{"a":1}')
        self.assertEqual(self.run_plutil('-p', 'in.json'),
                         ('in.json: Unexpected character { at line 1\n', '', 1))

    def test_unreadable_files(self):
        out, _, rc = self.run_plutil('-lint', 'nonexist.plist')
        self.assertEqual(rc, 1)
        cwd = os.path.realpath(self.work)
        self.assertRegex(out, re.escape(
            'nonexist.plist: file does not exist or is not readable or is not a regular file '
            '(Error Domain=NSCocoaErrorDomain Code=260 "The file “nonexist.plist” '
            'couldn’t be opened because there is no such file." UserInfo={NSFilePath='
            'nonexist.plist, NSURL=nonexist.plist -- file://' + cwd + '/, NSUnderlyingError=')
            + r'0x[0-9a-f]+' + re.escape(' {Error Domain=NSPOSIXErrorDomain Code=2 "') + r'[^"]+"\}\}\)\n$')
        os.makedirs(os.path.join(self.work, 'dir.plist'), exist_ok=True)
        out, _, rc = self.run_plutil('-p', '/tmp/../' + self.work.lstrip('/') + '/dir.plist')
        self.assertEqual(rc, 1)
        self.assertIn('Code=256 "The file “dir.plist” couldn’t be opened." '
                      'UserInfo={NSFilePath=/tmp/../', out)
        self.assertIn(', NSURL=file:///tmp/../', out)
        self.assertIn('{Error Domain=NSPOSIXErrorDomain Code=21 "', out)

    def test_write_errors(self):
        name = self.plist('w.plist', {'a': 'x'})
        self.assertEqual(self.run_plutil('-convert', 'json', '-o', '/nonexistent/dir/x.json', name),
                         ('/nonexistent/dir/x.json: No such file or directory\n', '', 1))
        self.assertEqual(self.run_plutil('-convert', 'xml1', '-o', '/', name)[2], 1)


class PlutilJSONTests(PlutilHost):
    def test_json_errors(self):
        # (input, NSJSONSerialization's message), measured with -convert xml1.
        cases = [
            ('{"a":}', 'Invalid value around line 1, column 5.'),
            ('{"a" 1}', 'No value for key in object around line 1, column 5.'),
            ('[1 2]', 'Badly formed array around line 1, column 3.'),
            ('{"a":tru}', "Something looked like a 'true' but wasn't around line 1, column 5."),
            ('["\\x"]', 'Invalid escape sequence around line 1, column 2.'),
            ('{"a":1}x', 'Garbage at end around line 1, column 7.'),
            ('[', 'Unexpected end of file during JSON parse. around line 1, column 0.'),
            ('[nan]', "Something looked like a 'null' but wasn't around line 1, column 1."),
            ('["a"', 'Unexpected end of file around line 1, column 4.'),
            ('{"a":1', 'Unexpected end of file around line 1, column 6.'),
            ('{1:2}', 'No string key for value in object around line 1, column 1.'),
            ('garbage {', 'JSON text did not start with array or object and option to allow '
                          'fragments not set. around line 1, column 0.'),
        ]
        for text, message in cases:
            with self.subTest(text=text):
                self.write('bj.json', text)
                out, _, rc = self.run_plutil('-convert', 'xml1', '-o', '-', 'bj.json')
                self.assertEqual(rc, 1)
                self.assertRegex(out, r'^bj\.json: Property List error: .* / JSON error: '
                                 + re.escape(message) + r'\n$')
        self.write('empty.json', '')
        self.assertEqual(self.run_plutil('-extract', 'a', 'raw', 'empty.json')[0],
                         'empty.json: Property List error: Cannot parse a NULL or zero-length data / '
                         'JSON error: Unable to parse empty data.\n')

    def test_json_input_and_trailing_commas(self):
        self.write('n.json', '{"a":1.0,"b":1e2,"c":-0,"d":12345678901234567890,"g":"\\ud83d\\ude00\\u00e9",'
                             '"h":[1,],"i":{"x":1,}}')
        out, _, rc = self.run_plutil('-convert', 'json', '-r', '-o', '-', 'n.json')
        self.assertEqual(rc, 0)
        self.assertEqual(out, '{\n  "a" : 1,\n  "b" : 100,\n  "c" : 0,\n  "d" : 12345678901234567890,\n'
                              '  "g" : "\U0001f600é",\n  "h" : [\n    1\n  ],\n  "i" : {\n'
                              '    "x" : 1\n  }\n}')

    def test_json_destination_checks(self):
        self.write('s.plist', '#plist\n"s"')
        self.assertEqual(self.run_plutil('-convert', 'json', '-o', '-', 's.plist'),
                         ('s.plist: invalid object in plist for destination format\n', '', 1))
        name = self.plist('a.plist', {'b': 1, 'nested': {'arr': [{'k': 'v'}, [1]]}})
        self.assertEqual(self.run_plutil('-extract', 'b', 'json', '-o', '-', name),
                         ('a.plist: invalid object in plist for JSON format\n', '', 1))
        self.assertEqual(self.run_plutil('-extract', 'nested', 'json', '-o', '-', name),
                         ('{"arr":[{"k":"v"},[1]]}', '', 0))
        self.write('e.json', '{"x":{}}')
        self.assertEqual(self.run_plutil('-insert', 'z', '-float', '1e400', '-o', '-', 'e.json'),
                         ('e.json: invalid object in plist for JSON format\n', '', 1))
        self.assertEqual(self.run_plutil('-insert', 'z', '-json', 'null', '-o', '-', name),
                         ("a.plist: Property list invalid for format: 100 (property lists cannot "
                          "contain objects of type 'CFNull')\n", '', 1))


class PlutilKeyPathTests(PlutilHost):
    DOC = {'s': 'hello', 'i': 42, 'arr': ['x', 'y'], 'dict': {'k1': 'v1', 'k2': {'deep': 7}},
           'dot.key': 'dotted', 'empty': ''}

    def setUp(self):
        self.name = self.plist('b.plist', self.DOC)

    def test_extract_and_type(self):
        cases = [
            (('-extract', 's', 'raw'), ('hello\n', '', 0)),
            (('-extract', 's', 'raw', '-n'), ('hello', '', 0)),
            (('-extract', 'arr.1', 'raw'), ('y\n', '', 0)),
            (('-extract', 'dict.k2.deep', 'raw', '-o', '-'), ('7\n', '', 0)),
            (('-extract', 'dict', 'raw'), ('k1\nk2\n', '', 0)),
            (('-extract', 'dot\\.key', 'raw'), ('dotted\n', '', 0)),
            (('-extract', 'empty', 'raw'), ('\n', '', 0)),
            (('-extract', 'dot.key', 'raw'),
             ('b.plist: Could not extract value, error: No value at that key path or invalid key path: '
              'dot.key\n', '', 1)),
            (('-extract', 'arr.5', 'raw'),
             ('b.plist: Could not extract value, error: No value at that key path or invalid key path: '
              'arr.5\n', '', 1)),
            (('-extract', 's', 'raw', '-expect', 'integer'),
             ('', 'b.plist: value at [s] expected to be integer but is a string\n', 1)),
            (('-type', 's'), ('string\n', '', 0)),
            (('-type', 'dict'), ('dictionary\n', '', 0)),
            (('-type', 'i', '-n'), ('integer', '', 0)),
            (('-type', 's', '-o', '-'), ('string\n', '', 0)),
            (('-type', 'i', '-expect', 'string'),
             ('', 'b.plist: value at [i] expected to be string but is a integer\n', 1)),
            (('-type', 'missing'),
             ('b.plist: Could not extract value, error: No value at that key path or invalid key path: '
              'missing\n', '', 1)),
        ]
        for args, want in cases:
            with self.subTest(args=args):
                self.assertEqual(self.run_plutil(*args, self.name), want)

    def test_modify_errors(self):
        prefix = 'b.plist: Could not modify plist, error: '
        cases = [
            (('-insert', 's', '-string', 'val'), 'Value hello already exists at key path s'),
            (('-insert', 'dict', '-string', 'val'),
             'Value {\n    k1 = v1;\n    k2 =     {\n        deep = 7;\n    };\n} already exists at key path dict'),
            (('-insert', 'arr.9', '-string', 'far'),
             'Index 9 out of bounds in array (\n    x,\n    y\n) of count 2 at keypath arr.9'),
            (('-insert', 'nope.deep', '-string', 'val'), 'Value val not valid for key path nope.deep'),
            (('-replace', 'nope.k', '-string', 'x'), 'Value x not valid for key path nope.k'),
            (('-remove', 'missing'), 'No value to remove at key path missing'),
            (('-remove', 'arr.7'), 'No value to remove at key path arr.7'),
            (('-insert', 'd2', '-date', 'notadate'), 'Failed to parse value notadate with type -date'),
            (('-insert', 'd', '-date', '2026-01-02T03:04:05.5Z'),
             'Failed to parse value 2026-01-02T03:04:05.5Z with type -date'),
            (('-insert', 'z', '-data', 'AQ'), 'Failed to parse value AQ with type -data'),
            (('-insert', 'z', '-data', 'AQ==garbage'), 'Failed to parse value AQ==garbage with type -data'),
            (('-insert', 'z', '-json', 'garbage'), 'Failed to parse value garbage with type -json'),
            (('-insert', 'z', '-xml', ''), 'Failed to parse value  with type -xml'),
            (('-insert', 'e4', '-wat', 'x'), 'Failed to parse value x with type -wat'),
        ]
        for args, message in cases:
            with self.subTest(args=args):
                self.assertEqual(self.run_plutil(*args, '-o', '-', self.name),
                                 (prefix + message + '\n', '', 1))

    def modified(self, *args):
        out, err, rc = self.run_plutil(*args, '-o', '-', self.name)
        self.assertEqual((err, rc), ('', 0))
        self.assertTrue(out.startswith('#plist-out\n'))
        return out[len('#plist-out\n'):]

    def test_insert_replace_remove(self):
        self.assertIn('  "arr" => [\n    0 => "first"\n    1 => "x"\n    2 => "y"\n  ]\n',
                      self.modified('-insert', 'arr.0', '-string', 'first'))
        self.assertIn('  "arr" => [\n    0 => "x"\n    1 => "y"\n    2 => "z"\n  ]\n',
                      self.modified('-insert', 'arr', '-string', 'z', '-append'))
        self.assertIn('  "arr" => [\n    0 => "x"\n    1 => "y"\n    2 => "c"\n  ]\n',
                      self.modified('-insert', 'arr.2', '-string', 'c'))
        # -replace on an array element inserts before it, as on macOS 15.5.
        self.assertIn('  "arr" => [\n    0 => "x"\n    1 => {\n    }\n    2 => "y"\n  ]\n',
                      self.modified('-replace', 'arr.1', '-dictionary'))
        self.assertIn('  "s" => "replaced"\n', self.modified('-replace', 's', '-string', 'replaced'))
        self.assertIn('  "a.b" => "v"\n', self.modified('-insert', 'a\\.b', '-string', 'v'))
        self.assertIn('  "" => "v"\n', self.modified('-insert', '', '-string', 'v'))
        self.assertNotIn('"i"', self.modified('-remove', 'i'))
        self.assertIn('    "k2" => {\n    }\n', self.modified('-remove', 'dict.k2.deep'))

    def test_typed_values(self):
        cases = [
            (('-bool', 'yes'), '1'), (('-bool', 'TRUE'), '1'), (('-bool', '1'), '0'),
            (('-bool', 'maybe'), '0'), (('-integer', '12x'), '12'), (('-integer', '0x10'), '0'),
            (('-integer', ''), '0'), (('-integer', ' 42abc'), '42'),
            (('-integer', '99999999999999999999'), '9223372036854775807'),
            (('-integer', '-9223372036854775808'), '-9223372036854775808'),
            (('-float', '2.25'), '2.25'), (('-float', 'abc'), '0'), (('-float', ' 2.5e3x'), '2500'),
            (('-date', '2026-01-02T03:04:05Z'), '2026-01-02 03:04:05 +0000'),
            (('-date', '2026-13-01T10:00:00Z'), '2027-01-01 10:00:00 +0000'),
            (('-data', 'AQID'), '{length = 3, bytes = 0x010203}'),
            (('-data', '!!'), '{length = 0, bytes = 0x}'),
            (('-data', 'AQID BA=='), '{length = 4, bytes = 0x01020304}'),
            (('-data', '=AQI'), '{length = 2, bytes = 0x0004}'),
            (('-json', '"str"'), '"str"'),
            (('-xml', '#plist\n[1]'), '[\n    0 => 1\n  ]'),
            (('-array',), '[\n  ]'),
        ]
        for args, want in cases:
            with self.subTest(args=args):
                self.assertIn('  "z" => ' + want + '\n', self.modified('-insert', 'z', *args))

    def test_in_place_keeps_the_input_format(self):
        self.write('j.json', '{"a":1,"b":[1,2,{"c":"d"}],"e":"\\u00e9\\/"}')
        self.assertEqual(self.run_plutil('-insert', 'z', '-integer', '1', 'j.json'), ('', '', 0))
        self.assertEqual(Path(self.work, 'j.json').read_text(),
                         '{"a":1,"b":[1,2,{"c":"d"}],"e":"é\\/","z":1}')
        self.assertEqual(self.run_plutil('-extract', 'b.2.c', 'raw', 'j.json'), ('d\n', '', 0))
        self.assertEqual(self.run_plutil('-convert', 'json', '-e', 'out', self.name), ('', '', 0))
        self.assertTrue(Path(self.work, 'b.out').read_text().startswith('{"arr":["x","y"],'))
        self.assertEqual(self.run_plutil('-convert', 'json', '-', stdin='#plist\n{"a":1}'), ('', '', 0))
        self.assertEqual(Path(self.work, '<stdin>').read_text(), '{"a":1}')


if __name__ == '__main__':
    unittest.main()
