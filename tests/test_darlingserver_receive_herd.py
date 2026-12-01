"""darlingserver's io_uring loop keeps one receive armed on its socket, not 32.

Measured in the guest (tests/fixtures/mach_ipc_bench.c, 2026-12-01): a semaphore_signal with nobody waiting, one
darlingserver round trip, took 12.6 us; during that loop darlingserver spent ~7 us of kernel time and the caller
~4.3 us per round trip, both far above what a datagram recvmsg/sendmsg costs. The loop armed 32 IORING_OP_RECVMSG on
the one listener socket (server.cpp start()). Each of them that finds the socket empty parks a poll entry on its wait
queue, and a datagram wakes them all: 32 poll callbacks in the sender's sendmsg, 32 task_work items in the loop,
one of which gets the message. The host replica tests/fixtures/io-uring-receive-herd.cpp, built from the patch's own
Ring, shows it: 11.4 us per round trip with 32 armed, 5.7 us with one (5.0 us for a plain blocking server), and
twice the throughput with 12 concurrent clients. One armed receive loses nothing: it is re-armed after every
completion, issued inline at the next submit, so a queued datagram completes in the same io_uring_enter, and the
socket keeps queueing (blocking senders wait) in between. DSERVER_RING_RECEIVES=N (1..32) arms more for comparisons.

The compiled check runs the replica with 1 and 32 armed receives and several clients that each keep a burst of
requests queued: every request must be answered exactly once and in order. It never starts Darling.
"""
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests/fixtures/io-uring-receive-herd.cpp'
BENCH = ROOT / 'tests/fixtures/mach_ipc_bench.c'


def patched(patch, path):
    """The hunks of `path` as the patch leaves them (context and added lines)."""
    sections = (ROOT / 'patches' / patch).read_text().split('diff --git ')
    section = next(s for s in sections if s.startswith('a/' + path + ' b/'))
    return '\n'.join(line[1:] for line in section.splitlines()
                     if line[:1] in (' ', '+') and not line.startswith('+++'))


class ArmedReceiveCountTests(unittest.TestCase):
    def setUp(self):
        self.header = patched('darlingserver.patch', 'internal-include/darlingserver/server.hpp')
        self.server = patched('darlingserver.patch', 'src/server.cpp')

    def test_one_receive_armed_by_default(self):
        self.assertIn('size_t _ringReceivesArmed = 1;', self.header)
        # the slot array keeps its capacity, so the switch can go back to the former count
        self.assertIn('static constexpr size_t ringReceiveCount = 32;', self.header)
        self.assertIn('std::array<std::optional<Message>, ringReceiveCount> _ringReceives;', self.header)

    def test_start_arms_only_the_configured_receives(self):
        start = self.server[self.server.index('// like the epoll loop, start taking calls only once initialization'):]
        start = start[:start.index('_ringReceiving = true;')]
        self.assertIn('for (size_t i = 0; i < _ringReceivesArmed; ++i) {\n\t\t\t_ringArmReceive(i);', start)
        self.assertNotIn('i < _ringReceives.size()', self.server)

    def test_switch_is_bounded_by_the_slot_array(self):
        self.assertIn('std::getenv("DSERVER_RING_RECEIVES")', self.server)
        self.assertRegex(self.server, r'count >= 1 && count <= ringReceiveCount\)\s*\{\s*_ringReceivesArmed = count;')
        self.assertIn('armed receive%s', self.server)

    def test_every_completion_rearms_its_own_slot(self):
        complete = self.server[self.server.index('void DarlingServer::Server::_ringComplete('):]
        receive = complete[:complete.index('} else if (tag == ringTagSend)')]
        # an error and a message both re-arm the slot; nothing else arms receives after start
        self.assertEqual(receive.count('_ringArmReceive(index);'), 2)
        self.assertEqual(self.server.count('_ringArmReceive('), 4)  # definition, start loop, two re-arms

    def test_documented(self):
        doc = (ROOT / 'docs/TROUBLESHOOTING.md').read_text()
        self.assertIn('`DSERVER_RING_RECEIVES=<1-32>`', doc)


class ReplicaTests(unittest.TestCase):
    def build(self, directory):
        compiler = shutil.which('c++')
        if not compiler:
            self.skipTest('C++ compiler unavailable')
        include = directory / 'darlingserver'
        include.mkdir()
        (include / 'uring.hpp').write_text(patched('darlingserver.patch', 'internal-include/darlingserver/uring.hpp'))
        source = directory / 'uring.cpp'
        source.write_text(patched('darlingserver.patch', 'src/uring.cpp'))
        binary = directory / 'receive-herd'
        subprocess.run([compiler, '-std=c++17', '-O2', '-DDSERVER_IO_URING=1', '-pthread', '-I' + str(directory),
                        str(source), str(FIXTURE), '-o', str(binary)], check=True, capture_output=True, text=True)
        return binary

    def test_every_request_answered_once_and_in_order(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            binary = self.build(directory)
            sockets = directory / 's'
            sockets.mkdir()
            for armed in ('1', '32'):
                with self.subTest(armed=armed):
                    result = subprocess.run([str(binary), 'check', armed], capture_output=True, text=True,
                                            timeout=30, env={**os.environ, 'RECEIVE_HERD_DIR': str(sockets)})
                    if result.returncode == 77:
                        self.skipTest(result.stderr.strip())
                    self.assertEqual(result.returncode, 0, result.stderr)


class BenchmarkFixtureTests(unittest.TestCase):
    """The guest benchmark used for the numbers above stays in the tree and stays bounded."""

    def test_measures_the_four_paths(self):
        source = BENCH.read_text()
        for call in ('mach_msg(', 'semaphore_signal(', 'semaphore_wait(', 'mach_absolute_time()',
                     'pthread_cond_wait('):
            self.assertIn(call, source)
        self.assertIn('median=', source)
        self.assertIn('p99=', source)

    def test_bounded(self):
        source = BENCH.read_text()
        self.assertRegex(source, r'#define MAX_ITER \d+')
        self.assertIn('if (iter > MAX_ITER)', source)
        self.assertNotRegex(source, r'\bfork\s*\(')


if __name__ == '__main__':
    unittest.main()
