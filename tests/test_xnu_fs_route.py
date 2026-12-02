"""statfs names the guest's volumes as macOS 15.5 does, and the routing table answers
`route get default` and `netstat -rn` the way a Mac's PF_ROUTE socket and net.route
sysctl do.

Source-only: reads patches/xnu.patch and compiles the pure helpers from the patched
C files against small fakes. Never starts Darling.
On macOS 15.5 `mount` prints "/dev/disk3s1s1 on / (apfs, sealed, local, read-only,
journaled)" on the Apple silicon reference Mac and "/dev/disk1s5s1 on / (...)" on an
Intel one, "devfs on /dev (devfs, local, nobrowse)" and the Data volume with "(apfs,
local, journaled, nobrowse, protect, root data)"; statfs on an APFS volume reports
f_iosize 1048576, and on a firmlinked path (/Users, /private/tmp) the Data volume. `route -n get default` prints "interface: en0" and
`netstat -rn` lists the default route with flags UGScg.
"""
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
XNU_PATCH = ROOT / 'patches/xnu.patch'
EMU = 'darling/src/libsystem_kernel/emulation/'
STAT = EMU + 'src/xnu_syscall/bsd/impl/stat/'
ROUTE = EMU + 'src/xnu_syscall/bsd/helper/network/route.c'


def patched_file(path):
    """The added and kept lines of path's hunks in patches/xnu.patch."""
    text = XNU_PATCH.read_text()
    start = text.index('+++ b/' + path + '\n')
    end = text.find('\ndiff --git ', start)
    section = text[start:end if end != -1 else len(text)]
    return '\n'.join(line[1:] for line in section.splitlines()[1:]
                     if line[:1] in ('+', ' ') and not line.startswith('+++'))


def c_function(source, name):
    """The full definition of C function name in source."""
    match = re.search(r'^(?:static )?[\w ]+?\**\s*\b' + name + r'\([^;]*?\)\n\{\n', source, re.M)
    if not match:
        raise AssertionError(name + ' not found')
    end = source.index('\n}\n', match.start())
    return source[match.start():end + 3]


def between(source, start, end):
    first = source.index(start)
    return source[first:source.index(end, first)]


def run_harness(harness):
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / 'harness.c'
        binary = Path(tmp) / 'harness'
        src.write_text(harness)
        subprocess.run(['cc', '-std=gnu11', '-w', '-o', str(binary), str(src)], check=True)
        subprocess.run([str(binary)], check=True, timeout=10)


STATFS_HARNESS = r'''
#include <assert.h>
#include <string.h>
#include <stddef.h>
static size_t test_strlcpy(char* dst, const char* src, size_t size)
{
	size_t len = strlen(src);
	if (size) {
		size_t n = len < size - 1 ? len : size - 1;
		memcpy(dst, src, n);
		dst[n] = 0;
	}
	return len;
}
#define strlcpy test_strlcpy
/* struct bsd_statfs64 of the patched conversion/stat/common.h: macOS's struct statfs64 */
struct bsd_statfs64
{
	unsigned int f_bsize;
	int f_iosize;
	long long f_blocks;
	long long f_bfree;
	long long f_bavail;
	long long f_files;
	long long f_ffree;
	unsigned long long f_fsid;
	unsigned int f_owner;
	unsigned int f_type;
	unsigned int f_flags;
	unsigned int f_fssubtype;
	char f_fstypename[16];
	char f_mntonname[1024];
	char f_mntfromname[1024];
	unsigned int f_flags_ext;
	unsigned int f_reserved[7];
};
/* statfs("/dev/null") as the guest sees it: the device file system, all used. */
static long sys_statfs64(const char* path, struct bsd_statfs64* buf)
{
	memset(buf, 0, sizeof(*buf));
	if (strcmp(path, "/dev/null") != 0)
		return -2;
	buf->f_bsize = 4096;
	buf->f_files = 782;
	buf->f_type = 19;
	buf->f_flags = 0x04101000;
	strcpy(buf->f_fstypename, "devfs");
	strcpy(buf->f_mntonname, "/dev");
	strcpy(buf->f_mntfromname, "devfs");
	return 0;
}
@FUNCTIONS@
/* A converted Linux statfs: the guest path of the Linux mount point and the Linux names. */
static struct bsd_statfs64 linux_view(const char* path, const char* mnt, const char* type, unsigned int flags)
{
	struct bsd_statfs64 b;
	memset(&b, 0, sizeof(b));
	b.f_bsize = 4096;
	b.f_blocks = 1000; b.f_bfree = 400; b.f_bavail = 300; b.f_files = 77; b.f_ffree = 55;
	b.f_fsid = 0x1234;
	b.f_type = 0xEF53;
	b.f_flags = flags;
	strcpy(b.f_mntonname, mnt);
	strcpy(b.f_fstypename, type);
	strcpy(b.f_mntfromname, "/dev/nvme0n1p2");
	lolsys_guest_volume(&b, path);
	return b;
}
static int is_volume(const struct bsd_statfs64* b, const char* on, const char* from, unsigned int flags,
	unsigned int ext)
{
	return strcmp(b->f_mntonname, on) == 0 && strcmp(b->f_mntfromname, from) == 0 &&
		strcmp(b->f_fstypename, "apfs") == 0 && b->f_type == 26 && b->f_iosize == 1048576 &&
		b->f_flags == flags && b->f_flags_ext == ext &&
		/* the real numbers stay */
		b->f_bsize == 4096 && b->f_blocks == 1000 && b->f_bfree == 400 && b->f_bavail == 300 &&
		b->f_files == 77 && b->f_ffree == 55 && b->f_fsid == 0x1234;
}
int main(void)
{
	/* f_flags of each volume on the reference Mac (macOS 15.5). */
	const unsigned int ROOT = 0x4480d001, DATA = 0x04909080, VM = 0x14909004, OTHER = 0x04909000;
	struct bsd_statfs64 b;
	unsigned int t;

	assert(sizeof(struct bsd_statfs64) == 2168);
	assert(offsetof(struct bsd_statfs64, f_flags_ext) == 2136);

	/* Linux disk file systems are local APFS volumes; a few keep their macOS names. */
	assert(strcmp(lolsys_macos_fstype("overlay", &t), "apfs") == 0 && t == 0x1a);
	assert(strcmp(lolsys_macos_fstype("ext4", &t), "apfs") == 0 && t == 26);
	assert(strcmp(lolsys_macos_fstype("btrfs", NULL), "apfs") == 0);
	assert(strcmp(lolsys_macos_fstype("tmpfs", NULL), "apfs") == 0);
	assert(strcmp(lolsys_macos_fstype("devtmpfs", &t), "devfs") == 0 && t == 19);
	assert(strcmp(lolsys_macos_fstype("vfat", &t), "msdos") == 0 && t == 0);
	assert(strcmp(lolsys_macos_fstype("nfs4", &t), "nfs") == 0 && t == 2);
	assert(strcmp(lolsys_macos_fstype("cifs", NULL), "smbfs") == 0);
	assert(strcmp(lolsys_macos_fstype("iso9660", NULL), "cd9660") == 0);
	assert(lolsys_macos_fstype("proc", NULL) == NULL && lolsys_macos_fstype("sysfs", NULL) == NULL);

	/* Outside the firmlinked folders the prefix is the sealed system snapshot on /. */
	b = linux_view("/", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/", "/dev/disk1s5s1", ROOT, 0) && lolsys_statfs_is_sealed(&b));
	b = linux_view("/System/Library/Frameworks", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/", "/dev/disk1s5s1", ROOT, 0));
	b = linux_view("/usr/bin", "/", "ext4", 0x1000);
	assert(is_volume(&b, "/", "/dev/disk1s5s1", ROOT, 0));
	b = linux_view("/System/Volumes", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/", "/dev/disk1s5s1", ROOT, 0));
	/* The firmlinked folders, and what the host stacks inside them, are the Data volume. */
	b = linux_view("/Users/Shared/Riot Games", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/System/Volumes/Data", "/dev/disk1s1", DATA, 1) && !lolsys_statfs_is_sealed(&b));
	b = linux_view("/private/tmp/x", "/private/tmp", "tmpfs", 0x1000);
	assert(is_volume(&b, "/System/Volumes/Data", "/dev/disk1s1", DATA, 1));
	b = linux_view("/usr/local/bin", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/System/Volumes/Data", "/dev/disk1s1", DATA, 1));
	b = linux_view("/System/Library/Caches/x", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/System/Volumes/Data", "/dev/disk1s1", DATA, 1));
	b = linux_view("/System/Volumes/Data", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/System/Volumes/Data", "/dev/disk1s1", DATA, 1));
	b = linux_view("/Applications", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/System/Volumes/Data", "/dev/disk1s1", DATA, 1));
	b = linux_view("/Library/Preferences", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/System/Volumes/Data", "/dev/disk1s1", DATA, 1));
	/* A sibling name is not a firmlink. */
	b = linux_view("/Usersx", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/", "/dev/disk1s5s1", ROOT, 0));
	/* The host root behind /Volumes/SystemRoot is reached through /Volumes: Data. */
	b = linux_view("/Volumes/SystemRoot/etc/hosts", "/Volumes/SystemRoot", "ext4", 0x1000);
	assert(is_volume(&b, "/System/Volumes/Data", "/dev/disk1s1", DATA, 1));
	b = linux_view("/Volumes/SystemRoot/tmp/a", "/Volumes/SystemRoot/tmp", "btrfs", 0x1000);
	assert(is_volume(&b, "/System/Volumes/Data", "/dev/disk1s1", DATA, 1));
	/* A read-only Linux mount stays read-only. */
	b = linux_view("/Users/u", "/", "overlay", 0x1000 | 0x1);
	assert(is_volume(&b, "/System/Volumes/Data", "/dev/disk1s1", DATA | 0x1, 1));
	/* The other volumes of the group. */
	b = linux_view("/System/Volumes/VM", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/System/Volumes/VM", "/dev/disk1s4", VM, 0));
	b = linux_view("/System/Volumes/Preboot", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/System/Volumes/Preboot", "/dev/disk1s2", OTHER, 0));
	b = linux_view("/System/Volumes/Update", "/", "overlay", 0x1000);
	assert(is_volume(&b, "/System/Volumes/Update", "/dev/disk1s6", OTHER, 0));
	/* The empty auto_home automount holds nothing. */
	b = linux_view("/System/Volumes/Data/home", "/", "overlay", 0x1000);
	assert(strcmp(b.f_mntonname, "/System/Volumes/Data/home") == 0 && strcmp(b.f_mntfromname, "map auto_home") == 0);
	assert(strcmp(b.f_fstypename, "autofs") == 0 && b.f_type == 29 && b.f_flags == 0x04500000);
	assert(b.f_blocks == 0 && b.f_bavail == 0 && b.f_files == 0 && b.f_bsize == 1024 && b.f_iosize == 512);
	/* The guest /dev is devfs on /dev, even where the prefix holds the directory. */
	b = linux_view("/dev", "/", "overlay", 0x1000);
	assert(strcmp(b.f_fstypename, "devfs") == 0 && strcmp(b.f_mntonname, "/dev") == 0);
	assert(strcmp(b.f_mntfromname, "devfs") == 0 && b.f_type == 19 && b.f_flags == 0x04101000);
	/* The prefix's /dev directory is on the disk overlay: its numbers come from the
	 * device file system behind /dev/null, never the whole disk's. */
	assert(b.f_blocks == 0 && b.f_bfree == 0 && b.f_files == 782 && b.f_ffree == 0);
	b = linux_view("/dev/null", "/Volumes/SystemRoot/dev", "devtmpfs", 0x1000);
	assert(b.f_type == 19 && strcmp(b.f_mntonname, "/dev") == 0);
	/* macOS devfs is always full: the used blocks and files, nothing free. */
	assert(b.f_blocks == 600 && b.f_bfree == 0 && b.f_bavail == 0 && b.f_files == 22 && b.f_ffree == 0);
	b = linux_view("/dev/pts/3", "/dev/pts", "devpts", 0x1000);
	assert(b.f_type == 19 && strcmp(b.f_fstypename, "devfs") == 0);
	b = linux_view("/devices", "/", "overlay", 0x1000);
	assert(strcmp(b.f_fstypename, "apfs") == 0 && strcmp(b.f_mntonname, "/") == 0);
	/* Linux-only file systems keep their name and mount point. */
	b = linux_view("/proc/1/stat", "/proc", "proc", 0x1000);
	assert(b.f_type == 0xEF53 && strcmp(b.f_fstypename, "proc") == 0 && strcmp(b.f_mntonname, "/proc") == 0);
	/* A removable or network volume keeps its own mount point and macOS name. */
	b = linux_view("/Volumes/SystemRoot/media/stick/a", "/Volumes/SystemRoot/media/stick", "vfat", 0x1000);
	assert(strcmp(b.f_fstypename, "msdos") == 0 && strcmp(b.f_mntonname, "/Volumes/SystemRoot/media/stick") == 0);
	assert(b.f_flags == 0x1000 && b.f_iosize == 4096);

	/* The volume index follows /usr/share/firmlinks. */
	assert(lolsys_volume_index("/Volumes") == LOLSYS_VOL_DATA);
	assert(lolsys_volume_index("/opt/homebrew") == LOLSYS_VOL_DATA);
	assert(lolsys_volume_index("/cores") == LOLSYS_VOL_DATA);
	assert(lolsys_volume_index("/usr/share/snmp") == LOLSYS_VOL_DATA);
	assert(lolsys_volume_index("/usr/share/man") == LOLSYS_VOL_ROOT);
	assert(lolsys_volume_index("/System/Library") == LOLSYS_VOL_ROOT);
	assert(lolsys_volume_index("") == LOLSYS_VOL_ROOT);

	/* getfsstat's list, in the Intel Mac's `mount` order, without Apple silicon's volumes. */
	assert(LOLSYS_VOL_COUNT == 7);
	assert(strcmp(lolsys_volumes[0].mnton, "/") == 0 && strcmp(lolsys_volumes[1].mnton, "/dev") == 0);
	assert(strcmp(lolsys_volumes[2].mnton, "/System/Volumes/VM") == 0);
	assert(strcmp(lolsys_volumes[3].mnton, "/System/Volumes/Preboot") == 0);
	assert(strcmp(lolsys_volumes[4].mnton, "/System/Volumes/Update") == 0);
	assert(strcmp(lolsys_volumes[5].mnton, "/System/Volumes/Data") == 0);
	assert(strcmp(lolsys_volumes[6].mnton, "/System/Volumes/Data/home") == 0);
	for (t = 0; t < LOLSYS_VOL_COUNT; t++) {
		assert(lolsys_volume_index(lolsys_volumes[t].probe) == (int) t);
		assert(strstr(lolsys_volumes[t].mnton, "SystemRoot") == NULL);
		assert(strstr(lolsys_volumes[t].mnton, "xarts") == NULL && strstr(lolsys_volumes[t].mnton, "iSCPreboot") == NULL);
		assert(strstr(lolsys_volumes[t].mnton, "Hardware") == NULL && strstr(lolsys_volumes[t].mnton, "mnt1") == NULL);
	}

	/* A mount point covers itself and what lies below it, not a longer sibling name. */
	assert(lolsys_mount_covers("/", 1, "/anything"));
	assert(lolsys_mount_covers("/tmp", 4, "/tmp") && lolsys_mount_covers("/tmp", 4, "/tmp/x"));
	assert(!lolsys_mount_covers("/tmp", 4, "/tmpx") && !lolsys_mount_covers("/tmp", 4, "/tm"));
	assert(lolsys_path_in("/dev", "/dev") && !lolsys_path_in("/devx", "/dev"));
	return 0;
}
'''

ROUTE_HARNESS = r'''
#include <assert.h>
#include <string.h>
#include <stddef.h>
@FUNCTIONS@
static const unsigned char* sockaddr_at(const char* msg, int addrs, int which)
{
	const char* cp = msg + sizeof(struct lolrt_msghdr);
	int bit;
	for (bit = 1; bit < which; bit <<= 1)
		if (addrs & bit)
			cp += lolrt_roundup((unsigned char) cp[0]);
	return (const unsigned char*) cp;
}
static int request(char* out, int type, int version, int family, int with_mask)
{
	struct lolrt_msghdr h;
	int at = sizeof(h);
	memset(out, 0, 256);
	/* route(8): RTA_DST 0.0.0.0, RTA_NETMASK of length 0, RTA_IFP an empty sockaddr_dl */
	out[at] = 16; out[at + 1] = family; at += 16;
	if (with_mask) at += 4;
	out[at] = 20; out[at + 1] = LOLRT_AF_LINK; at += 20;
	memset(&h, 0, sizeof(h));
	h.msglen = at;
	h.version = version;
	h.type = type;
	h.addrs = LOLRT_RTA_DST | (with_mask ? LOLRT_RTA_NETMASK : 0) | LOLRT_RTA_IFP;
	h.seq = 7;
	memcpy(out, &h, sizeof(h));
	return at;
}
int main(void)
{
	struct lolrt_route r[6];
	unsigned char a[4];
	int n = 0;

	assert(sizeof(struct lolrt_msghdr) == 92);
	assert(sizeof(struct lolrt_sockaddr_in) == 16 && sizeof(struct lolrt_sockaddr_dl) == 20);
	assert(lolrt_roundup(0) == 4 && lolrt_roundup(16) == 16 && lolrt_roundup(23) == 24);

	assert(!lolrt_parse_line("Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT", &r[0]));
	assert(!lolrt_parse_line("", &r[0]) && !lolrt_parse_line("eth0\t0000", &r[0]));
	assert(lolrt_parse_line("wlo1\t00000000\t0102A8C0\t0003\t0\t0\t600\t00000000\t0\t0\t0", &r[n++]));
	memcpy(a, &r[0].gateway, 4);
	assert(a[0] == 192 && a[1] == 168 && a[2] == 2 && a[3] == 1);
	assert(strcmp(r[0].name, "wlo1") == 0 && r[0].flags == 3 && r[0].metric == 600 && r[0].dst == 0);
	assert(lolrt_parse_line("eth0\t00000000\t0101000A\t0003\t0\t0\t100\t00000000\t0\t0\t0", &r[n++]));
	assert(lolrt_parse_line("wlo1\t0002A8C0\t00000000\t0001\t0\t0\t600\t00FFFFFF\t0\t0\t0", &r[n++]));
	assert(lolrt_parse_line("virbr0\t0000FEA9\t00000000\t0001\t0\t0\t1000\t0000FFFF\t0\t0\t0", &r[n++]));
	assert(lolrt_parse_line("down0\t0003A8C0\t00000000\t0000\t0\t0\t0\t00FFFFFF\t0\t0\t0", &r[n++]));

	/* `route get default`: the 0/0 route with the lowest metric. */
	assert(lolrt_select(r, n, 0, 1, 0) == 1);
	/* No netmask: the longest matching prefix. */
	a[0] = 192; a[1] = 168; a[2] = 2; a[3] = 5;
	unsigned int dst; memcpy(&dst, a, 4);
	assert(lolrt_select(r, n, dst, 0, 0) == 2);
	a[0] = 8; a[1] = 8; a[2] = 8; a[3] = 8; memcpy(&dst, a, 4);
	assert(lolrt_select(r, n, dst, 0, 0) == 1);
	/* A route that is not up is not answered; no default route is ESRCH upstream. */
	a[0] = 192; a[1] = 168; a[2] = 3; a[3] = 1; memcpy(&dst, a, 4);
	assert(lolrt_select(r, n, dst, 0, 0) == 1);
	assert(lolrt_select(r + 2, 3, 0, 1, 0) == -1);

	char req[256];
	unsigned int rdst = 1, rmask = 1; int have_mask = 0, seq = 0;
	int len = request(req, LOLRT_RTM_GET, LOLRT_VERSION, LOLRT_AF_INET, 1);
	assert(lolrt_parse_request(req, len, &rdst, &have_mask, &rmask, &seq) == 0);
	assert(rdst == 0 && rmask == 0 && have_mask == 1 && seq == 7);
	len = request(req, LOLRT_RTM_GET, LOLRT_VERSION, LOLRT_AF_INET, 0);
	assert(lolrt_parse_request(req, len, &rdst, &have_mask, &rmask, &seq) == 0 && have_mask == 0);
	len = request(req, 0x1 /* RTM_ADD */, LOLRT_VERSION, LOLRT_AF_INET, 1);
	assert(lolrt_parse_request(req, len, &rdst, &have_mask, &rmask, &seq) == LOLRT_EPERM);
	len = request(req, LOLRT_RTM_GET, 4, LOLRT_AF_INET, 1);
	assert(lolrt_parse_request(req, len, &rdst, &have_mask, &rmask, &seq) == LOLRT_EINVAL);
	len = request(req, LOLRT_RTM_GET, LOLRT_VERSION, 30 /* AF_INET6 */, 1);
	assert(lolrt_parse_request(req, len, &rdst, &have_mask, &rmask, &seq) == LOLRT_ESRCH);
	assert(lolrt_parse_request(req, 40, &rdst, &have_mask, &rmask, &seq) == LOLRT_EINVAL);

	/* The RTM_GET reply route(8)'s print_getmsg reads. */
	char msg[512];
	struct lolrt_msghdr h;
	int measured = lolrt_build(NULL, 0, &r[0], 2, 1500, LOLRT_RTM_GET, 1, 42, 7, LOLRT_RTF_DONE);
	int built = lolrt_build(msg, sizeof(msg), &r[0], 2, 1500, LOLRT_RTM_GET, 1, 42, 7, LOLRT_RTF_DONE);
	assert(measured == built && built == 92 + 16 + 16 + 16 + 20);
	memcpy(&h, msg, sizeof(h));
	assert(h.msglen == built && h.version == 5 && h.type == LOLRT_RTM_GET && h.index == 2);
	assert(h.pid == 42 && h.seq == 7 && h.error == 0 && h.rmx_mtu == 1500);
	assert(h.addrs == (LOLRT_RTA_DST | LOLRT_RTA_GATEWAY | LOLRT_RTA_NETMASK | LOLRT_RTA_IFP));
	/* <UP,GATEWAY,DONE,STATIC,PRCLONING,GLOBAL> */
	assert(h.flags == (0x1 | 0x2 | 0x40 | 0x800 | 0x10000 | 0x40000000));
	const unsigned char* sa = sockaddr_at(msg, h.addrs, LOLRT_RTA_GATEWAY);
	assert(sa[0] == 16 && sa[1] == LOLRT_AF_INET && sa[4] == 192 && sa[7] == 1);
	sa = sockaddr_at(msg, h.addrs, LOLRT_RTA_NETMASK);
	assert(sa[0] == 16 && sa[1] == LOLRT_AF_INET && sa[4] == 0);
	sa = sockaddr_at(msg, h.addrs, LOLRT_RTA_IFP);
	assert(sa[1] == LOLRT_AF_LINK && sa[2] == 2 && sa[5] == 4 && memcmp(sa + 8, "wlo1", 4) == 0);

	/* A NET_RT_DUMP2 entry of an on-link network: gateway link#N, flags UCS. */
	built = lolrt_build(msg, sizeof(msg), &r[2], 3, 0, LOLRT_RTM_GET2, 0, 0, 0, 0);
	memcpy(&h, msg, sizeof(h));
	assert(built == 92 + 16 + 20 + 16 && h.type == LOLRT_RTM_GET2);
	assert(h.flags == (0x1 | 0x100 | 0x800) && h.pid == 0 && h.seq == 0);
	sa = sockaddr_at(msg, h.addrs, LOLRT_RTA_GATEWAY);
	assert(sa[1] == LOLRT_AF_LINK && sa[2] == 3 && sa[5] == 0);
	/* Too small a buffer is never written past. */
	memset(msg, 0x5a, sizeof(msg));
	assert(lolrt_build(msg, 20, &r[0], 1, 0, LOLRT_RTM_GET, 1, 0, 0, 0) > 20);
	assert((unsigned char) msg[0] == 0x5a && (unsigned char) msg[20] == 0x5a);
	return 0;
}
'''


@unittest.skipUnless(shutil.which('cc'), 'needs a C compiler')
class StatfsVolumeTests(unittest.TestCase):
    def test_guest_volume_names(self):
        statfs = patched_file(STAT + 'statfs.c')
        table = between(statfs, '#define LOLSYS_VFS_NFS 2', '/* The macOS name of a Linux')
        functions = [table] + [c_function(statfs, name) for name in (
            'lolsys_macos_fstype', 'lolsys_path_in', 'lolsys_volume_index', 'lolsys_set_volume',
            'lolsys_guest_volume', 'lolsys_statfs_is_sealed', 'lolsys_mount_covers')]
        run_harness(STATFS_HARNESS.replace('@FUNCTIONS@', '\n'.join(functions)))


class StatfsSourceTests(unittest.TestCase):
    def test_statfs_and_fstatfs_present_the_macos_volume(self):
        statfs = patched_file(STAT + 'statfs.c')
        self.assertIn('\tmemset(buf, 0, sizeof(*buf));\n\tstatfs_linux_to_bsd64(&lbuf, buf);', statfs)
        self.assertIn('lolsys_present_statfs(buf, vc.path, uargs.path);', statfs)
        self.assertIn('buf->f_iosize = (v->type == LOLSYS_VFS_APFS) ? LOLSYS_APFS_IOSIZE : (int) buf->f_bsize;',
                      statfs)
        self.assertIn('\tlolsys_guest_volume(buf, guest_path);\n}', statfs)
        self.assertIn('#define LOLSYS_APFS_IOSIZE (1024 * 1024)', statfs)
        self.assertIn('if (!lolsys_mount_covers(e->mnton, len, path) || len < max_len)', statfs)
        fstatfs = patched_file(STAT + 'fstatfs.c')
        # The mount table holds Linux paths; fdpath gives the guest one.
        self.assertIn('__simple_sprintf(link, "/proc/self/fd/%d", fd);', fstatfs)
        self.assertIn('lolsys_present_statfs(buf, host_path, path);', fstatfs)
        self.assertNotIn('buf->f_iosize = 512;', fstatfs)

    def test_getfsstat_lists_the_mac_volumes_with_the_statfs_names(self):
        getfsstat = patched_file(STAT + 'getfsstat.c')
        body = getfsstat[getfsstat.index('long sys_getfsstat64('):]
        # The fixed list of the Mac's volumes, each read through statfs; no Linux mount table.
        self.assertIn('for (index = 0; index < lolsys_volume_count(); index++)', body)
        self.assertIn('if (lolsys_listed_volume(index, buf != NULL ? &buf[count] : &sbuf) != 0)', body)
        self.assertNotIn('/proc/self/mounts', getfsstat)
        self.assertNotIn('"/Volumes/SystemRoot"', getfsstat)
        statfs = patched_file(STAT + 'statfs.c')
        listed = c_function(statfs, 'lolsys_listed_volume')
        self.assertIn('if (sys_statfs64(lolsys_volumes[index].probe, buf) != 0)', listed)
        self.assertIn('if (strcmp(buf->f_mntonname, lolsys_volumes[index].mnton) != 0)', listed)
        header = patched_file(EMU + 'include/xnu_syscall/bsd/impl/stat/statfs.h')
        for line in ('int lolsys_volume_count(void);',
                     'int lolsys_listed_volume(int index, struct bsd_statfs64* buf);',
                     'int lolsys_statfs_is_sealed(const struct bsd_statfs64* buf);'):
            self.assertIn(line, header)
        common = patched_file(EMU + 'include/conversion/stat/common.h')
        self.assertIn('\tunsigned int f_flags_ext; /* darling-lol: MNT_EXT_* flags, as in macOS\'s struct statfs */\n'
                      '\tunsigned int f_reserved[7];\n};', common)

    def test_getattrlist_reports_the_sealed_system_volume(self):
        generic = patched_file(EMU + 'include/xnu_syscall/bsd/helper/xattr/getattrlist_generic.c')
        self.assertIn('#define VOLUME_SUPPORTED (ATTR_VOL_INFO | ATTR_VOL_CAPABILITIES)', generic)
        self.assertIn('#define VOL_CAP_FMT_SEALED 0x02000000', generic)
        self.assertIn('caps[1 + VOL_CAPABILITIES_FORMAT] = lolsys_statfs_is_sealed(&sfs) ? VOL_CAP_FMT_SEALED : 0;',
                      generic)
        # Only the sealed bit is known; every other capability stays unknown.
        self.assertIn('caps[5 + VOL_CAPABILITIES_FORMAT] = VOL_CAP_FMT_SEALED;', generic)
        self.assertNotIn('caps[6', generic)
        self.assertIn('lolsys_present_statfs(&sfs, vc.path, uargs.path);', generic)
        self.assertIn('rv = sys_fstatfs64(fd, &sfs);', generic)
        # xnu: volume attributes are requested on their own.
        self.assertIn('if (alist->commonattr || alist->dirattr || alist->fileattr || alist->forkattr)\n'
                      '\t\t\treturn -EINVAL;', generic)


@unittest.skipUnless(shutil.which('cc'), 'needs a C compiler')
class RouteMessageTests(unittest.TestCase):
    def test_route_messages(self):
        source = patched_file(ROUTE)
        pure = between(source, '// BEGIN route messages', '// END route messages')
        run_harness(ROUTE_HARNESS.replace('@FUNCTIONS@', pure))

    @unittest.skipUnless(hasattr(socket, 'AF_UNIX'), 'needs AF_UNIX')
    def test_self_connected_datagram_socket_reads_back_its_reply(self):
        # The routing socket relies on an autobound AF_UNIX datagram socket connected
        # to itself: what is written to it is read back with its boundary.
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.bind('')
            name = sock.getsockname()
            self.assertTrue(name.startswith(b'\0'))
            sock.connect(name)
            sock.send(b'reply-one')
            sock.send(b'two')
            self.assertEqual(sock.recv(2048), b'reply-one')
            self.assertEqual(sock.recv(2048), b'two')


class RouteWiringTests(unittest.TestCase):
    def test_pf_route_socket_and_write(self):
        socket_c = patched_file(EMU + 'src/xnu_syscall/bsd/impl/network/socket.c')
        self.assertIn('case PF_ROUTE:\n\t\t\t// darling-lol: a read-only routing socket (helper/network/route.c)\n'
                      '\t\t\treturn darling_route_socket(type, protocol);', socket_c)
        write_c = patched_file(EMU + 'src/xnu_syscall/bsd/impl/unistd/write.c')
        hook = write_c.index('if (darling_route_socket_count > 0)')
        self.assertLess(hook, write_c.index('ret = LINUX_SYSCALL3(__NR_write, fd, mem, len);'))
        self.assertIn('if (route_ret != DARLING_ROUTE_NOT_SOCKET)\n\t\t\treturn route_ret;', write_c)

    def test_route_socket_is_read_only_and_checks_reuse(self):
        source = patched_file(ROUTE)
        self.assertIn('ret = LINUX_SYSCALL(__NR_bind, fd, &family, sizeof(family));', source)
        self.assertIn('ret = LINUX_SYSCALL(__NR_connect, fd, addr, 2 + lolrt_sockets[slot].name_len);', source)
        self.assertIn('|| memcmp(name, lolrt_sockets[slot].name, name_len) != 0)\n\t{\n\t\tlolrt_forget(slot);\n'
                      '\t\treturn DARLING_ROUTE_NOT_SOCKET;', source)
        self.assertIn('if (h.type != LOLRT_RTM_GET)\n\t\treturn LOLRT_EPERM;', source)
        self.assertIn('fd = sys_open_nocancel("/proc/net/route", 0 /* O_RDONLY */, 0);', source)
        for check in ('sizeof(struct lolrt_msghdr) == sizeof(struct rt_msghdr)',
                      'sizeof(struct lolrt_msghdr) == sizeof(struct rt_msghdr2)',
                      'LOLRT_NET_RT_DUMP == NET_RT_DUMP && LOLRT_NET_RT_FLAGS == NET_RT_FLAGS'):
            self.assertIn('_Static_assert(' + check, source)

    def test_net_route_dumps(self):
        sysctl_net = patched_file(EMU + 'src/xnu_syscall/bsd/helper/misc/sysctl_net.c')
        self.assertIn('\t\tcase NET_RT_DUMP:\n\t\tcase NET_RT_FLAGS:\n\t\tcase NET_RT_DUMP2:\n'
                      '\t\t\tstatus = darling_route_dump(name[3], name[4], name[5], old, oldlen);', sysctl_net)
        # Routing messages use the interface index getifaddrs/if_indextoname see: the
        # Linux ifindex, which NET_RT_IFLIST gives each interface too.
        lookup = between(sysctl_net, 'int darling_iflist_lookup(', '\nstatic sysctl_handler(handle_route) {')
        self.assertIn('__real_ioctl(tmp_sock, LINUX_SIOCGIFINDEX, &tmp) >= 0 && tmp.lifr_ifindex > 0', lookup)
        self.assertIn('*index = tmp.lifr_ifindex;', lookup)
        self.assertNotIn('SIOCGIFCONF', lookup)
        self.assertIn('return darling_iflist_sysctl(old, oldlen, v2);', sysctl_net)
        source = patched_file(ROUTE)
        self.assertIn('if (total + len > size)\n\t\t\t\treturn -ENOMEM;', source)
        cmake = patched_file(EMU + 'CMakeLists.txt')
        self.assertIn('\tsrc/xnu_syscall/bsd/helper/network/route.c\n', cmake)


if __name__ == '__main__':
    unittest.main()
