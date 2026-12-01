"""The net.link.generic sysctls (ifmib(4)) that macOS's ifconfig -v, netstat -i and
netstat -w read, and the interface counters in NET_RT_IFLIST/IFLIST2.

Darling had no net.link tree: `ifconfig -v en0` began "ifconfig: sysctl
IFDATA_SUPPLEMENTAL: No such file or directory" and netstat -i stopped at its first
interface. The xnu emulation now answers net.link.generic.system.ifcount and
net.link.generic.ifdata/ifalldata.<index>.<IFDATA_GENERAL|LINKSPECIFIC|SUPPLEMENTAL>
as XNU's bsd/net/if_mib.c does, from one rtnetlink link dump with statistics
(helper/network/route.c, "interface MIB"), under the macOS names and Linux ifindexes
getifaddrs uses. struct ifmibdata is 180 bytes (if_data64 at 52, pragma pack(4)) on
x86_64 and i386 alike; struct ifmibdata_supplemental is 712 bytes on macOS 15.5 and
700 in the xnu headers the guest's netstat is built with.

Measured on the reference Mac (macOS 15.5): a record that does not fit is not copied
(ENOMEM, the length of the records before it), IFDATA_SUPPLEMENTAL gives a short
buffer its first bytes, ifmd_flags is if_flags sign-extended (0xffff8863), the send
queue holds 256 packets on lo0, none on gif0 and stf0 and 128 elsewhere,
IFDATA_LINKSPECIFIC is empty and IFDATA_ADDRS ENOENT, a write EPERM, five name
components after ifdata EINVAL and one after ifcount EISDIR.

Compiles the patched code against netlink dumps built in the test; never starts
Darling or touches the host's interfaces.
"""
import re
import shutil
import unittest

import test_runtime_compatibility as sources
from test_interface_names import EMU, NETLINK, ROUTE_C, ROUTE_H, SYSCTL_NET, between, header_body

SYSCTL_UNSPEC = EMU + 'src/xnu_syscall/bsd/helper/misc/sysctl_unspec.c'

# Links with statistics: the IFLA_STATS64 a kernel sends (struct rtnl_link_stats64, 24
# counters on Linux 4.6+, more on newer kernels; short on older ones), IFLA_TXQLEN and
# IFLA_PROMISCUITY. Index 4 is a hole (an interface deleted since boot).
STATS_LINKS = r'''
static void stats_link(int index, unsigned short type, const char* name, const char* kind, int parent,
	unsigned long long base, int counters, unsigned int txqlen, unsigned int promisc)
{
	unsigned long long st[26];
	int i, start;
	for (i = 0; i < 26; i++)
		st[i] = base + i; /* rx_packets = base, tx_packets = base + 1, ... */
	start = nl_len;
	link_msg(index, type, name, kind, parent);
	attr(13 /* IFLA_TXQLEN */, &txqlen, 4);
	attr(30 /* IFLA_PROMISCUITY */, &promisc, 4);
	attr(23 /* IFLA_STATS64 */, st, counters * 8);
	*(unsigned int*) (nl + start) = nl_len - start;
}
static void stats_links(void)
{
	/* out of index order, so entries and their statistics move together */
	stats_link(5, 65534, "tailscale0", "tun", 0, 500, 24, 500, 0);
	stats_link(3, 1, "wlo1", NULL, 1, 0x100000000ull + 300, 26, 1000, 2);
	stats_link(1, 772, "lo", NULL, 0, 100, 24, 1000, 0);
	/* a kernel older than 4.6: no rx_nohandler */
	stats_link(2, 1, "enp6s0", NULL, 1, 200, 23, 1000, 0);
	control_msg(3 /* NLMSG_DONE */);
}
'''

# The layouts of bsd/net/if_mib.h and if_var.h (pragma pack(4)), written out here
# rather than taken from route.c.
LAYOUTS = r'''
#pragma pack(push, 4)
struct t_if_data64 {
	unsigned char type, typelen, physical, addrlen, hdrlen, recvquota, xmitquota, unused1;
	uint32_t mtu, metric;
	uint64_t baudrate, ipackets, ierrors, opackets, oerrors, collisions, ibytes, obytes;
	uint64_t imcasts, omcasts, iqdrops, noproto;
	uint32_t recvtiming, xmittiming;
	int32_t lastchange[2];
};
struct t_if_data {
	unsigned char type, typelen, physical, addrlen, hdrlen, recvquota, xmitquota, unused1;
	uint32_t mtu, metric, baudrate, ipackets, ierrors, opackets, oerrors, collisions, ibytes, obytes;
	uint32_t imcasts, omcasts, iqdrops, noproto, recvtiming, xmittiming;
	int32_t lastchange[2];
	uint32_t unused2, hwassist, reserved1, reserved2;
};
struct t_ifmibdata {
	char name[16];
	uint32_t pcount, flags, snd_len, snd_maxlen, snd_drops, filler[4];
	struct t_if_data64 data;
};
struct t_if_msghdr2 {
	uint16_t msglen; uint8_t version, type; int32_t addrs, flags; uint16_t index;
	int32_t snd_len, snd_maxlen, snd_drops, timer;
	struct t_if_data64 data;
};
struct t_if_msghdr {
	uint16_t msglen; uint8_t version, type; int32_t addrs, flags; uint16_t index;
	struct t_if_data data;
};
#pragma pack(pop)
_Static_assert(sizeof(struct t_ifmibdata) == 180 && offsetof(struct t_ifmibdata, data) == 52, "ifmibdata");
_Static_assert(sizeof(struct t_if_msghdr2) == 160 && offsetof(struct t_if_msghdr2, data) == 32, "if_msghdr2");
_Static_assert(sizeof(struct t_if_msghdr) == 112 && offsetof(struct t_if_msghdr, data) == 16, "if_msghdr");
'''

MIB_MAIN = r'''
static struct darling_ifmap map;
static struct darling_ifstats stats[DARLING_IFMAP_MAX];
static unsigned char out[8192];

static long mib(int table, int index, int which, void* old, unsigned long* len)
{
	return lolif_mib(&map, table, index, which, old, len);
}
static void load_stats(void)
{
	int overflow = 0;
	memset(&map, 0, sizeof(map));
	memset(stats, 0, sizeof(stats));
	map.stats = stats;
	reset(); stats_links();
	assert(lolif_parse(&map, NULL, nl, nl_len, &overflow) == 1 && overflow == 0);
	lolif_assign(&map, "wlo1");
	map.complete = 1;
}
static int zero(const unsigned char* p, int n)
{
	while (n-- > 0)
		if (*p++)
			return 0;
	return 1;
}

int main(void)
{
	struct t_ifmibdata md;
	unsigned long len;
	int i, count;

	load_stats();
	assert(map.count == 4);
	for (i = 0; i < 4; i++)
		assert(map.entries[i].index == (i < 3 ? i + 1 : 5));
	/* statistics stayed with their interface while entries were sorted */
	assert(stats[0].rx_packets == 100 && stats[0].rx_nohandler == 123);
	assert(stats[1].rx_packets == 200 && stats[1].rx_nohandler == 0); /* 23 counters */
	assert(stats[2].rx_packets == 0x100000000ull + 300 && stats[2].promiscuity == 2);
	assert(stats[2].rx_nohandler == 0x100000000ull + 323);
	assert(stats[3].rx_packets == 500 && stats[3].promiscuity == 0);
	assert(same(map.entries[2].name, "en0") && same(map.entries[0].name, "lo0"));

	/* net.link.generic.system.ifcount: if_index, the highest index */
	len = 0;
	assert(mib(DARLING_IFMIB_SYSTEM, 0, 1, NULL, &len) == 0 && len == sizeof(int));
	len = 8; memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_SYSTEM, 0, 1, out, &len) == 0 && len == 4);
	memcpy(&count, out, 4);
	assert(count == 5 && out[4] == 0xa5);
	len = 2; memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_SYSTEM, 0, 1, out, &len) == -ENOMEM && len == 0 && out[0] == 0xa5);
	len = 4;
	assert(mib(DARLING_IFMIB_SYSTEM, 0, 2, out, &len) == -ENOENT);

	/* IFDATA_GENERAL of en0 (wlo1, ifindex 3) */
	len = 0;
	assert(mib(DARLING_IFMIB_IFDATA, 3, 1, NULL, &len) == 0 && len == 180);
	len = sizeof(out); memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_IFDATA, 3, 1, out, &len) == 0 && len == 180 && out[180] == 0xa5);
	memcpy(&md, out, sizeof(md));
	assert(same(md.name, "en0") && md.pcount == 2 && md.flags == 0xffff8863u);
	assert(md.snd_len == 0 && md.snd_maxlen == 128 && md.snd_drops == 300 + 7);
	assert(zero((const unsigned char*) md.filler, sizeof(md.filler)));
	assert(md.data.type == 6 && md.data.addrlen == 6 && md.data.hdrlen == 14 && md.data.mtu == 1500);
	assert(md.data.physical == 0 && md.data.metric == 0 && md.data.baudrate == 0);
	{
		unsigned long long b = 0x100000000ull + 300;
		assert(md.data.ipackets == b + 0 && md.data.opackets == b + 1);
		assert(md.data.ibytes == b + 2 && md.data.obytes == b + 3);
		assert(md.data.ierrors == b + 4 && md.data.oerrors == b + 5);
		assert(md.data.iqdrops == b + 6 && md.data.imcasts == b + 8 && md.data.collisions == b + 9);
		assert(md.data.noproto == b + 23 && md.data.omcasts == 0);
	}
	assert(md.data.recvtiming == 0 && md.data.lastchange[0] == 0);

	/* lo0 and utun0 */
	len = 180;
	assert(mib(DARLING_IFMIB_IFDATA, 1, 1, out, &len) == 0);
	memcpy(&md, out, sizeof(md));
	assert(same(md.name, "lo0") && md.flags == 0xffff8049u && md.data.type == 0x18 && md.data.hdrlen == 4);
	assert(md.snd_maxlen == 256);
	assert(md.data.mtu == 65536 && md.data.ipackets == 100 && md.data.addrlen == 0);
	len = 180;
	assert(mib(DARLING_IFMIB_IFDATA, 5, 1, out, &len) == 0);
	memcpy(&md, out, sizeof(md));
	assert(same(md.name, "utun0") && md.flags == 0xffff8051u && md.data.type == 1 && md.snd_maxlen == 128);

	/* A record that does not fit is not copied: ENOMEM and length 0 */
	len = 100; memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_IFDATA, 3, 1, out, &len) == -ENOMEM && len == 0 && out[0] == 0xa5);

	/* No interface at an index: ENOENT; other tags: ENOENT */
	len = 180;
	assert(mib(DARLING_IFMIB_IFDATA, 4, 1, out, &len) == -ENOENT);
	assert(mib(DARLING_IFMIB_IFDATA, 0, 1, out, &len) == -ENOENT);
	assert(mib(DARLING_IFMIB_IFDATA, 6, 1, out, &len) == -ENOENT);
	assert(mib(DARLING_IFMIB_IFDATA, -1, 1, out, &len) == -ENOENT);
	assert(mib(DARLING_IFMIB_IFDATA, 3, 3 /* IFDATA_ADDRS */, out, &len) == -ENOENT);
	assert(mib(DARLING_IFMIB_IFDATA, 3, 4 /* IFDATA_MULTIADDRS */, out, &len) == -ENOENT);
	assert(mib(DARLING_IFMIB_IFDATA, 3, 0, out, &len) == -ENOENT && len == 180);

	/* IFDATA_LINKSPECIFIC: no link MIB, nothing written */
	len = 64; memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_IFDATA, 3, 2, out, &len) == 0 && len == 0 && out[0] == 0xa5);
	len = 64;
	assert(mib(DARLING_IFMIB_IFDATA, 3, 2, NULL, &len) == 0 && len == 0);

	/* IFDATA_SUPPLEMENTAL: macOS 15.5's 712 bytes of zeros; a short buffer (the 700
	 * bytes of the guest's headers) gets its first bytes */
	len = 0;
	assert(mib(DARLING_IFMIB_IFDATA, 3, 5, NULL, &len) == 0 && len == 712);
	len = sizeof(out); memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_IFDATA, 3, 5, out, &len) == 0 && len == 712);
	assert(zero(out, 712) && out[712] == 0xa5);
	len = 700; memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_IFDATA, 3, 5, out, &len) == 0 && len == 700);
	assert(zero(out, 700) && out[700] == 0xa5);
	len = 100; memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_IFDATA, 3, 5, out, &len) == 0 && len == 100);
	assert(zero(out, 100) && out[100] == 0xa5);

	/* IFMIB_IFALLDATA: one record per index up to ifcount, a hole's empty */
	len = 0;
	assert(mib(DARLING_IFMIB_IFALLDATA, 0, 1, NULL, &len) == 0 && len == 5 * 180);
	len = sizeof(out); memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_IFALLDATA, 0, 1, out, &len) == 0 && len == 5 * 180 && out[5 * 180] == 0xa5);
	{
		static const char* names[5] = { "lo0", "en1", "en0", "", "utun0" };
		unsigned long long ipackets[5] = { 100, 200, 0x100000000ull + 300, 0, 500 };
		for (i = 0; i < 5; i++) {
			memcpy(&md, out + i * 180, sizeof(md));
			assert(same(md.name, names[i]) && md.data.ipackets == ipackets[i]);
		}
		assert(zero(out + 3 * 180, 180));
	}
	/* netstat -w's buffer: ifcount records fit exactly; fewer is ENOMEM with the
	 * records that fit */
	len = 4 * 180 + 100; memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_IFALLDATA, 0, 1, out, &len) == -ENOMEM && len == 4 * 180 && out[4 * 180] == 0xa5);
	len = 0;
	assert(mib(DARLING_IFMIB_IFALLDATA, 0, 5, NULL, &len) == 0 && len == 5 * 712);
	len = 5 * 712; memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_IFALLDATA, 0, 5, out, &len) == 0 && len == 5 * 712 && zero(out, 5 * 712));
	/* netstat -w sizes ifcount 700-byte records: it gets 700-byte records */
	len = 5 * 700; memset(out, 0xa5, sizeof(out));
	assert(mib(DARLING_IFMIB_IFALLDATA, 0, 5, out, &len) == 0 && len == 5 * 700 && zero(out, 5 * 700));
	assert(out[5 * 700] == 0xa5);
	len = 2 * 712;
	assert(mib(DARLING_IFMIB_IFALLDATA, 0, 5, out, &len) == -ENOMEM && len == 2 * 712);
	len = 100;
	assert(mib(DARLING_IFMIB_IFALLDATA, 0, 5, out, &len) == -ENOMEM && len == 100);
	len = 64;
	assert(mib(DARLING_IFMIB_IFALLDATA, 0, 2, out, &len) == 0 && len == 0);
	assert(mib(DARLING_IFMIB_IFALLDATA, 0, 3, out, &len) == -ENOENT);
	assert(mib(7, 0, 1, out, &len) == -ENOENT);

	/* NET_RT_IFLIST2 and NET_RT_IFLIST carry the counters netstat -i shows */
	{
		static struct darling_iflist list;
		static unsigned char msgs[1 << 14];
		const unsigned char* next;
		long total;
		int seen2 = 0, seen = 0;

		memcpy(&list.map, &map, sizeof(map));
		memcpy(list.stats, stats, sizeof(stats));
		list.map.stats = list.stats;
		total = lolif_messages(&list, 1, NULL);
		assert(lolif_messages(&list, 1, (char*) msgs) == total);
		for (next = msgs; next < msgs + total; next += *(const unsigned short*) next) {
			struct t_if_msghdr2 h;
			memcpy(&h, next, sizeof(h));
			assert(h.type == 0x12 && h.msglen >= 160);
			if (h.index == 3) {
				assert(h.snd_len == 0 && h.snd_maxlen == 128 && h.snd_drops == 307 && h.timer == 0);
				assert(h.data.ipackets == 0x100000000ull + 300 && h.data.obytes == 0x100000000ull + 303);
				assert(h.data.ierrors == 0x100000000ull + 304 && h.data.collisions == 0x100000000ull + 309);
				assert(h.data.type == 6 && h.data.addrlen == 6 && h.data.hdrlen == 14 && h.data.mtu == 1500);
				seen2 = 1;
			}
		}
		assert(seen2 && next == msgs + total);

		total = lolif_messages(&list, 0, NULL);
		assert(lolif_messages(&list, 0, (char*) msgs) == total);
		for (next = msgs; next < msgs + total; next += *(const unsigned short*) next) {
			struct t_if_msghdr h;
			memcpy(&h, next, sizeof(h));
			assert(h.type == 0xe && h.msglen >= 112);
			if (h.index == 3) {
				/* the 32-bit if_data keeps the low 32 bits */
				assert(h.data.ipackets == 300 && h.data.opackets == 301 && h.data.noproto == 323);
				assert(h.data.type == 6 && h.data.mtu == 1500 && h.data.hwassist == 0);
				seen = 1;
			}
			if (h.index == 1)
				assert(h.data.ipackets == 100 && h.data.type == 0x18);
		}
		assert(seen && next == msgs + total);

		/* without statistics (a failed dump), counters are 0 */
		list.map.stats = NULL;
		total = lolif_messages(&list, 1, (char*) msgs);
		{
			struct t_if_msghdr2 h;
			memcpy(&h, msgs, sizeof(h));
			assert(h.index == 1 && h.data.ipackets == 0 && h.snd_drops == 0 && h.data.mtu == 65536);
			assert(h.snd_maxlen == 256 && h.flags == 0x8049);
		}
	}

	/* A map without statistics parses as before */
	{
		static struct darling_ifmap plain;
		int overflow = 0;
		memset(&plain, 0, sizeof(plain));
		reset(); stats_links();
		assert(lolif_parse(&plain, NULL, nl, nl_len, &overflow) == 1 && plain.count == 4);
	}
	return 0;
}
'''

NAME_TO_OID_MAIN = r'''
#define _DEFAULT_SOURCE
#include <assert.h>
#include <errno.h>
#include <string.h>
#define CTLTYPE_NODE 1
#define CTLTYPE_INT 2
#define CTLTYPE_STRUCT 5
typedef long (*sysctl_handler_t)(const int*, int, void*, unsigned long*, void*, unsigned long);
#define sysctl_handler(_hname) long _hname(const int* name, int nlen, void* old, unsigned long* oldlen, void* _new, unsigned long newlen)
struct known_sysctl {
	int oid, type;
	const char* exttype;
	const char* name;
	union { const struct known_sysctl* subctls; sysctl_handler_t handler; };
};
static sysctl_handler(leaf) { return 0; }
static const struct known_sysctl l5[] = { { .oid = 1, .type = CTLTYPE_INT, .exttype = "I", .name = "ifcount", .handler = leaf }, { .oid = -1 } };
static const struct known_sysctl l4[] = { { .oid = 1, .type = CTLTYPE_NODE, .exttype = "", .name = "system", .subctls = l5 }, { .oid = -1 } };
static const struct known_sysctl l3[] = { { .oid = 0, .type = CTLTYPE_NODE, .exttype = "", .name = "generic", .subctls = l4 }, { .oid = -1 } };
static const struct known_sysctl l2[] = { { .oid = 18, .type = CTLTYPE_NODE, .exttype = "", .name = "link", .subctls = l3 }, { .oid = -1 } };
static const struct known_sysctl l1[] = { { .oid = 4, .type = CTLTYPE_NODE, .exttype = "", .name = "net", .subctls = l2 }, { .oid = -1 } };
static const struct known_sysctl sysctls_root = { .oid = 0, .type = CTLTYPE_NODE, .exttype = "", .name = "", .subctls = l1 };
@FUNCTION@
int main(void)
{
	int oid[16];
	unsigned long len = sizeof(oid);
	char name[] = "net.link.generic.system.ifcount";
	memset(oid, 0, sizeof(oid));
	assert(handle_name_to_oid(NULL, 0, oid, &len, name, sizeof(name)) == 0);
	assert(len == 5 * sizeof(int) && oid[0] == 4 && oid[1] == 18 && oid[2] == 0 && oid[3] == 1 && oid[4] == 1);
	len = 0;
	assert(handle_name_to_oid(NULL, 0, NULL, &len, name, sizeof(name)) == 0 && len == 5 * sizeof(int));
	len = 4 * sizeof(int);
	assert(handle_name_to_oid(NULL, 0, oid, &len, name, sizeof(name)) == -EINVAL);
	assert(handle_name_to_oid(NULL, 0, oid, &len, "net.link.nothing", 17) == -ENOENT);
	return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'C compiler required')
class IfmibTests(unittest.TestCase):
    patched = sources.CompatibilityChecks.patched
    run_c = sources.CompatibilityChecks.run_c

    def setUp(self):
        self.route = self.patched('xnu', ROUTE_C)
        self.header = header_body(self.patched('xnu', ROUTE_H))

    def sections(self):
        return ''.join(between(self.route, '// BEGIN ' + name, '// END ' + name)
                       for name in ('interface names', 'interface list', 'interface MIB'))

    def test_mib_records_match_xnu(self):
        self.run_c('#include <errno.h>\n#include <stdint.h>\n' + NETLINK + self.header + self.sections()
                   + STATS_LINKS + LAYOUTS + MIB_MAIN)

    def test_name_to_oid_takes_five_components(self):
        source = self.patched('xnu', SYSCTL_UNSPEC)
        function = between(source, 'sysctl_handler(handle_name_to_oid)\n{', '\n}\n')
        function = function.replace('sysctl_handler(handle_name_to_oid)', 'static sysctl_handler(handle_name_to_oid)', 1)
        prelude = ('#include <stdio.h>\n#define strlcpy test_strlcpy\n'
                   'static size_t strlcpy(char* d, const char* s, size_t n) '
                   '{ snprintf(d, n, "%s", s); return strlen(s); }\n')
        self.run_c(NAME_TO_OID_MAIN.replace('@FUNCTION@', prelude + function))

    def test_sysctl_tree_and_handlers(self):
        sysctl = self.patched('xnu', SYSCTL_NET)
        tree = between(sysctl, 'const struct known_sysctl sysctls_net[] = {', '};')
        self.assertIn('{ .oid = _NET_LINK, .type = CTLTYPE_NODE, .exttype = "", .name = "link", '
                      '.subctls = sysctls_net_link },', tree)
        self.assertIn('{ .oid = _NETLINK_GENERIC, .type = CTLTYPE_NODE, .exttype = "", .name = "generic", '
                      '.subctls = sysctls_net_link_generic },', sysctl)
        self.assertIn('{ .oid = _IFMIB_SYSTEM, .type = CTLTYPE_NODE, .exttype = "", .name = "system", '
                      '.subctls = sysctls_net_link_generic_system },', sysctl)
        self.assertIn('{ .oid = _IFMIB_IFCOUNT, .type = CTLTYPE_INT, .exttype = "I", .name = "ifcount", '
                      '.handler = handle_ifcount },', sysctl)
        self.assertIn('{ .oid = _IFMIB_IFDATA, .type = CTLTYPE_OPAQUE, .exttype = "", .name = "ifdata", '
                      '.handler = handle_ifdata },', sysctl)
        self.assertIn('{ .oid = _IFMIB_IFALLDATA, .type = CTLTYPE_OPAQUE, .exttype = "", .name = "ifalldata", '
                      '.handler = handle_ifalldata },', sysctl)
        for name, value in (('_NET_LINK', 18), ('_NETLINK_GENERIC', 0), ('_IFMIB_SYSTEM', 1),
                            ('_IFMIB_IFDATA', 2), ('_IFMIB_IFALLDATA', 3), ('_IFMIB_IFCOUNT', 1)):
            self.assertRegex(sysctl, r'\b' + name + ' = ' + str(value) + r',')

        ifcount = between(sysctl, 'static sysctl_handler(handle_ifcount) {', '\n}')
        self.assertIn('return -EPERM;', ifcount)
        self.assertIn('if (name != NULL && nlen != 5)\n\t\treturn -EISDIR;', ifcount)
        self.assertIn('darling_ifmib_sysctl(DARLING_IFMIB_SYSTEM, 0, _IFMIB_IFCOUNT, old, oldlen);', ifcount)
        for handler, table in (('handle_ifdata', 'DARLING_IFMIB_IFDATA'), ('handle_ifalldata', 'DARLING_IFMIB_IFALLDATA')):
            body = between(sysctl, 'static sysctl_handler(' + handler + ') {', '\n}')
            # a write is EPERM before the name is looked at, as in XNU's sysctl_root
            self.assertLess(body.index('return -EPERM;'), body.index('return -EINVAL;'))
            self.assertIn('if (name == NULL || nlen != 6)', body)
            self.assertIn('darling_ifmib_sysctl(' + table + ', name[4], name[5], old, oldlen);', body)

    def test_dumps_ask_for_statistics_only_for_counters(self):
        dump = sources.function(self.route, 'lolif_dump')
        self.assertIn('if (type == LOLIF_RTM_GETLINK && map != NULL && map->stats != NULL)\n'
                      '\t\treq.len = 16 + 16;', dump)
        self.assertIn('req.ext_mask = LOLIF_RTEXT_FILTER_SKIP_STATS;', dump)
        # Maps on a stack never point at stale statistics.
        load = sources.function(self.route, 'darling_ifmap_load')
        self.assertIn('map->stats = NULL;', load)
        self.assertLess(load.index('map->stats = NULL;'), load.index('lolif_load('))
        listing = sources.function(self.route, 'darling_iflist_sysctl')
        self.assertLess(listing.index('list->map.stats = list->stats;'), listing.index('lolif_load('))
        mib = sources.function(self.route, 'darling_ifmib_sysctl')
        self.assertIn('map = lolif_pages(size);', mib)
        self.assertIn('map->stats = stats;', mib)
        self.assertIn('ret = lolif_load(map, NULL, NULL, (unsigned char*) (stats + DARLING_IFMAP_MAX), LOLIF_RECV_SIZE);',
                      mib)
        self.assertIn('LINUX_SYSCALL(__NR_munmap, map, size);', mib)
        self.assertNotRegex(mib, r'struct darling_ifmap \w+;')
        # The layouts are checked against the SDK headers where they are built.
        self.assertIn('#include <net/if_mib.h>', self.route)
        self.assertIn('_Static_assert(sizeof(struct ifmibdata) == LOLIF_IFMD_LEN', self.route)
        self.assertIn('_Static_assert(sizeof(struct ifmibdata_supplemental) == LOLIF_IFMD_SUPP_SDK_LEN', self.route)
        self.assertRegex(self.route, r'#define LOLIF_IFMD_LEN 180\b')
        self.assertRegex(self.route, r'#define LOLIF_IFMD_SUPP_LEN 712\b')
        self.assertRegex(self.route, r'#define LOLIF_IFMD_SUPP_SDK_LEN 700\b')
        header = self.header
        self.assertIn('long darling_ifmib_sysctl(int table, int index, int which, void* old, unsigned long* oldlen);',
                      header)
        self.assertRegex(header, r'struct darling_ifstats\* stats;')
        # rtnl_link_stats64's order, which the dump is copied in
        fields = re.search(r'struct darling_ifstats \{(.*?)unsigned int promiscuity;', header, re.S).group(1)
        names = re.findall(r'(\w+)[,;]', fields)
        self.assertEqual(names[:10], ['rx_packets', 'tx_packets', 'rx_bytes', 'tx_bytes', 'rx_errors',
                                      'tx_errors', 'rx_dropped', 'tx_dropped', 'multicast', 'collisions'])
        self.assertEqual(names[-1], 'rx_nohandler')
        self.assertEqual(len(names), 24)


if __name__ == '__main__':
    unittest.main()
