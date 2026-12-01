"""Power sources and energy settings are reported the way macOS reports them.

`pmset -g ps` on a desktop host printed "Now drawing from 'AC Power'" and then
an "InternalBattery-0 ... discharging" line: iokitd took every sysfs
power_supply of type Battery for an internal battery, including a Bluetooth
keyboard's HID battery (scope "Device"). Only System-scope or scope-less
batteries power the computer now; a host without one reports an empty list,
as a Mac without an internal battery does. On AC a battery is charging,
charged or attached and not charging, "Time to Empty" counts only on battery
and "Time to Full Charge" only while charging, and iokitd publishes the
notify(3) words IOPSGetProvidingPowerSourceType and IOPSGetPercentRemaining
read, which nothing published before (the guest always drew from AC).

`pmset -g` listed no settings because the root domain published no
"Supported Features": IOKitUser drops every energy setting whose feature is
missing. It now publishes the features, platform defaults and energy-profile
overrides of an Intel MacBookPro16,1.

The fixture tests compile iokitd's own PowerSourceState.h on the host against
temporary power_supply trees; nothing reads the real /sys or starts Darling.
"""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import test_runtime_compatibility as compat
from test_power_assertions import function

HARNESS = r'''
#include "PowerSourceState.h"
#include <cstdio>
using namespace iokitd_ps;

int main(int, char** argv)
{
	PowerState state = readPowerState(argv[1]);
	std::printf("onAC=%d count=%zu time=%llx percent=%llx\n", state.onAC ? 1 : 0, state.batteries.size(),
		(unsigned long long)timeRemainingState(state), (unsigned long long)percentState(state));
	for (const Battery& b : state.batteries)
		std::printf("battery capacity=%d charging=%d charged=%d empty=%d full=%d voltage=%d\n",
			b.capacity, b.charging ? 1 : 0, b.charged ? 1 : 0, b.timeToEmpty, b.timeToFullCharge,
			b.hasVoltage ? b.voltage : -1);
	return 0;
}
'''

# The notify(3) bits of IOPowerSourcesPrivate.h.
EXTERNAL, CHARGING, UNKNOWN, VALID = 1 << 16, 1 << 17, 1 << 18, 1 << 19
FULLY_CHARGED, BATTERY_SUPPORT, RAW_EXTERNAL = 1 << 21, 1 << 22, 1 << 26
AC, BATTERY = 1 << 56, 2 << 56

# What an Intel MacBookPro16,1's root domain lists, and the pmset -g name of
# the settings each feature keeps. displaysleep, disksleep, sleep and
# ttyskeepawake need none.
EXPECTED_FEATURES = {
    'AdaptiveDimming': None, 'DeepSleep': 'standby', 'DisplayDims': 'halfdim',
    'GPUSwitch': 'gpuswitch', 'Hibernation': 'hibernatemode', 'LowPowerMode': 'lowpowermode',
    'MaintenanceWakeCalendarDate': None, 'PowerByCalendarDate': None, 'PowerNap': 'powernap',
    'PowerRelativeToShutdown': None, 'ProximityWake': 'proximitywake',
    'SleepServiceWakeCalendarKey': None, 'Wake On AC Change': 'acwake',
    'Wake On Clamshell Open': 'lidwake', 'WakeByCalendarDate': None,
    'WakeOnMagicPacket': 'womp', 'WakeRelativeToSleep': None,
}

# Platform energy defaults merged over IOKitUser's built-in Intel ones
# (System Sleep Timer 10, Hibernate Mode 0).
EXPECTED_OVERRIDES = {
    'System Sleep Timer': '1', 'Hibernate Mode': '3', 'Standby Enabled': '1',
    'Standby Delay': '10800', 'High Standby Delay': '86400',
    'Standby Battery Threshold': '50', 'LowPowerMode': '0',
}


def write(folder, name, **attributes):
    supply = Path(folder) / name
    supply.mkdir()
    for key, value in attributes.items():
        (supply / key).write_text(str(value) + '\n')


@unittest.skipUnless(shutil.which('c++') and shutil.which('patch'), 'C++ compiler and patch required')
class PowerSourceChecks(unittest.TestCase):
    def patched(self, path):
        return compat.CompatibilityChecks.patched(self, 'iokitd', path)

    def setUp(self):
        self.header = self.patched('src/PowerSourceState.h')
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        work = Path(self.work.name)
        (work / 'PowerSourceState.h').write_text(self.header)
        (work / 'check.cpp').write_text(HARNESS)
        self.binary = work / 'check'
        result = subprocess.run(['c++', '-std=c++17', '-O0', '-Wall', '-Wextra', '-Werror', '-I', str(work),
                                 str(work / 'check.cpp'), '-o', str(self.binary)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def read(self, build):
        with tempfile.TemporaryDirectory() as root:
            build(root)
            result = subprocess.run([str(self.binary), root], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        head = dict(field.split('=') for field in lines[0].split())
        batteries = [dict(field.split('=') for field in line.split()[1:]) for line in lines[1:]]
        return head, batteries

    def test_desktop_with_a_peripheral_battery_has_no_internal_battery(self):
        def build(root):
            # A Bluetooth keyboard's HID battery: never an internal battery.
            write(root, 'hid-00:11:22:33:44:55-battery', type='Battery', scope='Device',
                  present=1, status='Discharging', capacity=38)
            write(root, 'ucsi-source-psy-USBC000:001', type='USB', scope='Device', online=0)
        head, batteries = self.read(build)
        self.assertEqual(batteries, [])
        self.assertEqual(head['onAC'], '1')
        # Drawing from AC, no battery support; no valid percent.
        self.assertEqual(int(head['time'], 16), VALID | EXTERNAL | RAW_EXTERNAL | AC)
        self.assertEqual(int(head['percent'], 16), 0)
        # An empty tree, or none at all, is a desktop too.
        head, batteries = self.read(lambda root: None)
        self.assertEqual((head['onAC'], batteries), ('1', []))

    def test_laptop_on_ac_charging(self):
        def build(root):
            write(root, 'AC', type='Mains', online=1)
            write(root, 'BAT0', type='Battery', scope='System', present=1, status='Charging', capacity=61,
                  energy_now=30000000, energy_full=50000000, power_now=20000000, voltage_now=12400000)
            write(root, 'hid-keyboard-battery', type='Battery', scope='Device', present=1,
                  status='Discharging', capacity=10)
        head, batteries = self.read(build)
        self.assertEqual(head['onAC'], '1')
        self.assertEqual(batteries, [{'capacity': '61', 'charging': '1', 'charged': '0', 'empty': '0',
                                      'full': '60', 'voltage': '12400'}])
        self.assertEqual(int(head['time'], 16),
                         VALID | EXTERNAL | RAW_EXTERNAL | BATTERY_SUPPORT | CHARGING | AC)
        self.assertEqual(int(head['percent'], 16), VALID | EXTERNAL | RAW_EXTERNAL | CHARGING | 61)

    def test_laptop_on_ac_charged_or_held(self):
        def full(root):
            write(root, 'ADP1', type='Mains', online=1)
            write(root, 'BAT1', type='Battery', status='Full', capacity=100, charge_now=4000000,
                  charge_full=4000000, current_now=0)
        head, batteries = self.read(full)
        self.assertEqual(batteries[0]['charged'], '1')
        self.assertEqual((batteries[0]['charging'], batteries[0]['empty'], batteries[0]['full']), ('0', '0', '0'))
        self.assertEqual(int(head['percent'], 16), VALID | EXTERNAL | RAW_EXTERNAL | FULLY_CHARGED | 100)

        def held(root):
            # Charge limit reached: AC attached, not charging.
            write(root, 'AC', type='Mains', online=1)
            write(root, 'BAT0', type='Battery', status='Not charging', capacity=80)
        head, batteries = self.read(held)
        self.assertEqual(head['onAC'], '1')
        self.assertEqual((batteries[0]['charging'], batteries[0]['charged']), ('0', '0'))
        self.assertEqual((batteries[0]['empty'], batteries[0]['full']), ('0', '0'))

    def test_laptop_on_battery(self):
        def build(root):
            write(root, 'AC', type='Mains', online=0)
            write(root, 'BAT0', type='Battery', present=1, status='Discharging', capacity=82,
                  energy_now=41000000, power_now=4920000)
        head, batteries = self.read(build)
        self.assertEqual(head['onAC'], '0')
        self.assertEqual(batteries, [{'capacity': '82', 'charging': '0', 'charged': '0', 'empty': '500',
                                      'full': '0', 'voltage': '-1'}])
        # The reference Mac on battery: Valid | BattSupport | 500 minutes, Battery providing.
        self.assertEqual(int(head['time'], 16), VALID | BATTERY_SUPPORT | 500 | BATTERY)
        self.assertEqual(int(head['percent'], 16), VALID | 82)

        def no_rate(root):
            # No adapter entry and no rate: on battery, estimate unknown.
            write(root, 'BAT0', type='Battery', status='Discharging', capacity=40)
        head, batteries = self.read(no_rate)
        self.assertEqual((head['onAC'], batteries[0]['empty']), ('0', '-1'))
        self.assertEqual(int(head['time'], 16), VALID | BATTERY_SUPPORT | UNKNOWN | BATTERY)

    def test_absent_battery_is_skipped(self):
        def build(root):
            write(root, 'BAT0', type='Battery', present=0, status='Unknown', capacity=0)
        head, batteries = self.read(build)
        self.assertEqual((head['onAC'], batteries), ('1', []))

    def test_power_sources_are_reported_and_published(self):
        source = self.patched('src/PowerSources.mm')
        batteries = compat.function(source, 'copyInternalBatteries')
        for key in ('"Power Source State"', '"Is Charging"', '"Time to Empty"', '"Time to Full Charge"',
                    '"Current Capacity"', '"Max Capacity"', '"Transport Type"', '"Is Present"'):
            self.assertIn('ps[@' + key + ']', batteries)
        # "Is Charged" only once full, as powerd reports it.
        self.assertIn('if (battery.charged)\n\t\t\tps[@"Is Charged"] = @YES;', batteries)
        # The batteries come only from readPowerState, which skips Device scope.
        self.assertNotIn('readSysfs', source)
        self.assertNotIn('powerSupplies("Battery")', source)
        refresh = function(source, 'refreshPowerSources')
        self.assertIn('publishState(kIOPSTimeRemainingNotificationKey, iokitd_ps::timeRemainingState(state)',
                      refresh)
        self.assertIn('publishState(kIOPSNotifyPercentChange, iokitd_ps::percentState(state)', refresh)
        self.assertIn('notify_post(kIOPSNotifyPowerSource)', refresh)
        routine = source[source.index('kern_return_t _io_ps_copy_powersources_info'):]
        self.assertIn('copyInternalBatteries(refreshPowerSources())', routine)
        self.assertIn('60 * NSEC_PER_SEC', compat.function(source, 'initPowerSources'))
        self.assertIn('initPowerSources();', self.patched('src/main.mm'))
        self.assertIn('return !readLine(dir, "scope", scope) || scope != "Device";', self.header)

    def test_root_domain_publishes_the_energy_features(self):
        source = self.patched('src/IOPMrootDomain.mm')
        features = compat.function(source, 'supportedFeatures')
        names = re.findall(r'@"([^"]+)"', features[features.index('@['):features.index('];')])
        self.assertEqual(sorted(names), sorted(EXPECTED_FEATURES))
        # Feature ID above, AC | battery | UPS below, like macOS 15.5.
        self.assertIn('(featureID++ << 16) | 0x7', features)
        # A laptop: no Automatic Restart On Power Loss, no Sleep On Power Button feature.
        self.assertNotIn('Automatic Restart On Power Loss', features)
        properties = source[source.index('NSDictionary* IOPMrootDomain::getProperties()'):]
        properties = properties[:properties.index('\n}\n')]
        self.assertIn('@"Supported Features": supportedFeatures()', properties)
        overrides = properties[properties.index('@"SystemPowerProfileOverrideDict"'):]
        overrides = overrides[:overrides.index('},')]
        self.assertEqual(dict(re.findall(r'@"([^"]+)": @(\d+)', overrides)), EXPECTED_OVERRIDES)
        defaults = properties[properties.index('@"IOPlatformFeatureDefaults"'):]
        self.assertIn('@"TCPKeepAliveDuringSleep": @YES', defaults[:defaults.index('},')])
        self.assertIn('@"Hibernate File": @"/var/vm/sleepimage"', properties)
        # A MacBook's root domain always carries the clamshell booleans; the
        # presented one runs lid closed on external displays and stays awake.
        self.assertIn('@"AppleClamshellState": @YES', properties)
        self.assertIn('@"AppleClamshellCausesSleep": @NO', properties)
        # Clients may register for the clamshell interest messages.
        self.assertIn('kIOGeneralInterest', compat.function(source, 'IOPMrootDomain::acceptsInterest'))
        # The X11/X.h macro names stay out of anything main.mm includes.
        for header in ('src/PowerSources.h', 'src/IOPMrootDomain.h'):
            code = re.sub(r'//[^\n]*', '', self.patched(header))
            for macro in ('None', 'Status', 'Bool', 'True', 'False', 'Success', 'Always'):
                self.assertIsNone(re.search(r'\b%s\b' % macro, code), (header, macro))


if __name__ == '__main__':
    unittest.main()


class MatchingIsQuiet(unittest.TestCase):
    def test_matching_services_does_not_print_the_criteria(self):
        # iokitd printed every IOServiceGetMatchingServices dictionary with
        # CFShow, which showed up in the output of pmset and other clients.
        import test_runtime_compatibility as compat
        source = compat.CompatibilityChecks.patched(self, "iokitd", "src/ServiceRegistry.mm")
        self.assertNotIn('CFShow(criteria)', source)
