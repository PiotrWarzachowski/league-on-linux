"""IPPROTO_TCP socket options behave as on macOS 15.5.

Darling passed TCP_NODELAY and TCP_MAXSEG through, mapped TCP_KEEPALIVE, TCP_KEEPINTVL
and TCP_KEEPCNT, and failed every other option with ENOTSUP, so `nc -z -G 2 127.0.0.1 1`
stopped with "TCP_CONNECTIONTIMEOUT: Operation not supported" where macOS reports the
closed port. helper/network/tcpopt.c now answers every option macOS knows.

Measured on the macOS 15.5 reference (a probe run there, no addresses kept):
- a fresh TCP socket reads TCP_NODELAY 0, TCP_MAXSEG 512, TCP_KEEPALIVE 7200,
  TCP_KEEPINTVL 75, TCP_KEEPCNT 8 and 0 for the others; TCP_FASTOPEN is ENOTSUP unless
  listening; an unknown option is ENOPROTOOPT;
- set to 1, TCP_NODELAY reads 4, TCP_NOPUSH 0x1000, TCP_NOOPT 8 (tcpcb flag bits),
  the others 1; TCP_MAXSEG 1 and TCP_FASTOPEN on a socket that is not listening are
  EINVAL, setting TCP_CONNECTION_INFO or TCP_INFO ENOPROTOOPT;
- 0 selects the keepalive defaults (7200, 75, 8); -1 is EINVAL except for the flag
  options; TCP_SENDMOREACKS and TCP_DISABLE_BLACKHOLE_DETECTION take 0 or 1, the
  adaptive timeouts 0..10, TCP_ECN_MODE 0..2; TCP_RXT_MINIMUM_TIMEOUT is capped at 300;
  TCP_KEEPALIVE and TCP_CONNECTIONTIMEOUT above 4294967 are EINVAL, while
  TCP_RXT_CONNDROPTIME 5000000 reads back 705032 (milliseconds wrap at 32 bits);
- a value shorter than an int is EINVAL, NULL EFAULT; a 2-byte read gets 2 bytes;
  a UDP socket is EINVAL, a UNIX socket EOPNOTSUPP (set), a pipe ENOTSOCK, a bad
  descriptor EBADF; TCP_MAXSEG takes 400 before a connection, not 1000 or 100;
- a listening socket takes TCP_FASTOPEN 0 or 1 (2 is EINVAL) and reads it back;
- TCP_CONNECTION_INFO is 112 bytes (state 4 and options 7 on a loopback connection,
  state 1 options 2 when listening, state 0 options 2 maxseg 512 unconnected), the
  private TCP_INFO 408 bytes with the same first word.

The patched C is compiled against the host and run on real loopback sockets. Never
starts Darling.
"""
import shutil
import unittest

import test_runtime_compatibility as sources
import test_socket_connectx as connectx
from test_socket_errors import bsd_names

EMU = connectx.EMU
TCPOPT_C = EMU + 'src/xnu_syscall/bsd/helper/network/tcpopt.c'
TCPOPT_H = EMU + 'include/xnu_syscall/bsd/helper/network/tcpopt.h'
SOCKOPT_H = EMU + 'include/conversion/network/getsockopt.h'
SOCKOPT_C = EMU + 'src/conversion/network/getsockopt.c'
CONNECT_C = EMU + 'src/xnu_syscall/bsd/impl/network/connect.c'


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class TcpOptionTests(unittest.TestCase):
    patched = sources.CompatibilityChecks.patched
    run_c = sources.CompatibilityChecks.run_c
    support = connectx.SocketChecks.support

    def test_tcp_level_is_answered_before_the_linux_conversion(self):
        for path, name, call in ((connectx.SETSOCKOPT_C, 'sys_setsockopt', 'darling_tcpopt_setsockopt'),
                                 (connectx.GETSOCKOPT_C, 'sys_getsockopt', 'darling_tcpopt_getsockopt')):
            body = sources.function(self.patched('xnu', path), name)
            self.assertIn('if (level == XNU_IPPROTO_TCP)\n\t\treturn ' + call + '(fd, optname, optval, optlen);', body)
            self.assertLess(body.index(call), body.index('sockopt_bsd_to_linux'))
        # the old mapping passed macOS numbers to Linux; it is no longer reached
        conversion = sources.function(self.patched('xnu', SOCKOPT_C), 'sockopt_bsd_to_linux')
        tcp = conversion[conversion.index('*level == XNU_IPPROTO_TCP'):]
        tcp = tcp[:tcp.index('else if')]
        self.assertIn('return -ENOPROTOOPT;', tcp)
        self.assertNotIn('LINUX_TCP_KEEPIDLE', tcp)
        connect = sources.function(self.patched('xnu', CONNECT_C), 'sys_connect_nocancel')
        self.assertLess(connect.index('armed = darling_tcpopt_connect_armed(fd, &saved);'),
                        connect.index('LINUX_SYS_CONNECT'))
        self.assertIn('if (armed)\n\t\tdarling_tcpopt_connect_end(fd, saved);', connect)
        cmake = self.patched('xnu', connectx.CMAKE)
        self.assertIn('\tsrc/xnu_syscall/bsd/helper/network/tcpopt.c\n', cmake)

    def test_options_match_macos(self):
        header = connectx.guarded(self.patched('xnu', TCPOPT_H), 'NETWORK_TCPOPT_H')
        names = connectx.guarded(self.patched('xnu', SOCKOPT_H), 'DARLING_CONVERSION_NETWORK_GETSOCKOPT')
        body = bsd_names(connectx.strip_includes(self.patched('xnu', TCPOPT_C)))
        self.run_c(connectx.PRELUDE + self.support() + names + header + body + MAIN)


MAIN = r'''
#define SET(fd, opt, v) set_int(fd, opt, v)
static long set_int(int fd, int opt, int v) { return darling_tcpopt_setsockopt(fd, opt, &v, sizeof(v)); }
static int got;
static long get_int(int fd, int opt) { int length = sizeof(got); got = -12345;
	long r = darling_tcpopt_getsockopt(fd, opt, &got, &length); assert(r != 0 || length == 4); return r; }
static int linux_int(int fd, int name) { int v = -1; socklen_t l = sizeof(v);
	assert(getsockopt(fd, IPPROTO_TCP, name, &v, &l) == 0); return v; }
static int tcp(void) { int fd = socket(AF_INET, SOCK_STREAM, 0); assert(fd >= 0); return fd; }
static int listener(struct sockaddr_in* a)
{
	socklen_t l = sizeof(*a);
	int fd = tcp();
	memset(a, 0, sizeof(*a)); a->sin_family = AF_INET; a->sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	assert(bind(fd, (struct sockaddr*) a, sizeof(*a)) == 0 && listen(fd, 4) == 0);
	assert(getsockname(fd, (struct sockaddr*) a, &l) == 0);
	return fd;
}
/* the flag options: any value, read back as macOS's tcpcb bit */
static const int flags[][2] = { { BSD_TCP_NODELAY, 4 }, { BSD_TCP_NOPUSH, 0x1000 }, { BSD_TCP_NOOPT, 8 },
	{ BSD_TCP_RXT_FINDROP, 1 }, { BSD_TCP_NOTIMEWAIT, 1 }, { BSD_TCP_ENABLE_ECN, 1 } };
/* the options that read 0 on a fresh socket and back what was set */
static const int plain[] = { BSD_TCP_CONNECTIONTIMEOUT, BSD_TCP_PERSIST_TIMEOUT, BSD_TCP_RXT_CONNDROPTIME,
	BSD_TCP_SENDMOREACKS, BSD_TCP_NOTSENT_LOWAT, BSD_TCP_ADAPTIVE_READ_TIMEOUT, BSD_TCP_ADAPTIVE_WRITE_TIMEOUT,
	BSD_TCP_DISABLE_BLACKHOLE_DETECTION, BSD_TCP_ECN_MODE, BSD_TCP_RXT_MINIMUM_TIMEOUT };
#define COUNT(a) ((int) (sizeof(a) / sizeof((a)[0])))
int main(void)
{
	int fd, i, value, length, p[2], u, x;
	short small;
	unsigned char info[512];
	struct sockaddr_in a;

	/* connect looks at nothing until a socket gets TCP_CONNECTIONTIMEOUT */
	assert(darling_tcpopt_connect_used == 0);
	/* the numbers macOS uses */
	assert(BSD_TCP_KEEPALIVE == 0x10 && BSD_TCP_CONNECTIONTIMEOUT == 0x20 && BSD_TCP_KEEPINTVL == 0x101);
	assert(BSD_TCP_FASTOPEN == 0x105 && BSD_TCP_CONNECTION_INFO == 0x106 && BSD_TCP_NOTSENT_LOWAT == 0x201);
	assert(BSD_TCP_INFO == 0x200 && BSD_TCP_RXT_CONNDROPTIME == 0x80 && BSD_TCP_ECN_MODE == 0x210);
	assert(BSD_ENOPROTOOPT == 42 && BSD_ENOTSUP == 45 && BSD_EOPNOTSUPP == 102);
	/* SYN retransmissions that last at least that long */
	assert(tcpopt_syncnt(1) == 1 && tcpopt_syncnt(2) == 1 && tcpopt_syncnt(3) == 1 && tcpopt_syncnt(4) == 2);
	assert(tcpopt_syncnt(75) == 6 && tcpopt_syncnt(127) == 6 && tcpopt_syncnt(128) == 7);
	assert(tcpopt_syncnt(4294967) == 127);

	/* defaults */
	fd = tcp();
	for (i = 0; i < COUNT(flags); i++)
		assert(get_int(fd, flags[i][0]) == 0 && got == 0);
	for (i = 0; i < COUNT(plain); i++)
		assert(get_int(fd, plain[i]) == 0 && got == 0);
	assert(get_int(fd, BSD_TCP_MAXSEG) == 0 && got == 512);
	assert(get_int(fd, BSD_TCP_KEEPINTVL) == 0 && got == 75);
	assert(get_int(fd, BSD_TCP_FASTOPEN) == -BSD_ENOTSUP);
	assert(get_int(fd, 3) == -BSD_ENOPROTOOPT && get_int(fd, 0x999) == -BSD_ENOPROTOOPT);
	/* the first word of the structures: state 0, SACK */
	assert(get_int(fd, BSD_TCP_CONNECTION_INFO) == 0 && got == 0);
	assert(get_int(fd, BSD_TCP_INFO) == 0 && got == 0x200);
	close(fd);

	/* set to 1 (and 2, -1, 100000) */
	for (i = 0; i < COUNT(flags); i++)
	{
		int v[] = { 1, 2, -1, 100000 };
		for (int k = 0; k < 4; k++)
		{
			fd = tcp();
			assert(SET(fd, flags[i][0], v[k]) == 0);
			assert(get_int(fd, flags[i][0]) == 0 && got == flags[i][1]);
			assert(SET(fd, flags[i][0], 0) == 0 && get_int(fd, flags[i][0]) == 0 && got == 0);
			close(fd);
		}
	}
	for (i = 0; i < COUNT(plain); i++)
	{
		fd = tcp();
		assert(SET(fd, plain[i], 1) == 0 && get_int(fd, plain[i]) == 0 && got == 1);
		assert(SET(fd, plain[i], -1) == -BSD_EINVAL);
		assert(SET(fd, plain[i], 0) == 0 && get_int(fd, plain[i]) == 0 && got == 0);
		close(fd);
	}
	fd = tcp();
	assert(SET(fd, BSD_TCP_MAXSEG, 1) == -BSD_EINVAL && SET(fd, BSD_TCP_MAXSEG, 0) == -BSD_EINVAL);
	assert(SET(fd, BSD_TCP_MAXSEG, -1) == -BSD_EINVAL && SET(fd, BSD_TCP_MAXSEG, 100) == -BSD_EINVAL);
	assert(SET(fd, BSD_TCP_MAXSEG, 400) == 0 && get_int(fd, BSD_TCP_MAXSEG) == 0 && got == 400);
	assert(SET(fd, BSD_TCP_FASTOPEN, 1) == -BSD_EINVAL);
	assert(SET(fd, BSD_TCP_CONNECTION_INFO, 1) == -BSD_ENOPROTOOPT && SET(fd, BSD_TCP_INFO, 1) == -BSD_ENOPROTOOPT);
	assert(SET(fd, 3, 1) == -BSD_ENOPROTOOPT && SET(fd, 0x999, 1) == -BSD_ENOPROTOOPT);
	/* range checks */
	assert(SET(fd, BSD_TCP_SENDMOREACKS, 2) == -BSD_EINVAL && SET(fd, BSD_TCP_DISABLE_BLACKHOLE_DETECTION, 2) == -BSD_EINVAL);
	assert(SET(fd, BSD_TCP_ADAPTIVE_READ_TIMEOUT, 11) == -BSD_EINVAL && SET(fd, BSD_TCP_ADAPTIVE_WRITE_TIMEOUT, 10) == 0);
	assert(SET(fd, BSD_TCP_ECN_MODE, 3) == -BSD_EINVAL && SET(fd, BSD_TCP_ECN_MODE, 2) == 0);
	assert(get_int(fd, BSD_TCP_ENABLE_ECN) == 0 && got == 0);
	assert(SET(fd, BSD_TCP_ENABLE_ECN, 0) == 0 && get_int(fd, BSD_TCP_ECN_MODE) == 0 && got == 2);
	assert(SET(fd, BSD_TCP_RXT_MINIMUM_TIMEOUT, 100000) == 0 && get_int(fd, BSD_TCP_RXT_MINIMUM_TIMEOUT) == 0 && got == 300);
	assert(SET(fd, BSD_TCP_RXT_CONNDROPTIME, 5000000) == 0 && get_int(fd, BSD_TCP_RXT_CONNDROPTIME) == 0 && got == 705032);
	assert(SET(fd, BSD_TCP_KEEPALIVE, 5000000) == -BSD_EINVAL && SET(fd, BSD_TCP_CONNECTIONTIMEOUT, 5000000) == -BSD_EINVAL);
	assert(SET(fd, BSD_TCP_KEEPALIVE, -1) == -BSD_EINVAL && SET(fd, BSD_TCP_KEEPCNT, -1) == -BSD_EINVAL);
	close(fd);

	/* keepalive: Linux's options, 0 the macOS default, larger values read back as given */
	fd = tcp();
	assert(SET(fd, BSD_TCP_KEEPALIVE, 30) == 0 && linux_int(fd, LINUX_TCP_KEEPIDLE) == 30);
	assert(get_int(fd, BSD_TCP_KEEPALIVE) == 0 && got == 30);
	assert(SET(fd, BSD_TCP_KEEPALIVE, 0) == 0 && get_int(fd, BSD_TCP_KEEPALIVE) == 0 && got == 7200);
	assert(SET(fd, BSD_TCP_KEEPINTVL, 0) == 0 && get_int(fd, BSD_TCP_KEEPINTVL) == 0 && got == 75);
	assert(SET(fd, BSD_TCP_KEEPCNT, 0) == 0 && get_int(fd, BSD_TCP_KEEPCNT) == 0 && got == 8);
	assert(SET(fd, BSD_TCP_KEEPALIVE, 100000) == 0 && linux_int(fd, LINUX_TCP_KEEPIDLE) == 32767);
	assert(get_int(fd, BSD_TCP_KEEPALIVE) == 0 && got == 100000);
	assert(SET(fd, BSD_TCP_KEEPCNT, 100000) == 0 && linux_int(fd, LINUX_TCP_KEEPCNT) == 127);
	assert(get_int(fd, BSD_TCP_KEEPCNT) == 0 && got == 100000);
	assert(SET(fd, BSD_TCP_KEEPCNT, 5) == 0 && get_int(fd, BSD_TCP_KEEPCNT) == 0 && got == 5);
	/* the Linux options behind the others */
	assert(SET(fd, BSD_TCP_NOPUSH, 1) == 0 && linux_int(fd, LINUX_TCP_CORK) == 1);
	assert(SET(fd, BSD_TCP_NODELAY, 7) == 0 && linux_int(fd, LINUX_TCP_NODELAY) == 1);
	assert(SET(fd, BSD_TCP_RXT_CONNDROPTIME, 5) == 0 && linux_int(fd, LINUX_TCP_USER_TIMEOUT) == 5000);
	assert(SET(fd, BSD_TCP_NOTSENT_LOWAT, 4096) == 0 && linux_int(fd, LINUX_TCP_NOTSENT_LOWAT) == 4096);
	assert(SET(fd, BSD_TCP_CONNECTIONTIMEOUT, 2) == 0 && linux_int(fd, LINUX_TCP_SYNCNT) == 1);
	assert(darling_tcpopt_connect_used == 1 && get_int(fd, BSD_TCP_CONNECTIONTIMEOUT) == 0 && got == 2);
	assert(SET(fd, BSD_TCP_CONNECTIONTIMEOUT, 0) == 0 && linux_int(fd, LINUX_TCP_SYNCNT) == 6);
	assert(get_int(fd, BSD_TCP_CONNECTIONTIMEOUT) == 0 && got == 0);
	/* a dup shares what is kept; another socket does not see it */
	assert(SET(fd, BSD_TCP_NOOPT, 1) == 0);
	x = dup(fd);
	assert(get_int(x, BSD_TCP_NOOPT) == 0 && got == 8);
	close(x); close(fd);
	fd = tcp();
	assert(get_int(fd, BSD_TCP_NOOPT) == 0 && got == 0 && get_int(fd, BSD_TCP_KEEPCNT) == 0 && got != 100000);
	close(fd);

	/* sizes and pointers, in macOS's order */
	fd = tcp();
	small = 1;
	assert(darling_tcpopt_setsockopt(fd, BSD_TCP_NODELAY, &small, 2) == -BSD_EINVAL);
	assert(darling_tcpopt_setsockopt(fd, BSD_TCP_NODELAY, NULL, 4) == -BSD_EFAULT);
	assert(darling_tcpopt_setsockopt(-1, BSD_TCP_NODELAY, NULL, 4) == -BSD_EFAULT);
	value = -1; length = 2;
	assert(darling_tcpopt_getsockopt(fd, BSD_TCP_KEEPALIVE, &value, &length) == 0 && length == 2);
	assert((value & 0xffff) == 7200 && (value >> 16) == -1);
	length = 0;
	assert(darling_tcpopt_getsockopt(fd, BSD_TCP_KEEPALIVE, &value, &length) == 0 && length == 0);
	assert(darling_tcpopt_getsockopt(fd, BSD_TCP_KEEPALIVE, &value, NULL) == -BSD_EFAULT);
	length = -1;
	assert(darling_tcpopt_getsockopt(fd, BSD_TCP_KEEPALIVE, &value, &length) == -BSD_EINVAL);
	close(fd);
	/* other descriptors */
	u = socket(AF_INET, SOCK_DGRAM, 0);
	assert(get_int(u, BSD_TCP_NODELAY) == -BSD_EINVAL && SET(u, BSD_TCP_NODELAY, 1) == -BSD_EINVAL);
	assert(SET(u, BSD_TCP_CONNECTIONTIMEOUT, 1) == -BSD_EINVAL && get_int(u, 0x999) == -BSD_EINVAL);
	close(u);
	u = socket(AF_INET6, SOCK_DGRAM, 0);
	assert(u < 0 || SET(u, BSD_TCP_NODELAY, 1) == -BSD_EINVAL);
	if (u >= 0) close(u);
	u = socket(AF_UNIX, SOCK_STREAM, 0);
	assert(SET(u, BSD_TCP_CONNECTIONTIMEOUT, 1) == -BSD_EOPNOTSUPP);
	close(u);
	assert(pipe(p) == 0);
	assert(SET(p[0], BSD_TCP_NODELAY, 1) == -BSD_ENOTSOCK && get_int(p[0], BSD_TCP_NODELAY) == -BSD_ENOTSOCK);
	close(p[0]); close(p[1]);
	assert(SET(987, BSD_TCP_NODELAY, 1) == -BSD_EBADF);

	/* a listening socket: TCP Fast Open, its state */
	fd = listener(&a);
	assert(get_int(fd, BSD_TCP_FASTOPEN) == 0 && got == 0);
	assert(SET(fd, BSD_TCP_FASTOPEN, 1) == 0 && get_int(fd, BSD_TCP_FASTOPEN) == 0 && got == 1);
	assert(linux_int(fd, LINUX_TCP_FASTOPEN) == 10);
	assert(SET(fd, BSD_TCP_FASTOPEN, 2) == -BSD_EINVAL);
	assert(SET(fd, BSD_TCP_FASTOPEN, 0) == 0 && get_int(fd, BSD_TCP_FASTOPEN) == 0 && got == 0);
	length = sizeof(info); memset(info, 0xee, sizeof(info));
	assert(darling_tcpopt_getsockopt(fd, BSD_TCP_CONNECTION_INFO, info, &length) == 0 && length == 112);
	assert(info[0] == 1 && info[4] == 2 && info[112] == 0xee);
	{
		/* a connection over loopback */
		int c = tcp(), d;
		struct tcpopt_connection_info ci;
		struct tcpopt_info ti;
		assert(connect(c, (struct sockaddr*) &a, sizeof(a)) == 0 && (d = accept(fd, NULL, NULL)) >= 0);
		assert(write(c, "hi", 2) == 2 && read(d, info, 2) == 2);
		length = sizeof(ci);
		assert(darling_tcpopt_getsockopt(c, BSD_TCP_CONNECTION_INFO, &ci, &length) == 0 && length == 112);
		assert(ci.state == 4 && (ci.options & 7) == 7 && ci.snd_wscale > 0 && ci.maxseg > 512);
		assert(ci.snd_cwnd >= ci.maxseg && ci.txpackets >= 1 && ci.txbytes >= 2 && ci.snd_sbbytes == 0);
		assert(ci.rto == 0 && ci.snd_ssthresh == (65535u << 14));
		length = sizeof(ti);
		assert(darling_tcpopt_getsockopt(c, BSD_TCP_INFO, &ti, &length) == 0 && length == 408);
		assert(ti.state == 4 && ti.options == ci.options && ti.snd_mss == ci.maxseg && ti.rcv_mss > 0);
		assert(ti.txpackets == ci.txpackets && ti.txunacked == 0);
		length = sizeof(ti);
		assert(darling_tcpopt_getsockopt(d, BSD_TCP_INFO, &ti, &length) == 0 && ti.rxbytes >= 2 && ti.rxpackets >= 1);
		length = 8;
		assert(darling_tcpopt_getsockopt(c, BSD_TCP_CONNECTION_INFO, &ci, &length) == 0 && length == 8);
		assert(get_int(c, BSD_TCP_FASTOPEN) == -BSD_ENOTSUP && get_int(d, BSD_TCP_CONNECTIONTIMEOUT) == 0 && got == 0);
		close(c); close(d);
	}
	/* unconnected: closed, SACK, the default segment */
	x = tcp();
	length = sizeof(info);
	assert(darling_tcpopt_getsockopt(x, BSD_TCP_CONNECTION_INFO, info, &length) == 0 && length == 112);
	assert(info[0] == 0 && info[4] == 2 && *(unsigned int*) (info + 16) == 512);
	length = sizeof(info);
	assert(darling_tcpopt_getsockopt(x, BSD_TCP_INFO, info, &length) == 0 && length == 408 && info[0] == 0);
	close(x);

	/* TCP_CONNECTIONTIMEOUT bounds a blocking connect with TCP_USER_TIMEOUT, then lifts it;
	 * the refused port of `nc -z -G 2 127.0.0.1 port` is reported at once */
	{
		int c = tcp(), saved = -1, armed;
		struct sockaddr_in closed = a;
		close(fd); /* nothing listens there now */
		assert(SET(c, BSD_TCP_RXT_CONNDROPTIME, 9) == 0);
		assert(SET(c, BSD_TCP_CONNECTIONTIMEOUT, 2) == 0);
		armed = darling_tcpopt_connect_armed(c, &saved);
		assert(armed == 1 && saved == 9000 && linux_int(c, LINUX_TCP_USER_TIMEOUT) == 2000);
		assert(connect(c, (struct sockaddr*) &closed, sizeof(closed)) < 0 && errno == ECONNREFUSED);
		darling_tcpopt_connect_end(c, saved);
		assert(linux_int(c, LINUX_TCP_USER_TIMEOUT) == 9000);
		close(c);
		/* non-blocking: only TCP_SYNCNT */
		c = tcp();
		assert(SET(c, BSD_TCP_CONNECTIONTIMEOUT, 2) == 0 && fcntl(c, F_SETFL, O_NONBLOCK) == 0);
		assert(darling_tcpopt_connect_armed(c, &saved) == 0 && linux_int(c, LINUX_TCP_USER_TIMEOUT) == 0);
		close(c);
		/* without the option: nothing */
		c = tcp();
		assert(darling_tcpopt_connect_armed(c, &saved) == 0 && linux_int(c, LINUX_TCP_USER_TIMEOUT) == 0);
		close(c);
		/* a UNIX socket is never armed */
		c = socket(AF_UNIX, SOCK_STREAM, 0);
		assert(darling_tcpopt_connect_armed(c, &saved) == 0);
		close(c);
	}
	return 0;
}
'''


if __name__ == '__main__':
    unittest.main()
