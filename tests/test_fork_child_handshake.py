"""fork() returns only after its own child has checked in with darlingserver.

Measured in the guest with throwaway com.example.rclol.test.* jobs (launchd's
queued log read back by a root LaunchDaemon): WatchPaths, StartInterval and
RunAtLoad jobs, user agents and root daemons alike, often "Exited with code: 1"
before exec. Their StandardOutPath was never created, so the child died in its
first step, `_vproc_post_fork_ping()`, which fails when the child has no
bootstrap port. Sometimes the child was already gone when launchd attached its
EVFILT_PROC kevent (an assertion in job_start). WatchPaths jobs therefore ran on
every other change, and a RunAtLoad agent loaded at session start never ran.

launchd's runtime_fork() sets its bootstrap port to the job's manager port,
forks, and resets it to MACH_PORT_NULL as soon as fork() returns. The child's
task copies the parent's special ports when it checks in with darlingserver,
so fork() must not return before that. The parent waited on a per-process
semaphore that every checking-in child raises, without naming the child: a
raise left by a child no fork() waited for (a vfork() child, an orphan that
reached darlingserver after it was reparented to launchd) let a later fork()
return early. A guest probe reproduced it: after vfork() children, 3 of 8
fork()ed children had no bootstrap port. macOS's fork() returns a child that
already has the parent's special ports.

Now sys_fork() passes the child's PID and darlingserver waits for that child;
an interrupted wait reports EINTR (the caller retries) instead of success.
These checks never start Darling.
"""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
DSERVER = 'patches/darlingserver.patch'
XNU = 'patches/xnu.patch'
FORK = 'darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/process/fork.c'
MACH_INIT = 'libsyscall/mach/mach_init.c'


def new_side(patch, path):
    """The lines a patch leaves in `path`'s hunks (context and additions)."""
    sections = (ROOT / patch).read_text().split('diff --git ')
    section = next((s for s in sections if s.startswith('a/' + path + ' b/')), None)
    if section is None:
        raise AssertionError(f'{path} is not in {patch}')
    return '\n'.join(line[1:] for line in section.splitlines()
                     if line[:1] in (' ', '+') and not line.startswith('+++'))


def added(patch, path):
    sections = (ROOT / patch).read_text().split('diff --git ')
    section = next((s for s in sections if s.startswith('a/' + path + ' b/')), '')
    return '\n'.join(line[1:] for line in section.splitlines()
                     if line.startswith('+') and not line.startswith('+++'))


def function(code, signature):
    match = re.search(re.escape(signature) + r'[^{;]*\{', code)
    if not match:
        raise AssertionError(f'{signature} is missing')
    depth, start = 1, match.end()
    for index in range(start, len(code)):
        depth += (code[index] == '{') - (code[index] == '}')
        if depth == 0:
            return code[match.start():index + 1]
    raise AssertionError(f'{signature} is unterminated')


class ForkWaitNamesTheChildTests(unittest.TestCase):
    def test_rpc_carries_the_child_pid(self):
        rpc = new_side(DSERVER, 'scripts/generate-rpc-wrappers.py')
        self.assertRegex(rpc, r"\('fork_wait_for_child', \[\s*\('child_pid', 'int32_t'\),\s*\], \[\], "
                              r"ALLOW_INTERRUPTIONS\)")

    def test_sys_fork_parent_waits_for_its_child_and_retries_eintr(self):
        code = new_side(XNU, FORK)
        body = function(code, 'long sys_fork(void)')
        parent = body.split('else if (ret == 0)', 1)[1]
        self.assertRegex(parent, r'(?s)\}\s*else\s*\{.*?dserver_rpc_fork_wait_for_child\(ret\)')
        self.assertRegex(parent, r'while \(result == -LINUX_EINTR\)')
        self.assertIn('conversion/duct_errno.h', code)

    def test_atfork_parent_no_longer_waits_without_a_pid(self):
        body = function(new_side(XNU, MACH_INIT), 'int _mach_fork_parent(void)')
        self.assertNotIn('dserver_rpc_fork_wait_for_child', body)
        self.assertRegex(body, r'return 0;')

    def test_checkin_records_the_child_before_raising_the_parent(self):
        code = new_side(DSERVER, 'src/process.cpp')
        self.assertRegex(code, r'(?s)parent->_checkedInForkChildren\[_nspid\] = '
                               r'std::chrono::steady_clock::time_point::max\(\);\s*'
                               r'dtape_semaphore_up\(parent->_dtapeForkWaitSemaphore\);')

    def test_a_dead_child_still_counts_until_it_is_stale(self):
        # A child may check in and exit before its parent's wait arrives:
        # its death only starts the clock for dropping an unclaimed entry.
        code = added(DSERVER, 'src/process.cpp')
        self.assertRegex(code, r'(?s)auto parent = _parentProcess\.lock\(\).*?'
                               r'it->second = std::chrono::steady_clock::now\(\);')
        self.assertNotRegex(code, r'parent->_checkedInForkChildren\.erase\(_nspid\)')
        self.assertIn('_checkedInForkChildren.clear();', code)
        header = added(DSERVER, 'internal-include/darlingserver/process.hpp')
        self.assertIn('std::unordered_map<pid_t, std::chrono::steady_clock::time_point> '
                      '_checkedInForkChildren;', header)
        self.assertIn('bool waitForChildAfterFork(NSID child);', header)

    def test_interrupted_wait_reports_eintr(self):
        # The patch carries only the hunk around the change.
        call = new_side(DSERVER, 'src/call.cpp')
        self.assertRegex(call, r'(?s)ForkWaitForChild::processCall\(\) \{.*?'
                               r'if \(!process->waitForChildAfterFork\(_body\.child_pid\)\) \{\s*'
                               r'code = -EINTR;')


HARNESS = r'''
#include <cassert>
#include <chrono>
#include <cstdio>
#include <deque>
#include <mutex>
#include <shared_mutex>
#include <sys/types.h>
#include <unordered_map>
#include <unordered_set>

struct dtape_semaphore_t { int count; };
/* Children that will check in while the parent is blocked, in order. */
static std::deque<pid_t> arriving;
static bool interrupt_next;
struct Process;
static Process* parent;
static void checkin(pid_t child);
static bool dtape_semaphore_down_simple(dtape_semaphore_t* semaphore) {
	if (interrupt_next) { interrupt_next = false; return false; }
	if (semaphore->count == 0) {
		assert(!arriving.empty() && "the parent would block forever");
		pid_t child = arriving.front(); arriving.pop_front();
		checkin(child);
	}
	--semaphore->count;
	return true;
}

struct Process {
	using NSID = pid_t;
	mutable std::shared_mutex _rwlock;
	std::unordered_map<pid_t, std::chrono::steady_clock::time_point> _checkedInForkChildren;
	dtape_semaphore_t* _dtapeForkWaitSemaphore;
	bool waitForChildAfterFork(NSID child);
};
namespace DarlingServer { using Process = ::Process; }

/* WAIT_FUNCTION */

static std::unordered_set<pid_t> checked_in;
static void checkin(pid_t child) {
	/* Same order as Process::notifyCheckin: record, then raise. */
	std::unique_lock lock(parent->_rwlock);
	parent->_checkedInForkChildren[child] = std::chrono::steady_clock::time_point::max();
	checked_in.insert(child);
	++parent->_dtapeForkWaitSemaphore->count;
}

int main() {
	dtape_semaphore_t semaphore = {0};
	Process launchd;
	launchd._dtapeForkWaitSemaphore = &semaphore;
	parent = &launchd;

	/* A vfork() child (or a reparented orphan) raised the semaphore and
	 * nobody waited for it. */
	checkin(7);
	assert(semaphore.count == 1);

	/* fork() of child 9: the spare raise must not end the wait early. */
	arriving.push_back(9);
	assert(launchd.waitForChildAfterFork(9));
	assert(checked_in.count(9));
	assert(!launchd._checkedInForkChildren.count(9));

	/* A child that checked in before the parent started waiting. */
	checkin(11);
	assert(launchd.waitForChildAfterFork(11));
	assert(!launchd._checkedInForkChildren.count(11));

	/* Two threads fork at once and the second child arrives first. */
	arriving.push_back(13);
	arriving.push_back(12);
	assert(launchd.waitForChildAfterFork(12));
	assert(launchd.waitForChildAfterFork(13));

	/* A child that checked in and died before its parent asked. */
	checkin(17);
	launchd._checkedInForkChildren[17] = std::chrono::steady_clock::now();
	assert(launchd.waitForChildAfterFork(17));

	/* An orphan's entry nobody claims is dropped once it is stale. */
	checkin(19);
	launchd._checkedInForkChildren[19] = std::chrono::steady_clock::now() - std::chrono::seconds(60);
	checkin(21);
	assert(launchd.waitForChildAfterFork(21));
	assert(!launchd._checkedInForkChildren.count(19));

	/* An interrupted wait reports it, so the caller retries. */
	interrupt_next = true;
	assert(!launchd.waitForChildAfterFork(15));
	arriving.push_back(15);
	assert(launchd.waitForChildAfterFork(15));

	puts("FORK_WAIT_PASS");
	return 0;
}
'''


class ForkWaitHostTests(unittest.TestCase):
    def test_wait_ignores_raises_left_by_other_children(self):
        compiler = shutil.which('c++')
        if not compiler:
            self.skipTest('C++ compiler required')
        code = new_side(DSERVER, 'src/process.cpp')
        wait = function(code, 'bool DarlingServer::Process::waitForChildAfterFork(NSID child)')
        source = HARNESS.replace('/* WAIT_FUNCTION */', wait)
        with tempfile.TemporaryDirectory(prefix='fork-wait-') as folder:
            path, binary = Path(folder) / 'wait.cpp', Path(folder) / 'wait'
            path.write_text(source)
            build = subprocess.run([compiler, '-std=c++17', '-Wall', '-Werror', str(path), '-o', str(binary)],
                                   capture_output=True, text=True, timeout=120)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            run = subprocess.run([str(binary)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn('FORK_WAIT_PASS', run.stdout)


if __name__ == '__main__':
    unittest.main()
