"""Offline contracts for the IOHIDSystem event-status parameters.

The League game calls NXOpenEventStatus() and then IOHIDGetParameter() /
IOHIDSetParameter() with HIDMouseAcceleration. NXOpenEventStatus() looks up
IOService:/IOResources/IOHIDSystem and opens it with kIOHIDParamConnectType;
the parameter calls go through IOConnectGetService(), the service's
HIDParameters dictionary and IOConnectSetCFProperties(). iokitd publishes the
service with the stock macOS values and remembers sets for the session only.
These checks read the patches and never start Darling.
"""
from pathlib import Path
import json
import re
import unittest

import test_runtime_compatibility as compat

function = compat.function

ROOT = Path(__file__).resolve().parents[1]
PATCH = 'patches/iokitd.patch'
NEW_FILES = ('src/IOHIDSystem.h', 'src/IOHIDSystem.mm')

# HIDParameters of IOHIDSystem on the macOS 15.5 reference with stock settings.
MACOS_DEFAULTS = {
    'HIDMouseAcceleration': 45056,
    'HIDPointerAcceleration': 45056,
    'HIDScrollAcceleration': 20480,
    'HIDClickTime': 500000000,
    'HIDKeyRepeat': 83333333,
    'HIDInitialKeyRepeat': 500000000,
    'HIDPointerButtonMode': 2,
    'HIDF12EjectDelay': 250,
    'HIDUseLinearScalingMouseAcceleration': 1,
}
NANOSECOND_KEYS = ('HIDClickTime', 'HIDKeyRepeat', 'HIDInitialKeyRepeat')


def patch_section(path):
    marker = f'diff --git a/{path} b/{path}\n'
    parts = (ROOT / PATCH).read_text().split(marker)[1:]
    return '\n'.join(part.split('\ndiff --git ', 1)[0] for part in parts)


def added_lines(path):
    return '\n'.join(line[1:] for line in patch_section(path).splitlines()
                     if line.startswith('+') and not line.startswith('+++'))


def mig_handler(source, name):
    """A MIG server routine, whose parameter list starts on the next line."""
    start = re.search(r'^kern_return_t ' + re.escape(name) + r'\s*\(', source, re.M).start()
    opening = source.index('{', start)
    depth, end = 1, opening + 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end]


def method(source, qualified):
    """The body of a C++ member function such as IOHIDSystem::setParameters."""
    start = re.search(r'^[\w* ]*\b' + re.escape(qualified) + r'\(', source, re.M).start()
    opening = source.index('{', start)
    depth, end = 1, opening + 1
    while depth:
        depth += (source[end] == '{') - (source[end] == '}')
        end += 1
    return source[start:end]


class HidSystemPatchTests(unittest.TestCase):
    def setUp(self):
        self.header = added_lines('src/IOHIDSystem.h')
        self.source = added_lines('src/IOHIDSystem.mm')

    def test_new_files_are_tracked_by_the_manifest(self):
        component = next(c for c in json.loads((ROOT / 'upstream/manifest.json').read_text())['components']
                         if c['patch'] == PATCH)
        for path in NEW_FILES:
            self.assertIn('new file mode', patch_section(path))
            self.assertIn(path, component['new_files'])
        self.assertIn('src/IOHIDSystem.mm', added_lines('CMakeLists.txt'))

    def test_service_sits_where_nx_open_event_status_looks(self):
        register = method(self.source, 'IOHIDSystem::registerSelf')
        self.assertIn('registerInPlane(kIOServicePlane, "IOResources", IORegistryEntry::root())', register)
        self.assertIn('instance()->registerInPlane(kIOServicePlane, "IOHIDSystem", resources)', register)
        self.assertIn('registerService(instance())', register)
        self.assertIn('IOHIDSystem::registerSelf(registry);', added_lines('src/main.mm'))
        # Only the parameter connection opens; the server one is the window server's.
        self.assertIn('kHIDParamConnectType = 1;', self.source)
        self.assertIn('if (type != kHIDParamConnectType)\n\t\treturn kIOReturnUnsupported;',
                      method(self.source, 'IOHIDSystem::newUserClient'))
        conforms = method(self.source, 'IOHIDSystem::conformsTo')
        self.assertIn('"IOHIDSystem"', conforms)

    def test_parameters_start_at_the_macos_defaults(self):
        defaults = method(self.source, 'defaultParameters')
        values = {key: int(value) for key, value in
                  re.findall(r'@"(\w+)": @(\d+)(?:LL)?,', defaults)}
        for key, expected in MACOS_DEFAULTS.items():
            self.assertEqual(values.get(key), expected, key)
        self.assertEqual(MACOS_DEFAULTS['HIDMouseAcceleration'] / 65536, 0.6875)
        for key in NANOSECOND_KEYS:
            # 64-bit numbers, as NXKeyRepeatInterval() and NXClickTime() read them
            self.assertRegex(defaults, r'@"' + key + r'": @\d+LL,')
        self.assertIn('@"HIDMouseAcceleration": @45056,', defaults)
        self.assertIn('@"HIDClickSpace": @[ @0, @0 ],', defaults)
        # The reference publishes no trackpad acceleration in HIDParameters.
        self.assertNotIn('HIDTrackpadAcceleration', defaults)
        properties = method(self.source, 'IOHIDSystem::getProperties')
        self.assertIn('@"HIDParameters": [[m_parameters copy] autorelease],', properties)
        self.assertIn('@"IOProviderClass": @"IOResources",', properties)

    def test_sets_are_only_remembered(self):
        body = method(self.source, 'IOHIDSystem::setParameters')
        self.assertIn('[m_parameters addEntriesFromDictionary: parameters];', body)
        self.assertIn('return kIOReturnNoSpace;', body)
        self.assertIn('kMaxParameters = 256;', self.source)
        # No host input settings, preferences or processes are touched.
        for forbidden in ('XChangePointerControl', 'XSetPointer', 'XInput', 'system(', 'exec',
                          'CFPreferences', 'NSUserDefaults', 'popen', 'xset', 'gsettings'):
            self.assertNotIn(forbidden, self.source + self.header, forbidden)
        self.assertIn('return m_owner->setParameters(properties);',
                      method(self.source, 'IOHIDParamUserClient::setProperties'))
        self.assertIn('return m_owner;', method(self.source, 'IOHIDParamUserClient::getService'))

    def test_user_client_defaults_stay_unsupported(self):
        header = added_lines('src/IOUserClient.h')
        self.assertIn('virtual IOService* getService() { return nullptr; }', header)
        self.assertIn('virtual IOReturn setProperties(NSDictionary* properties) { return kIOReturnUnsupported; }',
                      header)


@unittest.skipUnless(compat.shutil.which('patch'), 'patch required')
class HidSystemSourceTests(unittest.TestCase):
    patched = compat.CompatibilityChecks.patched

    def test_connection_handlers_replace_the_stubs(self):
        stubs = self.patched('iokitd', 'src/stubs.c')
        self.assertNotIn('is_io_connect_get_service', stubs)
        self.assertNotIn('is_io_connect_set_properties', stubs)

        service = self.patched('iokitd', 'src/IOService.mm')
        get_service = mig_handler(service, 'is_io_connect_get_service')
        self.assertIn('*service = MACH_PORT_NULL;', get_service)
        self.assertIn('client->getService()', get_service)
        self.assertIn('*service = owner->port();', get_service)

        set_properties = mig_handler(service, 'is_io_connect_set_properties')
        # The out-of-line request is released on every path, which always replies success.
        self.assertIn('~Input() { if (bytes && size) vm_deallocate(', set_properties)
        self.assertNotRegex(set_properties, r'\breturn (?!KERN_SUCCESS;)[^;\n]*;')
        self.assertIn('sizeof(io_struct_inband_t) * 1024', set_properties)
        self.assertIn('IOCFUnserializeBinary(properties, propertiesCnt', set_properties)
        self.assertIn('CFGetTypeID(dict) == CFDictionaryGetTypeID()', set_properties)
        self.assertIn('client->setProperties((NSDictionary*) dict)', set_properties)
        self.assertIn('CFRelease(dict);', set_properties)

    def test_iokituser_reads_and_writes_through_the_connection(self):
        api = self.patched('IOKitUser', 'hidsystem.subproj/IOEventStatusAPI.c')
        opener = function(api, 'NXOpenEventStatus')
        self.assertIn('kIOServicePlane ":/IOResources/IOHIDSystem"', opener)
        self.assertIn('kIOHIDParamConnectType', opener)
        copy = function(api, 'IOHIDCopyCFTypeParameter')
        self.assertIn('IOConnectGetService( handle, &hidsystem )', copy)
        self.assertIn('CFSTR(kIOHIDParametersKey)', copy)
        self.assertIn('#define kIOHIDParametersKey\t\t"HIDParameters"', api)
        self.assertIn('IOConnectSetCFProperty( handle, key, numberRef )', function(api, 'IOHIDSetParameter'))
        self.assertIn('IOConnectSetCFProperty( handle, key, parameter )', function(api, 'IOHIDSetCFTypeParameter'))


if __name__ == '__main__':
    unittest.main()
