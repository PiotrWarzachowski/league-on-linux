"""connectx/disconnectx, SO_NOSIGPIPE and the IPv6 interface ioctls behave as on macOS.

Darling's syscall table had no connectx (447) or disconnectx (448), so `nc -z host
port` and other connectx users failed with "Unimplemented syscall (447)".
setsockopt(SO_NOSIGPIPE) was accepted and ignored (getsockopt reported whatever its
buffer held), so a write to a broken connection raised SIGPIPE in a client that had
asked not to get it. macOS's ifconfig asks SIOCGIFAFLAG_IN6, SIOCGIFALIFETIME_IN6 and
SIOCGIFINFO_IN6 on an AF_INET6 socket; Linux answered "Inappropriate ioctl for
device", so no inet6 line was shown.

Measured on the macOS 15.5 reference (a probe run there, no addresses kept):
- connectx on a blocking TCP socket connects, returns 0 and connection id 1, sends
  iov data and sets *len to the bytes sent; on a non-blocking one it fails with
  EINPROGRESS (with data, connection id 0). CONNECT_RESUME_ON_READ_WRITE returns 0 at
  once. NULL endpoints or destination, iov without len or with no iovecs are EINVAL
  and leave len and the connection id alone; a refused connect is ECONNREFUSED with
  connection id 1; a scope to a missing interface ENXIO; a UNIX socket EOPNOTSUPP;
  a connected socket EISCONN; a pipe ENOTSOCK. UDP connects at once and sends data.
- disconnectx closes a TCP connection (the peer reads EOF), succeeds without one,
  rejects association id 5 (EINVAL); UDP fails with ENOTCONN without a peer.
- SO_NOSIGPIPE reads back as 0 or 1 in 4 bytes (a 2-byte buffer gets 2 bytes), a
  value shorter than an int is EINVAL, NULL EFAULT, a pipe ENOTSOCK; with it set,
  write, writev, send, sendto and sendmsg fail with EPIPE and raise no SIGPIPE; a dup
  shares it and an accepted socket inherits it.
- SIOCGIFAFLAG_IN6 on an address that is not on the interface is EADDRNOTAVAIL, a
  wrong link-local scope EINVAL, an unknown interface ENXIO, an AF_INET socket
  EOPNOTSUPP; permanent addresses have flags 0 and infinite lifetimes (expire 0,
  vltime/pltime 0xffffffff); SIOCGIFINFO_IN6 gives the link MTU, basereachable 30000,
  retrans 1000, flags PERFORMNUD|DAD (0x201), chlim 64, and EINVAL for an interface
  without IPv6 (ifconfig then prints no nd6 line).

The patched C is compiled against the host and run on real loopback sockets or
on netlink and /proc data built by the test. Never starts Darling.
"""
import re
import shutil
import unittest

import test_runtime_compatibility as sources
import test_interface_names as names
from test_socket_errors import bsd_names

EMU = 'darling/src/libsystem_kernel/emulation/'
CMAKE = EMU + 'CMakeLists.txt'
TABLE = EMU + 'src/xnu_syscall/bsd/bsd_syscall_table.c'
BASE_H = EMU + 'include/common/base.h'
ERRNO_C = EMU + 'src/conversion/errno.c'
DUCT_ERRNO_H = EMU + 'include/conversion/duct_errno.h'
DUCT_H = EMU + 'include/conversion/network/duct.h'
DUCT_C = EMU + 'src/conversion/network/duct.c'
RECVMSG_H = EMU + 'include/conversion/network/recvmsg.h'
NOSIGPIPE_H = EMU + 'include/xnu_syscall/bsd/helper/network/nosigpipe.h'
NOSIGPIPE_C = EMU + 'src/xnu_syscall/bsd/helper/network/nosigpipe.c'
CONNECTX_C = EMU + 'src/xnu_syscall/bsd/impl/network/connectx.c'
WRITE_C = EMU + 'src/xnu_syscall/bsd/impl/unistd/write.c'
WRITEV_C = EMU + 'src/xnu_syscall/bsd/impl/unistd/writev.c'
CLOSE_C = EMU + 'src/xnu_syscall/bsd/impl/unistd/close.c'
DUP_C = EMU + 'src/xnu_syscall/bsd/impl/unistd/dup.c'
DUP2_C = EMU + 'src/xnu_syscall/bsd/impl/unistd/dup2.c'
FCNTL_C = EMU + 'src/xnu_syscall/bsd/impl/fcntl/fcntl.c'
ACCEPT_C = EMU + 'src/xnu_syscall/bsd/impl/network/accept.c'
SOCKET_C = EMU + 'src/xnu_syscall/bsd/impl/network/socket.c'
SOCKETPAIR_C = EMU + 'src/xnu_syscall/bsd/impl/network/socketpair.c'
SENDTO_C = EMU + 'src/xnu_syscall/bsd/impl/network/sendto.c'
SENDMSG_C = EMU + 'src/xnu_syscall/bsd/impl/network/sendmsg.c'
SETSOCKOPT_C = EMU + 'src/xnu_syscall/bsd/impl/network/setsockopt.c'
GETSOCKOPT_C = EMU + 'src/xnu_syscall/bsd/impl/network/getsockopt.c'
IOCTL_C = EMU + 'src/xnu_syscall/bsd/impl/ioctl/ioctl.c'
IOCTL_SOCKET_C = EMU + 'src/xnu_syscall/bsd/helper/ioctl/socket.c'
ROUTE_C = EMU + 'src/xnu_syscall/bsd/helper/network/route.c'
ROUTE_H = EMU + 'include/xnu_syscall/bsd/helper/network/route.h'
BSD_SOCKET_H = 'bsd/sys/socket.h'
BSD_ERRNO_H = 'bsd/sys/errno.h'
ND6_H = 'bsd/netinet6/nd6.h'


def strip_includes(source):
    return re.sub(r'^#include .*$', '', source, flags=re.M)


def guarded(header, guard):
    """A header without its include guard."""
    return header.split('#define ' + guard, 1)[1].rsplit('#endif', 1)[0]


# The emulation's Linux system calls, made on the host: base.h's LINUX_SYSCALL macros
# over syscall(2), returning -errno as the raw call does.
HOST_SYSCALL = r'''
#include <stdarg.h>
#include <sys/syscall.h>
static long __lolsys_syscall(long a1, long a2, long a3, long a4, long a5, long a6, int nr)
{
	long ret = syscall(nr, a1, a2, a3, a4, a5, a6);
	return ret < 0 ? -errno : ret;
}
'''

PRELUDE = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <net/if.h>
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/uio.h>
#include <sys/un.h>
'''


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class SocketChecks(unittest.TestCase):
    patched = sources.CompatibilityChecks.patched
    run_c = sources.CompatibilityChecks.run_c

    def support(self):
        """BSD errno values (BSD_E*), Linux ones (LINUX_E*), errno_linux_to_bsd, host
        system calls and the network conversion headers."""
        errno_h = self.patched('xnu', BSD_ERRNO_H)
        bsd_errno = ''.join('#define BSD_%s %s\n' % match for match in
                            dict(re.findall(r'^#define\s+(E[A-Z0-9]+)\s+(\d+)\b', errno_h, re.M)).items())
        errno_c = self.patched('xnu', ERRNO_C)
        table = errno_c[errno_c.index('static const int linux_to_darwin'):]
        table = table[:table.index('int errno_linux_to_bsd')] + sources.function(errno_c, 'errno_linux_to_bsd')
        base = self.patched('xnu', BASE_H)
        macros = '\n'.join(re.findall(r'^#define (?:LINUX_SYSCALL|__SYSCALL_)\w*\(.*$', base, re.M))
        return (bsd_errno + self.patched('xnu', DUCT_ERRNO_H) + bsd_names(table) + HOST_SYSCALL + macros + '\n'
                + guarded(self.patched('xnu', DUCT_H), 'DARLING_CONVERSION_NETWORK_DUCT')
                + guarded(self.patched('xnu', RECVMSG_H), 'DARLING_CONVERSION_NETWORK_RECVMSG'))

    def socket_header(self):
        """sa_endpoints_t and the connectx constants from XNU's <sys/socket.h>."""
        header = self.patched('xnu', BSD_SOCKET_H)
        endpoints = re.search(r'^typedef struct sa_endpoints \{.*?\} sa_endpoints_t;', header, re.M | re.S).group(0)
        constants = re.findall(r'^#define (?:SAE_\w+|CONNECT_RESUME_ON_READ_WRITE|CONNECT_DATA_\w+)\s.*$', header, re.M)
        return 'typedef uint32_t sae_associd_t;\ntypedef uint32_t sae_connid_t;\n' + '\n'.join(constants) + '\n' + endpoints + '\n'

    # --- connectx / disconnectx ---------------------------------------------------

    def test_table_and_build_list_connectx(self):
        table = self.patched('xnu', TABLE)
        self.assertIn('\t[447] = sys_connectx, // darling-lol\n\t[448] = sys_disconnectx,\n', table)
        self.assertIn('#include <darling/emulation/xnu_syscall/bsd/impl/network/connectx.h>', table)
        cmake = self.patched('xnu', CMAKE)
        self.assertIn('\tsrc/xnu_syscall/bsd/impl/network/connectx.c\n', cmake)
        self.assertIn('\tsrc/xnu_syscall/bsd/helper/network/nosigpipe.c\n', cmake)
        # macOS's numbers and flags, as the guest's libsyscall uses them
        socket_h = self.patched('xnu', BSD_SOCKET_H)
        self.assertRegex(socket_h, r'#define CONNECT_RESUME_ON_READ_WRITE\s+0x1\b')
        self.assertRegex(socket_h, r'#define CONNECT_DATA_IDEMPOTENT\s+0x2\b')
        self.assertRegex(socket_h, r'#define SO_NOSIGPIPE\s+0x1022\b')
        self.assertRegex(socket_h, r'#define MSG_NOSIGNAL\s+0x80000\b')
        syscalls = self.patched('xnu', 'bsd/kern/syscalls.master')
        self.assertRegex(syscalls, r'(?m)^447\s.*\bconnectx\(')
        self.assertRegex(syscalls, r'(?m)^448\s.*\bdisconnectx\(')
        connectx = self.patched('xnu', CONNECTX_C)
        # a cancellation point, like connect
        self.assertIn('CANCELATION_POINT();\n\treturn sys_connectx_nocancel(', connectx)
        self.assertIn('CANCELATION_POINT();\n\treturn sys_disconnectx_nocancel(', connectx)
        # the existing sockaddr conversion
        self.assertIn('sys_connect_nocancel(fd, ep->sae_dstaddr, ep->sae_dstaddrlen)', connectx)
        self.assertIn('sys_bind(fd, ep->sae_srcaddr, ep->sae_srcaddrlen)', connectx)

    def connectx_program(self, body):
        connectx = bsd_names(strip_includes(self.patched('xnu', CONNECTX_C)))
        return PRELUDE + self.support() + self.socket_header() + r'''
#define CANCELATION_POINT()
/* sys_bind and sys_connect_nocancel: a BSD sockaddr (sa_len, sa_family) to Linux */
static long bsd_address_call(int connect_it, int fd, const void* name, int length)
{
	unsigned char address[256];
	int ret;
	if (length > (int) sizeof(address))
		return -BSD_EINVAL;
	memcpy(address, name, length);
	*(unsigned short*) address = address[1] == 30 ? AF_INET6 : address[1];
	ret = connect_it ? connect(fd, (struct sockaddr*) address, length) : bind(fd, (struct sockaddr*) address, length);
	return ret < 0 ? errno_linux_to_bsd(-errno) : 0;
}
long sys_bind(int fd, const void* name, int socklen) { return bsd_address_call(0, fd, name, socklen); }
long sys_connect_nocancel(int fd, const void* name, int socklen) { return bsd_address_call(1, fd, name, socklen); }
''' + connectx + r'''
struct bsd_in { uint8_t len, family; uint16_t port; uint32_t addr; char zero[8]; };
struct bsd_in6 { uint8_t len, family; uint16_t port; uint32_t flow; unsigned char addr[16]; uint32_t scope; };

static int listener(int type, struct bsd_in* out)
{
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	socklen_t length = sizeof(a);
	int fd = socket(AF_INET, type, 0);
	assert(bind(fd, (struct sockaddr*) &a, sizeof(a)) == 0);
	assert(getsockname(fd, (struct sockaddr*) &a, &length) == 0);
	if (type == SOCK_STREAM)
		assert(listen(fd, 16) == 0);
	memset(out, 0, sizeof(*out));
	out->len = sizeof(*out); out->family = 2; out->port = a.sin_port; out->addr = a.sin_addr.s_addr;
	return fd;
}
static int accept_one(int l)
{
	struct pollfd p = { l, POLLIN, 0 };
	assert(poll(&p, 1, 2000) == 1);
	return accept(l, NULL, NULL);
}
static long readable(int fd, char* buf, int size)
{
	struct pollfd p = { fd, POLLIN, 0 };
	if (poll(&p, 1, 2000) != 1)
		return -1;
	return read(fd, buf, size);
}
static int peer(int fd)
{
	struct sockaddr_storage s;
	socklen_t length = sizeof(s);
	return getpeername(fd, (struct sockaddr*) &s, &length) == 0 ? 0 : errno;
}
int main(void)
{
	struct bsd_in a, u;
	sa_endpoints_t ep;
	char data[] = "hello", buf[16];
	struct iovec io = { data, 5 };
	size_t len;
	sae_connid_t cid;
	int l, c, s, ret;
	signal(SIGPIPE, SIG_IGN);
	l = listener(SOCK_STREAM, &a);
	memset(&ep, 0, sizeof(ep));
	ep.sae_dstaddr = (const struct sockaddr*) &a;
	ep.sae_dstaddrlen = sizeof(a);
''' + body + r'''
	return 0;
}
'''

    def test_connectx_tcp_matches_macos(self):
        self.run_c(self.connectx_program(r'''
	/* blocking: connected, connection id 1; *len is 0 without data */
	c = socket(AF_INET, SOCK_STREAM, 0); cid = 777;
	assert(sys_connectx(c, &ep, SAE_ASSOCID_ANY, 0, NULL, 0, NULL, &cid) == 0 && cid == 1);
	assert(peer(c) == 0);
	s = accept_one(l); close(s); close(c);
	c = socket(AF_INET, SOCK_STREAM, 0); cid = 777; len = 777;
	assert(sys_connectx(c, &ep, SAE_ASSOCID_ANY, 0, NULL, 0, &len, &cid) == 0 && cid == 1 && len == 0);
	/* connecting again: EISCONN, both still written */
	cid = 777; len = 777;
	assert(sys_connectx(c, &ep, SAE_ASSOCID_ANY, 0, NULL, 0, &len, &cid) == -BSD_EISCONN && cid == 0 && len == 0);
	/* ... before a source address could be bound */
	{
		struct bsd_in src = a; src.port = 0;
		sa_endpoints_t e = ep; e.sae_srcaddr = (const struct sockaddr*) &src; e.sae_srcaddrlen = sizeof(src);
		assert(sys_connectx(c, &e, SAE_ASSOCID_ANY, 0, NULL, 0, NULL, &cid) == -BSD_EISCONN);
	}
	s = accept_one(l); close(s); close(c);

	/* blocking with data, with or without CONNECT_DATA_IDEMPOTENT (no Fast Open) */
	for (int idem = 0; idem < 2; idem++) {
		c = socket(AF_INET, SOCK_STREAM, 0); cid = 777; len = 777;
		ret = sys_connectx(c, &ep, SAE_ASSOCID_ANY, idem ? CONNECT_DATA_IDEMPOTENT : 0, &io, 1, &len, &cid);
		assert(ret == 0 && len == 5 && cid == 1);
		s = accept_one(l);
		assert(readable(s, buf, sizeof(buf)) == 5 && memcmp(buf, "hello", 5) == 0);
		close(s); close(c);
	}

	/* CONNECT_RESUME_ON_READ_WRITE on a blocking socket: 0 at once, still blocking;
	 * the first write waits for the handshake and goes through */
	c = socket(AF_INET, SOCK_STREAM, 0); cid = 777;
	assert(sys_connectx(c, &ep, SAE_ASSOCID_ANY, CONNECT_RESUME_ON_READ_WRITE, NULL, 0, NULL, &cid) == 0 && cid == 1);
	assert((fcntl(c, F_GETFL) & O_NONBLOCK) == 0);
	assert(write(c, "z", 1) == 1);
	s = accept_one(l);
	assert(readable(s, buf, sizeof(buf)) == 1 && buf[0] == 'z');
	close(s); close(c);

	/* non-blocking: EINPROGRESS with connection id 1 */
	c = socket(AF_INET, SOCK_STREAM, 0); fcntl(c, F_SETFL, O_NONBLOCK); cid = 777; len = 777;
	assert(sys_connectx(c, &ep, SAE_ASSOCID_ANY, 0, NULL, 0, &len, &cid) == -BSD_EINPROGRESS && cid == 1 && len == 0);
	{ struct pollfd p = { c, POLLOUT, 0 }; assert(poll(&p, 1, 2000) == 1 && peer(c) == 0); }
	s = accept_one(l); close(s); close(c);
	/* ... with data: EINPROGRESS, connection id 0; Linux cannot queue data before the
	 * handshake, so *len says nothing was taken (macOS queues it and says 5) */
	c = socket(AF_INET, SOCK_STREAM, 0); fcntl(c, F_SETFL, O_NONBLOCK); cid = 777; len = 777;
	assert(sys_connectx(c, &ep, SAE_ASSOCID_ANY, 0, &io, 1, &len, &cid) == -BSD_EINPROGRESS && cid == 0 && len == 0);
	s = accept_one(l); close(s); close(c);
	/* ... CONNECT_RESUME_ON_READ_WRITE: 0 */
	c = socket(AF_INET, SOCK_STREAM, 0); fcntl(c, F_SETFL, O_NONBLOCK); cid = 777;
	assert(sys_connectx(c, &ep, SAE_ASSOCID_ANY, CONNECT_RESUME_ON_READ_WRITE, NULL, 0, NULL, &cid) == 0 && cid == 1);
	assert((fcntl(c, F_GETFL) & O_NONBLOCK) != 0);
	s = accept_one(l); close(s); close(c);

	/* unknown flags and association ids are ignored */
	c = socket(AF_INET, SOCK_STREAM, 0);
	assert(sys_connectx(c, &ep, 5, 0x100, NULL, 0, NULL, &cid) == 0 && cid == 1);
	s = accept_one(l); close(s); close(c);

	/* argument errors leave *len and the connection id alone */
	c = socket(AF_INET, SOCK_STREAM, 0); cid = 777; len = 777;
	assert(sys_connectx(c, NULL, 0, 0, NULL, 0, &len, &cid) == -BSD_EINVAL && cid == 777 && len == 777);
	{
		sa_endpoints_t e = ep; e.sae_dstaddr = NULL;
		assert(sys_connectx(c, &e, 0, 0, NULL, 0, &len, &cid) == -BSD_EINVAL && cid == 777);
		e = ep; e.sae_dstaddrlen = 1;
		assert(sys_connectx(c, &e, 0, 0, NULL, 0, &len, &cid) == -BSD_EINVAL && cid == 777);
		e = ep; e.sae_dstaddrlen = 256;
		assert(sys_connectx(c, &e, 0, 0, NULL, 0, &len, &cid) == -BSD_ENAMETOOLONG && cid == 777);
		e = ep; e.sae_srcaddr = (const struct sockaddr*) &a; e.sae_srcaddrlen = 0;
		assert(sys_connectx(c, &e, 0, 0, NULL, 0, &len, &cid) == -BSD_EINVAL && cid == 777);
	}
	assert(sys_connectx(c, &ep, 0, 0, &io, 1, NULL, &cid) == -BSD_EINVAL && cid == 777);
	assert(sys_connectx(c, &ep, 0, 0, &io, 0, &len, &cid) == -BSD_EINVAL && len == 777);
	assert(sys_connectx(c, &ep, 0, 0, &io, 1025, &len, &cid) == -BSD_EINVAL && len == 777);
	{ int p[2]; assert(pipe(p) == 0);
	  assert(sys_connectx(p[0], &ep, 0, 0, NULL, 0, &len, &cid) == -BSD_ENOTSOCK && cid == 777);
	  close(p[0]); close(p[1]); }
	assert(sys_connectx(987, &ep, 0, 0, NULL, 0, &len, &cid) == -BSD_EBADF && cid == 777);
	/* an IPv6 destination on an IPv4 socket */
	{
		struct bsd_in6 d6 = { sizeof(d6), 30, a.port };
		sa_endpoints_t e = ep; e.sae_dstaddr = (const struct sockaddr*) &d6; e.sae_dstaddrlen = sizeof(d6);
		d6.addr[15] = 1;
		assert(sys_connectx(c, &e, 0, 0, NULL, 0, &len, &cid) == -BSD_EAFNOSUPPORT && cid == 0 && len == 0);
	}
	close(c);

	/* a refused connect: ECONNREFUSED, the handshake was started (id 1) */
	{
		struct bsd_in closed;
		int t = listener(SOCK_STREAM, &closed);
		sa_endpoints_t e = ep; e.sae_dstaddr = (const struct sockaddr*) &closed;
		close(t);
		c = socket(AF_INET, SOCK_STREAM, 0); cid = 777; len = 777;
		assert(sys_connectx(c, &e, 0, 0, NULL, 0, &len, &cid) == -BSD_ECONNREFUSED && cid == 1 && len == 0);
		close(c);
	}

	/* a source address, a scope to the loopback interface, a missing interface */
	{
		struct bsd_in src = a; src.port = 0;
		sa_endpoints_t e = ep; e.sae_srcaddr = (const struct sockaddr*) &src; e.sae_srcaddrlen = sizeof(src);
		c = socket(AF_INET, SOCK_STREAM, 0);
		assert(sys_connectx(c, &e, 0, 0, NULL, 0, NULL, &cid) == 0 && cid == 1);
		s = accept_one(l); close(s); close(c);
		e = ep; e.sae_srcif = if_nametoindex("lo");
		assert(e.sae_srcif > 0);
		c = socket(AF_INET, SOCK_STREAM, 0);
		assert(sys_connectx(c, &e, 0, 0, NULL, 0, NULL, &cid) == 0);
		{ char dev[IFNAMSIZ] = ""; socklen_t dl = sizeof(dev);
		  assert(getsockopt(c, SOL_SOCKET, SO_BINDTODEVICE, dev, &dl) == 0 && strcmp(dev, "lo") == 0); }
		s = accept_one(l); close(s); close(c);
		e.sae_srcif = 99999;
		c = socket(AF_INET, SOCK_STREAM, 0); cid = 777;
		assert(sys_connectx(c, &e, 0, 0, NULL, 0, NULL, &cid) == -BSD_ENXIO && cid == 0);
		close(c);
	}

	/* UNIX and listening sockets have no connectx: EOPNOTSUPP, id 0 written */
	c = socket(AF_UNIX, SOCK_STREAM, 0); cid = 777;
	assert(sys_connectx(c, &ep, 0, 0, NULL, 0, NULL, &cid) == -BSD_EOPNOTSUPP && cid == 0);
	close(c);
	cid = 777;
	assert(sys_connectx(l, &ep, 0, 0, NULL, 0, NULL, &cid) == -BSD_EOPNOTSUPP && cid == 0);

	/* IPv6 loopback, when the host has it */
	c = socket(AF_INET6, SOCK_STREAM, 0);
	if (c >= 0) {
		struct sockaddr_in6 h = { .sin6_family = AF_INET6, .sin6_addr = IN6ADDR_LOOPBACK_INIT };
		socklen_t hl = sizeof(h);
		int l6 = socket(AF_INET6, SOCK_STREAM, 0);
		if (bind(l6, (struct sockaddr*) &h, sizeof(h)) == 0) {
			struct bsd_in6 d6 = { sizeof(d6), 30 };
			sa_endpoints_t e = ep;
			assert(getsockname(l6, (struct sockaddr*) &h, &hl) == 0 && listen(l6, 4) == 0);
			d6.port = h.sin6_port; d6.addr[15] = 1;
			e.sae_dstaddr = (const struct sockaddr*) &d6; e.sae_dstaddrlen = sizeof(d6);
			assert(sys_connectx(c, &e, 0, 0, &io, 1, &len, &cid) == 0 && cid == 1 && len == 5);
			s = accept_one(l6);
			assert(readable(s, buf, sizeof(buf)) == 5);
			close(s);
		}
		close(l6); close(c);
	}
'''))

    def test_connectx_udp_and_disconnectx_match_macos(self):
        self.run_c(self.connectx_program(r'''
	/* UDP: connected at once, id 1; again is fine; data is sent */
	{
		int ul = listener(SOCK_DGRAM, &u);
		sa_endpoints_t e = ep; e.sae_dstaddr = (const struct sockaddr*) &u;
		c = socket(AF_INET, SOCK_DGRAM, 0); cid = 777; len = 777;
		assert(sys_connectx(c, &e, 0, 0, NULL, 0, &len, &cid) == 0 && cid == 1 && len == 0 && peer(c) == 0);
		assert(sys_connectx(c, &e, 0, 0, NULL, 0, NULL, &cid) == 0);
		/* disconnectx: the association is gone; again is ENOTCONN */
		assert(sys_disconnectx(c, SAE_ASSOCID_ANY, SAE_CONNID_ANY) == 0 && peer(c) == ENOTCONN);
		assert(sys_disconnectx(c, SAE_ASSOCID_ANY, SAE_CONNID_ANY) == -BSD_ENOTCONN);
		close(c);
		c = socket(AF_INET, SOCK_DGRAM, 0); cid = 777; len = 777;
		assert(sys_connectx(c, &e, 0, CONNECT_RESUME_ON_READ_WRITE, &io, 1, &len, &cid) == 0 && cid == 1 && len == 5);
		assert(readable(ul, buf, sizeof(buf)) == 5 && memcmp(buf, "hello", 5) == 0);
		assert(sys_disconnectx(c, SAE_ASSOCID_ALL, 7) == 0);
		close(c); close(ul);
	}

	/* TCP: the peer reads end of file; again, and without a connection, succeeds */
	c = socket(AF_INET, SOCK_STREAM, 0);
	assert(sys_connectx(c, &ep, 0, 0, NULL, 0, NULL, &cid) == 0);
	s = accept_one(l);
	assert(sys_disconnectx(c, SAE_ASSOCID_ANY, 7) == 0);
	assert(readable(s, buf, sizeof(buf)) == 0);
	assert(write(c, "q", 1) < 0 && errno == EPIPE);
	assert(sys_disconnectx(c, SAE_ASSOCID_ANY, SAE_CONNID_ANY) == 0);
	close(s); close(c);
	c = socket(AF_INET, SOCK_STREAM, 0);
	assert(sys_disconnectx(c, SAE_ASSOCID_ANY, SAE_CONNID_ANY) == 0);
	/* an association id other than ANY or ALL */
	assert(sys_disconnectx(c, 5, SAE_CONNID_ANY) == -BSD_EINVAL);
	close(c);

	/* UNIX: EOPNOTSUPP; a pipe ENOTSOCK; a closed descriptor EBADF */
	{ int sv[2]; assert(socketpair(AF_UNIX, SOCK_STREAM, 0, sv) == 0);
	  assert(sys_disconnectx(sv[0], 0, 0) == -BSD_EOPNOTSUPP); close(sv[0]); close(sv[1]); }
	{ int p[2]; assert(pipe(p) == 0);
	  assert(sys_disconnectx(p[0], 0, 0) == -BSD_ENOTSOCK); close(p[0]); close(p[1]); }
	assert(sys_disconnectx(987, 0, 0) == -BSD_EBADF);
'''))

    # --- SO_NOSIGPIPE -----------------------------------------------------------------

    def test_nosigpipe_follows_every_descriptor_path(self):
        pins = {
            WRITE_C: ['if (darling_nosigpipe_fd(fd))\n\t{\n\t\tlong sent = darling_nosigpipe_write(fd, mem,'],
            WRITEV_C: ['if (darling_nosigpipe_fd(fd))\n\t{\n\t\tlong sent = darling_nosigpipe_writev(fd, iovp, len);'],
            SENDTO_C: ['if (darling_nosigpipe_fd(fd))\n\t\tlinux_flags |= LINUX_MSG_NOSIGNAL;'],
            SENDMSG_C: ['if (darling_nosigpipe_fd(socket))\n\t\tlinux_flags |= LINUX_MSG_NOSIGNAL;'],
            CLOSE_C: ['darling_nosigpipe_forget(fd);\n\n\tif (kqueue_close(fd)) {',
                      'darling_nosigpipe_forget(fd);\n\tret = LINUX_SYSCALL1(__NR_close, fd);'],
            DUP_C: ['kqueue_dup(fd, ret);\n\t\tdarling_nosigpipe_copy(fd, ret);'],
            DUP2_C: ['kqueue_dup(fd_from, fd_to);\n\t\tdarling_nosigpipe_copy(fd_from, fd_to);'],
            FCNTL_C: ['kqueue_dup(fd, ret);\n\t\t\tdarling_nosigpipe_copy(fd, ret);'],
            ACCEPT_C: ['darling_nosigpipe_copy(fd, ret);'],
            SOCKET_C: ['darling_nosigpipe_copy(-1, ret);'],
            SOCKETPAIR_C: ['darling_nosigpipe_copy(-1, sv[0]);', 'darling_nosigpipe_copy(-1, sv[1]);'],
            SETSOCKOPT_C: ['if (level == BSD_SOL_SOCKET && optname == BSD_SO_NOSIGNAL)\n\t\t'
                           'return darling_nosigpipe_setsockopt(fd, optval, optlen);'],
            GETSOCKOPT_C: ['if (level == BSD_SOL_SOCKET && optname == BSD_SO_NOSIGNAL)\n\t\t'
                           'return darling_nosigpipe_getsockopt(fd, optval, optlen);'],
            DUCT_C: ['if (flags & BSD_MSG_NOSIGNAL)\n\t\toflags |= LINUX_MSG_NOSIGNAL;'],
            DUCT_H: ['#define BSD_MSG_NOSIGNAL    0x80000'],
        }
        for path, needles in pins.items():
            source = self.patched('xnu', path)
            for needle in needles:
                self.assertIn(needle, source, path)
        # the guarded-descriptor check still comes first in close
        close = sources.function(self.patched('xnu', CLOSE_C), 'sys_close_nocancel')
        self.assertLess(close.index('guard_table_check'), close.index('darling_nosigpipe_forget'))
        # the routing socket's write still comes first
        write = sources.function(self.patched('xnu', WRITE_C), 'sys_write_nocancel')
        self.assertLess(write.index('darling_route_socket_write'), write.index('darling_nosigpipe_write'))
        # the option is answered before the generic conversion
        for path, name in ((SETSOCKOPT_C, 'sys_setsockopt'), (GETSOCKOPT_C, 'sys_getsockopt')):
            body = sources.function(self.patched('xnu', path), name)
            self.assertLess(body.index('BSD_SO_NOSIGNAL'), body.index('sockopt_bsd_to_linux'))

    def test_nosigpipe_write_send_and_getsockopt_match_macos(self):
        header = guarded(self.patched('xnu', NOSIGPIPE_H), 'NETWORK_NOSIGPIPE_H')
        nosigpipe = bsd_names(strip_includes(self.patched('xnu', NOSIGPIPE_C)))
        write = bsd_names(sources.function(self.patched('xnu', WRITE_C), 'sys_write_nocancel'))
        writev = bsd_names(sources.function(self.patched('xnu', WRITEV_C), 'sys_writev_nocancel'))
        sendto = bsd_names(sources.function(self.patched('xnu', SENDTO_C), 'sys_sendto_nocancel'))
        sendmsg = bsd_names(sources.function(self.patched('xnu', SENDMSG_C), 'sys_sendmsg_nocancel'))
        flags = sources.function(self.patched('xnu', DUCT_C), 'msgflags_bsd_to_linux')
        self.run_c(PRELUDE + self.support() + header + nosigpipe + r'''
/* what the send paths need besides the option */
#define DARLING_ROUTE_NOT_SOCKET (-0x7fff0000L)
static int darling_route_socket_count = 0;
static long darling_route_socket_write(int fd, const void* buf, int len) { assert(!"no routing socket"); return 0; }
struct sockaddr_fixup { union { unsigned short linux_family; struct { unsigned char bsd_length, bsd_family; }; };
	union { char sun_path[104]; }; };
static unsigned long sockaddr_fixup_size_from_bsd(const void* a, int l) { return l; }
static int sockaddr_fixup_from_bsd(struct sockaddr_fixup* o, const void* a, int l) { assert(!"no address"); return 0; }
int sfamily_bsd_to_linux(int family) { return family; }
int socket_level_bsd_to_linux(int level) { return level; }
''' + flags + write + writev + sendto + sendmsg + r'''
static volatile int sigpipes;
static void on_sigpipe(int s) { sigpipes++; }
static int broken(int on)
{
	int sv[2];
	assert(socketpair(AF_UNIX, SOCK_STREAM, 0, sv) == 0);
	assert(darling_nosigpipe_setsockopt(sv[0], &on, sizeof(on)) == 0);
	close(sv[1]);
	sigpipes = 0;
	return sv[0];
}
int main(void)
{
	int fd, value, length, p[2];
	short small;
	char byte = 'x';
	struct iovec io = { &byte, 1 };
	struct bsd_msghdr msg = { 0 };
	msg.msg_iov = &io; msg.msg_iovlen = 1;
	signal(SIGPIPE, on_sigpipe);

	/* Nothing is looked up until a socket gets the option. */
	assert(darling_nosigpipe_used == 0 && darling_nosigpipe_fd(0) == 0);

	/* get/set as macOS answers them */
	fd = broken(0);
	value = -1; length = sizeof(value);
	assert(darling_nosigpipe_getsockopt(fd, &value, &length) == 0 && value == 0 && length == 4);
	value = 5;
	assert(darling_nosigpipe_setsockopt(fd, &value, sizeof(value)) == 0);
	value = -1; length = 8;
	assert(darling_nosigpipe_getsockopt(fd, &value, &length) == 0 && value == 1 && length == 4);
	small = 0; length = sizeof(small);
	assert(darling_nosigpipe_getsockopt(fd, &small, &length) == 0 && small == 1 && length == 2);
	assert(darling_nosigpipe_setsockopt(fd, &small, sizeof(small)) == -BSD_EINVAL);
	assert(darling_nosigpipe_setsockopt(fd, NULL, 4) == -BSD_EFAULT);
	length = -1;
	assert(darling_nosigpipe_getsockopt(fd, &value, &length) == -BSD_EINVAL);
	assert(darling_nosigpipe_getsockopt(fd, &value, NULL) == -BSD_EFAULT);
	value = 0;
	assert(darling_nosigpipe_setsockopt(fd, &value, sizeof(value)) == 0);
	length = sizeof(value);
	assert(darling_nosigpipe_getsockopt(fd, &value, &length) == 0 && value == 0);
	assert(pipe(p) == 0);
	value = 1;
	assert(darling_nosigpipe_setsockopt(p[1], &value, sizeof(value)) == -BSD_ENOTSOCK);
	assert(darling_nosigpipe_getsockopt(p[1], &value, &length) == -BSD_ENOTSOCK);
	assert(darling_nosigpipe_setsockopt(987, &value, sizeof(value)) == -BSD_EBADF);

	/* Without the option a broken connection raises SIGPIPE, as on macOS ... */
	assert(sys_write_nocancel(fd, &byte, 1) == -BSD_EPIPE && sigpipes == 1);
	close(fd);
	/* ... unless send asks for MSG_NOSIGNAL (macOS's 0x80000) */
	fd = broken(0);
	assert(sys_sendto_nocancel(fd, &byte, 1, 0x80000, NULL, 0) == -BSD_EPIPE && sigpipes == 0);
	close(fd);

	/* With it: EPIPE and no SIGPIPE from write, writev, send, sendto and sendmsg */
	fd = broken(1);
	assert(darling_nosigpipe_used == 1 && darling_nosigpipe_fd(fd) == 1);
	assert(sys_write_nocancel(fd, &byte, 1) == -BSD_EPIPE);
	assert(sys_writev_nocancel(fd, &io, 1) == -BSD_EPIPE);
	assert(sys_sendto_nocancel(fd, &byte, 1, 0, NULL, 0) == -BSD_EPIPE);
	assert(sys_sendmsg_nocancel(fd, &msg, 0) == -BSD_EPIPE);
	assert(sigpipes == 0);
	/* writev's limit stays EINVAL */
	assert(sys_writev_nocancel(fd, &io, 1025) == -BSD_EINVAL);

	/* a dup shares it; close forgets it */
	{
		int d = dup(fd);
		darling_nosigpipe_copy(fd, d);
		assert(sys_write_nocancel(d, &byte, 1) == -BSD_EPIPE && sigpipes == 0);
		darling_nosigpipe_forget(d);
		close(d);
		assert(darling_nosigpipe_fd(d) == 0 && darling_nosigpipe_fd(fd) == 1);
	}
	/* a new socket on a reused number starts without it */
	darling_nosigpipe_forget(fd);
	close(fd);
	assert(darling_nosigpipe_fd(fd) == 0);

	/* Data still flows on a healthy socket with the option. */
	{
		int sv[2], one = 1;
		char got[4];
		assert(socketpair(AF_UNIX, SOCK_STREAM, 0, sv) == 0);
		assert(darling_nosigpipe_setsockopt(sv[0], &one, sizeof(one)) == 0);
		assert(sys_write_nocancel(sv[0], "ab", 2) == 2 && sys_writev_nocancel(sv[0], &io, 1) == 1);
		assert(read(sv[1], got, sizeof(got)) == 3 && memcmp(got, "abx", 3) == 0);
		close(sv[0]); close(sv[1]);
	}

	/* A stale bit on a descriptor that is no longer a socket: written as before (a
	 * pipe raises SIGPIPE on macOS too) and forgotten. */
	close(p[0]);
	darling_nosigpipe_set(p[1], 1);
	assert(sys_write_nocancel(p[1], &byte, 1) == -BSD_EPIPE && sigpipes == 1);
	assert(darling_nosigpipe_fd(p[1]) == 0);
	close(p[1]);

	/* Descriptors past the first 65536 get their own chunk. */
	{
		struct rlimit r;
		int sv[2], one = 1, high;
		assert(getrlimit(RLIMIT_NOFILE, &r) == 0);
		if (r.rlim_max > 70001) {
			r.rlim_cur = 70001;
			assert(setrlimit(RLIMIT_NOFILE, &r) == 0);
			assert(socketpair(AF_UNIX, SOCK_STREAM, 0, sv) == 0);
			high = dup2(sv[0], 70000);
			assert(high == 70000);
			assert(darling_nosigpipe_setsockopt(high, &one, sizeof(one)) == 0 && darling_nosigpipe_fd(high) == 1);
			assert(darling_nosigpipe_fd(high - 65536) == 0);
			close(sv[1]); sigpipes = 0;
			assert(sys_write_nocancel(high, &byte, 1) == -BSD_EPIPE && sigpipes == 0);
			darling_nosigpipe_forget(high);
			assert(darling_nosigpipe_fd(high) == 0);
			close(high); close(sv[0]);
		}
	}
	return 0;
}
''')

    # --- IPv6 interface ioctls --------------------------------------------------------

    def test_ipv6_ioctls_are_dispatched_first(self):
        ioctl = self.patched('xnu', IOCTL_C)
        self.assertIn('IOCTL_STEP(handle_socket_in6(fd, cmd, arg, &retval));\n'
                      '\tIOCTL_STEP(handle_socket(fd, cmd, arg, &retval));', ioctl)
        source = self.patched('xnu', IOCTL_SOCKET_C)
        self.assertIn('#include <netinet6/nd6.h>', source)
        # the existing interface requests are untouched
        self.assertNotIn('SIOCGIFAFLAG_IN6', sources.function(source, 'names_interface'))
        # address flags and lifetimes come from the netlink address dump
        route = self.patched('xnu', ROUTE_C)
        parse = sources.function(route, 'lolif_add_addr')
        self.assertIn('if (atype == LOLIF_IFA_FLAGS && alen >= 8)', parse)
        self.assertIn('else if (atype == LOLIF_IFA_CACHEINFO && alen >= 4 + 16)', parse)
        find = sources.function(route, 'darling_ifaddr6_find')
        self.assertIn('lolif_dump(fd, LOLIF_RTM_GETADDR, NULL, addrs,', find)
        self.assertIn('LINUX_SYSCALL(__NR_munmap, addrs, size);', find)
        # nd6.h's layout, as the guest's ifconfig passes it
        nd6 = self.patched('xnu', ND6_H)
        self.assertRegex(nd6, r'struct\s+in6_ondireq \{\n\tchar ifname\[IFNAMSIZ\];\n\tstruct \{\n'
                              r'\t\tu_int32_t linkmtu;')
        self.assertRegex(nd6, r'#define ND6_IFF_IFDISABLED\s+0x8\b')

    def test_ipv6_ioctls_match_macos(self):
        route = self.patched('xnu', ROUTE_C)
        header = names.header_body(self.patched('xnu', ROUTE_H))
        section = names.between(route, '// BEGIN interface names', '// END interface names')
        match = sources.function(route, 'darling_ifaddr6_match')
        source = self.patched('xnu', IOCTL_SOCKET_C)
        # the IPv6 section stands before the interface-name handlers, so that
        # test_ifmedia's "everything after case SIOCGIFMEDIA" stays that handler
        tail = names.between(source, '// darling-lol: the IPv6 requests macOS',
                             '// darling-lol: the requests answered here that name an interface')
        self.assertLess(source.index('// darling-lol: the IPv6 requests macOS'), source.index('case SIOCGIFMEDIA:'))
        nd6 = self.patched('xnu', ND6_H)
        ondireq = re.search(r'^struct\s+in6_ondireq \{.*?^\};', nd6, re.M | re.S).group(0)
        nd_flags = '\n'.join(re.findall(r'^#define ND6_IFF_(?:PERFORMNUD|DAD)\s.*$', nd6, re.M))
        in6_var = self.patched('xnu', 'bsd/netinet6/in6_var.h')
        iff = '\n'.join(re.findall(r'^#define IN6_IFF_(?:TENTATIVE|DUPLICATED|DEPRECATED|AUTOCONF|TEMPORARY|DYNAMIC|'
                                   r'OPTIMISTIC|SECURED)\s.*$', in6_var, re.M))
        self.run_c(PRELUDE + names.NETLINK + header + section + names.HOST_LINKS + match + r'''
#include <sys/syscall.h>
#include <time.h>
#define IOCTL_HANDLED 1
#define IOCTL_PASS 0
#define LINUX_IFNAMSIZ 16
#define BSD_AF_INET6 30
typedef uint32_t u_int32_t;
typedef uint8_t u_int8_t;
/* Darwin's layouts (LP64): sockaddr_in6 with sin6_len, in6_ifreq's union (not the
 * host's struct ifreq macros) */
#undef ifr_name
#undef ifr_addr
struct bsd_sockaddr_in6 { uint8_t sin6_len, sin6_family; uint16_t sin6_port; uint32_t sin6_flowinfo;
	struct { unsigned char bytes[16]; } sin6_addr; uint32_t sin6_scope_id; };
struct in6_addrlifetime { long ia6t_expire, ia6t_preferred; uint32_t ia6t_vltime, ia6t_pltime; };
struct in6_ifreq { char ifr_name[IFNAMSIZ];
	union { struct bsd_sockaddr_in6 ifru_addr; int ifru_flags6; struct in6_addrlifetime ifru_lifetime; char pad[272]; } ifr_ifru; };
#define ifr_addr ifr_ifru.ifru_addr
#define sockaddr_in6 bsd_sockaddr_in6
#undef AF_INET6
#define AF_INET6 BSD_AF_INET6
''' + ondireq + '\n' + nd_flags + '\n' + iff + r'''
#define SIOCGIFAFLAG_IN6 0xc1206949
#define SIOCGIFINFO_IN6 0xc030694c
#define SIOCGIFALIFETIME_IN6 0xc1206951
struct linux_ifreq { char lifr_name[LINUX_IFNAMSIZ]; union { int lifr_mtu; char pad[24]; }; };
static int errno_linux_to_bsd(long ret) { return (int) ret; }
#define LINUX_SYSCALL(nr, ...) host_##nr(__VA_ARGS__)
static long host___NR_getsockopt(int fd, int level, int name, void* value, int* length)
{
	socklen_t size = *length;
	int ret = getsockopt(fd, level, name, value, &size);
	*length = size;
	return ret < 0 ? -errno : ret;
}
static long host___NR_read(int fd, void* buf, unsigned long size) { long r = read(fd, buf, size); return r < 0 ? -errno : r; }
static long host___NR_clock_gettime(int clock, void* ts) { return clock_gettime(clock, ts) < 0 ? -errno : 0; }
static int fake_index_calls;
static long __real_ioctl(int fd, int cmd, void* arg) { fake_index_calls++; return -ENODEV; }
/* /proc/sys/net/ipv6 lives in a directory made here */
static char root[64];
static long sys_open_nocancel(const char* path, int flags, unsigned int mode)
{
	char full[256];
	assert(strncmp(path, "/proc/sys/net/ipv6/", 19) == 0);
	snprintf(full, sizeof(full), "%s%s", root, path);
	int fd = open(full, O_RDONLY);
	return fd < 0 ? -errno : fd;
}
static long close_internal(int fd) { return close(fd); }
static int load_calls;
static struct darling_ifmap host_map;
int darling_ifmap_load(struct darling_ifmap* map, const char* default_ifname)
{
	assert(default_ifname == NULL);
	load_calls++;
	*map = host_map;
	return 0;
}
/* the RTM_GETADDR dump: struct ifaddrmsg, IFA_ADDRESS, IFA_FLAGS, IFA_CACHEINFO */
static void addr6(int index, int prefixlen, const char* text, unsigned int flags, unsigned int pref, unsigned int valid)
{
	int start = nl_len;
	unsigned char address[16];
	unsigned int cache[4] = { pref, valid, 100, 200 };
	assert(inet_pton(10 /* Linux AF_INET6 */, text, address) == 1);
	put32(0); put16(20 /* RTM_NEWADDR */); put16(2); put32(2); put32(0);
	nl[nl_len++] = 10; nl[nl_len++] = prefixlen; nl[nl_len++] = flags & 0xff; nl[nl_len++] = 0;
	put32(index);
	attr(1 /* IFA_ADDRESS */, address, 16);
	attr(8 /* IFA_FLAGS */, &flags, 4);
	if (pref || valid)
		attr(6 /* IFA_CACHEINFO */, cache, 16);
	*(unsigned int*) (nl + start) = nl_len - start;
}
static struct darling_ifaddrs host_addrs;
int darling_ifaddr6_find(int index, const unsigned char* addr, struct darling_ifaddr* found)
{
	return darling_ifaddr6_match(&host_addrs, index, addr, found);
}
static void put_file(const char* section, const char* name, const char* key, const char* value)
{
	char path[256];
	snprintf(path, sizeof(path), "%s/proc/sys/net/ipv6/%s/%s", root, section, name);
	char cmd[300]; snprintf(cmd, sizeof(cmd), "mkdir -p '%s'", path); assert(system(cmd) == 0);
	snprintf(path + strlen(path), sizeof(path) - strlen(path), "/%s", key);
	FILE* f = fopen(path, "w"); assert(f); fputs(value, f); fclose(f);
}
''' + tail + r'''
static struct in6_ifreq req(const char* name, const char* text, uint32_t scope)
{
	struct in6_ifreq r;
	memset(&r, 0, sizeof(r));
	strcpy(r.ifr_name, name);
	r.ifr_addr.sin6_len = sizeof(r.ifr_addr);
	r.ifr_addr.sin6_family = BSD_AF_INET6;
	r.ifr_addr.sin6_scope_id = scope;
	assert(inet_pton(10, text, r.ifr_addr.sin6_addr.bytes) == 1);
	return r;
}
static int aflag(int fd, const char* name, const char* text, uint32_t scope, int* flags)
{
	struct in6_ifreq r = req(name, text, scope);
	int ret = 99;
	assert(handle_socket_in6(fd, SIOCGIFAFLAG_IN6, &r, &ret) == IOCTL_HANDLED);
	assert(strcmp(r.ifr_name, name) == 0);
	*flags = r.ifr_ifru.ifru_flags6;
	return ret;
}
int main(void)
{
	int s6 = socket(10 /* Linux AF_INET6 */, SOCK_DGRAM, 0), s4 = socket(AF_INET, SOCK_DGRAM, 0), p[2];
	int ret, flags, overflow = 0;
	struct in6_ifreq r;
	struct in6_ondireq nd;
	time_t now = time(NULL);

	assert(s6 >= 0 && s4 >= 0 && pipe(p) == 0);
	strcpy(root, "/tmp/lolin6.XXXXXX");
	assert(mkdtemp(root) != NULL);
	load(&host_map, "wlo1"); /* lo0 = lo (1), en0 = wlo1 (3), en1 = enp6s0 (2), utun0 = tailscale0 (5) */
	reset();
	addr6(1, 128, "::1", 0x80, 0, 0);                                    /* permanent */
	addr6(3, 64, "fe80::5", 0x80 | 0x800, 0, 0);                         /* stable-privacy link-local */
	addr6(3, 64, "2001:db8::5", 0x100 | 0x800, 1800, 3600);             /* SLAAC, stable privacy */
	addr6(3, 64, "2001:db8::6", 0x01, 600, 3600);                        /* temporary */
	addr6(3, 64, "2001:db8::7", 0x20, 0, 3600);                          /* deprecated */
	addr6(3, 128, "2001:db8::8", 0x00, 1800, 3600);                      /* a DHCPv6 lease */
	addr6(3, 64, "2001:db8::9", 0x80 | 0x40, 0, 0);                      /* tentative */
	addr6(3, 64, "2001:db8::a", 0x80 | 0x08, 0, 0);                      /* duplicated */
	addr6(3, 64, "2001:db8::b", 0x80 | 0x04, 0, 0);                      /* optimistic */
	addr6(5, 64, "fe80::7", 0x80, 0, 0);
	control_msg(3);
	assert(lolif_parse(NULL, &host_addrs, nl, nl_len, &overflow) == 1 && host_addrs.count == 10);

	/* SIOCGIFAFLAG_IN6 */
	assert(aflag(s6, "lo0", "::1", 0, &flags) == 0 && flags == 0);
	assert(aflag(s6, "en0", "fe80::5", 0, &flags) == 0 && flags == IN6_IFF_SECURED);
	assert(aflag(s6, "en0", "fe80::5", 3, &flags) == 0);                 /* getifaddrs' scope id */
	assert(aflag(s6, "en0", "fe80:3::5", 0, &flags) == 0);               /* KAME's embedded scope */
	assert(aflag(s6, "en0", "fe80::5", 9, &flags) == -EINVAL);
	assert(aflag(s6, "en0", "fe80:9::5", 0, &flags) == -EINVAL);
	assert(aflag(s6, "en0", "2001:db8::5", 0, &flags) == 0 && flags == (IN6_IFF_AUTOCONF | IN6_IFF_SECURED));
	assert(aflag(s6, "en0", "2001:db8::6", 0, &flags) == 0 && flags == (IN6_IFF_AUTOCONF | IN6_IFF_TEMPORARY));
	assert(aflag(s6, "en0", "2001:db8::7", 0, &flags) == 0 && flags == (IN6_IFF_AUTOCONF | IN6_IFF_DEPRECATED));
	assert(aflag(s6, "en0", "2001:db8::8", 0, &flags) == 0 && flags == IN6_IFF_DYNAMIC);
	assert(aflag(s6, "en0", "2001:db8::9", 0, &flags) == 0 && flags == IN6_IFF_TENTATIVE);
	assert(aflag(s6, "en0", "2001:db8::a", 0, &flags) == 0 && flags == IN6_IFF_DUPLICATED);
	assert(aflag(s6, "en0", "2001:db8::b", 0, &flags) == 0 && flags == IN6_IFF_OPTIMISTIC);
	assert(aflag(s6, "utun0", "fe80::7", 5, &flags) == 0 && flags == 0);
	/* not on that interface, or not IPv6 */
	assert(aflag(s6, "en0", "::1", 0, &flags) == -EADDRNOTAVAIL);
	assert(aflag(s6, "lo0", "::2", 0, &flags) == -EADDRNOTAVAIL);
	r = req("lo0", "::1", 0); r.ifr_addr.sin6_family = 2;
	assert(handle_socket_in6(s6, SIOCGIFAFLAG_IN6, &r, &ret) == IOCTL_HANDLED && ret == -EADDRNOTAVAIL);
	/* unknown interfaces (a Linux name too), other families, other descriptors */
	assert(aflag(s6, "zz9", "::1", 0, &flags) == -ENXIO);
	assert(aflag(s6, "wlo1", "::1", 0, &flags) == -ENXIO);
	assert(aflag(s4, "lo0", "::1", 0, &flags) == -EOPNOTSUPP);
	assert(aflag(p[0], "lo0", "::1", 0, &flags) == -ENOTTY);
	assert(fake_index_calls == 0);

	/* SIOCGIFALIFETIME_IN6: forever is 0 and 0xffffffff; otherwise when it ends */
	r = req("lo0", "::1", 0);
	assert(handle_socket_in6(s6, SIOCGIFALIFETIME_IN6, &r, &ret) == IOCTL_HANDLED && ret == 0);
	assert(r.ifr_ifru.ifru_lifetime.ia6t_expire == 0 && r.ifr_ifru.ifru_lifetime.ia6t_preferred == 0);
	assert(r.ifr_ifru.ifru_lifetime.ia6t_vltime == 0xffffffff && r.ifr_ifru.ifru_lifetime.ia6t_pltime == 0xffffffff);
	r = req("en0", "2001:db8::5", 0);
	assert(handle_socket_in6(s6, SIOCGIFALIFETIME_IN6, &r, &ret) == IOCTL_HANDLED && ret == 0);
	assert(r.ifr_ifru.ifru_lifetime.ia6t_vltime == 3600 && r.ifr_ifru.ifru_lifetime.ia6t_pltime == 1800);
	assert(r.ifr_ifru.ifru_lifetime.ia6t_expire >= now + 3600 && r.ifr_ifru.ifru_lifetime.ia6t_expire <= now + 3602);
	assert(r.ifr_ifru.ifru_lifetime.ia6t_preferred >= now + 1800 && r.ifr_ifru.ifru_lifetime.ia6t_preferred <= now + 1802);
	r = req("en0", "2001:db8::99", 0);
	assert(handle_socket_in6(s6, SIOCGIFALIFETIME_IN6, &r, &ret) == IOCTL_HANDLED && ret == -EADDRNOTAVAIL);

	/* SIOCGIFINFO_IN6 from /proc/sys/net/ipv6 */
	put_file("conf", "wlo1", "disable_ipv6", "0\n");
	put_file("conf", "wlo1", "mtu", "1480\n");
	put_file("conf", "wlo1", "hop_limit", "64\n");
	put_file("neigh", "wlo1", "base_reachable_time_ms", "30000\n");
	put_file("neigh", "wlo1", "retrans_time_ms", "1000\n");
	put_file("conf", "tailscale0", "disable_ipv6", "1\n");
	put_file("conf", "lo", "disable_ipv6", "0\n");
	memset(&nd, 0x5a, sizeof(nd)); strcpy(nd.ifname, "en0");
	assert(handle_socket_in6(s6, SIOCGIFINFO_IN6, &nd, &ret) == IOCTL_HANDLED && ret == 0);
	assert(strcmp(nd.ifname, "en0") == 0);
	assert(nd.ndi.linkmtu == 1480 && nd.ndi.maxmtu == 1480 && nd.ndi.basereachable == 30000);
	assert(nd.ndi.reachable >= 14 && nd.ndi.reachable <= 44 && nd.ndi.retrans == 1000);
	assert(nd.ndi.flags == (ND6_IFF_PERFORMNUD | ND6_IFF_DAD) && nd.ndi.flags == 0x201);
	assert(nd.ndi.chlim == 64 && nd.ndi.receivedra == 0 && nd.ndi.collision_count == 0);
	/* IPv6 turned off: IFDISABLED; missing files: macOS's defaults and the link MTU */
	strcpy(nd.ifname, "utun0");
	assert(handle_socket_in6(s6, SIOCGIFINFO_IN6, &nd, &ret) == IOCTL_HANDLED && ret == 0);
	assert(nd.ndi.flags == 0x209 && nd.ndi.basereachable == 30000 && nd.ndi.retrans == 1000 && nd.ndi.chlim == 64);
	assert(nd.ndi.linkmtu == 1500);
	strcpy(nd.ifname, "lo0");
	assert(handle_socket_in6(s6, SIOCGIFINFO_IN6, &nd, &ret) == IOCTL_HANDLED && ret == 0 && nd.ndi.linkmtu == 65536);
	/* no IPv6 on the interface: EINVAL, which ifconfig does not print */
	strcpy(nd.ifname, "en1");
	assert(handle_socket_in6(s6, SIOCGIFINFO_IN6, &nd, &ret) == IOCTL_HANDLED && ret == -EINVAL);
	strcpy(nd.ifname, "zz9");
	assert(handle_socket_in6(s6, SIOCGIFINFO_IN6, &nd, &ret) == IOCTL_HANDLED && ret == -ENXIO);
	strcpy(nd.ifname, "lo0");
	assert(handle_socket_in6(s4, SIOCGIFINFO_IN6, &nd, &ret) == IOCTL_HANDLED && ret == -EOPNOTSUPP);

	/* other requests pass untouched and build no map; NULL is EFAULT */
	load_calls = 0;
	assert(handle_socket_in6(s6, 0xc0206911, &r, &ret) == IOCTL_PASS && load_calls == 0);
	assert(handle_socket_in6(s6, SIOCGIFAFLAG_IN6, NULL, &ret) == IOCTL_HANDLED && ret == -EFAULT);
	{ char cmd[100]; snprintf(cmd, sizeof(cmd), "rm -rf '%s'", root); system(cmd); }
	return 0;
}
''')


if __name__ == '__main__':
    unittest.main()
