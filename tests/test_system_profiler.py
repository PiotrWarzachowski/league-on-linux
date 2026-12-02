"""system_profiler hardware/software overviews, with stub guest commands; never starts Darling."""
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools/darling-system_profiler.sh'

IOREG = '''+-o MacBookPro16,1  <class IOPlatformExpertDevice, id 0x100000110, registered, matched, active, busy 0 (0 ms), retain 30>
    {
      "IOPlatformSerialNumber" = "USER-SUPPLIED"
      "model" = <"MacBookPro16,1">
      "manufacturer" = <"Apple Inc.">
      "IOPlatformUUID" = "8E1F2A3B-4C5D-4E6F-8A7B-9C0D1E2F3A4B"
      "provisioning_UDID" = "8E1F2A3B-4C5D-4E6F-8A7B-9C0D1E2F3A4B"
      "ROM" = <0a1b2c3d4e5f>
    }
'''
SYSCTL = {
    'hw.physicalcpu': '8', 'hw.packages': '1', 'hw.memsize': str(32 << 30),
    'machdep.cpu.brand_string': 'AMD Ryzen 7 5800X 8-Core Processor & more',
    'hw.l2cachesize': str(512 << 10), 'hw.l3cachesize': str(32 << 20), 'hw.cpufrequency': '3800000000',
}


class SystemProfilerTests(unittest.TestCase):
    def test_awk_ternaries_parse_under_bsd_awk(self):
        # The guest runs macOS's one-true-awk, which rejects an unparenthesized
        # comparison as a ternary condition inside printf arguments
        # ("i == primary ? ..."); gawk on the host accepts it, so check the source.
        import re
        for number, line in enumerate(SCRIPT.read_text().splitlines(), 1):
            code = line.split('#', 1)[0] if line.lstrip().startswith('#') else line
            for match in re.finditer(r'(\S+)\s+\?\s+"', code):
                self.assertTrue(match.group(1).endswith(')'),
                                f'line {number}: parenthesize the ternary condition: {line.strip()}')

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.bin = Path(self.folder.name)
        self.stub('sysctl', 'import sys\nvalues = %r\nname = sys.argv[-1]\n'
                  'if name not in values: sys.exit(1)\nprint(values[name])' % SYSCTL)
        self.stub('sw_vers', 'import sys\nprint({"-productName": "macOS", "-productVersion": "11.7.4", '
                  '"-buildVersion": "20G1120"}[sys.argv[1]])')
        self.stub('uname', 'print("Darwin 20.6.0")')
        self.stub('hostname', 'print("darling")')
        self.stub('ioreg', 'import sys\nsys.stdout.write(%r)' % IOREG)

    def tearDown(self):
        self.folder.cleanup()

    def stub(self, name, body):
        path = self.bin / name
        path.write_text('#!%s\n%s\n' % (sys.executable, body))
        path.chmod(0o755)

    def run_profiler(self, *args, env=None):
        child_env = {'PATH': '%s:%s' % (self.bin, os.environ['PATH']), 'USER': 'player'}
        child_env.update(env or {})
        return subprocess.run(['sh', str(SCRIPT), *args], env=child_env, check=True, capture_output=True, text=True).stdout

    def drm_root(self, vendor='0x1002', device='0x67ff', vram=4 << 30):
        root = Path(self.folder.name) / 'system-root'
        device_dir = root / 'sys/class/drm/card0/device'
        device_dir.mkdir(parents=True)
        (device_dir / 'vendor').write_text(vendor + '\n')
        (device_dir / 'device').write_text(device + '\n')
        (device_dir / 'mem_info_vram_total').write_text(str(vram) + '\n')
        return root

    def display(self, root, **env):
        child_env = {'RCLOL_SYSTEM_ROOT': str(root)}
        child_env.update(env)
        items = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=child_env).encode())[0]['_items']
        # Most existing assertions exercise the discrete card; the MacBookPro16,1
        # overview also includes its integrated Intel GPU before it.
        return next((item for item in items if item['sppci_model'] == 'AMD Radeon Pro 5500M'), items[0])

    def xrandr(self, root, output, status=0):
        path = root / 'usr/bin/xrandr'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!%s\nimport sys\nassert sys.argv[1:] == ["--verbose", "--current"]\n'
                        'sys.stdout.write(%r)\nsys.exit(%d)\n' % (sys.executable, output, status))
        path.chmod(0o755)

    def xml_items(self, data_type, env=None):
        report = plistlib.loads(self.run_profiler('-xml', data_type, env=env).encode())
        self.assertEqual(report[0]['_dataType'], data_type)
        return report[0]['_items'][0]

    def network_root(self, default='wlo1'):
        root = Path(self.folder.name) / ('net-root-%s' % default)
        for name, index, physical, wireless in (('lo', 1, False, False), ('enp6s0', 2, True, False),
                                                ('wlo1', 3, True, True), ('virbr0', 4, False, False)):
            path = root / 'sys/class/net' / name
            path.mkdir(parents=True)
            (path / 'ifindex').write_text('%d\n' % index)
            if physical:
                (path / 'device').mkdir()
            if wireless:
                (path / 'wireless').mkdir()
        route = root / 'proc/net/route'
        route.parent.mkdir(parents=True)
        lines = ['Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT']
        if default:
            lines.append('%s\t00000000\t0101A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0' % default)
            lines.append('enp6s0\t00000000\t0101A8C0\t0003\t0\t0\t700\t00000000\t0\t0\t0')
        lines.append('virbr0\t007AA8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0')
        route.write_text('\n'.join(lines) + '\n')
        return root

    def test_interfaces_have_the_bsd_names_the_guest_network_stack_gives(self):
        # en0 is the default-route NIC (as route get default reports it), the rest follow by ifindex.
        env = {'RCLOL_SYSTEM_ROOT': str(self.network_root())}
        self.assertEqual(self.xml_items('SPEthernetDataType', env)['spethernet_BSD_Name'], 'en1')
        airport = self.xml_items('SPAirPortDataType', env)['spairport_airport_interfaces']
        self.assertEqual([item['_name'] for item in airport], ['en0'])
        text = self.run_profiler('SPEthernetDataType', 'SPAirPortDataType', env=env)
        self.assertIn('BSD name: en1', text)
        self.assertIn('        en0:\n', text)
        self.assertNotIn('wlo1', text)
        # The card type macOS writes, with the MacBookPro16,1's Broadcom IDs (compat)
        # or the host card's PCI IDs (host).
        self.assertEqual(airport[0]['spairport_wireless_card_type'],
                         'spairport_wireless_card_type_wifi (0x14E4, 0x7BF)')
        self.assertIn('          Card Type: Wi-Fi  (0x14E4, 0x7BF)\n', text)
        device = Path(env['RCLOL_SYSTEM_ROOT']) / 'sys/class/net/wlo1/device'
        (device / 'vendor').write_text('0x8086\n')
        (device / 'device').write_text('0x2725\n')
        host_env = {**env, 'RCLOL_PLATFORM_PROFILE': 'host'}
        airport = self.xml_items('SPAirPortDataType', host_env)['spairport_airport_interfaces']
        self.assertEqual(airport[0]['spairport_wireless_card_type'],
                         'spairport_wireless_card_type_wifi (0x8086, 0x2725)')
        # Without a default route the first physical NIC is en0.
        env = {'RCLOL_SYSTEM_ROOT': str(self.network_root(default=None))}
        self.assertEqual(self.xml_items('SPEthernetDataType', env)['spethernet_BSD_Name'], 'en0')

    def pactl(self, root, info, sinks='', sources=''):
        """A host pactl that answers `info` and `list sinks|sources` like PulseAudio's."""
        path = root / 'usr/bin/pactl'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!%s\nimport os, sys\nassert os.environ.get("LC_ALL") == "C"\n'
                        'answers = {("info",): %r, ("list", "sinks"): %r, ("list", "sources"): %r}\n'
                        'sys.stdout.write(answers[tuple(sys.argv[1:])])\n' % (sys.executable, info, sinks, sources))
        path.chmod(0o755)

    def audio(self, env):
        report = plistlib.loads(self.run_profiler('-xml', 'SPAudioDataType', env=env).encode())
        self.assertEqual(report[0]['_dataType'], 'SPAudioDataType')
        [group] = report[0]['_items']
        self.assertEqual(group['_name'], 'coreaudio_device')
        return group['_items'], self.run_profiler('SPAudioDataType', env=env)

    def test_compat_audio_presents_coreaudio_built_in_devices_text_and_xml(self):
        # macOS 15.5's layout (measured on the reference Mac) with the devices
        # CoreAudio presents under the compat profile; channels and sample rate are
        # the values the guest's CoreAudio reports for both devices.
        root = Path(self.folder.name) / 'audio-root'
        self.pactl(root, 'Default Sink: host.sink\n')  # never consulted under compat
        for env in ({'RCLOL_PLATFORM_PROFILE': 'compat'}, {}):
            env = {**env, 'RCLOL_SYSTEM_ROOT': str(root),
                   'RCLOL_SYSTEM_PROP': str(Path(self.folder.name) / 'missing.prop')}
            with self.subTest(env=env):
                items, text = self.audio(env)
                self.assertEqual(items, [{
                    '_name': 'MacBook Pro Microphone',
                    'coreaudio_default_audio_input_device': 'spaudio_yes',
                    'coreaudio_device_input': 2,
                    'coreaudio_device_manufacturer': 'Apple Inc.',
                    'coreaudio_device_srate': 44100.0,
                    'coreaudio_device_transport': 'coreaudio_device_type_builtin',
                    'coreaudio_input_source': 'MacBook Pro Microphone',
                }, {
                    '_name': 'MacBook Pro Speakers',
                    '_properties': 'coreaudio_default_audio_system_device',
                    'coreaudio_default_audio_output_device': 'spaudio_yes',
                    'coreaudio_default_audio_system_device': 'spaudio_yes',
                    'coreaudio_device_manufacturer': 'Apple Inc.',
                    'coreaudio_device_output': 2,
                    'coreaudio_device_srate': 44100.0,
                    'coreaudio_device_transport': 'coreaudio_device_type_builtin',
                    'coreaudio_output_source': 'MacBook Pro Speakers',
                }])
                self.assertEqual(text, 'Audio:\n\n    Devices:\n\n'
                                 '        MacBook Pro Microphone:\n\n'
                                 '          Default Input Device: Yes\n'
                                 '          Input Channels: 2\n'
                                 '          Manufacturer: Apple Inc.\n'
                                 '          Current SampleRate: 44100\n'
                                 '          Transport: Built-in\n'
                                 '          Input Source: MacBook Pro Microphone\n\n'
                                 '        MacBook Pro Speakers:\n\n'
                                 '          Default Output Device: Yes\n'
                                 '          Default System Output Device: Yes\n'
                                 '          Manufacturer: Apple Inc.\n'
                                 '          Output Channels: 2\n'
                                 '          Current SampleRate: 44100\n'
                                 '          Transport: Built-in\n'
                                 '          Output Source: MacBook Pro Speakers\n\n')
        # The XML keeps macOS's sorted key order inside each device.
        xml = self.run_profiler('-xml', 'SPAudioDataType', env={'RCLOL_PLATFORM_PROFILE': 'compat'})
        keys = [line.split('</key>')[0].split('<key>')[1] for line in xml.splitlines()
                if '<key>coreaudio_' in line or '<key>_properties' in line]
        self.assertEqual(keys[:6], sorted(keys[:6]))
        self.assertEqual(keys[6:], sorted(keys[6:]))

    def test_host_audio_takes_the_pulseaudio_default_devices(self):
        root = Path(self.folder.name) / 'audio-host-root'
        self.pactl(root, 'Server Name: PulseAudio (on PipeWire 1.0.5)\n'
                         'Default Sample Specification: float32le 2ch 48000Hz\n'
                         'Default Sink: alsa_output.usb-Focusrite.analog-stereo\n'
                         'Default Source: alsa_input.pci-0000_00_1f.3.analog-stereo\n',
                   sinks='Sink #45\n\tState: RUNNING\n\tName: alsa_output.pci-0000_00_1f.3.analog-stereo\n'
                         '\tDescription: Built-in Audio Analog Stereo\n'
                         '\tProperties:\n\t\tdevice.bus = "pci"\n\t\tdevice.vendor.name = "Intel Corporation"\n'
                         'Sink #46\n\tState: IDLE\n\tName: alsa_output.usb-Focusrite.analog-stereo\n'
                         '\tDescription: Scarlett <Solo> & Co | USB\n\tDriver: PipeWire\n'
                         '\tProperties:\n\t\tdevice.bus = "usb"\n\t\tdevice.vendor.name = "Focusrite"\n'
                         '\t\tdevice.form_factor = "external"\n',
                   sources='Source #50\n\tName: alsa_input.pci-0000_00_1f.3.analog-stereo\n'
                           '\tDescription: Built-in Audio Analog Stereo\n'
                           '\tProperties:\n\t\tdevice.bus = "pci"\n\t\tdevice.vendor.name = "Intel Corporation"\n'
                           '\t\tdevice.form_factor = "internal"\n')
        env = {'RCLOL_SYSTEM_ROOT': str(root), 'RCLOL_PLATFORM_PROFILE': 'host'}
        microphone, speakers = self.audio(env)[0]
        self.assertEqual(microphone, {
            '_name': 'Built-in Audio Analog Stereo',
            'coreaudio_default_audio_input_device': 'spaudio_yes',
            'coreaudio_device_input': 2,
            'coreaudio_device_manufacturer': 'Intel Corporation',
            'coreaudio_device_srate': 44100.0,
            'coreaudio_device_transport': 'coreaudio_device_type_builtin',
        })
        self.assertEqual(speakers['_name'], 'Scarlett <Solo> & Co  USB')
        self.assertEqual(speakers['coreaudio_device_manufacturer'], 'Focusrite')
        self.assertEqual(speakers['coreaudio_device_transport'], 'coreaudio_device_type_usb')
        self.assertEqual(speakers['coreaudio_device_output'], 2)
        self.assertNotIn('coreaudio_output_source', speakers)
        text = self.run_profiler('SPAudioDataType', env=env)
        self.assertIn('        Built-in Audio Analog Stereo:\n\n          Default Input Device: Yes\n'
                      '          Input Channels: 2\n          Manufacturer: Intel Corporation\n'
                      '          Current SampleRate: 44100\n          Transport: Built-in\n\n', text)
        self.assertIn('          Transport: USB\n\n', text)
        self.assertNotIn('Source:', text)

    def test_host_audio_falls_back_like_coreaudio_without_a_pulseaudio_answer(self):
        # The installed profile selects host; CoreAudio then names both devices "PulseAudio".
        prop = Path(self.folder.name) / 'darling-system.prop'
        prop.write_text('profile=host\n')
        missing = Path(self.folder.name) / 'no-pactl-root'
        unanswered = Path(self.folder.name) / 'no-server-root'
        self.pactl(unanswered, '')
        for root in (missing, unanswered):
            with self.subTest(root=root.name):
                items, text = self.audio({'RCLOL_SYSTEM_ROOT': str(root), 'RCLOL_SYSTEM_PROP': str(prop)})
                self.assertEqual([(item['_name'], item['coreaudio_device_manufacturer'],
                                   item['coreaudio_device_transport']) for item in items],
                                 [('PulseAudio', 'PulseAudio', 'coreaudio_device_type_unknown')] * 2)
                self.assertIn('        PulseAudio:\n\n          Default Output Device: Yes\n', text)
                self.assertIn('          Transport: Unknown\n', text)

    def test_hardware_reports_iokit_identity_and_sysctl_values(self):
        item = self.xml_items('SPHardwareDataType')
        self.assertEqual(item, {
            '_name': 'hardware_overview', 'machine_name': 'MacBook Pro', 'machine_model': 'MacBookPro16,1',
            'cpu_type': 'AMD Ryzen 7 5800X 8-Core Processor & more', 'current_processor_speed': '3.8 GHz',
            'packages': 1, 'number_processors': 8, 'l2_cache_core': '512 KB', 'l3_cache': '32 MB',
            'physical_memory': '32 GB', 'serial_number': 'USER-SUPPLIED',
            'platform_UUID': '8E1F2A3B-4C5D-4E6F-8A7B-9C0D1E2F3A4B',
            'provisioning_UDID': '8E1F2A3B-4C5D-4E6F-8A7B-9C0D1E2F3A4B',
        })
        text = self.run_profiler('SPHardwareDataType')
        self.assertIn('      Serial Number (system): USER-SUPPLIED\n', text)
        self.assertIn('      Model Name: MacBook Pro\n', text)

    def test_missing_iokit_and_sysctl_values_are_omitted(self):
        self.stub('ioreg', 'import sys\nsys.exit(1)')
        self.stub('sysctl', 'import sys\nsys.exit(1)')
        self.assertEqual(self.xml_items('SPHardwareDataType'), {'_name': 'hardware_overview'})
        self.assertNotIn('Serial Number', self.run_profiler('SPHardwareDataType'))

    def test_software_overview(self):
        item = self.xml_items('SPSoftwareDataType')
        self.assertEqual(item, {
            '_name': 'os_overview', 'os_version': 'macOS 11.7.4 (20G1120)', 'kernel_version': 'Darwin 20.6.0',
            'boot_volume': 'Macintosh HD', 'boot_mode': 'normal_boot', 'local_host_name': 'darling',
            'user_name': 'player',
        })
        self.assertIn('      Boot Mode: Normal\n', self.run_profiler('SPSoftwareDataType'))

    def test_listed_and_default_types(self):
        listed = self.run_profiler('-listDataTypes')
        self.assertIn('SPHardwareDataType', listed)
        self.assertIn('SPSoftwareDataType', listed)
        self.assertIn('SPAudioDataType', listed)
        self.assertIn('SPStorageDataType', listed)
        types = [entry['_dataType'] for entry in plistlib.loads(self.run_profiler('-xml').encode())]
        self.assertEqual(types[:2], ['SPHardwareDataType', 'SPSoftwareDataType'])

    def stub_df(self):
        # BSD df -k -P in the guest: the real sizes of the file system holding the path.
        self.stub('df', 'import sys\nassert sys.argv[1:3] == ["-k", "-P"], sys.argv\n'
                  'rows = {"/System/Volumes/Data": ("/dev/disk1s1", 239362496, 187573280, 7626528),\n'
                  '        "/": ("/dev/disk1s5s1", 239362496, 19810620, 7626528)}\n'
                  'if sys.argv[3] not in rows: sys.exit(1)\n'
                  'name, size, used, free = rows[sys.argv[3]]\n'
                  'print("Filesystem 1024-blocks Used Available Capacity Mounted on")\n'
                  'print(name, size, used, free, "97%", sys.argv[3])')

    def test_storage_lists_the_intel_boot_volumes_with_real_sizes(self):
        self.stub_df()
        report = plistlib.loads(self.run_profiler('-xml', 'SPStorageDataType').encode())
        self.assertEqual(report[0]['_dataType'], 'SPStorageDataType')
        drive = {'is_internal_disk': 'yes', 'media_name': 'AppleAPFSMedia', 'medium_type': 'ssd',
                 'partition_map_type': 'unknown_partition_map_type', 'protocol': 'PCI-Express',
                 'smart_status': 'Verified'}
        volume = {'file_system': 'APFS', 'free_space_in_bytes': 7626528 * 1024, 'ignore_ownership': 'no',
                  'physical_drive': drive, 'size_in_bytes': 239362496 * 1024}
        self.assertEqual(report[0]['_items'], [
            dict(volume, _name='Macintosh HD - Data', bsd_name='disk1s1', mount_point='/System/Volumes/Data',
                 writable='yes'),
            dict(volume, _name='Macintosh HD', bsd_name='disk1s5s1', mount_point='/', writable='no'),
        ])
        text = self.run_profiler('SPStorageDataType')
        self.assertTrue(text.startswith('Storage:\n\n    Macintosh HD - Data:\n\n'
                                        '      Free: 7.81 GB (7,809,564,672 bytes)\n'
                                        '      Capacity: 245.11 GB (245,107,195,904 bytes)\n'
                                        '      Mount Point: /System/Volumes/Data\n'
                                        '      File System: APFS\n'
                                        '      Writable: Yes\n'
                                        '      Ignore Ownership: No\n'
                                        '      BSD Name: disk1s1\n'
                                        '      Physical Drive:\n'
                                        '          Media Name: AppleAPFSMedia\n'
                                        '          Medium Type: SSD\n'
                                        '          Protocol: PCI-Express\n'
                                        '          Internal: Yes\n'
                                        '          Partition Map Type: Unknown\n'
                                        '          S.M.A.R.T. Status: Verified\n\n'
                                        '    Macintosh HD:\n\n'), text)
        self.assertIn('      Mount Point: /\n      File System: APFS\n      Writable: No\n', text)
        # No Apple silicon volumes, and nothing without a source (SSD model, UUIDs).
        for absent in ('Apple Fabric', 'mnt1', 'Device Name', 'Volume UUID', 'disk3'):
            self.assertNotIn(absent, text)
        report = json.loads(self.run_profiler('-json', 'SPStorageDataType'))
        self.assertEqual(report['SPStorageDataType'][1]['size_in_bytes'], 239362496 * 1024)

    def test_storage_leaves_out_a_volume_df_cannot_read(self):
        self.stub('df', 'import sys\nsys.exit(1)')
        self.assertEqual(plistlib.loads(self.run_profiler('-xml', 'SPStorageDataType').encode())[0]['_items'], [])
        self.assertEqual(self.run_profiler('SPStorageDataType'), 'Storage:\n\n')

    def test_json_matches_the_xml_items_in_macos_layout(self):
        # The Riot Client's crash reporter runs `system_profiler SPHardwareDataType -json`
        # and reads SPHardwareDataType[0].machine_model; macOS 10.15+ prints one object
        # keyed by data type with each type's _items, as measured on the reference Mac.
        env = {'RCLOL_SYSTEM_ROOT': str(self.network_root()), 'RCLOL_PLATFORM_PROFILE': 'compat',
               'RCLOL_SYSTEM_PROP': str(Path(self.folder.name) / 'missing.prop')}
        types = ['SPSoftwareDataType', 'SPHardwareDataType', 'SPAudioDataType',
                 'SPEthernetDataType', 'SPAirPortDataType']
        report = json.loads(self.run_profiler(*types, '-json', env=env))
        self.assertEqual(list(report), sorted(types))
        xml = plistlib.loads(self.run_profiler('-xml', *types, env=env).encode())
        for entry in xml:
            self.assertEqual(report[entry['_dataType']], entry['_items'], entry['_dataType'])
        self.assertEqual(report['SPHardwareDataType'][0]['machine_model'], 'MacBookPro16,1')
        self.assertEqual(report['SPHardwareDataType'][0]['number_processors'], 8)

    def test_json_formatting_follows_nsjsonserialization(self):
        output = self.run_profiler('-json', 'SPSoftwareDataType', 'SPNoSuchDataType',
                                   env={'USER': 'a"b/c&<d>'})
        # Sorted keys, two-space indents, " : ", an empty array as "[", a blank line
        # and "]", unescaped slashes, escaped quotes and no final newline.
        self.assertEqual(output, '{\n'
                         '  "SPNoSuchDataType" : [\n\n  ],\n'
                         '  "SPSoftwareDataType" : [\n'
                         '    {\n'
                         '      "_name" : "os_overview",\n'
                         '      "boot_mode" : "normal_boot",\n'
                         '      "boot_volume" : "Macintosh HD",\n'
                         '      "kernel_version" : "Darwin 20.6.0",\n'
                         '      "local_host_name" : "darling",\n'
                         '      "os_version" : "macOS 11.7.4 (20G1120)",\n'
                         '      "user_name" : "a\\"b/c&<d>"\n'
                         '    }\n'
                         '  ]\n'
                         '}')
        # -xml wins over -json in either order, as on macOS.
        for args in (('-json', '-xml'), ('-xml', '-json')):
            self.assertTrue(self.run_profiler(*args, 'SPSoftwareDataType').startswith('<?xml'))

    def test_host_display_reports_host_card_by_default(self):
        item = self.display(self.drm_root(), RCLOL_PLATFORM_PROFILE='host',
                            RCLOL_GPU_NAME='host', RCLOL_GPU_VRAM_MB='host')
        self.assertEqual(item['sppci_model'], 'AMD Graphics')
        self.assertEqual(item['spdisplays_device-id'], '0x67ff')
        # macOS's AMD vendor value; the text report prints "AMD (0x1002)".
        self.assertEqual(item['spdisplays_vendor'], 'sppci_vendor_amd')
        self.assertEqual(item['_name'], 'AMD Graphics')
        self.assertEqual(item['spdisplays_vram'], '4 GB')
        self.assertEqual(item['spdisplays_bus'], 'spdisplays_builtin')

    def test_compat_display_is_opt_in_and_matches_metal_for_amd(self):
        item = self.display(self.drm_root(), RCLOL_PLATFORM_PROFILE='compat',
                            RCLOL_GPU_NAME='mac', RCLOL_GPU_VRAM_MB='4096')
        self.assertEqual(item['sppci_model'], 'AMD Radeon Pro 5500M')
        self.assertEqual(item['spdisplays_device-id'], '0x7340')
        self.assertEqual(item['spdisplays_vendor'], 'sppci_vendor_amd')
        self.assertEqual(item['spdisplays_vram'], '4 GB')
        self.assertEqual(item['spdisplays_bus'], 'spdisplays_pcie')

    def test_compat_display_presents_nvidia_as_the_mac_discrete_gpu(self):
        # No Mac that runs macOS 14 has an NVIDIA GPU; iokitd and Metal present
        # the same Radeon Pro 5500M.
        item = self.display(self.drm_root('0x10de', '0x1b80', 6 << 30),
                            RCLOL_PLATFORM_PROFILE='compat', RCLOL_GPU_NAME='mac',
                            RCLOL_GPU_VRAM_MB='4096')
        self.assertEqual(item['sppci_model'], 'AMD Radeon Pro 5500M')
        self.assertEqual(item['spdisplays_device-id'], '0x7340')
        self.assertEqual(item['spdisplays_vendor'], 'sppci_vendor_amd')
        self.assertEqual(item['spdisplays_vram'], '4 GB')
        self.assertEqual(item['spdisplays_bus'], 'spdisplays_pcie')

    def test_compat_macbook_pair_and_active_display_text_and_xml(self):
        root = self.drm_root()
        self.xrandr(root, 'Screen 0: minimum 8 x 8, current 4480 x 1440, maximum 32767 x 32767\n'
                    'DP-1 disconnected (normal left inverted right x axis y axis)\n'
                    'eDP-1 connected 1920x1080+0+0 (normal left inverted right x axis y axis)\n'
                    'DP-2 connected primary 2560x1440+1920+0 (normal left inverted right x axis y axis)\n'
                    '   2560x1440 60.00*+\n')
        env = {'RCLOL_SYSTEM_ROOT': str(root), 'RCLOL_PLATFORM_PROFILE': 'compat',
               'RCLOL_GPU_NAME': 'mac', 'RCLOL_GPU_VRAM_MB': '4096'}
        items = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=env).encode())[0]['_items']
        self.assertEqual([item['sppci_model'] for item in items],
                         ['Intel UHD Graphics 630', 'AMD Radeon Pro 5500M'])
        intel, amd = items
        self.assertEqual(intel['spdisplays_vram_shared'], '1536 MB')
        self.assertNotIn('spdisplays_vram', intel)
        self.assertEqual(intel['spdisplays_revision-id'], '0x0002')
        self.assertEqual(amd['spdisplays_revision-id'], '0x0040')
        self.assertEqual(amd['spdisplays_pcie_width'], 'x16')
        for item in items:
            self.assertEqual(item['spdisplays_automatic_graphics_switching'], 'spdisplays_supported')
            self.assertEqual(item['spdisplays_gmux-version'], '5.0.0')
            self.assertEqual(item['spdisplays_mtlgpufamilysupport'], 'spdisplays_metal3')
        self.assertNotIn('spdisplays_ndrvs', intel)
        panels = amd['spdisplays_ndrvs']
        self.assertEqual([panel['_name'] for panel in panels], ['Display 3', 'Display 2'])
        # The Displays reporter's resolution key; the text report localizes it.
        self.assertEqual(panels[0]['spdisplays_pixelresolution'], 'spdisplays_qhd')
        self.assertEqual(panels[0]['spdisplays_resolution'], '2560 x 1440 @ 60.00Hz')
        self.assertEqual(panels[0]['spdisplays_main'], 'spdisplays_yes')
        self.assertNotIn('spdisplays_main', panels[1])
        self.assertEqual(panels[1]['spdisplays_pixelresolution'], '1920 x 1080')
        self.assertEqual(panels[1]['spdisplays_connection_type'], 'spdisplays_internal')
        self.assertEqual(panels[1]['spdisplays_display_type'], 'spdisplays_LCD')
        text = self.run_profiler('SPDisplaysDataType', env=env)
        self.assertLess(text.index('Intel UHD Graphics 630:'), text.index('AMD Radeon Pro 5500M:'))
        for line in ('      VRAM (Dynamic, Max): 1536 MB', '      VRAM (Total): 4 GB',
                     '      Revision ID: 0x0002', '      Revision ID: 0x0040',
                     '      PCIe Lane Width: x16', '      Vendor: Intel', '      Automatic Graphics Switching: Supported',
                     '      gMux Version: 5.0.0', '      Metal Support: Metal 3',
                     '      Displays:', '        Display 3:',
                     '          Resolution: 2560 x 1440 (QHD/WQHD - Wide Quad High Definition)',
                     '          Resolution: 1920 x 1080',
                     '          Main Display: Yes', '          Mirror: Off', '          Online: Yes',
                     '          Connection Type: Internal'):
            self.assertIn(line + '\n', text)
        self.assertNotIn('Retina', text)  # NSScreen backingScaleFactor is 1.0 on X11.
        # Only the external display: X11 has no ambient light sensor reading.
        self.assertEqual(text.count('Automatically Adjust Brightness: No'), 1)
        self.assertNotIn('Automatically Adjust Brightness: Yes', text)
        self.assertEqual(text, self.run_profiler('-detailLevel', 'mini', 'SPDisplaysDataType', env=env))

    def test_host_display_keeps_one_gpu_and_uses_current_rotated_geometry(self):
        root = self.drm_root('0x10de', '0x1b80', 6 << 30)
        self.xrandr(root, 'DP-1 connected primary 1080x1920-1080+0 left (normal left inverted right x axis y axis)\n'
                    '   1920x1080 60.00*+\n')
        env = {'RCLOL_SYSTEM_ROOT': str(root), 'RCLOL_PLATFORM_PROFILE': 'host', 'RCLOL_GPU_NAME': 'host'}
        items = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=env).encode())[0]['_items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['spdisplays_device-id'], '0x1b80')
        self.assertEqual(items[0]['spdisplays_mtlgpufamilysupport'], 'spdisplays_metal3')
        self.assertEqual(items[0]['spdisplays_ndrvs'][0]['spdisplays_pixelresolution'], '1080 x 1920')
        text = self.run_profiler('SPDisplaysDataType', env=env)
        self.assertIn('      Metal Support: Metal 3\n      Displays:\n', text)
        self.assertIn('          Resolution: 1080 x 1920\n', text)
        self.assertNotIn('Intel UHD Graphics 630', text)
        self.assertNotIn('Automatic Graphics Switching', text)

    def test_display_query_failure_does_not_invent_a_panel(self):
        root = self.drm_root()
        self.xrandr(root, '', status=1)
        item = self.display(root, RCLOL_PLATFORM_PROFILE='compat', RCLOL_GPU_NAME='mac')
        self.assertNotIn('spdisplays_ndrvs', item)
        self.assertEqual(item['spdisplays_mtlgpufamilysupport'], 'spdisplays_metal3')

    def test_other_model_does_not_add_a_synthetic_gpu(self):
        self.stub('ioreg', 'print(%r)' % IOREG.replace('MacBookPro16,1', 'Macmini8,1'))
        root = self.drm_root()
        env = {'RCLOL_SYSTEM_ROOT': str(root), 'RCLOL_PLATFORM_PROFILE': 'compat', 'RCLOL_GPU_NAME': 'mac'}
        items = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=env).encode())[0]['_items']
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['sppci_model'], 'AMD Radeon Pro 5500M')

    def test_host_connectors_belong_to_one_gpu_without_duplicate_displays(self):
        root = self.drm_root('0x8086', '0x9bc4', 0)
        amd = root / 'sys/class/drm/card1/device'
        amd.mkdir(parents=True)
        (amd / 'vendor').write_text('0x1002\n')
        (amd / 'device').write_text('0x67ff\n')
        (root / 'sys/class/drm/card1-DP-1').mkdir()
        self.xrandr(root, 'DP-1 connected primary 1920x1080+0+0\n'
                    'XWAYLAND0 connected 1280x720+1920+0\n')
        env = {'RCLOL_SYSTEM_ROOT': str(root), 'RCLOL_PLATFORM_PROFILE': 'host', 'RCLOL_GPU_NAME': 'host'}
        items = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=env).encode())[0]['_items']
        self.assertEqual([panel['_name'] for panel in items[0]['spdisplays_ndrvs']], ['Display 2'])
        self.assertEqual([panel['_name'] for panel in items[1]['spdisplays_ndrvs']], ['Display 1'])

    def test_mirrored_outputs_and_first_active_main_without_primary(self):
        root = self.drm_root()
        self.xrandr(root, 'DP-1 disconnected\nDP-2 connected 1920x1080+0+0\n'
                    'HDMI-1 connected 1920x1080+0+0\n')
        item = self.display(root, RCLOL_PLATFORM_PROFILE='host', RCLOL_GPU_NAME='host')
        panels = item['spdisplays_ndrvs']
        self.assertEqual([panel['_name'] for panel in panels], ['Display 2', 'Display 3'])
        self.assertEqual(panels[0]['spdisplays_main'], 'spdisplays_yes')
        self.assertTrue(all(panel['spdisplays_mirror'] == 'spdisplays_on' for panel in panels))

    @staticmethod
    def edid_lines(name):
        """An EDID block as xrandr --verbose prints it, with a 0xFC monitor name descriptor."""
        edid = bytearray(128)
        edid[0:8] = bytes.fromhex('00ffffffffffff00')
        descriptor = bytes([0, 0, 0, 0xfc, 0]) + (name.encode() + b'\n').ljust(13, b' ')
        edid[72:90] = descriptor
        hexed = edid.hex()
        return '\tEDID: \n' + ''.join('\t\t%s\n' % hexed[i:i + 32] for i in range(0, 256, 32))

    def test_displays_take_the_edid_monitor_name_like_macos(self):
        root = self.drm_root()
        self.xrandr(root, 'Screen 0: minimum 8 x 8, current 5360 x 1440, maximum 32767 x 32767\n'
                    'DP-2 connected primary 3440x1440+0+0 (0x1c6) normal (normal left inverted right x axis y axis) 800mm x 340mm\n'
                    '\tIdentifier: 0x1c3\n' + self.edid_lines('PL3466WQ') +
                    '\tBorderDimensions: 4 \n'
                    '  3440x1440 (0x1c6) 319.750MHz +HSync -VSync *current +preferred\n'
                    'HDMI-2 connected 1920x1080+3440+0 (0x1d0) normal (normal left inverted right x axis y axis) 521mm x 293mm\n'
                    'DP-3 connected 1280x1024+5360+0 (0x1e0) normal (normal left inverted right x axis y axis) 0mm x 0mm\n'
                    + self.edid_lines('S24F350').replace('fc', 'fd', 1) +
                    '  1920x1080 (0x1d0) 148.500MHz +HSync +VSync *current\n')
        env = {'RCLOL_SYSTEM_ROOT': str(root), 'RCLOL_PLATFORM_PROFILE': 'compat',
               'RCLOL_GPU_NAME': 'mac', 'RCLOL_GPU_VRAM_MB': '4096'}
        items = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=env).encode())[0]['_items']
        panels = items[-1]['spdisplays_ndrvs']
        # No EDID (HDMI-2) or no name descriptor (DP-3) keeps the NSScreen-style name.
        self.assertEqual([panel['_name'] for panel in panels], ['PL3466WQ', 'Display 2', 'Display 3'])
        self.assertEqual(panels[0]['_spdisplays_pixels'], '3440 x 1440')
        text = self.run_profiler('SPDisplaysDataType', env=env)
        self.assertIn('        PL3466WQ:\n          Resolution: 3440 x 1440 (UWQHD - Ultra-Wide Quad HD)\n', text)
        self.assertNotIn('Display 1:', text)

    def test_clamshell_external_displays_carry_the_macos_external_fields(self):
        # A MacBookPro16,1 with its lid closed: the panel output is off, the
        # two external monitors hang under the Radeon with the fields macOS
        # 15.5 prints for an external display, in its order.
        root = self.drm_root()
        self.xrandr(root, 'Screen 0: minimum 8 x 8, current 5360 x 1440, maximum 32767 x 32767\n'
                    'eDP-1 connected (normal left inverted right x axis y axis)\n'
                    '  3072x1920 (0x50) 300.000MHz +HSync -VSync +preferred\n'
                    '        h: width  3072 start 3120 end 3152 total 3232 skew    0 clock  92.82KHz\n'
                    '        v: height 1920 start 1923 end 1929 total 1950           clock  47.60Hz\n'
                    'DP-2 connected primary 3440x1440+0+0 (0x1c6) normal (normal left inverted right x axis y axis) 800mm x 340mm\n'
                    + self.edid_lines('PL3466WQ') +
                    '  3440x1440 (0x1c6) 319.750MHz +HSync -VSync *current +preferred\n'
                    '        h: width  3440 start 3488 end 3520 total 3600 skew    0 clock  88.82KHz\n'
                    '        v: height 1440 start 1443 end 1453 total 1481           clock  59.97Hz\n'
                    '  2560x1440 (0x1c7) 241.500MHz +HSync -VSync\n'
                    '        h: width  2560 start 2608 end 2640 total 2720 skew    0 clock  88.79KHz\n'
                    '        v: height 1440 start 1443 end 1448 total 1481           clock  59.95Hz\n'
                    'HDMI-2 connected 1920x1080+3440+0 (0x1d0) normal (normal left inverted right x axis y axis) 521mm x 293mm\n'
                    + self.edid_lines('S24F350') +
                    '  1920x1080 (0x1d0) 148.500MHz +HSync +VSync *current\n'
                    '        h: width  1920 start 2008 end 2052 total 2200 skew    0 clock  67.50KHz\n'
                    '        v: height 1080 start 1084 end 1089 total 1125           clock  60.00Hz\n')
        env = {'RCLOL_SYSTEM_ROOT': str(root), 'RCLOL_PLATFORM_PROFILE': 'compat',
               'RCLOL_GPU_NAME': 'mac', 'RCLOL_GPU_VRAM_MB': '4096'}
        intel, amd = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=env).encode())[0]['_items']
        self.assertNotIn('spdisplays_ndrvs', intel)
        main, second = amd['spdisplays_ndrvs']
        self.assertEqual(main, {
            '_name': 'PL3466WQ', '_spdisplays_displayID': '2', '_spdisplays_pixels': '3440 x 1440',
            '_spdisplays_resolution': '3440 x 1440 @ 59.97Hz',
            'spdisplays_pixelresolution': 'spdisplays_uwqhd',
            'spdisplays_resolution': '3440 x 1440 @ 59.97Hz', 'spdisplays_depth': 'CGSThirtytwoBitColor',
            'spdisplays_main': 'spdisplays_yes', 'spdisplays_mirror': 'spdisplays_off',
            'spdisplays_online': 'spdisplays_yes', 'spdisplays_rotation': 'spdisplays_supported',
            'spdisplays_ambient_brightness': 'spdisplays_no',
            'spdisplays_connection_type': 'spdisplays_displayport_dongletype_dp',
        })
        self.assertNotIn('spdisplays_main', second)
        # The Mac's ports are all Thunderbolt 3 (DisplayPort), whatever the host connector.
        self.assertEqual(second['spdisplays_connection_type'], 'spdisplays_displayport_dongletype_dp')
        self.assertEqual(second['spdisplays_pixelresolution'], 'spdisplays_1080p')
        self.assertEqual(second['spdisplays_resolution'], '1920 x 1080 @ 60.00Hz')
        for panel in (main, second):
            self.assertNotIn('spdisplays_display_type', panel)
            self.assertFalse([key for key in panel if 'serial' in key])
        text = self.run_profiler('SPDisplaysDataType', env=env)
        self.assertIn('        PL3466WQ:\n'
                      '          Resolution: 3440 x 1440 (UWQHD - Ultra-Wide Quad HD)\n'
                      '          UI Looks like: 3440 x 1440 @ 59.97Hz\n'
                      '          Framebuffer Depth: 24-Bit Color (ARGB8888)\n'
                      '          Main Display: Yes\n'
                      '          Mirror: Off\n'
                      '          Online: Yes\n'
                      '          Rotation: Supported\n'
                      '          Automatically Adjust Brightness: No\n'
                      '          Connection Type: Thunderbolt/DisplayPort\n'
                      '        S24F350:\n'
                      '          Resolution: 1920 x 1080 (1080p FHD - Full High Definition)\n'
                      '          UI Looks like: 1920 x 1080 @ 60.00Hz\n', text)
        for absent in ('Color LCD', 'Internal', 'Built-In Retina', '_spdisplays', 'Serial', '3072'):
            self.assertNotIn(absent, text)
        # The host profile keeps the host connector type.
        env.update(RCLOL_PLATFORM_PROFILE='host', RCLOL_GPU_NAME='host')
        item = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=env).encode())[0]['_items'][0]
        self.assertEqual([panel['spdisplays_connection_type'] for panel in item['spdisplays_ndrvs']],
                         ['spdisplays_displayport_dongletype_dp', 'spdisplays_displayport_dongletype_dvi'])
        text = self.run_profiler('SPDisplaysDataType', env=env)
        self.assertIn('          Connection Type: DVI or HDMI\n', text)

    def clamshell_root(self):
        root = self.drm_root('0x10de', '0x2488', 8 << 30)
        self.xrandr(root, 'eDP-1 connected (normal left inverted right x axis y axis)\n'
                    'DP-2 connected primary 3440x1440+0+0 (0x1c6) normal (normal left inverted right x axis y axis) 800mm x 340mm\n'
                    + self.edid_lines('PL3466WQ') +
                    '  3440x1440 (0x1c6) 319.750MHz +HSync -VSync *current +preferred\n'
                    '        h: width  3440 start 3488 end 3520 total 3600 skew    0 clock  88.82KHz\n'
                    '        v: height 1440 start 1443 end 1453 total 1481           clock  59.97Hz\n'
                    'HDMI-0 connected 1920x1080+3440+0 (0x1d0) normal (normal left inverted right x axis y axis) 521mm x 293mm\n'
                    + self.edid_lines('S24F350') +
                    '  1920x1080 (0x1d0) 148.500MHz +HSync +VSync *current\n'
                    '        h: width  1920 start 2008 end 2052 total 2200 skew    0 clock  67.50KHz\n'
                    '        v: height 1080 start 1084 end 1089 total 1125           clock  60.00Hz\n')
        return root

    def test_macbook_pro_16_1_report_is_the_macos_text_byte_for_byte(self):
        # The whole Graphics/Displays report of a MacBookPro16,1 with its lid
        # closed and two external monitors, in macOS 15.5's field order and
        # space indentation (SPDisplaysReporter's SPProperties _order).
        env = {'RCLOL_SYSTEM_ROOT': str(self.clamshell_root()), 'RCLOL_PLATFORM_PROFILE': 'compat',
               'RCLOL_GPU_NAME': 'mac', 'RCLOL_GPU_VRAM_MB': '4096'}
        self.assertEqual(self.run_profiler('SPDisplaysDataType', env=env),
                         'Graphics/Displays:\n\n'
                         '    Intel UHD Graphics 630:\n\n'
                         '      Chipset Model: Intel UHD Graphics 630\n'
                         '      Type: GPU\n'
                         '      Bus: Built-In\n'
                         '      VRAM (Dynamic, Max): 1536 MB\n'
                         '      Vendor: Intel\n'
                         '      Device ID: 0x3e9b\n'
                         '      Revision ID: 0x0002\n'
                         '      Automatic Graphics Switching: Supported\n'
                         '      gMux Version: 5.0.0\n'
                         '      Metal Support: Metal 3\n\n'
                         '    AMD Radeon Pro 5500M:\n\n'
                         '      Chipset Model: AMD Radeon Pro 5500M\n'
                         '      Type: GPU\n'
                         '      Bus: PCIe\n'
                         '      PCIe Lane Width: x16\n'
                         '      VRAM (Total): 4 GB\n'
                         '      Vendor: AMD (0x1002)\n'
                         '      Device ID: 0x7340\n'
                         '      Revision ID: 0x0040\n'
                         '      ROM Revision: 113-D3220E-190\n'
                         '      Automatic Graphics Switching: Supported\n'
                         '      gMux Version: 5.0.0\n'
                         '      Metal Support: Metal 3\n'
                         '      Displays:\n'
                         '        PL3466WQ:\n'
                         '          Resolution: 3440 x 1440 (UWQHD - Ultra-Wide Quad HD)\n'
                         '          UI Looks like: 3440 x 1440 @ 59.97Hz\n'
                         '          Framebuffer Depth: 24-Bit Color (ARGB8888)\n'
                         '          Main Display: Yes\n'
                         '          Mirror: Off\n'
                         '          Online: Yes\n'
                         '          Rotation: Supported\n'
                         '          Automatically Adjust Brightness: No\n'
                         '          Connection Type: Thunderbolt/DisplayPort\n'
                         '        S24F350:\n'
                         '          Resolution: 1920 x 1080 (1080p FHD - Full High Definition)\n'
                         '          UI Looks like: 1920 x 1080 @ 60.00Hz\n'
                         '          Framebuffer Depth: 24-Bit Color (ARGB8888)\n'
                         '          Mirror: Off\n'
                         '          Online: Yes\n'
                         '          Rotation: Supported\n'
                         '          Automatically Adjust Brightness: No\n'
                         '          Connection Type: Thunderbolt/DisplayPort\n\n')
        report = json.loads(self.run_profiler('-json', 'SPDisplaysDataType', env=env))
        intel, amd = report['SPDisplaysDataType']
        # Items are named after the Localizable keys, as the M1's "kHW_AppleM1Item".
        self.assertEqual((intel['_name'], amd['_name']), ('kHW_IntelUHDGraphics630Item', 'kHW_AMDRadeonPro5500MItem'))
        self.assertEqual((intel['spdisplays_vendor'], amd['spdisplays_vendor']), ('Intel', 'sppci_vendor_amd'))
        self.assertEqual(amd['spdisplays_rom-revision'], '113-D3220E-190')
        self.assertNotIn('spdisplays_rom-revision', intel)
        self.assertEqual([panel['_name'] for panel in amd['spdisplays_ndrvs']], ['PL3466WQ', 'S24F350'])

    def test_profile_alone_takes_the_installed_gpu_presentation(self):
        # A guest shell with only RCLOL_PLATFORM_PROFILE=compat printed the host
        # NVIDIA card while Metal and iokitd present the Mac's pair.
        prop = Path(self.folder.name) / 'darling-system.prop'
        prop.write_text('profile=compat\ncompat.gpu.name=mac\ncompat.gpu.vram=4096\nhost.gpu.name=host\n')
        root = self.clamshell_root()
        env = {'RCLOL_SYSTEM_ROOT': str(root), 'RCLOL_SYSTEM_PROP': str(prop), 'RCLOL_PLATFORM_PROFILE': 'compat'}
        items = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=env).encode())[0]['_items']
        self.assertEqual([item['sppci_model'] for item in items], ['Intel UHD Graphics 630', 'AMD Radeon Pro 5500M'])
        env['RCLOL_PLATFORM_PROFILE'] = 'host'
        items = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=env).encode())[0]['_items']
        self.assertEqual([item['spdisplays_device-id'] for item in items], ['0x2488'])
        # The launcher's Metal name for a custom compat.gpu.name.
        env = {'RCLOL_SYSTEM_ROOT': str(root), 'RCLOL_SYSTEM_PROP': str(Path(self.folder.name) / 'none.prop'),
               'RCLOL_PLATFORM_PROFILE': 'compat', 'DARLING_METAL_GPU_NAME': 'Custom GPU'}
        items = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=env).encode())[0]['_items']
        self.assertEqual(items[0]['sppci_model'], 'Custom GPU')

    def test_nvidia_proc_model_has_no_tabs_or_empty_vendor(self):
        # The guest's BSD sed reads "[ \t]" as space, backslash or t, which kept
        # the driver's tabs in the chipset name and left "Vendor: \t\t (0x10de)".
        import re
        for number, line in enumerate(SCRIPT.read_text().splitlines(), 1):
            for expression in re.findall(r"sed (?:-[a-z] )*'([^']*)'", line):
                self.assertNotIn('\\t', expression, 'line %d: BSD sed has no \\t: %s' % (number, line.strip()))
        root = Path(self.folder.name) / 'nvidia-tabs'
        device_dir = root / 'sys/class/drm/card1/device'
        device_dir.mkdir(parents=True)
        (device_dir / 'vendor').write_text('0x10de\n')
        (device_dir / 'device').write_text('0x2488\n')
        (device_dir / 'uevent').write_text('PCI_SLOT_NAME=0000:01:00.0\n')
        info = root / 'proc/driver/nvidia/gpus/0000:01:00.0'
        info.mkdir(parents=True)
        (info / 'information').write_text('Model: \t\t NVIDIA GeForce RTX 3070 \nIRQ:   \t\t 217\nBus Type: \t PCIe\n')
        text = self.run_profiler('SPDisplaysDataType', env={'RCLOL_SYSTEM_ROOT': str(root),
                                 'RCLOL_PLATFORM_PROFILE': 'host', 'RCLOL_GPU_NAME': 'host'})
        self.assertIn('    NVIDIA GeForce RTX 3070:\n\n      Chipset Model: NVIDIA GeForce RTX 3070\n'
                      '      Type: GPU\n      Bus: PCIe\n', text)
        self.assertIn('      Vendor: NVIDIA (0x10de)\n', text)
        self.assertNotIn('\t', text)

    def test_xrandr_retries_the_backend_display_zero_fallback(self):
        root = self.drm_root()
        self.xrandr(root, '')
        path = root / 'usr/bin/xrandr'
        path.write_text('#!%s\nimport os, sys\n'
                        'if os.environ.get("DISPLAY") != ":0": sys.exit(1)\n'
                        'print("DP-1 connected primary 1600x900+0+0")\n' % sys.executable)
        item = self.display(root, RCLOL_PLATFORM_PROFILE='host', RCLOL_GPU_NAME='host', DISPLAY=':99')
        self.assertEqual(item['spdisplays_ndrvs'][0]['spdisplays_pixelresolution'], '1600 x 900')

    def test_pair_preserves_vram_overrides_and_does_not_duplicate_host_gpus(self):
        root = self.drm_root(vram=8 << 30)
        intel = root / 'sys/class/drm/card1/device'
        intel.mkdir(parents=True)
        (intel / 'vendor').write_text('0x8086\n')
        (intel / 'device').write_text('0x1234\n')
        env = {'RCLOL_SYSTEM_ROOT': str(root), 'RCLOL_PLATFORM_PROFILE': 'compat', 'RCLOL_GPU_NAME': 'mac'}
        for requested, expected in [('host', '8 GB'), ('2048', '2 GB'), ('1536', '1536 MB')]:
            with self.subTest(vram=requested):
                env['RCLOL_GPU_VRAM_MB'] = requested
                items = plistlib.loads(self.run_profiler('-xml', 'SPDisplaysDataType', env=env).encode())[0]['_items']
                self.assertEqual(len(items), 2)
                self.assertEqual(items[1]['spdisplays_vram'], expected)
                self.assertEqual(items[0]['spdisplays_vram_shared'], '1536 MB')
                self.assertEqual(items[1]['sppci_bus'], 'spdisplays_pcie')

    def test_host_name_keeps_nvidia_identity(self):
        self.root_nv = self.drm_root('0x10de', '0x1b80', 6 << 30)
        item = self.display(self.root_nv, RCLOL_PLATFORM_PROFILE='compat', RCLOL_GPU_NAME='host')
        self.assertEqual(item['spdisplays_device-id'], '0x1b80')
        self.assertEqual(item['spdisplays_vendor'], 'sppci_vendor_Nvidia')
        text = self.run_profiler('SPDisplaysDataType', env={'RCLOL_SYSTEM_ROOT': str(self.root_nv),
                                 'RCLOL_PLATFORM_PROFILE': 'compat', 'RCLOL_GPU_NAME': 'host'})
        self.assertIn('      Vendor: NVIDIA (0x10de)\n', text)

    def test_standalone_run_reads_the_installed_profile(self):
        prop = Path(self.folder.name) / 'darling-system.prop'
        prop.write_text('profile=host\nprofile=compat\ncompat.gpu.name=mac\ncompat.gpu.vram=4096\n')
        item = self.display(self.drm_root(), RCLOL_SYSTEM_PROP=str(prop))
        self.assertEqual(item['sppci_model'], 'AMD Radeon Pro 5500M')
        self.assertEqual(item['spdisplays_vram'], '4 GB')

    def test_launcher_handoff_wins_over_the_installed_profile(self):
        prop = Path(self.folder.name) / 'darling-system.prop'
        prop.write_text('profile=compat\ncompat.gpu.name=mac\ncompat.gpu.vram=4096\n')
        item = self.display(self.drm_root(), RCLOL_SYSTEM_PROP=str(prop), RCLOL_PLATFORM_PROFILE='host',
                            RCLOL_GPU_NAME='host', RCLOL_GPU_VRAM_MB='host')
        self.assertNotEqual(item['sppci_model'], 'AMD Radeon Pro 5500M')

    def test_nvidia_proc_model_pcie_bus_and_host_vram_fallback(self):
        root = Path(self.folder.name) / 'nvidia-root'
        device_dir = root / 'sys/class/drm/card1/device'
        device_dir.mkdir(parents=True)
        (device_dir / 'vendor').write_text('0x10de\n')
        (device_dir / 'device').write_text('0x2489\n')
        (device_dir / 'uevent').write_text('DRIVER=nvidia\nPCI_SLOT_NAME=0000:05:00.0\n')
        nv_info = root / 'proc/driver/nvidia/gpus/0000:05:00.0'
        nv_info.mkdir(parents=True)
        (nv_info / 'information').write_text('Model: \t\t NVIDIA GeForce RTX 3060 Ti\nBus Type: \t PCIe\n')
        item = self.display(root, RCLOL_PLATFORM_PROFILE='host', RCLOL_GPU_NAME='host',
                            RCLOL_GPU_VRAM_MB='host', RCLOL_HOST_GPU_VRAM_MB='8192')
        self.assertEqual(item['sppci_model'], 'NVIDIA GeForce RTX 3060 Ti')
        self.assertEqual(item['spdisplays_bus'], 'spdisplays_pcie')
        self.assertEqual(item['spdisplays_vram'], '8 GB')

    def test_host_vram_fallback_is_not_applied_to_non_nvidia_cards(self):
        root = Path(self.folder.name) / 'intel-root'
        device_dir = root / 'sys/class/drm/card0/device'
        device_dir.mkdir(parents=True)
        (device_dir / 'vendor').write_text('0x8086\n')
        (device_dir / 'device').write_text('0x9bc4\n')
        item = self.display(root, RCLOL_PLATFORM_PROFILE='host', RCLOL_GPU_NAME='host',
                            RCLOL_GPU_VRAM_MB='host', RCLOL_HOST_GPU_VRAM_MB='8192')
        self.assertNotIn('8192', item.get('spdisplays_vram', ''))


if __name__ == '__main__':
    unittest.main()
