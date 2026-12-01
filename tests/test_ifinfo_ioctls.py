"""The other interface requests (group 'i') are answered as on macOS 15.5.

macOS's `ifconfig lo0` / `ifconfig -a` asks SIOCGIFMETRIC (0xc0206917),
SIOCGIFCONSTRAINED (0xc02069cc), SIOCGIFCAP (0xc020695b), SIOCGIFPSRCADDR (0xc020693f)
and SIOCGIFPSRCADDR_IN6 (0xc120693f), SIOCGIFCLAT46ADDR (0xc02469c9),
SIOCGIFNAT64PREFIX (0xc06069c1), SIOCGIFVLAN (0xc020697f), SIOCGDRVSPEC (0xc028697b),
SIOCGIFBOND (0xc0206947), SIOCGIF6LOWPAN (0xc02069c5) and SIOCGIFSTATUS (0xc331693d);
Darling passed these macOS numbers to Linux and printed "Passing thru unhandled ioctl"
for each. helper/ioctl/ifinfo.c answers them, and ifconfig -v's requests, by interface.

Measured on the macOS 15.5 reference (a probe run there, no addresses kept):
- lo0: metric 0, eflags 0x12000000, xflags 4, options 0x1203 (requested and current),
  no device MTU (EOPNOTSUPP), type {IFT_LOOP, loopback, 0}, functional type loopback,
  link quality 100, state bitmask 6 with LQM 100, ECN mode 2, throttle ENXIO, link
  parameters all 0;
- en0 (Wi-Fi): eflags 0x45200890, xflags 1, options 0x6460, device MTU {1500, 46, 1500},
  type {IFT_ETHER, Ethernet, Wi-Fi}, functional Wi-Fi, QoS marking, no-ACK
  prioritisation and wake flags 1, throttle level 0, link parameters flags 2 and the
  FQ_CODEL scheduler (7); a wired port: eflags 0x41000080, options 0x460, functional
  wired, link parameters flags 0, scheduler 7, link quality -2 when inactive;
- bridge0 type 209, options 0x63; utun0 type {IFT_OTHER, utun}, xflags 4; gif0 type
  55 and SIOCGIFPSRCADDR EADDRNOTAVAIL; these have link quality -1 and state bitmask 4;
- tunnel, VLAN, bond, 6LoWPAN, driver and status requests and unknown 'i' requests are
  EOPNOTSUPP on an existing interface; a name no interface has is ENXIO, and so is an
  _IOR or _IO request; CLAT46 and NAT64 are ENOENT, probing connectivity EPERM; agent ids
  count 0; a UNIX socket is answered too.

The patched C is compiled against the host with an interface map built by the test
and run on real sockets. Never starts Darling.
"""
import re
import shutil
import unittest

import test_runtime_compatibility as sources
import test_interface_names as names
import test_socket_connectx as connectx
from test_socket_errors import bsd_names

EMU = connectx.EMU
IFINFO_C = EMU + 'src/xnu_syscall/bsd/helper/ioctl/ifinfo.c'
SOCKET_H = EMU + 'include/xnu_syscall/bsd/helper/ioctl/socket.h'


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class InterfaceInfoTests(unittest.TestCase):
    patched = sources.CompatibilityChecks.patched
    run_c = sources.CompatibilityChecks.run_c
    support = connectx.SocketChecks.support

    def test_dispatched_after_the_named_requests(self):
        ioctl = self.patched('xnu', connectx.IOCTL_C)
        self.assertIn('\tIOCTL_STEP(handle_socket(fd, cmd, arg, &retval));\n'
                      '\tIOCTL_STEP(handle_socket_ifinfo(fd, cmd, arg, &retval));\n'
                      '\tIOCTL_STEP(handle_termios(fd, cmd, arg, &retval));', ioctl)
        self.assertIn('int handle_socket_ifinfo(int fd, unsigned int cmd, void* arg, int* retval);',
                      self.patched('xnu', SOCKET_H))
        self.assertIn('\tsrc/xnu_syscall/bsd/helper/ioctl/ifinfo.c\n', self.patched('xnu', connectx.CMAKE))
        # the existing handlers keep their requests (test_ifmedia, test_interface_names)
        socket_c = self.patched('xnu', connectx.IOCTL_SOCKET_C)
        self.assertNotIn('ifinfo', socket_c)

    def test_requests_match_macos(self):
        source = connectx.strip_includes(self.patched('xnu', IFINFO_C))
        # the host's struct ifreq is Linux's (40 bytes); the request layouts are checked below
        source = source.replace(' && sizeof(struct ifreq) == 32', '')
        header = names.header_body(self.patched('xnu', names.ROUTE_H))
        self.run_c(PRELUDE + self.support() + header + DARWIN + bsd_names(source) + MAIN)


PRELUDE = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <sys/un.h>
'''

DARWIN = r'''
/* Darwin's <sys/ioccom.h>, <net/if.h>, <net/if_types.h> and in6_ifreq (LP64) */
#define IFNAMSIZ 16
#define IOCPARM_MASK 0x1fff
#define IOCPARM_LEN(x) (((x) >> 16) & IOCPARM_MASK)
#define IOCGROUP(x) (((x) >> 8) & 0xff)
#define IOC_VOID 0x20000000u
#define IOC_OUT 0x40000000u
#define IOC_IN 0x80000000u
#define IOC_INOUT (IOC_IN | IOC_OUT)
#define _IOC(inout, group, num, len) ((inout) | (((len) & IOCPARM_MASK) << 16) | ((group) << 8) | (num))
#define _IO(g, n) _IOC(IOC_VOID, (g), (n), 0)
#define _IOR(g, n, t) _IOC(IOC_OUT, (g), (n), sizeof(t))
#define _IOWR(g, n, t) _IOC(IOC_INOUT, (g), (n), sizeof(t))
#define IFT_OTHER 0x1
#define IFT_ETHER 0x6
#define IFT_PPP 0x17
#define IFT_LOOP 0x18
#define IFT_GIF 0x37
#define IFT_STF 0x39
#define IFT_L2VLAN 0x87
#define IFT_IEEE8023ADLAG 0x88
#define IFT_BRIDGE 0xd1
struct in6_ifreq { char ifr_name[IFNAMSIZ]; union { char pad[272]; } ifr_ifru; };
#define IOCTL_HANDLED 1
#define IOCTL_PASS 0
static struct darling_ifmap host_map;
int darling_ifmap_load(struct darling_ifmap* map, const char* default_ifname)
{
	assert(default_ifname == NULL);
	*map = host_map;
	return 0;
}
int darling_ifmap_linux(const struct darling_ifmap* map, const char* name, char* out)
{
	for (int i = 0; i < map->count; i++)
		if (strncmp(map->entries[i].name, name, DARLING_IFNAMSIZ) == 0) {
			memcpy(out, map->entries[i].linux_name, DARLING_IFNAMSIZ);
			return 0;
		}
	return -1;
}
static long __real_ioctl(int fd, int cmd, void* arg) { assert(!"Linux is not asked"); return -1; }
'''

MAIN = r'''
struct ifr { char name[16]; union { unsigned char b[16]; unsigned int w[4]; unsigned long long q; }; };
static void add(const char* linux_name, const char* name, int index, int kind, unsigned int flags, unsigned int mtu)
{
	struct darling_ifmap_entry* e = &host_map.entries[host_map.count++];
	memset(e, 0, sizeof(*e));
	strcpy(e->linux_name, linux_name); strcpy(e->name, name);
	e->index = index; e->kind = kind; e->flags = flags; e->mtu = mtu;
}
static int ask(int fd, unsigned int cmd, const char* name, void* request)
{
	int ret = 99;
	strcpy((char*) request, name);
	assert(handle_socket_ifinfo(fd, cmd, request, &ret) == IOCTL_HANDLED);
	assert(strcmp((char*) request, name) == 0);
	return ret;
}
static struct ifr r;
static int q(int fd, unsigned int cmd, const char* name)
{
	memset(&r, 0x5a, sizeof(r));
	return ask(fd, cmd, name, &r);
}
#define UP_RUNNING 0x41
int main(void)
{
	int s = socket(AF_INET, SOCK_DGRAM, 0), u = socket(AF_UNIX, SOCK_STREAM, 0), p[2], ret;
	unsigned char big[1024];
	const unsigned int failing[] = { 0xc020697f, 0xc028697b, 0xc0206947, 0xc02069c5, 0xc331693d, 0xc120693f,
		0xc02069fa /* unknown */, 0x802069fa /* unknown _IOW */ };
	assert(s >= 0 && u >= 0 && pipe(p) == 0);
	add("lo", "lo0", 1, DARLING_IF_LO, 0x49 | UP_RUNNING, 65536);
	add("wlo1", "en0", 3, DARLING_IF_EN, 0x1003 | UP_RUNNING, 1500);
	add("enp6s0", "en1", 2, DARLING_IF_EN, 0x1003, 1500);
	add("virbr0", "bridge100", 4, DARLING_IF_BRIDGE, 0x1003, 1500);
	add("tailscale0", "utun0", 5, DARLING_IF_UTUN, 0x10d1, 1280);
	add("gre1", "gif0", 6, DARLING_IF_GIF, 0x90, 1476);
	host_map.complete = 1;

	/* the macOS request numbers */
	assert(LOLIFI_SIOCGIFMETRIC == 0xc0206917 && LOLIFI_SIOCGIFCONSTRAINED == 0xc02069cc);
	assert(LOLIFI_SIOCGIFCAP == 0xc020695b && LOLIFI_SIOCGIFPSRCADDR == 0xc020693f);
	assert(LOLIFI_SIOCGIFCLAT46ADDR == 0xc02469c9 && LOLIFI_SIOCGIFNAT64PREFIX == 0xc06069c1);
	assert(LOLIFI_SIOCGIFEFLAGS == 0xc020698e && LOLIFI_SIOCGIFXFLAGS == 0xc02069ce);
	assert(LOLIFI_SIOCGIFDEVMTU == 0xc0206944 && LOLIFI_SIOCGIFGENERATIONID == 0xc02069d9);
	assert(LOLIFI_SIOCGIFTYPE == 0xc020699f && LOLIFI_SIOCGIFFUNCTIONALTYPE == 0xc02069ad);
	assert(LOLIFI_SIOCGIFLINKQUALITYMETRIC == 0xc020698a && LOLIFI_SIOCGIFINTERFACESTATE == 0xc02069aa);
	assert(LOLIFI_SIOCGIFDESC == 0xc0946990 && LOLIFI_SIOCGIFLINKPARAMS == 0xc0f06992);
	assert(LOLIFI_SIOCGIFTHROTTLE == 0xc0146995 && LOLIFI_SIOCGIFAGENTIDS == 0xc02069a7);
	assert(LOLIFI_SIOCGETROUTERMODE_IN6 == 0xc1206989 && LOLIFI_SIOCGETROUTERMODE == 0xc02069d1);
	assert(LOLIFI_SIOCGQOSMARKINGENABLED == 0xc02069b7 && LOLIFI_SIOCGIFLOWPOWER == 0xc02069c7);

	/* ifconfig's own requests */
	assert(q(s, LOLIFI_SIOCGIFMETRIC, "lo0") == 0 && r.w[0] == 0 && r.w[3] == 0);
	assert(q(s, LOLIFI_SIOCGIFCONSTRAINED, "en0") == 0 && r.w[0] == 0);
	assert(q(s, LOLIFI_SIOCGIFCAP, "lo0") == 0 && r.w[0] == 0x1203 && r.w[1] == 0x1203);
	assert(q(s, LOLIFI_SIOCGIFCAP, "en0") == 0 && r.w[0] == 0x6460 && r.w[1] == 0x6460);
	assert(q(s, LOLIFI_SIOCGIFCAP, "en1") == 0 && r.w[1] == 0x460);
	assert(q(s, LOLIFI_SIOCGIFCAP, "bridge100") == 0 && r.w[1] == 0x63);
	assert(q(s, LOLIFI_SIOCGIFCAP, "utun0") == 0 && r.w[1] == 0);
	assert(q(s, LOLIFI_SIOCGIFPSRCADDR, "gif0") == -BSD_EADDRNOTAVAIL);
	assert(q(s, LOLIFI_SIOCGIFPSRCADDR, "lo0") == -BSD_EOPNOTSUPP);
	for (unsigned i = 0; i < sizeof(failing) / sizeof(failing[0]); i++) {
		memset(big, 0, sizeof(big));
		assert(ask(s, failing[i], "lo0", big) == -BSD_EOPNOTSUPP);
		assert(ask(s, failing[i], "en0", big) == -BSD_EOPNOTSUPP);
		assert(ask(s, failing[i], "zz9", big) == -BSD_ENXIO);
	}
	memset(big, 0, sizeof(big));
	assert(ask(s, LOLIFI_SIOCGIFCLAT46ADDR, "en0", big) == -BSD_ENOENT);
	assert(ask(s, LOLIFI_SIOCGIFNAT64PREFIX, "lo0", big) == -BSD_ENOENT);
	assert(ask(s, LOLIFI_SIOCGIFNAT64PREFIX, "zz9", big) == -BSD_ENXIO);

	/* ifconfig -v */
	assert(q(s, LOLIFI_SIOCGIFEFLAGS, "lo0") == 0 && r.q == 0x12000000);
	assert(q(s, LOLIFI_SIOCGIFEFLAGS, "en0") == 0 && r.q == 0x45200890);
	assert(q(s, LOLIFI_SIOCGIFEFLAGS, "en1") == 0 && r.q == 0x41000080);
	assert(q(s, LOLIFI_SIOCGIFEFLAGS, "utun0") == 0 && r.q == 0x1002080);
	assert(q(s, LOLIFI_SIOCGIFXFLAGS, "lo0") == 0 && r.q == 4);
	assert(q(s, LOLIFI_SIOCGIFXFLAGS, "en0") == 0 && r.q == 1);
	assert(q(s, LOLIFI_SIOCGIFDEVMTU, "lo0") == -BSD_EOPNOTSUPP);
	assert(q(s, LOLIFI_SIOCGIFDEVMTU, "en0") == 0 && r.w[0] == 1500 && r.w[1] == 46 && r.w[2] == 1500);
	assert(q(s, LOLIFI_SIOCGIFDEVMTU, "en1") == 0 && r.w[2] == 9000);
	assert(q(s, LOLIFI_SIOCGIFGENERATIONID, "en0") == 0 && r.q == 3);
	assert(q(s, LOLIFI_SIOCGIFTYPE, "lo0") == 0 && r.w[0] == 24 && r.w[1] == 1 && r.w[2] == 0);
	assert(q(s, LOLIFI_SIOCGIFTYPE, "en0") == 0 && r.w[0] == 6 && r.w[1] == 2 && r.w[2] == 3);
	assert(q(s, LOLIFI_SIOCGIFTYPE, "en1") == 0 && r.w[0] == 6 && r.w[1] == 2 && r.w[2] == 0);
	assert(q(s, LOLIFI_SIOCGIFTYPE, "bridge100") == 0 && r.w[0] == 209 && r.w[1] == 2);
	assert(q(s, LOLIFI_SIOCGIFTYPE, "utun0") == 0 && r.w[0] == 1 && r.w[1] == 17);
	assert(q(s, LOLIFI_SIOCGIFTYPE, "gif0") == 0 && r.w[0] == 55 && r.w[1] == 10);
	assert(q(s, LOLIFI_SIOCGIFFUNCTIONALTYPE, "lo0") == 0 && r.w[0] == 1);
	assert(q(s, LOLIFI_SIOCGIFFUNCTIONALTYPE, "en0") == 0 && r.w[0] == 3);
	assert(q(s, LOLIFI_SIOCGIFFUNCTIONALTYPE, "en1") == 0 && r.w[0] == 2);
	assert(q(s, LOLIFI_SIOCGIFFUNCTIONALTYPE, "utun0") == 0 && r.w[0] == 0);
	assert(q(s, LOLIFI_SIOCGIFLINKQUALITYMETRIC, "lo0") == 0 && (int) r.w[0] == 100);
	assert(q(s, LOLIFI_SIOCGIFLINKQUALITYMETRIC, "en0") == 0 && (int) r.w[0] == 100);
	assert(q(s, LOLIFI_SIOCGIFLINKQUALITYMETRIC, "en1") == 0 && (int) r.w[0] == -2);
	assert(q(s, LOLIFI_SIOCGIFLINKQUALITYMETRIC, "utun0") == 0 && (int) r.w[0] == -1);
	assert(q(s, LOLIFI_SIOCGIFINTERFACESTATE, "lo0") == 0 && r.w[0] == 0x00640006);
	assert(q(s, LOLIFI_SIOCGIFINTERFACESTATE, "en1") == 0 && r.w[0] == 0x00fe0006);
	assert(q(s, LOLIFI_SIOCGIFINTERFACESTATE, "utun0") == 0 && r.w[0] == 4);
	assert(q(s, LOLIFI_SIOCGQOSMARKINGENABLED, "en0") == 0 && r.w[0] == 1);
	assert(q(s, LOLIFI_SIOCGQOSMARKINGENABLED, "lo0") == 0 && r.w[0] == 0);
	assert(q(s, LOLIFI_SIOCGECNMODE, "lo0") == 0 && r.w[0] == 2);
	assert(q(s, LOLIFI_SIOCGIFWAKEFLAGS, "en0") == 0 && r.w[0] == 1);
	assert(q(s, LOLIFI_SIOCGIFOPPORTUNISTIC, "lo0") == -BSD_ENXIO);
	assert(q(s, LOLIFI_SIOCGIFOPPORTUNISTIC, "en0") == 0 && r.w[0] == 0);
	assert(q(s, LOLIFI_SIOCGIFPROBECONNECTIVITY, "en0") == -BSD_EPERM);
	assert(q(s, LOLIFI_SIOCGIFLOWPOWER, "en0") == 0 && r.w[0] == 0);
	assert(q(s, LOLIFI_SIOCGETROUTERMODE, "en0") == 0 && r.w[0] == 0);
	/* agent ids: none, the list pointer as given */
	assert(q(s, LOLIFI_SIOCGIFAGENTIDS, "en0") == 0 && r.w[0] == 0 && r.w[2] == 0x5a5a5a5a);
	{
		struct lolifi_throttlereq t;
		struct lolifi_descreq d;
		struct lolifi_linkparamsreq l;
		struct in6_ifreq six;
		memset(&t, 0x5a, sizeof(t));
		assert(ask(s, LOLIFI_SIOCGIFTHROTTLE, "lo0", &t) == -BSD_ENXIO);
		assert(ask(s, LOLIFI_SIOCGIFTHROTTLE, "en0", &t) == 0 && t.level == 0);
		memset(&d, 0x5a, sizeof(d));
		assert(ask(s, LOLIFI_SIOCGIFDESC, "en0", &d) == 0 && d.length == 0 && d.desc[127] == 0);
		memset(&l, 0x5a, sizeof(l));
		assert(ask(s, LOLIFI_SIOCGIFLINKPARAMS, "en0", &l) == 0 && l.flags == 2 && l.sched == 7 && l.rest[200] == 0);
		assert(ask(s, LOLIFI_SIOCGIFLINKPARAMS, "en1", &l) == 0 && l.flags == 0 && l.sched == 7);
		assert(ask(s, LOLIFI_SIOCGIFLINKPARAMS, "utun0", &l) == 0 && l.flags == 0 && l.sched == 7);
		assert(ask(s, LOLIFI_SIOCGIFLINKPARAMS, "lo0", &l) == 0 && l.flags == 0 && l.sched == 0);
		memset(&six, 0x5a, sizeof(six));
		assert(ask(s, LOLIFI_SIOCGETROUTERMODE_IN6, "en0", &six) == 0 && six.ifr_ifru.pad[0] == 0);
	}

	/* names, descriptors and directions as ifioctl and soo_ioctl see them */
	assert(q(s, LOLIFI_SIOCGIFMETRIC, "zz9") == -BSD_ENXIO);
	assert(q(s, LOLIFI_SIOCGIFMETRIC, "wlo1") == -BSD_ENXIO); /* Linux names are not known */
	assert(q(u, LOLIFI_SIOCGIFCAP, "lo0") == 0 && r.w[1] == 0x1203);
	assert(q(p[0], LOLIFI_SIOCGIFMETRIC, "lo0") == -BSD_ENOTTY);
	assert(q(s, _IOR('i', 251, struct ifr), "lo0") == -BSD_ENXIO);
	assert(handle_socket_ifinfo(s, _IO('i', 252), NULL, &ret) == IOCTL_HANDLED && ret == -BSD_ENXIO);
	assert(handle_socket_ifinfo(s, LOLIFI_SIOCGIFMETRIC, NULL, &ret) == IOCTL_HANDLED && ret == -BSD_EFAULT);
	/* other groups are not touched */
	assert(handle_socket_ifinfo(s, 0x4004667f /* FIONREAD */, &r, &ret) == IOCTL_PASS);
	assert(handle_socket_ifinfo(s, 0x40087468 /* TIOCGWINSZ */, &r, &ret) == IOCTL_PASS);
	return 0;
}
'''


if __name__ == '__main__':
    unittest.main()
