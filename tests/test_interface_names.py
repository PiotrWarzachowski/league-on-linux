"""The guest sees macOS interface names (lo0, en0, bridge100, utun0) instead of Linux's.

On macOS 15.5 `ifconfig -l` lists lo0, en0, en1, bridge0, utun0, ... and `route -n get
default` prints "interface: en0". The map lives in the xnu emulation's
helper/network/route.c ("interface names") and is applied by NET_RT_IFLIST/IFLIST2
(getifaddrs, if_nametoindex, if_indextoname), SIOCGIFCONF, the interface ioctls that
take a name and the routing socket's RTM_GET reply.

Compiles the patched map against netlink dumps built in the test and never starts
Darling or touches the host's interfaces.
"""
from pathlib import Path
import re
import shutil
import unittest

import test_runtime_compatibility as sources

EMU = 'darling/src/libsystem_kernel/emulation/'
ROUTE_C = EMU + 'src/xnu_syscall/bsd/helper/network/route.c'
ROUTE_H = EMU + 'include/xnu_syscall/bsd/helper/network/route.h'
SOCKET_C = EMU + 'src/xnu_syscall/bsd/helper/ioctl/socket.c'
SYSCTL_NET = EMU + 'src/xnu_syscall/bsd/helper/misc/sysctl_net.c'


def between(source, start, end):
    first = source.index(start)
    return source[first:source.index(end, first) + len(end)]


def header_body(header):
    """route.h without its include guard."""
    body = header.split('#define NETWORK_ROUTE_H', 1)[1]
    return body.rsplit('#endif', 1)[0]


# Builds RTM_NEWLINK messages the way the kernel does: struct nlmsghdr, struct
# ifinfomsg, then attributes (IFLA_IFNAME, IFLA_MTU, IFLA_LINKINFO{IFLA_INFO_KIND}
# with NLA_F_NESTED, IFLA_PARENT_DEV_NAME).
NETLINK = r'''
#include <assert.h>
#include <stddef.h>
#include <string.h>
static unsigned char nl[1 << 16];
static int nl_len;
static void put(const void* p, int n) { memcpy(nl + nl_len, p, n); nl_len += n; }
static void put16(unsigned short v) { put(&v, 2); }
static void put32(unsigned int v) { put(&v, 4); }
static void align(void) { while (nl_len & 3) nl[nl_len++] = 0; }
static void attr(unsigned short type, const void* p, int n) { put16(4 + n); put16(type); put(p, n); align(); }
static void reset(void) { nl_len = 0; }
static void link_msg(int index, unsigned short type, const char* name, const char* kind, int parent)
{
	int start = nl_len, info;
	unsigned int mtu = 1500;
	put32(0); put16(16 /* RTM_NEWLINK */); put16(2 /* NLM_F_MULTI */); put32(1); put32(0);
	nl[nl_len++] = 0; nl[nl_len++] = 0; put16(type); put32(index); put32(0x1043); put32(0);
	attr(4 /* IFLA_MTU */, &mtu, 4);
	attr(3 /* IFLA_IFNAME */, name, strlen(name) + 1);
	if (kind) {
		info = nl_len;
		put16(0); put16(18 /* IFLA_LINKINFO */ | 0x8000 /* NLA_F_NESTED */);
		attr(1 /* IFLA_INFO_KIND */, kind, strlen(kind));
		*(unsigned short*) (nl + info) = nl_len - info;
	}
	if (parent)
		attr(56 /* IFLA_PARENT_DEV_NAME */, "0000:00:14.3", 13);
	*(unsigned int*) (nl + start) = nl_len - start;
}
static void control_msg(unsigned short type)
{
	put32(20); put16(type); put16(2); put32(1); put32(0); put32(0);
}
static int same(const char* a, const char* b) { return a && b && strcmp(a, b) == 0; }
'''

# The host this was written on: lo, an Ethernet NIC with a lower index than the Wi-Fi
# NIC that carries the default route, libvirt and Docker bridges, Tailscale, plus one
# interface of every other class and a NIC that Linux really calls en0.
HOST_LINKS = r'''
static const char* bsd(const struct darling_ifmap* map, const char* linux_name)
{
	static char out[DARLING_IFNAMSIZ];
	darling_ifmap_name(map, linux_name, out);
	return out;
}
static const char* linux_of(const struct darling_ifmap* map, const char* name)
{
	static char out[DARLING_IFNAMSIZ];
	if (darling_ifmap_linux(map, name, out) != 0)
		return NULL;
	return out;
}
static void host_links(void)
{
	link_msg(5, 65534, "tailscale0", "tun", 0);
	link_msg(3, 1, "wlo1", NULL, 1);
	link_msg(1, 772, "lo", NULL, 0);
	link_msg(2, 1, "enp6s0", NULL, 1);
	link_msg(4, 1, "virbr0", "bridge", 0);
}
static void more_links(void)
{
	link_msg(13, 1, "docker0", "bridge", 0);
	link_msg(6, 1, "br-755e2f894276", "bridge", 0);
	link_msg(15, 1, "vethba27d16", "veth", 0);
	link_msg(16, 1, "virbr0-nic", "tun", 0);
	link_msg(17, 65534, "wg0", "wireguard", 0);
	link_msg(18, 776, "sit0", "sit", 0);
	link_msg(19, 768, "tunl0", "ipip", 0);
	link_msg(20, 512, "ppp0", NULL, 0);
	link_msg(21, 1, "bond0", "bond", 0);
	link_msg(22, 1, "bond0.100", "vlan", 0);
	link_msg(23, 1, "vboxnet0", NULL, 0);
	link_msg(24, 1, "en0", NULL, 1);
}
static void load(struct darling_ifmap* map, const char* default_ifname)
{
	int overflow = 0;
	memset(map, 0, sizeof(*map));
	reset(); host_links();
	assert(lolif_parse(map, nl, nl_len, &overflow) == 0);
	reset(); more_links(); control_msg(3 /* NLMSG_DONE */);
	assert(lolif_parse(map, nl, nl_len, &overflow) == 1);
	assert(overflow == 0);
	lolif_assign(map, default_ifname);
	map->complete = 1;
}
'''

MAP_MAIN = r'''
int main(void)
{
	struct darling_ifmap map;
	int i, overflow = 0;

	/* The default route uses wlo1: it is en0 although enp6s0 has the lower index. */
	load(&map, "wlo1");
	assert(map.count == 17);
	for (i = 1; i < map.count; i++)
		assert(map.entries[i - 1].index < map.entries[i].index);
	assert(same(bsd(&map, "lo"), "lo0"));
	assert(same(bsd(&map, "wlo1"), "en0"));
	assert(same(bsd(&map, "enp6s0"), "en1"));
	assert(same(bsd(&map, "en0"), "en2"));
	assert(same(bsd(&map, "virbr0"), "bridge100"));
	assert(same(bsd(&map, "br-755e2f894276"), "bridge101"));
	assert(same(bsd(&map, "docker0"), "bridge102"));
	assert(same(bsd(&map, "tailscale0"), "utun0"));
	assert(same(bsd(&map, "wg0"), "utun1"));
	assert(same(bsd(&map, "vethba27d16"), "vmenet0"));
	assert(same(bsd(&map, "virbr0-nic"), "vmenet1"));
	assert(same(bsd(&map, "vboxnet0"), "vmenet2"));
	assert(same(bsd(&map, "sit0"), "stf0"));
	assert(same(bsd(&map, "tunl0"), "gif0"));
	assert(same(bsd(&map, "ppp0"), "ppp0"));
	assert(same(bsd(&map, "bond0"), "bond0"));
	assert(same(bsd(&map, "bond0.100"), "vlan0"));
	/* SIOCGIFCONF names a labelled address "enp6s0:1"; on macOS it is en1's. */
	assert(same(bsd(&map, "enp6s0:1"), "en1"));
	/* An interface created after the dump keeps its name rather than taking another's. */
	assert(same(bsd(&map, "newif0"), "newif0"));

	/* Reversible: every macOS name reaches its Linux interface. */
	for (i = 0; i < map.count; i++)
		assert(same(linux_of(&map, map.entries[i].name), map.entries[i].linux_name));
	/* The host NIC Linux calls en0 is en2; "en0" is the default-route interface. */
	assert(same(linux_of(&map, "en0"), "wlo1"));
	assert(same(linux_of(&map, "en2"), "en0"));
	/* Linux names are never accepted, and unknown names fail. */
	assert(linux_of(&map, "wlo1") == NULL && linux_of(&map, "lo") == NULL);
	assert(linux_of(&map, "en9") == NULL && linux_of(&map, "") == NULL);
	assert(linux_of(&map, "0123456789abcdef") == NULL); /* IFNAMSIZ bytes, no NUL */

	/* A VPN carrying the default route stays utun; en0 is the first hardware NIC. */
	load(&map, "tailscale0");
	assert(same(bsd(&map, "enp6s0"), "en0") && same(bsd(&map, "wlo1"), "en1"));
	assert(same(bsd(&map, "en0"), "en2") && same(bsd(&map, "tailscale0"), "utun0"));
	/* No default route: the first hardware NIC. */
	load(&map, "");
	assert(same(bsd(&map, "enp6s0"), "en0") && same(bsd(&map, "wlo1"), "en1"));
	load(&map, NULL);
	assert(same(bsd(&map, "enp6s0"), "en0"));
	/* A bridge that carries the default route (a bridged NIC) is en0. */
	load(&map, "docker0");
	assert(same(bsd(&map, "docker0"), "en0") && same(bsd(&map, "enp6s0"), "en1"));
	assert(same(bsd(&map, "virbr0"), "bridge100") && same(bsd(&map, "br-755e2f894276"), "bridge101"));
	assert(same(bsd(&map, "wlo1"), "en2"));
	/* Loopback never becomes en0. */
	load(&map, "lo");
	assert(same(bsd(&map, "lo"), "lo0") && same(bsd(&map, "enp6s0"), "en0"));

	/* Before Linux 5.16 no link reports a parent: Ethernet without a link kind is hardware. */
	memset(&map, 0, sizeof(map));
	reset();
	link_msg(1, 772, "lo", NULL, 0);
	link_msg(2, 1, "eth0", NULL, 0);
	link_msg(3, 1, "veth0", "veth", 0);
	link_msg(4, 1, "eth1", NULL, 0);
	control_msg(3);
	assert(lolif_parse(&map, nl, nl_len, &overflow) == 1);
	lolif_assign(&map, "eth1");
	assert(same(bsd(&map, "eth1"), "en0") && same(bsd(&map, "eth0"), "en1"));
	assert(same(bsd(&map, "veth0"), "vmenet0"));

	/* Dump errors and malformed messages. */
	memset(&map, 0, sizeof(map));
	reset(); control_msg(2 /* NLMSG_ERROR */);
	assert(lolif_parse(&map, nl, nl_len, &overflow) == -1);
	reset(); link_msg(7, 1, "eth7", NULL, 1);
	assert(lolif_parse(&map, nl, nl_len - 4, &overflow) == -1);
	reset(); link_msg(0, 1, "eth0", NULL, 1); link_msg(8, 1, "eth8", NULL, 1); link_msg(8, 1, "dup8", NULL, 1);
	assert(lolif_parse(&map, nl, nl_len, &overflow) == 0);
	assert(map.count == 1 && same(map.entries[0].linux_name, "eth8"));
	/* An attribute longer than its message ends the attributes, not the parse. */
	reset(); link_msg(9, 1, "eth9", NULL, 0);
	*(unsigned short*) (nl + 32) = 400;
	assert(lolif_parse(&map, nl, nl_len, &overflow) == 0 && map.count == 1);

	/* More links than the map holds: the rest are reported, so the map is incomplete. */
	memset(&map, 0, sizeof(map));
	reset();
	for (i = 1; i <= DARLING_IFMAP_MAX + 3; i++) {
		char name[16];
		strcpy(name, "veth");
		name[4] = '0' + i / 100; name[5] = '0' + (i / 10) % 10; name[6] = '0' + i % 10; name[7] = 0;
		link_msg(i, 1, name, "veth", 0);
	}
	assert(lolif_parse(&map, nl, nl_len, &overflow) == 0);
	assert(overflow == 1 && map.count == DARLING_IFMAP_MAX);

	/* No map (the dump failed): names pass unchanged both ways. */
	memset(&map, 0, sizeof(map));
	assert(same(bsd(&map, "wlo1"), "wlo1") && same(linux_of(&map, "wlo1"), "wlo1"));
	/* An incomplete map passes unknown names, and still maps the known ones. */
	load(&map, "wlo1");
	map.complete = 0;
	assert(same(linux_of(&map, "en0"), "wlo1") && same(linux_of(&map, "veth999"), "veth999"));
	return 0;
}
'''

# `route -n get default`: the RTM_GET reply's RTA_IFP names en0, the interface the
# map gives the 0.0.0.0/0 route the reply answers.
ROUTE_MAIN = r'''
int main(void)
{
	struct lolrt_route r[3], shown;
	struct darling_ifmap map;
	char msg[512];
	int n = 0, best, def, len, at;
	struct lolrt_msghdr h;

	assert(lolrt_parse_line("enp6s0\t00000000\t0101000A\t0003\t0\t0\t700\t00000000\t0\t0\t0", &r[n++]));
	assert(lolrt_parse_line("wlo1\t00000000\t0102A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0", &r[n++]));
	assert(lolrt_parse_line("virbr0\t007AA8C0\t00000000\t0001\t0\t0\t0\t00FFFFFF\t0\t0\t0", &r[n++]));
	best = lolrt_select(r, n, 0, 1, 0);
	def = lolrt_select(r, n, 0, 1, 0);
	assert(best == 1 && def == 1);
	load(&map, r[def].name);
	shown = r[best];
	darling_ifmap_name(&map, r[best].name, shown.name);
	len = lolrt_build(msg, sizeof(msg), &shown, 3, 1500, LOLRT_RTM_GET, 1, 42, 7, LOLRT_RTF_DONE);
	memcpy(&h, msg, sizeof(h));
	assert(h.addrs & LOLRT_RTA_IFP);
	at = len - 20; /* RTA_IFP: a 20-byte sockaddr_dl naming a 3-letter interface */
	assert(msg[at + 1] == LOLRT_AF_LINK && msg[at + 5] == 3 && memcmp(msg + at + 8, "en0", 3) == 0);
	/* `netstat -rn` resolves the virbr0 route's index to bridge100 through getifaddrs. */
	assert(same(bsd(&map, r[2].name), "bridge100"));
	return 0;
}
'''

# The ioctl wrapper and the interface queries, with Darwin's struct ifreq and Linux's
# answers faked.
SOCKET_MAIN = r'''
#include <errno.h>
#define IFNAMSIZ 16
#define IOCTL_HANDLED 1
#define IOCTL_PASS 0
#define AF_UNSPEC 0
#define AF_INET 2
#define IFF_MULTICAST 0x8000
#define SIOCGIFFLAGS 0x101
#define SIOCGIFMTU 0x102
#define SIOCGIFADDR 0x103
#define SIOCGIFDSTADDR 0x104
#define SIOCGIFBRDADDR 0x105
#define SIOCGIFNETMASK 0x106
#define SIOCGIFMEDIA 0x107
#define SIOCSIFFLAGS 0x108
struct sockaddr { unsigned char sa_len, sa_family; char sa_data[14]; };
struct sockaddr_in { unsigned char b[16]; };
struct ifreq { char ifr_name[IFNAMSIZ]; union { struct sockaddr ifr_addr; short ifr_flags; int ifr_mtu; }; };
@LINUX@
static struct darling_ifmap host_map;
static int load_calls;
int darling_ifmap_load(struct darling_ifmap* map, const char* default_ifname)
{
	assert(default_ifname == NULL);
	load_calls++;
	*map = host_map;
	return 0;
}
static char seen[IFNAMSIZ];
static int linux_status;
static long __real_ioctl(int fd, int cmd, void* arg)
{
	struct linux_ifreq* lifr = arg;
	assert(fd == 9);
	memcpy(seen, lifr->lifr_name, IFNAMSIZ);
	if (linux_status)
		return linux_status;
	switch (cmd) {
	case LINUX_SIOCGIFFLAGS: lifr->lifr_flags = 0x1043; return 0;
	case LINUX_SIOCGIFMTU: lifr->lifr_mtu = 1500; return 0;
	case LINUX_SIOCGIFADDR:
		lifr->lifr_addr.sa_family = 2;
		memcpy(lifr->lifr_addr.sa_data, "\0\0\xc0\xa8\x01\x02\0\0\0\0\0\0\0\0", 14);
		return 0;
	}
	assert(!"unexpected Linux request");
	return -1;
}
static unsigned int inner_cmd;
static char inner_name[IFNAMSIZ];
static int interface_query(int fd, unsigned int cmd, struct ifreq* ifr, int* retval);
static int handle_socket_request(int fd, unsigned int cmd, void* arg, int* retval)
{
	inner_cmd = cmd;
	if (arg != NULL)
		memcpy(inner_name, arg, IFNAMSIZ);
	if (cmd == SIOCGIFMEDIA || cmd == SIOCSIFFLAGS) {
		*retval = 0;
		return IOCTL_HANDLED;
	}
	return interface_query(fd, cmd, arg, retval);
}
@FUNCTIONS@
int main(void)
{
	struct ifreq ifr;
	int ret = 99;

	load(&host_map, "wlo1");

	/* Flags of en0 come from wlo1, converted to Darwin's bits; the name is put back. */
	memset(&ifr, 0, sizeof(ifr)); strcpy(ifr.ifr_name, "en0");
	assert(handle_socket(9, SIOCGIFFLAGS, &ifr, &ret) == IOCTL_HANDLED && ret == 0);
	assert(same(seen, "wlo1") && same(inner_name, "wlo1") && same(ifr.ifr_name, "en0"));
	assert((unsigned short) ifr.ifr_flags == 0x8043);

	strcpy(ifr.ifr_name, "en1");
	assert(handle_socket(9, SIOCGIFMTU, &ifr, &ret) == IOCTL_HANDLED && ret == 0);
	assert(same(seen, "enp6s0") && ifr.ifr_mtu == 1500 && same(ifr.ifr_name, "en1"));

	strcpy(ifr.ifr_name, "lo0");
	assert(handle_socket(9, SIOCGIFADDR, &ifr, &ret) == IOCTL_HANDLED && ret == 0);
	assert(same(seen, "lo") && ifr.ifr_addr.sa_len == 16 && ifr.ifr_addr.sa_family == AF_INET);
	assert((unsigned char) ifr.ifr_addr.sa_data[2] == 0xc0 && ifr.ifr_addr.sa_data[5] == 2);

	/* Linux's error is the answer (an interface without an IPv4 address). */
	linux_status = -EADDRNOTAVAIL;
	strcpy(ifr.ifr_name, "utun0");
	assert(handle_socket(9, SIOCGIFADDR, &ifr, &ret) == IOCTL_HANDLED && ret == -EADDRNOTAVAIL);
	assert(same(seen, "tailscale0") && same(ifr.ifr_name, "utun0"));
	linux_status = 0;

	/* SIOCGIFMEDIA sees the Linux name (its Wi-Fi check reads it). */
	strcpy(ifr.ifr_name, "en0");
	assert(handle_socket(9, SIOCGIFMEDIA, &ifr, &ret) == IOCTL_HANDLED);
	assert(inner_cmd == SIOCGIFMEDIA && same(inner_name, "wlo1") && same(ifr.ifr_name, "en0"));

	/* A Linux name, or a name no interface has, is ENXIO and never reaches Linux. */
	memset(seen, 0, sizeof(seen)); inner_cmd = 0;
	strcpy(ifr.ifr_name, "wlo1");
	assert(handle_socket(9, SIOCGIFFLAGS, &ifr, &ret) == IOCTL_HANDLED && ret == -ENXIO);
	assert(seen[0] == 0 && inner_cmd == 0 && same(ifr.ifr_name, "wlo1"));
	strcpy(ifr.ifr_name, "en7");
	assert(handle_socket(9, SIOCGIFMTU, &ifr, &ret) == IOCTL_HANDLED && ret == -ENXIO);

	/* Other requests are not touched and build no map. */
	load_calls = 0;
	strcpy(ifr.ifr_name, "anything");
	assert(handle_socket(9, SIOCSIFFLAGS, &ifr, &ret) == IOCTL_HANDLED);
	assert(load_calls == 0 && same(inner_name, "anything"));
	assert(handle_socket(9, SIOCGIFFLAGS, NULL, &ret) == IOCTL_HANDLED && ret == -EFAULT);
	assert(load_calls == 0);
	return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'C compiler required')
class InterfaceNameTests(unittest.TestCase):
    patched = sources.CompatibilityChecks.patched
    run_c = sources.CompatibilityChecks.run_c

    def setUp(self):
        self.route = self.patched('xnu', ROUTE_C)
        self.header = header_body(self.patched('xnu', ROUTE_H))
        self.names = between(self.route, '// BEGIN interface names', '// END interface names')

    def test_names_follow_macos_rules_and_reverse(self):
        self.run_c(NETLINK + self.header + self.names + HOST_LINKS + MAP_MAIN)

    def test_route_reply_names_the_default_interface_en0(self):
        messages = between(self.route, '// BEGIN route messages', '// END route messages')
        self.run_c(NETLINK + self.header + messages + self.names + HOST_LINKS + ROUTE_MAIN)

    def test_ioctls_translate_names_both_ways(self):
        source = self.patched('xnu', SOCKET_C)
        linux = '\n'.join(re.findall(r'^#define LINUX_\w+ .*$', source, re.M))
        linux += '\n' + re.search(r'^struct linux_sockaddr \{.*?^\};', source, re.M | re.S).group(0)
        linux += '\n' + re.search(r'^struct linux_ifreq \{.*?^\};', source, re.M | re.S).group(0)
        functions = ''.join(sources.function(source, name)
                            for name in ('names_interface', 'handle_socket', 'interface_query'))
        functions = functions.replace('int handle_socket(', 'static int handle_socket(', 1)
        harness = SOCKET_MAIN.replace('@LINUX@', linux).replace('@FUNCTIONS@', functions)
        self.run_c(NETLINK + self.header + self.names + HOST_LINKS + harness)

    def test_linux_request_numbers(self):
        source = self.patched('xnu', SOCKET_C)
        numbers = dict(re.findall(r'^#define LINUX_(SIOCGIF\w+) (0x[0-9a-f]+)$', source, re.M))
        # <linux/sockios.h>
        self.assertEqual({name: int(value, 16) for name, value in numbers.items()}, {
            'SIOCGIFCONF': 0x8912, 'SIOCGIFFLAGS': 0x8913, 'SIOCGIFADDR': 0x8915,
            'SIOCGIFDSTADDR': 0x8917, 'SIOCGIFBRDADDR': 0x8919, 'SIOCGIFNETMASK': 0x891b,
            'SIOCGIFMTU': 0x8921, 'SIOCGIFHWADDR': 0x8927})

    def test_every_boundary_uses_the_map(self):
        socket_c = self.patched('xnu', SOCKET_C)
        conf = between(socket_c, 'case SIOCGIFCONF:', 'ifc->ifc_len = written;')
        self.assertIn('darling_ifmap_load(&map, NULL);', conf)
        self.assertIn('darling_ifmap_name(&map, curr->lifr_name, bsd_name);', conf)
        self.assertEqual(conf.count('memcpy(ifr->ifr_name, bsd_name, name_len);'), 2)
        self.assertIn('memcpy(dl->sdl_data, bsd_name, name_len);', conf)
        self.assertNotIn('memcpy(ifr->ifr_name, curr->lifr_name', conf)
        # The hardware address is still asked of the Linux interface.
        self.assertIn('memcpy(hw.lifr_name, curr->lifr_name, LINUX_IFNAMSIZ);', conf)
        # SIOCGIFFLAGS is answered; setting flags is still unsupported.
        request = sources.function(socket_c, 'handle_socket_request')
        self.assertNotIn('case SIOCGIFFLAGS:\n\t\tcase SIOCSIFFLAGS:', request)
        self.assertIn('return interface_query(fd, cmd, (struct ifreq*) arg, retval);', request)

        sysctl = self.patched('xnu', SYSCTL_NET)
        iflist = sources.function(sysctl, 'do_iflist')
        self.assertIn('darling_ifmap_load(&map, NULL);', iflist)
        self.assertIn('darling_ifmap_name(&map, curr->lifr_name, bsd_name);', iflist)
        self.assertIn('memcpy(dl->sdl_data, bsd_name, name_len);', iflist)
        self.assertNotIn('memcpy(dl->sdl_data, curr->lifr_name', iflist)
        self.assertIn('ifm->ifm_type = v2 ? RTM_IFINFO2 : RTM_IFINFO;', iflist)
        self.assertIn('ifm2->ifm_data.ifi_type = dl->sdl_type;', iflist)
        route = between(sysctl, 'static sysctl_handler(handle_route) {', '\nout:')
        self.assertIn('case _NET_RT_IFLIST:\n\t\t\tstatus = do_iflist(old, oldlen, 0);', route)
        self.assertIn('case _NET_RT_IFLIST2:\n\t\t\tstatus = do_iflist(old, oldlen, 1);', route)
        self.assertIn('_NET_RT_IFLIST2 = 6,', sysctl)
        # getifaddrs listed only the first five IPv4 addresses.
        self.assertIn('#define IFC_MAX_INTERFACES 64', sysctl)

        # The routing socket's reply and en0 come from the same default route.
        write = sources.function(self.route, 'darling_route_socket_write')
        self.assertIn('def = lolrt_select(routes, count, 0, 1, 0);', write)
        self.assertIn("darling_ifmap_load(&map, def >= 0 ? routes[def].name : \"\");", write)
        self.assertIn('darling_ifmap_name(&map, routes[best].name, shown.name);', write)
        self.assertIn('reply_len = lolrt_build(reply, sizeof(reply), &shown,', write)
        default = sources.function(self.route, 'darling_route_default_ifname')
        self.assertIn('int best = lolrt_select(routes, count, 0, 1, 0);', default)
        load = sources.function(self.route, 'darling_ifmap_load')
        self.assertIn('darling_route_default_ifname(def);', load)
        self.assertIn('LINUX_SYSCALL(__NR_socket, LINUX_AF_NETLINK, LINUX_SOCK_RAW | LINUX_SOCK_CLOEXEC, '
                      'LINUX_NETLINK_ROUTE);', load)
        self.assertIn('req.ext_mask = LOLIF_RTEXT_FILTER_SKIP_STATS;', load)
        self.assertIn('close_internal(fd);', load)
        # A failed dump leaves an empty map, which passes names unchanged.
        self.assertIn('map->count = 0;\n\t\treturn ret < 0 ? errno_linux_to_bsd(ret) : -EIO;', load)

    def test_iokitd_primary_interface_is_en0(self):
        iokitd = (Path(__file__).resolve().parents[1] / 'patches/iokitd.patch').read_text()
        self.assertIn('+\t\t@"BSD Name": @"en0",', iokitd)
        self.assertIn('+\t\t@"IOPrimaryInterface": @YES,', iokitd)


if __name__ == '__main__':
    unittest.main()
