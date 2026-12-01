"""A failed non-blocking TCP connect reports macOS errno values in the guest.

The League client UI's RemotingClientTransport connects to its local backend with
socket(), fcntl(O_NONBLOCK), setsockopt(SO_NOSIGPIPE), connect() and
select(nfds, NULL, &write, &except, 500 ms); a select result of 1 counts as
connected and the TLS handshake starts, without a getsockopt(SO_ERROR) check.

Measured on the macOS 15.5 reference with a refused loopback connect: connect fails
with EINPROGRESS (36), select reports the socket writable at once,
getsockopt(SO_ERROR) gives ECONNREFUSED (61) once and then 0, and a later write
fails with EPIPE (32). The guest gives the same values through the xnu emulation's
errno_linux_to_bsd and sys_getsockopt, which this test compiles from the patched
source and feeds with a real refused connect on the host.

The client's many fast retries in the guest come from a kernel difference, not
from this translation: macOS drops a SYN to a port that is bound but not yet
listening (connect stays pending, select times out), while Linux answers it with
a reset (ECONNREFUSED). The "errno is 22" in the client's log is not this
connect, write or read, which give 61 or 32 in the guest too; the guest did answer
macOS's own socket options and fcntl(F_GETNOSIGPIPE) with EINVAL
(test_socket_options.py).

Never starts Darling.
"""
import re
import shutil
import unittest

import test_runtime_compatibility as sources

EMU = 'darling/src/libsystem_kernel/emulation/'
ERRNO_C = EMU + 'src/conversion/errno.c'
DUCT_ERRNO_H = EMU + 'include/conversion/duct_errno.h'
SOCKOPT_H = EMU + 'include/conversion/network/getsockopt.h'
SOCKOPT_C = EMU + 'src/conversion/network/getsockopt.c'
GETSOCKOPT_C = EMU + 'src/xnu_syscall/bsd/impl/network/getsockopt.c'
TIMEVAL_H = EMU + 'include/conversion/time/gettimeofday.h'
BSD_ERRNO_H = 'bsd/sys/errno.h'


def bsd_names(source):
    """Prefix the unqualified errno names (macOS values in Darling) with BSD_."""
    return re.sub(r'(?<!\w)(E[A-Z0-9]+)\b', r'BSD_\1', source)


@unittest.skipUnless(shutil.which('cc') and shutil.which('patch'), 'C compiler and patch required')
class SocketErrorChecks(unittest.TestCase):
    patched = sources.CompatibilityChecks.patched
    run_c = sources.CompatibilityChecks.run_c

    def program(self):
        errno_h = self.patched('xnu', BSD_ERRNO_H)
        bsd_errno = ''.join('#define BSD_%s %s\n' % match for match in
                            dict(re.findall(r'^#define\s+(E[A-Z0-9]+)\s+(\d+)\b', errno_h, re.M)).items())
        errno_c = self.patched('xnu', ERRNO_C)
        table = errno_c[errno_c.index('static const int linux_to_darwin'):]
        table = table[:table.index('int errno_linux_to_bsd')] + sources.function(errno_c, 'errno_linux_to_bsd')
        conversion = sources.function(self.patched('xnu', SOCKOPT_C), 'sockopt_bsd_to_linux')
        getsockopt_c = self.patched('xnu', GETSOCKOPT_C)
        queued = re.search(r'^#define LINUX_FIONREAD.*?\n#define LINUX_TIOCOUTQ.*?\n', getsockopt_c, re.M | re.S).group(0)
        getsockopt = bsd_names(queued + sources.function(getsockopt_c, 'sockopt_queued') +
                               sources.function(getsockopt_c, 'sys_getsockopt'))
        return r'''
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <unistd.h>
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/select.h>
#include <sys/socket.h>
''' + bsd_errno + self.patched('xnu', DUCT_ERRNO_H) + self.patched('xnu', SOCKOPT_H) + \
            self.patched('xnu', TIMEVAL_H) + r'''
#define LOCAL_PEERCRED 1
struct xucred { int cr_version; };
/* the emulation's raw Linux syscall: here the host call, returning -errno */
#define LINUX_SYSCALL(nr, ...) host_##nr(__VA_ARGS__)
static long host___NR_getsockopt(int fd, int level, int name, void* value, int* length)
{
	socklen_t size = (socklen_t) *length;
	int ret = getsockopt(fd, level, name, value, &size);
	*length = (int) size;
	return ret < 0 ? -errno : ret;
}
static long host___NR_ioctl(int fd, unsigned long request, void* value)
{
	assert(!"SO_NREAD and SO_NWRITE are not asked here (test_socket_options.py)");
	return 0;
}
/* the descriptor checks are answered elsewhere (test_socket_options.py) */
static long darling_socket_fd_check(int fd)
{
	assert(!"no unknown option is asked here");
	return 0;
}
/* SO_NOSIGPIPE is answered elsewhere (test_socket_connectx.py) */
static long darling_nosigpipe_getsockopt(int fd, void* value, int* length)
{
	assert(!"SO_NOSIGPIPE is not asked here");
	return 0;
}
/* IPPROTO_TCP is answered elsewhere (test_tcp_options.py) */
static long darling_tcpopt_getsockopt(int fd, int name, void* value, int* length)
{
	assert(!"IPPROTO_TCP is not asked here");
	return 0;
}
''' + bsd_names(table + conversion) + getsockopt + r'''
static int refused_socket(void)
{
	struct sockaddr_in address = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
	socklen_t length = sizeof(address);
	int probe = socket(AF_INET, SOCK_STREAM, 0), fd, ret;
	fd_set write, except;
	struct timeval timeout = { 2, 0 };
	/* a loopback port that nothing holds: bind an ephemeral port, then release it */
	assert(bind(probe, (struct sockaddr*) &address, sizeof(address)) == 0);
	assert(getsockname(probe, (struct sockaddr*) &address, &length) == 0);
	close(probe);
	fd = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
	assert(fcntl(fd, F_SETFL, O_NONBLOCK) == 0);
	ret = connect(fd, (struct sockaddr*) &address, sizeof(address));
	assert(ret < 0);
	/* the client accepts EAGAIN (35) or EINPROGRESS (36) and then selects */
	assert(errno_linux_to_bsd(-errno) == -BSD_EINPROGRESS || errno_linux_to_bsd(-errno) == -BSD_ECONNREFUSED);
	FD_ZERO(&write); FD_ZERO(&except); FD_SET(fd, &write); FD_SET(fd, &except);
	/* refused: writable at once, as on macOS (the client counts select() == 1 as connected) */
	assert(select(fd + 1, NULL, &write, &except, &timeout) == 1);
	assert(FD_ISSET(fd, &write) && !FD_ISSET(fd, &except));
	return fd;
}

int main(void)
{
	int fd, error, length;
	char byte = 0;
	signal(SIGPIPE, SIG_IGN);

	/* the macOS numbers, so a misread header cannot make both sides agree */
	assert(BSD_EINPROGRESS == 36 && BSD_ECONNREFUSED == 61 && BSD_ENOTCONN == 57 && BSD_EPIPE == 32);
	assert(BSD_EINVAL == 22 && BSD_ECONNRESET == 54 && BSD_ETIMEDOUT == 60 && BSD_EHOSTUNREACH == 65);
	assert(errno_linux_to_bsd(-EINPROGRESS) == -36 && errno_linux_to_bsd(ECONNREFUSED) == 61);
	assert(errno_linux_to_bsd(-ENOTCONN) == -57 && errno_linux_to_bsd(-EPIPE) == -32);
	assert(errno_linux_to_bsd(-ECONNRESET) == -54 && errno_linux_to_bsd(-ETIMEDOUT) == -60);
	assert(errno_linux_to_bsd(-EHOSTUNREACH) == -65 && errno_linux_to_bsd(-ENETUNREACH) == -BSD_ENETUNREACH);

	/* getsockopt(SO_ERROR) after the refused connect: ECONNREFUSED once, then 0; write: EPIPE */
	fd = refused_socket();
	error = -1; length = sizeof(error);
	assert(sys_getsockopt(fd, BSD_SOL_SOCKET, BSD_SO_ERROR, &error, &length) == 0);
	assert(error == BSD_ECONNREFUSED && length == sizeof(error));
	error = -1;
	assert(sys_getsockopt(fd, BSD_SOL_SOCKET, BSD_SO_ERROR, &error, &length) == 0 && error == 0);
	assert(write(fd, &byte, 1) < 0 && errno_linux_to_bsd(-errno) == -BSD_EPIPE);
	close(fd);

	/* the client's path: no SO_ERROR check, the TLS handshake writes first */
	fd = refused_socket();
	assert(write(fd, &byte, 1) < 0 && errno_linux_to_bsd(-errno) == -BSD_ECONNREFUSED);
	assert(write(fd, &byte, 1) < 0 && errno_linux_to_bsd(-errno) == -BSD_EPIPE);
	close(fd);

	/* reading a refused socket: end of file (as on macOS) or ENOTCONN, never EINVAL */
	fd = refused_socket();
	assert(sys_getsockopt(fd, BSD_SOL_SOCKET, BSD_SO_ERROR, &error, &length) == 0);
	length = (int) read(fd, &byte, 1);
	assert(length == 0 || (length < 0 && errno_linux_to_bsd(-errno) == -BSD_ENOTCONN));
	close(fd);
	return 0;
}
'''

    def test_refused_nonblocking_connect_reports_macos_errno_values(self):
        self.run_c(self.program())

    def test_so_error_value_is_translated(self):
        source = self.patched('xnu', GETSOCKOPT_C)
        branch = source[source.index('optname == BSD_SO_ERROR'):]
        self.assertIn('*err = errno_linux_to_bsd(*err);', branch[:branch.index('}')])


if __name__ == '__main__':
    unittest.main()
