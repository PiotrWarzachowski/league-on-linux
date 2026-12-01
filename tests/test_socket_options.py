"""macOS's own socket options, F_SETNOSIGPIPE/F_GETNOSIGPIPE and poll's end-of-file bits.

The guest answered every SOL_SOCKET option it did not know, macOS's own included,
with EINVAL (22), and so did fcntl(F_GETNOSIGPIPE) and fcntl(F_SETNOSIGPIPE): a
caller that asked SO_NREAD or SO_NWRITE about a socket was left with errno 22 where
macOS answers, and a refused or reset socket polled as POLLIN|POLLOUT|POLLERR|POLLHUP.

Measured on the macOS 15.5 reference (a probe run there, no addresses kept):
- SO_NREAD gives the bytes waiting (1000 after a 1000-byte write on loopback; a UDP
  socket's first datagram, 3 of 3+7; 13 on a UNIX stream pair) and SO_NWRITE the
  bytes in the send buffer (0 once the loopback peer holds them); both are 0 on a
  listening socket. A 2-byte buffer gets 2 bytes, a larger one 4 and size 4, a NULL
  buffer size 0, a size of 0 nothing; a NULL size is EFAULT. Setting either option
  is ENOPROTOOPT (42), as is getting or setting an unknown SOL_SOCKET option (0x9999);
  a pipe is ENOTSOCK (38) and a closed descriptor EBADF (9) first.
- F_SETNOSIGPIPE with any non-zero argument sets SO_NOSIGPIPE (read back as 1 by
  F_GETNOSIGPIPE and getsockopt), 0 clears it; a pipe reads 0; a closed descriptor is
  EBADF.
- poll(POLLIN|POLLOUT) on a refused connect gives POLLIN|POLLHUP (0x11); on a
  connection reset by its peer POLLIN|POLLPRI|POLLHUP|POLLRDBAND (0x93) when all four
  read bits are asked, and POLLHUP alone (0x10) for POLLOUT; an established
  connection POLLOUT (0x4). An unconnected TCP socket is not ready at all on macOS;
  Linux gives POLLOUT|POLLHUP, which is left at POLLHUP rather than made readable.

The patched C is compiled against the host and run on real loopback sockets. Never
starts Darling.
"""
import re
import shutil
import unittest

import test_runtime_compatibility as sources
from test_socket_errors import bsd_names, BSD_ERRNO_H, DUCT_ERRNO_H, ERRNO_C, SOCKOPT_H, TIMEVAL_H

EMU = 'darling/src/libsystem_kernel/emulation/'
SOCKOPT_C = EMU + 'src/conversion/network/getsockopt.c'
GETSOCKOPT_C = EMU + 'src/xnu_syscall/bsd/impl/network/getsockopt.c'
SETSOCKOPT_C = EMU + 'src/xnu_syscall/bsd/impl/network/setsockopt.c'
NOSIGPIPE_C = EMU + 'src/xnu_syscall/bsd/helper/network/nosigpipe.c'
NOSIGPIPE_H = EMU + 'include/xnu_syscall/bsd/helper/network/nosigpipe.h'
FCNTL_C = EMU + 'src/xnu_syscall/bsd/impl/fcntl/fcntl.c'
POLL_C = EMU + 'src/xnu_syscall/bsd/impl/select/poll.c'

PRELUDE = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
'''

HOST_CALLS = r'''
/* the emulation's raw Linux syscall: here the host call, returning -errno */
#define LINUX_SYSCALL(nr, ...) host_##nr(__VA_ARGS__)
static long host_result(long ret) { return ret < 0 ? -errno : ret; }
static long host___NR_getsockopt(int fd, int level, int name, void* value, int* length)
{
	socklen_t size = (socklen_t) *length;
	int ret = getsockopt(fd, level, name, value, &size);
	*length = (int) size;
	return host_result(ret);
}
static long host___NR_setsockopt(int fd, int level, int name, const void* value, int length)
{
	return host_result(setsockopt(fd, level, name, value, (socklen_t) length));
}
static long host___NR_ioctl(int fd, unsigned long request, void* value)
{
	return host_result(ioctl(fd, request, value));
}
static long host___NR_poll(struct pollfd* fds, unsigned int nfds, int timeout)
{
	return host_result(poll(fds, nfds, timeout));
}
'''

SOCKETS = r'''
static struct sockaddr_in loopback(void)
{
	struct sockaddr_in a = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	return a;
}
/* a connected loopback pair; *listener stays open */
static int pair(int* listener, int* server)
{
	struct sockaddr_in a = loopback();
	socklen_t length = sizeof(a);
	int l = socket(AF_INET, SOCK_STREAM, 0), c;
	assert(bind(l, (struct sockaddr*) &a, sizeof(a)) == 0 && listen(l, 4) == 0);
	assert(getsockname(l, (struct sockaddr*) &a, &length) == 0);
	c = socket(AF_INET, SOCK_STREAM, 0);
	assert(connect(c, (struct sockaddr*) &a, sizeof(a)) == 0);
	*server = accept(l, NULL, NULL);
	assert(*server >= 0);
	*listener = l;
	return c;
}
/* a non-blocking connect to a loopback port nothing holds, refused by now */
static int refused(void)
{
	struct sockaddr_in a = loopback();
	socklen_t length = sizeof(a);
	int probe = socket(AF_INET, SOCK_STREAM, 0), fd;
	struct pollfd p;
	assert(bind(probe, (struct sockaddr*) &a, sizeof(a)) == 0);
	assert(getsockname(probe, (struct sockaddr*) &a, &length) == 0);
	close(probe);
	fd = socket(AF_INET, SOCK_STREAM, 0);
	assert(fcntl(fd, F_SETFL, O_NONBLOCK) == 0);
	assert(connect(fd, (struct sockaddr*) &a, sizeof(a)) < 0 && errno == EINPROGRESS);
	p.fd = fd; p.events = POLLOUT; p.revents = 0;
	assert(poll(&p, 1, 2000) == 1);
	return fd;
}
'''


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class SocketOptionChecks(unittest.TestCase):
    patched = sources.CompatibilityChecks.patched
    run_c = sources.CompatibilityChecks.run_c

    def errno_support(self):
        errno_h = self.patched('xnu', BSD_ERRNO_H)
        bsd_errno = ''.join('#define BSD_%s %s\n' % match for match in
                            dict(re.findall(r'^#define\s+(E[A-Z0-9]+)\s+(\d+)\b', errno_h, re.M)).items())
        errno_c = self.patched('xnu', ERRNO_C)
        table = errno_c[errno_c.index('static const int linux_to_darwin'):]
        table = table[:table.index('int errno_linux_to_bsd')] + sources.function(errno_c, 'errno_linux_to_bsd')
        return bsd_errno + self.patched('xnu', DUCT_ERRNO_H) + HOST_CALLS + bsd_names(table)

    def fd_check(self):
        return bsd_names(sources.function(self.patched('xnu', NOSIGPIPE_C), 'darling_socket_fd_check'))

    def test_unknown_socket_options_are_enoprotoopt_after_the_descriptor_check(self):
        conversion = self.patched('xnu', SOCKOPT_C)
        branch = conversion[conversion.index('case BSD_SO_NOSIGNAL:'):]
        branch = branch[branch.index('default:'):branch.index('else if (*level == XNU_IPPROTO_TCP)')]
        self.assertIn('return -ENOPROTOOPT;', branch)
        self.assertNotIn('EINVAL', branch)
        for path, name in ((GETSOCKOPT_C, 'sys_getsockopt'), (SETSOCKOPT_C, 'sys_setsockopt')):
            body = sources.function(self.patched('xnu', path), name)
            check = body[body.index('ret = sockopt_bsd_to_linux'):]
            check = check[:check.index('if (ret != 0 || !linux_optname)')]
            self.assertIn('ret == -ENOPROTOOPT && level == BSD_SOL_SOCKET', check, name)
            self.assertIn('darling_socket_fd_check(fd)', check, name)
        header = self.patched('xnu', NOSIGPIPE_H)
        self.assertIn('long darling_socket_fd_check(int fd);', header)

    def test_socket_options_match_macos(self):
        getsockopt_c = self.patched('xnu', GETSOCKOPT_C)
        queued = re.search(r'^#define LINUX_FIONREAD.*?\n#define LINUX_TIOCOUTQ.*?\n', getsockopt_c, re.M | re.S).group(0)
        conversion = sources.function(self.patched('xnu', SOCKOPT_C), 'sockopt_bsd_to_linux')
        getsockopt = queued + sources.function(getsockopt_c, 'sockopt_queued') + \
            sources.function(getsockopt_c, 'sys_getsockopt')
        setsockopt = sources.function(self.patched('xnu', SETSOCKOPT_C), 'sys_setsockopt')
        program = PRELUDE + self.errno_support() + self.patched('xnu', SOCKOPT_H) + \
            self.patched('xnu', TIMEVAL_H) + r'''
#define LOCAL_PEERCRED 1
struct xucred { int cr_version; };
static long darling_nosigpipe_getsockopt(int fd, void* value, int* length) { assert(!"not asked"); return 0; }
static long darling_nosigpipe_setsockopt(int fd, const void* value, int length) { assert(!"not asked"); return 0; }
static long darling_tcpopt_getsockopt(int fd, int name, void* value, int* length) { assert(!"not asked"); return 0; }
static long darling_tcpopt_setsockopt(int fd, int name, const void* value, int length) { assert(!"not asked"); return 0; }
''' + self.fd_check() + bsd_names(conversion + getsockopt + setsockopt) + SOCKETS + r'''
#define SO_NREAD 0x1020
#define SO_NWRITE 0x1024
static int get(int fd, int name, int* value, int length, int* size)
{
	*size = length;
	return (int) sys_getsockopt(fd, BSD_SOL_SOCKET, name, value, size);
}

int main(void)
{
	int listener, server, client, value, size, fds[2], udp, sender, unix_pair[2];
	char data[1000];
	struct sockaddr_in a = loopback();
	socklen_t length = sizeof(a);
	signal(SIGPIPE, SIG_IGN);
	memset(data, 'x', sizeof(data));

	client = pair(&listener, &server);
	/* a listening socket: Linux's ioctls fail there, macOS answers 0 */
	value = -7; assert(get(listener, SO_NREAD, &value, 4, &size) == 0 && value == 0 && size == 4);
	value = -7; assert(get(listener, SO_NWRITE, &value, 4, &size) == 0 && value == 0 && size == 4);
	assert(fcntl(client, F_SETFL, O_NONBLOCK) == 0);
	assert(write(client, data, 1000) == 1000);
	usleep(100000);
	value = -7; assert(get(server, SO_NREAD, &value, 4, &size) == 0 && value == 1000 && size == 4);
	value = -7; assert(get(client, SO_NWRITE, &value, 4, &size) == 0 && value == 0 && size == 4);
	/* sooptcopyout: 2 bytes into a 2-byte buffer, 4 into a larger one, none for size 0 */
	value = -1; assert(get(server, SO_NREAD, &value, 2, &size) == 0 && size == 2 && value == (int) 0xffff03e8);
	value = -7; assert(get(server, SO_NREAD, &value, 8, &size) == 0 && size == 4 && value == 1000);
	value = -7; assert(get(server, SO_NREAD, &value, 0, &size) == 0 && size == 0 && value == -7);
	size = 4; assert(sys_getsockopt(server, BSD_SOL_SOCKET, SO_NREAD, NULL, &size) == 0 && size == 0);
	assert(sys_getsockopt(server, BSD_SOL_SOCKET, SO_NREAD, &value, NULL) == -BSD_EFAULT);
	/* the counts are read-only, like an unknown option */
	assert(sys_setsockopt(server, BSD_SOL_SOCKET, SO_NREAD, &value, 4) == -BSD_ENOPROTOOPT);
	assert(sys_setsockopt(server, BSD_SOL_SOCKET, SO_NWRITE, &value, 4) == -BSD_ENOPROTOOPT);
	assert(get(server, 0x9999, &value, 4, &size) == -BSD_ENOPROTOOPT);
	assert(sys_setsockopt(server, BSD_SOL_SOCKET, 0x9999, &value, 4) == -BSD_ENOPROTOOPT);
	/* the descriptor first: ENOTSOCK for a pipe, EBADF for a closed descriptor */
	assert(pipe(fds) == 0);
	assert(get(fds[0], SO_NREAD, &value, 4, &size) == -BSD_ENOTSOCK);
	assert(get(fds[0], 0x9999, &value, 4, &size) == -BSD_ENOTSOCK);
	assert(sys_setsockopt(fds[0], BSD_SOL_SOCKET, 0x9999, &value, 4) == -BSD_ENOTSOCK);
	assert(get(999, SO_NREAD, &value, 4, &size) == -BSD_EBADF);
	assert(get(999, 0x9999, &value, 4, &size) == -BSD_EBADF);
	/* known options still pass through */
	assert(get(server, BSD_SO_TYPE, &value, 4, &size) == 0 && value == SOCK_STREAM);

	/* a datagram socket: the first datagram's size; a UNIX stream: every byte */
	udp = socket(AF_INET, SOCK_DGRAM, 0);
	sender = socket(AF_INET, SOCK_DGRAM, 0);
	assert(bind(udp, (struct sockaddr*) &a, sizeof(a)) == 0);
	assert(getsockname(udp, (struct sockaddr*) &a, &length) == 0);
	assert(sendto(sender, data, 3, 0, (struct sockaddr*) &a, sizeof(a)) == 3);
	assert(sendto(sender, data, 7, 0, (struct sockaddr*) &a, sizeof(a)) == 7);
	usleep(50000);
	value = -7; assert(get(udp, SO_NREAD, &value, 4, &size) == 0 && value == 3);
	assert(socketpair(AF_UNIX, SOCK_STREAM, 0, unix_pair) == 0);
	assert(write(unix_pair[0], data, 9) == 9 && write(unix_pair[0], data, 4) == 4);
	value = -7; assert(get(unix_pair[1], SO_NREAD, &value, 4, &size) == 0 && value == 13);
	return 0;
}
'''
        self.run_c(program)

    def test_fcntl_nosigpipe_matches_macos(self):
        source = self.patched('xnu', FCNTL_C)
        body = sources.function(source, 'sys_fcntl_nocancel')
        block = body[body.index('\t\tcase F_SETNOSIGPIPE:'):body.index('// TODO: implement remaining commands')]
        self.assertIn('case F_GETNOSIGPIPE:', block)
        program = PRELUDE + self.errno_support() + self.patched('xnu', SOCKOPT_H) + r'''
#define F_SETNOSIGPIPE 73
#define F_GETNOSIGPIPE 74
static int flags[1024];
static int darling_nosigpipe_get(int fd) { return flags[fd]; }
static void darling_nosigpipe_set(int fd, int on) { flags[fd] = on; }
''' + self.fd_check() + 'static long fcntl_nosigpipe(int fd, int cmd, long arg)\n{\n\tlong ret;\n\tswitch (cmd)\n\t{\n' + \
            bsd_names(block) + '\t}\n\treturn -12345;\n}\n' + SOCKETS + r'''
int main(void)
{
	int listener, server, client = pair(&listener, &server), fds[2], value, size = 4;
	assert(pipe(fds) == 0);
	assert(fcntl_nosigpipe(client, F_GETNOSIGPIPE, 0) == 0);
	assert(fcntl_nosigpipe(client, F_SETNOSIGPIPE, 5) == 0 && flags[client] == 1);
	assert(fcntl_nosigpipe(client, F_GETNOSIGPIPE, 0) == 1);
	assert(fcntl_nosigpipe(client, F_SETNOSIGPIPE, 0) == 0 && flags[client] == 0);
	assert(fcntl_nosigpipe(client, F_GETNOSIGPIPE, 0) == 0);
	/* a pipe's flag is not emulated: it reads 0 and accepts only 0 */
	assert(fcntl_nosigpipe(fds[1], F_GETNOSIGPIPE, 0) == 0);
	assert(fcntl_nosigpipe(fds[1], F_SETNOSIGPIPE, 0) == 0);
	assert(fcntl_nosigpipe(fds[1], F_SETNOSIGPIPE, 1) == -BSD_EINVAL && flags[fds[1]] == 0);
	assert(fcntl_nosigpipe(999, F_GETNOSIGPIPE, 0) == -BSD_EBADF);
	assert(fcntl_nosigpipe(999, F_SETNOSIGPIPE, 1) == -BSD_EBADF);
	(void) value; (void) size;
	return 0;
}
'''
        self.run_c(program)

    def test_poll_reports_end_of_file_as_macos(self):
        source = self.patched('xnu', POLL_C)
        self.assertIn('poll_revents_linux_to_bsd(fds, nfds);', sources.function(source, 'sys_poll_nocancel'))
        program = PRELUDE + self.errno_support() + r'''
#define __NR_poll 7
''' + sources.function(source, 'poll_revents_linux_to_bsd') + \
            sources.function(source, 'sys_poll_nocancel') + SOCKETS + r'''
static int revents(int fd, short events)
{
	struct pollfd p = { fd, events, 0 };
	assert(sys_poll_nocancel(&p, 1, 0) == (p.revents != 0));
	return p.revents;
}

int main(void)
{
	int listener, server, client, fd, fresh;
	struct linger reset = { 1, 0 };
	signal(SIGPIPE, SIG_IGN);

	/* a refused connect: POLLIN|POLLHUP, never writable or POLLERR */
	fd = refused();
	assert(revents(fd, POLLIN | POLLOUT) == (POLLIN | POLLHUP));
	assert(revents(fd, POLLOUT) == POLLHUP);
	close(fd);

	/* an established connection is unchanged; reset by its peer, it is like refused */
	client = pair(&listener, &server);
	assert(revents(client, POLLIN | POLLOUT) == POLLOUT);
	assert(setsockopt(server, SOL_SOCKET, SO_LINGER, &reset, sizeof(reset)) == 0);
	close(server);
	usleep(100000);
	assert(revents(client, POLLIN | POLLOUT | POLLPRI | POLLRDBAND) == 0x93);
	assert(revents(client, POLLOUT) == POLLHUP);

	/* an unconnected socket is not made readable (macOS does not report it) */
	fresh = socket(AF_INET, SOCK_STREAM, 0);
	assert(revents(fresh, POLLIN | POLLOUT) == POLLHUP);
	return 0;
}
'''
        self.run_c(program)


if __name__ == '__main__':
    unittest.main()
