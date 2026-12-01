"""The commpage presents the same CPU as cpuid, machdep.cpu.* and hw.optional.*.

XNU fills _COMM_PAGE_CPUFAMILY and _COMM_PAGE_CACHE_LINESIZE for every x86
process; the loader left both at 0. Under profile=compat they are the
i7-9750H's, and the capability word (_get_cpu_capabilities()) is decoded from
the identity table's own leaf 1 and leaf 7 words, so it has neither HLE nor RTM
when the host has TSX, just as the cpuid trap and hw.optional.hle/rtm report.
"""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
IDENTITY = 'darling/src/libsystem_kernel/emulation/src/common/cpu_identity.c'


def section(patch, path):
    text = (ROOT / 'patches' / patch).read_text()
    return text.split(f'diff --git a/{path} b/{path}\n', 1)[1].split('\ndiff --git ', 1)[0]


def patched_lines(path, patch='darling.patch'):
    """Added and context lines of one file's section."""
    return '\n'.join(line[1:] for line in section(patch, path).splitlines()
                     if line.startswith(('+', ' ')) and not line.startswith('+++'))


def header_constant(header, name):
    return int(re.search(rf'#define {name} UINT32_C\((0x[0-9a-f]+)\)', header).group(1), 16)


def identity_field(identity, name):
    return int(re.search(rf'\.{name} = (0x[0-9a-f]+)u,', identity).group(1), 16)


class CommpageCpuIdentityTests(unittest.TestCase):
    def test_compat_words_are_the_identity_table(self):
        header = patched_lines('src/startup/mldr/commpage-cpu-caps.h')
        identity = patched_lines(IDENTITY, 'xnu.patch')
        for constant, field in (('COMMPAGE_COMPAT_SIGNATURE', 'signature'),
                                ('COMMPAGE_COMPAT_LEAF1_ECX', 'leaf1_ecx'),
                                ('COMMPAGE_COMPAT_LEAF1_EDX', 'leaf1_edx'),
                                ('COMMPAGE_COMPAT_LEAF7_EBX', 'leaf7_ebx')):
            self.assertEqual(header_constant(header, constant), identity_field(identity, field),
                             constant)
        # A real i7-9750H has no TSX: neither HLE (bit 4) nor RTM (bit 11).
        self.assertEqual(header_constant(header, 'COMMPAGE_COMPAT_LEAF7_EBX') & ((1 << 4) | (1 << 11)), 0)

    def test_compat_capabilities_mask_host_words_with_the_identity(self):
        commpage = patched_lines('src/startup/mldr/commpage.c')
        get_caps = commpage[commpage.index('uint64_t get_cpu_caps(void)\n{'):]
        get_caps = get_caps[:get_caps.index('\n}\n')]
        self.assertIn('ecx1 &= COMMPAGE_COMPAT_LEAF1_ECX;', get_caps)
        self.assertIn('edx1 &= COMMPAGE_COMPAT_LEAF1_EDX;', get_caps)
        self.assertIn('ebx7 &= COMMPAGE_COMPAT_LEAF7_EBX;', get_caps)
        self.assertNotIn('0x000c4b3c', commpage)

    def test_loader_writes_both_fields_after_the_profile_choice(self):
        commpage = patched_lines('src/startup/mldr/commpage.c')
        start = commpage.index('unsigned int signature = 0, ebx1 = 0, c, d;')
        block = commpage[start:commpage.index('*(uint32_t*)CGET(_COMM_PAGE_CPUFAMILY)', start) + 80]
        self.assertIn('__cpuid_count(1, 0, signature, ebx1, c, d);', block)
        self.assertIn('if (compat_profile)\n\t\t{\n\t\t\tsignature = COMMPAGE_COMPAT_SIGNATURE;\n'
                      '\t\t\tebx1 = 8u << 8;', block)
        self.assertIn('linesize = commpage_cache_linesize(ebx1);', block)
        self.assertIn('my_caps |= commpage_cache_linesize_cap(linesize);', block)
        self.assertIn('*(uint16_t*)CGET(_COMM_PAGE_CACHE_LINESIZE) = linesize;', block)
        self.assertIn('*(uint32_t*)CGET(_COMM_PAGE_CPUFAMILY) = commpage_cpufamily(signature);', block)
        # compat_profile is chosen before, the capability word stored after
        self.assertLess(commpage.index('const bool compat_profile'), start)
        self.assertLess(commpage.index('my_caps |= commpage_cache_linesize_cap(linesize);'),
                        commpage.index('*cpu_caps64 = my_caps;'))

    @unittest.skipUnless(shutil.which('cc'), 'C compiler required')
    def test_decoding_agrees_with_the_compat_identity(self):
        header = patched_lines('src/startup/mldr/commpage-cpu-caps.h')
        body = header[header.index('#include <stdint.h>'):header.rindex('#endif')]
        harness = f"""
#include <assert.h>
#include <stdint.h>
/* osfmk/i386/cpu_capabilities.h */
#define kHasMMX 0x00000001
#define kHasSSE 0x00000002
#define kHasSSE2 0x00000004
#define kHasSSE3 0x00000008
#define kCache32 0x00000010
#define kCache64 0x00000020
#define kCache128 0x00000040
#define kHasSupplementalSSE3 0x00000100
#define k64Bit 0x00000200
#define kHasSSE4_1 0x00000400
#define kHasSSE4_2 0x00000800
#define kHasAES 0x00001000
#define kHasAVX1_0 0x01000000
#define kHasRDRAND 0x02000000
#define kHasF16C 0x04000000
#define kHasENFSTRG 0x08000000
#define kHasFMA 0x10000000
#define kHasAVX2_0 0x20000000
#define kHasBMI1 0x40000000
#define kHasBMI2 0x80000000
#define kHasRTM 0x0000000100000000ULL
#define kHasHLE 0x0000000200000000ULL
#define kHasRDSEED 0x0000000800000000ULL
#define kHasADX 0x0000000400000000ULL
#define kHasMPX 0x0000001000000000ULL
#define kHasSGX 0x0000002000000000ULL
{body}
int main(void)
{{
    /* A TSX host with every feature bit: the compat words keep neither HLE
     * nor RTM, nor anything else the i7-9750H lacks. */
    uint64_t compat = commpage_decode_cpu_caps(0xffffffffu & COMMPAGE_COMPAT_LEAF1_ECX,
        0xffffffffu & COMMPAGE_COMPAT_LEAF1_EDX, 0xffffffffu & COMMPAGE_COMPAT_LEAF7_EBX, 6, 1);
    assert(!(compat & kHasHLE) && !(compat & kHasRTM));
    const uint64_t expected = k64Bit | kHasMMX | kHasSSE | kHasSSE2 | kHasSSE3
        | kHasSupplementalSSE3 | kHasSSE4_1 | kHasSSE4_2 | kHasAES | kHasRDRAND
        | kHasAVX1_0 | kHasFMA | kHasF16C | kHasAVX2_0 | kHasENFSTRG | kHasBMI1
        | kHasBMI2 | kHasRDSEED | kHasADX | kHasMPX | kHasSGX;
    assert(compat == expected);
    /* The host still gates every instruction set: no AVX2 or BMI2 on a host
     * without them. */
    uint64_t older = commpage_decode_cpu_caps(COMMPAGE_COMPAT_LEAF1_ECX,
        COMMPAGE_COMPAT_LEAF1_EDX, (1u << 3) & COMMPAGE_COMPAT_LEAF7_EBX, 6, 1);
    assert(!(older & kHasAVX2_0) && !(older & kHasBMI2) && (older & kHasBMI1));

    assert(commpage_cpufamily(COMMPAGE_COMPAT_SIGNATURE) == 0x0f817246); /* i7-9750H */
    assert(commpage_cpufamily(0x000806ea) == 0x0f817246); /* Kaby Lake-R */
    assert(commpage_cpufamily(0x000506e3) == 0x37fc219f); /* Skylake */
    assert(commpage_cpufamily(0x000306c3) == 0x10b282dc); /* Haswell */
    assert(commpage_cpufamily(0x000706e5) == 0x38435547); /* Ice Lake */
    assert(commpage_cpufamily(0x00a20f12) == 0);          /* Zen 3 */
    assert(commpage_cpufamily(0x000b0671) == 0);          /* Raptor Lake: not in XNU */
    assert(commpage_cpufamily(0) == 0);
    assert(commpage_cache_linesize(8u << 8) == 64);
    assert(commpage_cache_linesize(0x050c0800) == 64);
    assert(commpage_cache_linesize(0) == 64);
    assert(commpage_cache_linesize(4u << 8) == 32 && commpage_cache_linesize(16u << 8) == 128);
    assert(commpage_cache_linesize(3u << 8) == 64); /* not a size the capability word names */
    assert(commpage_cache_linesize_cap(64) == kCache64);
    assert(commpage_cache_linesize_cap(32) == kCache32);
    assert(commpage_cache_linesize_cap(128) == kCache128);
    return 0;
}}
"""
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'commpage.c'
            binary = Path(folder) / 'commpage'
            source.write_text(harness)
            subprocess.run(['cc', '-Wall', '-Wextra', '-Werror', str(source), '-o', str(binary)],
                           check=True)
            subprocess.run([str(binary)], check=True)

    def test_hw_optional_tsx_keys_read_the_compat_leaf_7(self):
        # hw.optional.hle / rtm go through darling_sysctl_cpuid(7), the cpuid
        # trap's transform, so they report 0 under compat like the commpage.
        hw = patched_lines('darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/helper/misc/sysctl_hw.c',
                           'xnu.patch')
        self.assertIn('optional_handler(rtm, 7, 1, 11)', hw)
        self.assertIn('optional_handler(hle, 7, 1, 4)', hw)
        self.assertIn('if (leaf == 7)\n\t\t\tdarling_sysctl_cpuid(7, 0, regs);', hw)


if __name__ == '__main__':
    unittest.main()
