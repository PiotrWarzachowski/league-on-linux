"""Host-only tests for the CoreAudio device identity (platform identity profile).

The PulseAudio backend presents its default source and sink as a
MacBookPro16,1's built-in microphone and speakers in the compat profile, and as
the PulseAudio default device's own description in the host profile. These
tests compile the identity helpers from the patched source; nothing starts
Darling or PulseAudio.
"""

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from test_runtime_compatibility import CompatibilityChecks, function

PA_IMPL = 'src/CoreAudio/CoreAudio/pulse/AudioHardwareImplPA.cpp'
PA_HEADER = 'src/CoreAudio/CoreAudio/pulse/AudioHardwareImplPA.h'
BASE_HEADER = 'src/CoreAudio/include/CoreAudio/AudioHardwareBase.h'
HARDWARE = 'src/CoreAudio/CoreAudio/AudioHardware.cpp'
LOOP = 'src/CoreAudio/CoreAudio/pulse/PADispatchMainLoop.cpp'


def member(source, name):
    """function() for a member whose return type is a reference."""
    return function(source.replace('const PADeviceIdentity& ' + name, 'const PADeviceIdentity ' + name), name)


@unittest.skipUnless(shutil.which('patch'), 'patch required')
class CoreAudioIdentityTests(unittest.TestCase):
    def source(self, path):
        # Reuse the patched-file reader without inheriting its tests.
        return CompatibilityChecks.patched(self, 'darling', path)

    def run_cpp(self, source):
        compiler = shutil.which('c++')
        if compiler is None:
            self.skipTest('needs a C++17 compiler')
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / 'check.cpp'
            file.write_text(source)
            binary = Path(folder) / 'check'
            result = subprocess.run([compiler, '-std=c++17', '-Wno-multichar', '-O0', str(file), '-o', str(binary)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_header_declares_apple_selectors_and_transport_types(self):
        header = self.source(BASE_HEADER)
        for line in ("kAudioDevicePropertyDataSource                      = 'ssrc',",
                     "kAudioDevicePropertyDataSources                     = 'ssc#',",
                     "kAudioDevicePropertyDataSourceNameForIDCFString     = 'lscn',",
                     "kAudioDeviceTransportTypeBuiltIn        = 'bltn',",
                     "kAudioDeviceTransportTypeUSB            = 'usb ',",
                     "kAudioDeviceTransportTypeBluetooth      = 'blue',"):
            self.assertIn(line, header)

    def test_identity_helpers_runtime(self):
        impl = self.source(PA_IMPL)
        header = self.source(PA_HEADER)
        base = self.source(BASE_HEADER)
        identity = re.search(r'struct PADeviceIdentity\n\{.*?\n\};\n', header, re.S).group(0)
        transports = re.search(r'enum\n\{\n    kAudioDeviceTransportTypeUnknown.*?\n\};\n', base, re.S).group(0)
        helpers = ''.join(function(impl, name) for name in (
            'paCompatProfileEnabled', 'paCompatIdentity', 'paTransportTypeForDevice', 'paHostIdentity'))
        self.run_cpp('''
#include <cassert>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <string>
typedef uint32_t UInt32;
''' + transports + identity + helpers + r'''
int main() {
    unsetenv("RCLOL_PLATFORM_PROFILE");
    assert(!paCompatProfileEnabled());
    setenv("RCLOL_PLATFORM_PROFILE", "host", 1);
    assert(!paCompatProfileEnabled());
    setenv("RCLOL_PLATFORM_PROFILE", "compatible", 1);
    assert(!paCompatProfileEnabled());
    setenv("RCLOL_PLATFORM_PROFILE", "compat", 1);
    assert(paCompatProfileEnabled());

    PADeviceIdentity mic = paCompatIdentity(true);
    assert(mic.name == "MacBook Pro Microphone");
    assert(mic.manufacturer == "Apple Inc.");
    assert(mic.uid == "BuiltInMicrophoneDevice");
    assert(mic.modelUid == "Digital Mic");
    assert(mic.transportType == 'bltn');
    assert(mic.dataSource == 'imic');
    assert(mic.dataSourceName == mic.name);
    assert(mic.terminalType == 0x201);

    PADeviceIdentity speakers = paCompatIdentity(false);
    assert(speakers.name == "MacBook Pro Speakers");
    assert(speakers.manufacturer == "Apple Inc.");
    assert(speakers.uid == "BuiltInSpeakerDevice");
    assert(speakers.modelUid == "Speaker");
    assert(speakers.transportType == 'bltn');
    assert(speakers.dataSource == 'ispk');
    assert(speakers.dataSourceName == speakers.name);
    assert(speakers.terminalType == 0x301);

    // Host profile: the PulseAudio description and vendor, stable UIDs.
    PADeviceIdentity host = paHostIdentity(true, "Webcam C920 Analog Stereo", "Logitech, Inc.", "usb", nullptr);
    assert(host.name == "Webcam C920 Analog Stereo");
    assert(host.manufacturer == "Logitech, Inc.");
    assert(host.uid == "PulseAudio:Input");
    assert(host.transportType == 'usb ');
    assert(host.dataSource == 0 && host.terminalType == 0);

    host = paHostIdentity(false, "Built-in Audio Analog Stereo", "", "pci", "internal");
    assert(host.name == "Built-in Audio Analog Stereo");
    assert(host.manufacturer == "PulseAudio");
    assert(host.uid == "PulseAudio:Output");
    assert(host.transportType == 'bltn');

    // No answer from PulseAudio: the previous identification.
    host = paHostIdentity(false, nullptr, nullptr, nullptr, nullptr);
    assert(host.name == "PulseAudio" && host.manufacturer == "PulseAudio");
    assert(host.uid == "PulseAudio:Output" && host.modelUid == "unknown");
    assert(host.transportType == 0);

    assert(paTransportTypeForDevice("bluetooth", nullptr) == 'blue');
    assert(paTransportTypeForDevice(nullptr, "internal") == 'bltn');
    assert(paTransportTypeForDevice("", "") == 0);
    return 0;
}
''')

    def test_identity_properties_are_dispatched_per_profile(self):
        impl = self.source(PA_IMPL)
        getter = function(impl, 'AudioHardwareImplPA::getIdentityProperty')
        for selector in ('kAudioDevicePropertyDeviceName', 'kAudioDevicePropertyDeviceNameCFString',
                         'kAudioDevicePropertyDeviceManufacturerCFString', 'kAudioDevicePropertyDeviceUID',
                         'kAudioDevicePropertyModelUID', 'kAudioDevicePropertyTransportType',
                         'kAudioDevicePropertyDataSource', 'kAudioDevicePropertyDataSources',
                         'kAudioDevicePropertyDataSourceNameForIDCFString'):
            self.assertIn('case ' + selector + ':', getter)
        # A built-in device lists its data source on its own direction's scope.
        self.assertIn('inAddress->mScope != deviceScope', getter)
        # UIDs never wait for PulseAudio; the name and transport may.
        self.assertIn('paCopyCFString(deviceIdentity(false).uid', getter)
        self.assertIn('paCopyCFString(deviceIdentity(true).name', getter)

        resolve = member(impl, 'AudioHardwareImplPA::deviceIdentity')
        self.assertIn('if (compat)\n\t\treturn input ? compatInput : compatOutput;', resolve)
        # Never wait for a PulseAudio reply on the queue that delivers it.
        self.assertIn('PADispatchMainLoop::onLoopQueue()', resolve)
        self.assertIn('dispatch_semaphore_wait(query->done', resolve)
        self.assertLess(resolve.index('if (compat)'), resolve.index('getPAContext'))

        get = function(impl, 'AudioHardwareImplPA::getPropertyData')
        self.assertLess(get.index('getIdentityProperty('), get.index('case kAudioDevicePropertyStreams:'))

        server = function(impl, 'paIdentityServerCB')
        self.assertIn('info->default_source_name', server)
        self.assertIn('info->default_sink_name', server)
        self.assertIn('PA_PROP_DEVICE_VENDOR_NAME', impl)

        loop = self.source(LOOP)
        self.assertIn('dispatch_queue_set_specific(m_queue,&g_loopQueueKey,&g_loopQueueKey,nullptr);', loop)

    def test_stream_terminal_type_and_runtime_strings(self):
        hardware = self.source(HARDWARE)
        self.assertIn('value=device->streamTerminalType();break;', hardware)
        impl = self.source(PA_IMPL)
        # A run-time description has no CFStringGetCStringPtr; the char[]
        # selectors copy from the std::string instead.
        getter = function(impl, 'AudioHardwareImplPA::getIdentityProperty')
        self.assertIn('paCopyCString(deviceIdentity(true).name', getter)
        self.assertIn('paCopyCString(deviceIdentity(true).manufacturer', getter)
        self.assertNotIn('CFStringGetCStringPtr', getter)
        terminal = function(impl, 'AudioHardwareImplPA::streamTerminalType')
        self.assertIn('deviceIdentity(false).terminalType', terminal)


if __name__ == '__main__':
    unittest.main()
