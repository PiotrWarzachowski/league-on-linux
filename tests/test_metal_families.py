"""MTLDevice supportsFamily:/supportsFeatureSet: answer as the presented Intel Mac with an AMD GPU.

The helpers live in MTLDeviceInfo.h (plain C++), so they are compiled and checked on the host
from the header as shipped in patches/metal.patch; the Objective-C methods are checked
structurally. Nothing here starts Darling or the client.
"""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_metal_device_info import header_from_patch  # noqa: E402
import test_runtime_compatibility as helpers  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]

# MTLGPUFamily values and the answer of an Intel MacBookPro16,1 (AMD GPU) on macOS 15.5,
# restricted to what Indium implements: Metal3 is YES on that Mac but not claimed.
FAMILIES = {
    **{1000 + n: False for n in range(1, 11)},  # Apple1..Apple10: Apple silicon only
    2001: True, 2002: True,                      # Mac1, Mac2
    3001: True, 3002: True, 3003: True,          # Common1..Common3
    4001: False, 4002: False,                    # MacCatalyst1/2: NO on macOS 15.5
    5001: False, 5002: False,                    # Metal3 (not implemented by Indium), Metal4
    0: False, 9999: False,
}
# MTLFeatureSet values: macOS GPUFamily1 v1-v4, ReadWriteTextureTier2, GPUFamily2 v1.
FEATURE_SETS = {
    **{n: False for n in range(0, 19)},          # iOS feature sets
    **{n: n <= 10005 for n in range(10000, 10010)},
    30000: False, 30001: False, 30002: False,    # tvOS feature sets
}

PROGRAM = r'''
#include <Metal/MTLDeviceInfo.h>
#include <cstdio>
int main() {
    struct { unsigned long value; bool expected; } families[] = { %(families)s };
    struct { unsigned long value; bool expected; } sets[] = { %(sets)s };
    int failures = 0;
    for (auto& f : families)
        if (MTLDeviceInfo::supportsFamily(f.value) != f.expected) { std::printf("family %%lu\n", f.value); ++failures; }
    for (auto& f : sets)
        if (MTLDeviceInfo::supportsFeatureSet(f.value) != f.expected) { std::printf("feature set %%lu\n", f.value); ++failures; }
    if (MTLDeviceInfo::claimsAllFamilies(nullptr) || MTLDeviceInfo::claimsAllFamilies("") ||
        MTLDeviceInfo::claimsAllFamilies("0") || MTLDeviceInfo::claimsAllFamilies("10") ||
        MTLDeviceInfo::claimsAllFamilies("yes") || !MTLDeviceInfo::claimsAllFamilies("1")) {
        std::printf("claimsAllFamilies\n");
        ++failures;
    }
    return failures != 0;
}
'''


def table(answers):
    return ', '.join('{%dul, %s}' % (value, 'true' if yes else 'false') for value, yes in answers.items())


class MetalFamilyTests(unittest.TestCase):
    def test_families_match_intel_amd_mac(self):
        compiler = shutil.which('c++')
        if not compiler:
            self.skipTest('no C++ compiler')
        with tempfile.TemporaryDirectory() as folder:
            include = Path(folder) / 'include/Metal'
            include.mkdir(parents=True)
            (include / 'MTLDeviceInfo.h').write_text(header_from_patch())
            source = Path(folder) / 'families.cpp'
            source.write_text(PROGRAM % {'families': table(FAMILIES), 'sets': table(FEATURE_SETS)})
            binary = Path(folder) / 'families'
            build = subprocess.run([compiler, '-std=c++17', '-Wall', '-Werror', '-I', str(include.parent),
                                    str(source), '-o', str(binary)], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            result = subprocess.run([str(binary)], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout)

    def test_game_renderer_gate_still_passes(self):
        # The game creates its Metal renderer when any of Common2, Apple4, Metal3 or Mac2 is YES.
        self.assertTrue(FAMILIES[3002] or FAMILIES[1004] or FAMILIES[5001] or FAMILIES[2002])
        self.assertTrue(FAMILIES[3002] and FAMILIES[2002])


@unittest.skipUnless(shutil.which('patch'), 'patch required')
class MetalFamilyMethodTests(unittest.TestCase):
    def patched(self, path):
        return helpers.CompatibilityChecks.patched(self, 'metal', path)

    def test_device_methods_use_the_family_tables(self):
        source = self.patched('src/Metal/MTLDevice.mm')
        self.assertNotIn('supportsFamily: (NSUInteger)family { return YES; }', source)
        self.assertNotIn('supportsFeatureSet: (NSUInteger)featureSet { return YES; }', source)
        family = source.split('- (BOOL)supportsFamily: (NSUInteger)family', 1)[1].split('\n}', 1)[0]
        self.assertIn('MTLDeviceInfo::supportsFamily(family)', family)
        self.assertIn('claimsAllGpuFamilies()', family)
        feature = source.split('- (BOOL)supportsFeatureSet: (NSUInteger)featureSet', 1)[1].split('\n}', 1)[0]
        self.assertIn('MTLDeviceInfo::supportsFeatureSet(featureSet)', feature)
        self.assertIn('claimsAllGpuFamilies()', feature)
        self.assertIn('getenv("DARLING_METAL_ALL_GPU_FAMILIES")', source)

    def test_unified_memory_and_location_workarounds_unchanged(self):
        source = self.patched('src/Metal/MTLDevice.mm')
        unified = source.split('- (BOOL)hasUnifiedMemory', 1)[1].split('\n}', 1)[0]
        self.assertIn('return reportHost ? _sharesSystemMemory : YES;', unified)
        self.assertIn('- (MTLDeviceLocation)location { return MTLDeviceLocationSlot; }', source)


if __name__ == '__main__':
    unittest.main()
