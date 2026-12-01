"""The guest interface list (NET_RT_IFLIST) must give each link entry its BSD type.

Consumers that look for a hardware address pick the Ethernet link entry by sdl_type;
a zero type makes every interface look like none of them. The list is built from an
rtnetlink link dump in helper/network/route.c ("interface list"): the Linux hardware
type and link kind decide sdl_type and ifi_type, as macOS 15.5 shows them (en* and
bridge* are IFT_ETHER with a 6-byte address, a bridge's ifi_type IFT_BRIDGE, lo0
IFT_LOOP, utun IFT_OTHER, gif IFT_GIF, stf IFT_STF). test_interface_names compiles
it against built dumps.
"""
import unittest
from pathlib import Path

PATCH = Path(__file__).resolve().parent.parent / 'patches/xnu.patch'
FILE = 'darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/helper/network/route.c'


def added_lines():
    text = PATCH.read_text()
    start = text.index('diff --git a/' + FILE + ' ')
    end = text.find('\ndiff --git ', start)
    return [line[1:].strip() for line in text[start:end].splitlines() if line.startswith('+') and not line.startswith('+++')]


class InterfaceListLinkType(unittest.TestCase):
    def setUp(self):
        self.lines = added_lines()

    def test_ethernet_gets_type_and_address(self):
        self.assertIn('#define LOLIF_IFT_ETHER 0x6', self.lines)
        self.assertIn('*sdl_type = *ifi_type = LOLIF_IFT_ETHER;', self.lines)
        # The hardware address comes from IFLA_ADDRESS of an Ethernet link.
        self.assertIn('else if (atype == LOLIF_IFLA_ADDRESS && alen == 4 + (int) sizeof(e.addr) '
                      '&& e.type == LOLIF_ARPHRD_ETHER)', self.lines)
        self.assertIn('alen = (sdl_type == LOLIF_IFT_ETHER) ? e->alen : 0;', self.lines)

    def test_other_links_have_no_address(self):
        self.assertIn('#define LOLIF_IFT_LOOP 0x18', self.lines)
        self.assertIn('*sdl_type = *ifi_type = LOLIF_IFT_LOOP;', self.lines)
        self.assertIn('*sdl_type = *ifi_type = LOLIF_IFT_OTHER;', self.lines)
        self.assertIn('*ifi_type = LOLIF_IFT_BRIDGE;', self.lines)

    def test_interface_data_matches_link_entry(self):
        # if_data (lolif_data64, shared with net.link.generic's ifmibdata) takes the
        # same type and address length as the link entry.
        self.assertIn('d->type = ifi_type;', self.lines)
        self.assertIn('d->addrlen = (sdl_type == LOLIF_IFT_ETHER) ? e->alen : 0;', self.lines)
        self.assertIn('lolif_data64(&d, e, s);', self.lines)
        self.assertIn('out[head + 4] = sdl_type;', self.lines)
        self.assertIn('out[head + 6] = alen;', self.lines)


if __name__ == '__main__':
    unittest.main()
