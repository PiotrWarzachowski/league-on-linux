#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""Give the guest user the global preferences a macOS 15.5 user has.

macOS keeps AppleLanguages and AppleLocale in the global domain
(~/Library/Preferences/.GlobalPreferences.plist) and applications read them
from there. Darling's Foundation used to copy an empty AppleLanguages array
into every application's own domain instead. This tool, run on a stopped
prefix:

- adds the global values from the configured locale when the user has none
  (existing user choices are kept),
- adds each other key a new macOS 15.5 account's global domain has (from
  /System/Library/User Template and the first login) that is missing; a value
  already present is never changed,
- gives /Library/Preferences/.GlobalPreferences.plist the system language,
  locale and country Setup Assistant writes, when it has no language,
- gives /Library/Preferences/SystemConfiguration/preferences.plist the
  ComputerName Setup Assistant sets ("<first name>'s MacBook Pro", with a
  right single quotation mark) and the LocalHostName macOS derives from it
  ("<first name>s-MacBook-Pro"), each only when
  it is missing, and keeps that file XML (the kernel's kern.hostname reader
  parses XML only),
- removes the empty AppleLanguages arrays Darling wrote into application
  domains, deleting a domain file that held nothing else (macOS has no such
  file), and
- gives ~/Library/Preferences/com.apple.HIToolbox.plist the keyboard input
  sources Setup Assistant enables, for the macOS layout matching the host's
  XKB layout (U.S. when it has no match), only when the domain lists no
  enabled input sources; keys already present are never changed.

Without --write it lists the changes; --check exits nonzero if any are needed.
"""
import argparse
import copy
import importlib.util
import json
from pathlib import Path
import plistlib
import os
import re
import subprocess
import sys

_spec = importlib.util.spec_from_file_location(
    'darling_platform', Path(__file__).resolve().with_name('configure-darling-platform.py'))
_platform = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_platform)
checked_path = _platform.checked_path
ensure_stopped = _platform.ensure_stopped
atomic_write = _platform.atomic_write
MAX_SIZE = _platform.MAX_SIZE

LOCALE_RE = re.compile(r'^[a-z]{2,3}(_[A-Z]{2})?$')
# Values a macOS 15 language migration leaves in the global domain (measured on 15.5).
LANGUAGES_SCHEMA_VERSION = 5400
USER_PREFERENCES_MODE = 0o600
# /Library/Preferences/.GlobalPreferences.plist is root's 0644 file on macOS 15.5.
SYSTEM_PREFERENCES_MODE = 0o644
# macOS names Chinese languages by script (zh-Hans-CN), not zh-CN.
CHINESE_SCRIPTS = {'CN': 'Hans', 'SG': 'Hans', 'MY': 'Hans', 'TW': 'Hant', 'HK': 'Hant', 'MO': 'Hant'}
# Every localization of /System/Library/User Template/*.lproj ships
# AppleAntiAliasingThreshold 4 and Non_localized adds AppleMiniaturizeOnDoubleClick
# false; the springing, alert-flash and Force Click keys are the macOS defaults
# a new account's first login writes (a MacBookPro16,1 has a Force Touch trackpad).
ACCOUNT_DEFAULTS = {
    'AppleAntiAliasingThreshold': 4,
    'AppleMiniaturizeOnDoubleClick': False,
    'com.apple.springing.enabled': True,
    'com.apple.springing.delay': 0.5,
    'com.apple.sound.beep.flash': 0,
    'com.apple.trackpad.forceClick': True,
}
# configd's preferences: System > System > ComputerName and System > Network >
# HostNames > LocalHostName. Root's 0644 XML file on macOS 15.5.
SC_PREFERENCES = 'Library/Preferences/SystemConfiguration/preferences.plist'
SC_PREFERENCES_MODE = 0o644
# The model iokitd presents when the prefix identity names none.
DEFAULT_MODEL = 'MacBookPro16,1'
# Setup Assistant names the Mac after the model's marketing name.
MODEL_NAMES = {'MacBookPro': 'MacBook Pro', 'MacBookAir': 'MacBook Air', 'MacBook': 'MacBook',
               'iMacPro': 'iMac Pro', 'iMac': 'iMac', 'Macmini': 'Mac mini', 'MacPro': 'Mac Pro',
               'Mac': 'Mac'}
MODEL_RE = re.compile(r'^([A-Za-z]+)[0-9]+,[0-9]+$')
# ComputerNameEncoding: kCFStringEncodingMacRoman (what macOS 15.5 stores for
# "<name>\u2019s MacBook Pro"), kCFStringEncodingUTF8 for a name MacRoman cannot hold.
ENCODING_MAC_ROMAN = 0
ENCODING_UTF8 = 0x08000100
DNS_LABEL_MAX = 63
# ar.lproj of the User Template is the right-to-left one among the client's locales.
RIGHT_TO_LEFT_DEFAULTS = {
    'AppleTextDirection': True,
    'NSFont': 'GeezaPro',
    'NSFixedPitchFont': 'GeezaPro',
}
# The keyboard input sources Setup Assistant enables for the keyboard layout it
# chose, in the user's com.apple.HIToolbox domain (a 0600 file cfprefsd writes).
HITOOLBOX = 'com.apple.HIToolbox.plist'
# Host XKB (layout, variant) -> macOS keyboard layout (input source ID suffix,
# "KeyboardLayout ID", "KeyboardLayout Name"). Linux "pl" is the Polish
# programmer's layout (QWERTY, AltGr diacritics), which macOS calls Polish Pro.
# Any layout or variant not listed presents U.S.
MAC_LAYOUTS = {
    'US': (0, 'U.S.'),
    'British': (2, 'British'),
    'German': (3, 'German'),
    'French': (1, 'French'),
    'PolishPro': (30788, 'Polish Pro'),
    'Dvorak': (16300, 'Dvorak'),
    'Colemak': (12825, 'Colemak'),
}
XKB_LAYOUTS = {
    ('us', ''): 'US',
    ('us', 'mac'): 'US',
    ('us', 'dvorak'): 'Dvorak',
    ('us', 'colemak'): 'Colemak',
    ('gb', ''): 'British',
    ('gb', 'extd'): 'British',
    ('gb', 'mac'): 'British',
    ('de', ''): 'German',
    ('de', 'nodeadkeys'): 'German',
    ('de', 'mac'): 'German',
    ('de', 'mac_nodeadkeys'): 'German',
    ('fr', ''): 'French',
    ('fr', 'mac'): 'French',
    ('pl', ''): 'PolishPro',
}
DEFAULT_MAC_LAYOUT = 'US'
XKB_NAME_RE = re.compile(r'^[A-Za-z0-9_-]{1,32}$')
# Inside Toolbox or distrobox the host's own files are under /run/host.
KEYBOARD_FILES = (Path('/run/host/etc/default/keyboard'), Path('/etc/default/keyboard'))
COMMAND_TIMEOUT = 5


def check_locale(locale):
    if not LOCALE_RE.match(locale or ''):
        raise ValueError('Locale must look like en_GB, got %r' % (locale,))


def language_tag(locale):
    check_locale(locale)
    language, _, region = locale.partition('_')
    if language == 'zh' and region in CHINESE_SCRIPTS:
        return 'zh-%s-%s' % (CHINESE_SCRIPTS[region], region)
    return locale.replace('_', '-')


def global_values(locale):
    return {
        'AppleLanguages': [language_tag(locale)],
        'AppleLocale': locale,
        'AppleLanguagesSchemaVersion': LANGUAGES_SCHEMA_VERSION,
        'AppleLanguagesDidMigrate': _platform.EMULATED_PRODUCT_VERSION,
    }


def account_defaults(locale):
    check_locale(locale)
    values = dict(ACCOUNT_DEFAULTS)
    if locale.split('_')[0] == 'ar':
        values.update(RIGHT_TO_LEFT_DEFAULTS)
    return values


def system_values(locale):
    values = {'AppleLanguages': [language_tag(locale)], 'AppleLocale': locale}
    if '_' in locale:
        values['Country'] = locale.split('_')[1]
    return values


def read_plist(path):
    with path.open('rb') as stream:
        raw = stream.read(MAX_SIZE + 1)
    if len(raw) > MAX_SIZE:
        raise ValueError('%s exceeds %d bytes' % (path, MAX_SIZE))
    data = plistlib.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('%s is not a dictionary plist' % path)
    return data


def model_name(model):
    match = MODEL_RE.match(model or '')
    return MODEL_NAMES.get(match.group(1), 'Mac') if match else 'Mac'


def presented_model(prefix):
    """The model in the prefix's platform identity, else the default MacBookPro16,1."""
    for path, reader in ((_platform.destination(prefix), _platform.load),
                         (checked_path(prefix, 'private/etc/darling-smbios.conf'), _platform.load)):
        if path.is_file():
            try:
                model = reader(path).get('model')
            except (OSError, ValueError, TypeError, plistlib.InvalidFileException):
                continue
            if model:
                return model
    return DEFAULT_MODEL


def account_first_name(prefix, guest_user):
    """The first word of the guest account's full name. Darling's startup writes
    the guest passwd with the login name capitalized as the full name, so a
    prefix that has not started yet gets the same."""
    passwd = checked_path(prefix, 'private/etc/passwd')
    if passwd.is_file():
        for line in passwd.read_text(errors='replace').splitlines():
            fields = line.split(':')
            if len(fields) >= 7 and fields[0] == guest_user:
                words = fields[4].split()
                if words:
                    return words[0]
                break
    return guest_user[:1].upper() + guest_user[1:]


def computer_name(first_name, model):
    """Setup Assistant's name for the Mac: "<first name>\u2019s <model>", with
    U+2019 RIGHT SINGLE QUOTATION MARK as on macOS 15.5."""
    name = model_name(model)
    return '%s\u2019s %s' % (first_name, name) if first_name else name


def local_host_name(name):
    """LocalHostName from a ComputerName, as macOS derives it: ASCII only,
    spaces become hyphens and every other character outside [A-Za-z0-9-]
    (apostrophes included) is dropped, at most 63 characters. The result must
    be a DNS label (SCPreferencesSetLocalHostName() refuses anything else),
    so it neither starts nor ends with a hyphen. None when nothing is left."""
    label = re.sub(r'[^A-Za-z0-9-]', '', name.replace(' ', '-'))[:DNS_LABEL_MAX].strip('-')
    return label or None


def name_encoding(name):
    try:
        name.encode('mac_roman')
    except UnicodeEncodeError:
        return ENCODING_UTF8
    return ENCODING_MAC_ROMAN


def dictionary(parent, key):
    """parent[key], created when missing; None when it holds something else."""
    value = parent.setdefault(key, {})
    return value if isinstance(value, dict) else None


def system_names(prefix, guest_user):
    """[(action, path, data)] for configd's preferences file, or []."""
    path = checked_path(prefix, SC_PREFERENCES)
    binary = False
    current = {}
    if path.is_file():
        try:
            current = read_plist(path)
        except (ValueError, plistlib.InvalidFileException):
            return []  # not a preferences file this tool can extend; leave it alone
        with path.open('rb') as stream:
            binary = stream.read(6) == b'bplist'
    wanted = copy.deepcopy(current)
    system = dictionary(wanted, 'System')
    names = dictionary(system, 'System') if system is not None else None
    network = dictionary(system, 'Network') if system is not None else None
    hostnames = dictionary(network, 'HostNames') if network is not None else None
    if names is None or hostnames is None:
        return []  # not configd's layout; leave it alone
    computer = names.get('ComputerName')
    if not isinstance(computer, str) or not computer:
        computer = computer_name(account_first_name(prefix, guest_user), presented_model(prefix))
        names['ComputerName'] = computer
        names['ComputerNameEncoding'] = name_encoding(computer)
    local = hostnames.get('LocalHostName')
    if not isinstance(local, str) or not local:
        derived = local_host_name(computer) or local_host_name(model_name(presented_model(prefix)))
        hostnames['LocalHostName'] = derived
    if wanted == current and not binary:
        return []
    return [('write-xml', path, wanted)]


def first_xkb_entry(layouts, variants=''):
    """(layout, variant) for the first layout of a comma-separated XKB list, or None."""
    layout = (layouts or '').split(',')[0].strip()
    variant = (variants or '').split(',')[0].strip()
    if not XKB_NAME_RE.match(layout):
        return None
    if variant and not XKB_NAME_RE.match(variant):
        variant = ''
    return layout, variant


def parse_fields(text, separator, layout_key, variant_key):
    values = {}
    for line in text.splitlines():
        key, found, value = line.partition(separator)
        if found:
            values[key.strip()] = value.strip().strip('"\'')
    return first_xkb_entry(values.get(layout_key), values.get(variant_key))


def run_command(argv, run):
    try:
        result = run(argv, capture_output=True, text=True, timeout=COMMAND_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def detect_host_layout(env=None, run=subprocess.run, keyboard_files=KEYBOARD_FILES):
    """The host session's first XKB (layout, variant): `setxkbmap -query` when a
    display is set, then localectl's X11 layout, then /etc/default/keyboard.
    A modifier remapper such as Kinto leaves the layout alone. None when no
    source answers."""
    env = os.environ if env is None else env
    if env.get('DISPLAY'):
        output = run_command(['setxkbmap', '-query'], run)
        found = output and parse_fields(output, ':', 'layout', 'variant')
        if found:
            return found
    output = run_command(['localectl', 'status'], run)
    found = output and parse_fields(output, ':', 'X11 Layout', 'X11 Variant')
    if found:
        return found
    for path in keyboard_files:
        try:
            text = path.read_text(errors='replace')
        except OSError:
            continue
        found = parse_fields(text, '=', 'XKBLAYOUT', 'XKBVARIANT')
        if found:
            return found
    return None


def mac_layout(xkb):
    """The macOS layout name (a MAC_LAYOUTS key) for an XKB (layout, variant)."""
    return XKB_LAYOUTS.get(tuple(xkb), DEFAULT_MAC_LAYOUT) if xkb else DEFAULT_MAC_LAYOUT


def input_source_values(layout):
    """The com.apple.HIToolbox keys a new macOS 15.5 account has for one keyboard
    layout (measured on the reference Mac: the layout, Character Palette and
    Press and Hold enabled; the layout and Press and Hold selected)."""
    layout_id, name = MAC_LAYOUTS[layout]

    def source():
        return {'InputSourceKind': 'Keyboard Layout', 'KeyboardLayout ID': layout_id,
                'KeyboardLayout Name': name}

    def method(bundle_id):
        return {'Bundle ID': bundle_id, 'InputSourceKind': 'Non Keyboard Input Method'}

    return {
        'AppleCurrentKeyboardLayoutInputSourceID': 'com.apple.keylayout.' + layout,
        'AppleEnabledInputSources': [
            source(), method('com.apple.CharacterPaletteIM'), method('com.apple.PressAndHold'),
        ],
        'AppleSelectedInputSources': [source(), method('com.apple.PressAndHold')],
    }


def input_sources(preferences, layout, current=None):
    """[(action, path, data)] for the user's keyboard input sources, or []. A
    domain that already lists enabled sources, or that cannot be read, is
    the user's and stays as it is; otherwise only missing keys are added.
    current, when given, is the domain's content as already planned."""
    path = preferences / HITOOLBOX
    if path.is_symlink():
        return []
    if current is None:
        current = {}
        if path.exists():
            try:
                current = read_plist(path)
            except (OSError, ValueError, plistlib.InvalidFileException):
                return []
    if 'AppleEnabledInputSources' in current:
        return []
    wanted = dict(current)
    for key, value in input_source_values(layout).items():
        wanted.setdefault(key, value)
    return [('write', path, wanted)] if wanted != current else []


def plan(prefix, guest_user, locale, keyboard_layout=DEFAULT_MAC_LAYOUT):
    """Return [(action, path, data)] with action 'write', 'write-system' or 'delete'."""
    preferences = checked_path(prefix, 'Users/%s/Library/Preferences' % guest_user)
    changes = []
    global_path = preferences / '.GlobalPreferences.plist'
    current = read_plist(global_path) if global_path.is_file() else {}
    wanted = dict(current)
    # Keep the user's own language choices; only fill what is missing as a unit.
    if not current.get('AppleLanguages'):
        wanted.update(global_values(locale))
    for key, value in account_defaults(locale).items():
        wanted.setdefault(key, value)
    if wanted != current:
        changes.append(('write', global_path, wanted))
    system_path = checked_path(prefix, 'Library/Preferences/.GlobalPreferences.plist')
    system = read_plist(system_path) if system_path.is_file() else {}
    wanted = dict(system)
    if not system.get('AppleLanguages'):
        wanted.update(system_values(locale))
    if wanted != system:
        changes.append(('write-system', system_path, wanted))
    changes.extend(system_names(prefix, guest_user))
    if preferences.is_dir():
        for path in sorted(preferences.glob('*.plist')):
            if path.name.startswith('.') or path.is_symlink() or not path.is_file():
                continue
            try:
                data = read_plist(path)
            except (ValueError, plistlib.InvalidFileException):
                continue
            if data.get('AppleLanguages') != []:
                continue
            rest = {key: value for key, value in data.items() if key != 'AppleLanguages'}
            changes.append(('delete', path, None) if not rest else ('write', path, rest))
    # The empty AppleLanguages cleanup may already rewrite the HIToolbox domain;
    # add the input sources to what that change leaves.
    hitoolbox = preferences / HITOOLBOX
    earlier = next((change for change in changes if change[1] == hitoolbox), None)
    if earlier:
        added = input_sources(preferences, keyboard_layout, earlier[2] or {})
        if added:
            changes[changes.index(earlier)] = added[0]
    else:
        changes.extend(input_sources(preferences, keyboard_layout))
    return changes


def apply(changes):
    for action, path, data in changes:
        if action == 'delete':
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            if action == 'write-xml':
                atomic_write(path, plistlib.dumps(data, fmt=plistlib.FMT_XML),
                             create_backup=False, mode=SC_PREFERENCES_MODE)
                continue
            mode = SYSTEM_PREFERENCES_MODE if action == 'write-system' else USER_PREFERENCES_MODE
            atomic_write(path, plistlib.dumps(data, fmt=plistlib.FMT_BINARY),
                         create_backup=False, mode=mode)


def load_config():
    config = Path(__file__).resolve().parents[1] / 'build/config.json'
    if not config.is_file():
        config = Path('@PROJECT_ROOT@') / 'build/config.json'
    return json.loads(config.read_text()) if config.is_file() else {}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--prefix', type=Path)
    parser.add_argument('--guest-user')
    parser.add_argument('--locale')
    parser.add_argument('--keyboard-layout', metavar='LAYOUT[:VARIANT]',
                        help='host XKB layout to present (default: detect the host session layout)')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--write', action='store_true')
    mode.add_argument('--check', action='store_true')
    args = parser.parse_args(argv)
    config = load_config()
    prefix = args.prefix or Path(config.get('prefix') or Path.home() / '.darling')
    guest_user = args.guest_user or config.get('guest_user')
    locale = args.locale or config.get('locale') or 'en_US'
    if not guest_user or '/' in guest_user or guest_user in ('.', '..'):
        parser.error('a guest user name is required (--guest-user or build/config.json)')
    if args.keyboard_layout is not None:
        layout, _, variant = args.keyboard_layout.partition(':')
        xkb = first_xkb_entry(layout, variant)
    else:
        xkb = detect_host_layout()
    changes = plan(prefix.resolve(), guest_user, locale, mac_layout(xkb))
    for action, path, data in changes:
        print('%s %s' % (action, path))
    if args.check:
        return 1 if changes else 0
    if args.write and changes:
        ensure_stopped(prefix.resolve())
        apply(changes)
    return 0


if __name__ == '__main__':
    sys.exit(main())
