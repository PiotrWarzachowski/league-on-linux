/* Guest micro-benchmark for Mach IPC latency (darling-lol).
 *
 * Measures, in one process with two threads:
 *   msg   Mach message round trip (A: send+receive on its reply port; B: receive, then reply)
 *   sem   semaphore_signal/semaphore_wait ping-pong (one round trip = two hand-offs)
 *   ssig  semaphore_signal with nobody waiting (a single trap, no hand-off)
 *   mat   mach_absolute_time() call cost
 *   pth   pthread mutex/condition-variable ping-pong (one round trip = two hand-offs)
 * and prints median and p99 per round trip in microseconds (mat: nanoseconds).
 *
 * Bounded: a fixed iteration count per test (ITER, default 5000), a few seconds in total even at 200 us per trip.
 * Usage: mach_ipc_bench [iterations] [all|mat|sem|ssig|msg|pth]
 *
 * Build in the darling-lol distrobox (no SDK headers needed beyond the Darling build tree):
 *   clang -target x86_64-apple-macosx11.0 -O2 -fuse-ld=lld -nostdlib \
 *     -isysroot /usr/local/libexec/darling <darling include flags> mach_ipc_bench.c -lSystem -o mach_ipc_bench
 * (tools/build-riot-clock-fastpath-check.py shows how to take the include flags from the build tree), or with Xcode
 * on a Mac: clang -O2 mach_ipc_bench.c -o mach_ipc_bench.
 */
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <mach/semaphore.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define MAX_ITER 100000

static int iter = 5000;
static double tick_ns;
static uint64_t samples[MAX_ITER];

static int cmp_u64(const void* a, const void* b)
{
	uint64_t x = *(const uint64_t*) a, y = *(const uint64_t*) b;
	return x < y ? -1 : x > y;
}

static void report(const char* name, const char* unit, double scale)
{
	qsort(samples, iter, sizeof(samples[0]), cmp_u64);
	double med = samples[iter / 2] * tick_ns / scale;
	double p99 = samples[(iter * 99) / 100] * tick_ns / scale;
	printf("%-5s n=%d median=%.3f %s p99=%.3f %s\n", name, iter, med, unit, p99, unit);
	fflush(stdout);
}

/* ---- Mach message round trip ---- */
typedef struct {
	mach_msg_header_t h;
	int payload[4];
} small_msg_t;
typedef struct {
	small_msg_t m;
	mach_msg_trailer_t t;
} small_rcv_t;

static mach_port_t service_port;

static void* msg_server(void* arg)
{
	(void) arg;
	small_rcv_t buf;
	memset(&buf, 0, sizeof(buf));
	kern_return_t kr = mach_msg(&buf.m.h, MACH_RCV_MSG, 0, sizeof(buf), service_port, MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL);
	while (kr == KERN_SUCCESS) {
		mach_port_t reply = buf.m.h.msgh_remote_port;
		int id = buf.m.h.msgh_id;
		buf.m.h.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE, 0);
		buf.m.h.msgh_size = sizeof(buf.m);
		buf.m.h.msgh_remote_port = reply;
		buf.m.h.msgh_local_port = MACH_PORT_NULL;
		buf.m.h.msgh_id = id + 100;
		if (id == 999) {
			mach_msg(&buf.m.h, MACH_SEND_MSG, sizeof(buf.m), 0, MACH_PORT_NULL, MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL);
			break;
		}
		/* reply and wait for the next request in one trap, as MIG servers do */
		kr = mach_msg(&buf.m.h, MACH_SEND_MSG | MACH_RCV_MSG, sizeof(buf.m), sizeof(buf), service_port,
			MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL);
	}
	return NULL;
}

static int bench_msg(void)
{
	mach_port_t reply;
	if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &service_port) != KERN_SUCCESS)
		return 1;
	mach_port_insert_right(mach_task_self(), service_port, service_port, MACH_MSG_TYPE_MAKE_SEND);
	if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &reply) != KERN_SUCCESS)
		return 1;
	pthread_t th;
	pthread_create(&th, NULL, msg_server, NULL);

	union {
		small_msg_t s;
		small_rcv_t r;
	} buf;
	for (int i = -100; i < iter; ++i) {
		memset(&buf, 0, sizeof(buf));
		buf.s.h.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, MACH_MSG_TYPE_MAKE_SEND_ONCE);
		buf.s.h.msgh_size = sizeof(buf.s);
		buf.s.h.msgh_remote_port = service_port;
		buf.s.h.msgh_local_port = reply;
		buf.s.h.msgh_id = 1;
		buf.s.payload[0] = i;
		uint64_t t0 = mach_absolute_time();
		kern_return_t kr = mach_msg(&buf.s.h, MACH_SEND_MSG | MACH_RCV_MSG, sizeof(buf.s), sizeof(buf), reply,
			MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL);
		uint64_t t1 = mach_absolute_time();
		if (kr != KERN_SUCCESS || buf.s.h.msgh_id != 101 || buf.s.payload[0] != i) {
			printf("msg   FAILED kr=0x%x id=%d\n", kr, buf.s.h.msgh_id);
			return 1;
		}
		if (i >= 0)
			samples[i] = t1 - t0;
	}
	/* stop the server thread */
	memset(&buf, 0, sizeof(buf));
	buf.s.h.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, MACH_MSG_TYPE_MAKE_SEND_ONCE);
	buf.s.h.msgh_size = sizeof(buf.s);
	buf.s.h.msgh_remote_port = service_port;
	buf.s.h.msgh_local_port = reply;
	buf.s.h.msgh_id = 999;
	mach_msg(&buf.s.h, MACH_SEND_MSG | MACH_RCV_MSG | MACH_RCV_TIMEOUT, sizeof(buf.s), sizeof(buf), reply, 2000,
		MACH_PORT_NULL);
	pthread_join(th, NULL);
	report("msg", "us", 1000.0);
	mach_port_mod_refs(mach_task_self(), reply, MACH_PORT_RIGHT_RECEIVE, -1);
	mach_port_destroy(mach_task_self(), service_port);
	return 0;
}

/* ---- semaphore ping-pong ---- */
static semaphore_t sem_a, sem_b;
static volatile int sem_stop;

static void* sem_peer(void* arg)
{
	(void) arg;
	for (;;) {
		if (semaphore_wait(sem_a) != KERN_SUCCESS)
			return NULL;
		if (sem_stop)
			return NULL;
		semaphore_signal(sem_b);
	}
}

static int bench_sem(void)
{
	if (semaphore_create(mach_task_self(), &sem_a, SYNC_POLICY_FIFO, 0) != KERN_SUCCESS ||
	    semaphore_create(mach_task_self(), &sem_b, SYNC_POLICY_FIFO, 0) != KERN_SUCCESS)
		return 1;
	pthread_t th;
	pthread_create(&th, NULL, sem_peer, NULL);
	for (int i = -100; i < iter; ++i) {
		uint64_t t0 = mach_absolute_time();
		semaphore_signal(sem_a);
		kern_return_t kr = semaphore_wait(sem_b);
		uint64_t t1 = mach_absolute_time();
		if (kr != KERN_SUCCESS) {
			printf("sem   FAILED kr=0x%x\n", kr);
			return 1;
		}
		if (i >= 0)
			samples[i] = t1 - t0;
	}
	sem_stop = 1;
	semaphore_signal(sem_a);
	pthread_join(th, NULL);
	report("sem", "us", 1000.0);

	semaphore_destroy(mach_task_self(), sem_a);
	semaphore_destroy(mach_task_self(), sem_b);
	return 0;
}

/* a signal with nobody waiting: one trap and one server round trip, no hand-off; the banked count is consumed
 * outside the timed region */
static int bench_ssig(void)
{
	semaphore_t sem;
	if (semaphore_create(mach_task_self(), &sem, SYNC_POLICY_FIFO, 0) != KERN_SUCCESS)
		return 1;
	for (int i = 0; i < iter; ++i) {
		uint64_t t0 = mach_absolute_time();
		semaphore_signal(sem);
		uint64_t t1 = mach_absolute_time();
		samples[i] = t1 - t0;
		semaphore_wait(sem);
	}
	report("ssig", "us", 1000.0);
	semaphore_destroy(mach_task_self(), sem);
	return 0;
}

/* ---- mach_absolute_time ---- */
static void bench_mat(void)
{
	for (int i = 0; i < iter; ++i) {
		uint64_t t0 = mach_absolute_time();
		for (int k = 0; k < 100; ++k)
			(void) mach_absolute_time();
		uint64_t t1 = mach_absolute_time();
		samples[i] = t1 - t0;
	}
	report("mat", "ns/100", 1.0);
}

/* ---- pthread mutex/condvar ping-pong ---- */
static pthread_mutex_t pm = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t pc = PTHREAD_COND_INITIALIZER;
static volatile int turn; /* 0: main's turn, 1: peer's turn, 2: stop */

static void* pth_peer(void* arg)
{
	(void) arg;
	pthread_mutex_lock(&pm);
	for (;;) {
		while (turn == 0)
			pthread_cond_wait(&pc, &pm);
		if (turn == 2)
			break;
		turn = 0;
		pthread_cond_broadcast(&pc);
	}
	pthread_mutex_unlock(&pm);
	return NULL;
}

static void bench_pth(void)
{
	pthread_t th;
	pthread_create(&th, NULL, pth_peer, NULL);
	pthread_mutex_lock(&pm);
	for (int i = -100; i < iter; ++i) {
		uint64_t t0 = mach_absolute_time();
		turn = 1;
		pthread_cond_broadcast(&pc);
		while (turn != 0)
			pthread_cond_wait(&pc, &pm);
		uint64_t t1 = mach_absolute_time();
		if (i >= 0)
			samples[i] = t1 - t0;
	}
	turn = 2;
	pthread_cond_broadcast(&pc);
	pthread_mutex_unlock(&pm);
	pthread_join(th, NULL);
	report("pth", "us", 1000.0);
}

int main(int argc, char** argv)
{
	if (argc > 1)
		iter = atoi(argv[1]);
	if (iter < 100)
		iter = 100;
	if (iter > MAX_ITER)
		iter = MAX_ITER;
	mach_timebase_info_data_t tb;
	mach_timebase_info(&tb);
	tick_ns = (double) tb.numer / (double) tb.denom;
	const char* only = argc > 2 ? argv[2] : "all";
	int all = strcmp(only, "all") == 0;
	if (all || strcmp(only, "mat") == 0)
		bench_mat();
	if ((all || strcmp(only, "sem") == 0) && bench_sem())
		return 1;
	if ((all || strcmp(only, "ssig") == 0) && bench_ssig())
		return 1;
	if ((all || strcmp(only, "msg") == 0) && bench_msg())
		return 1;
	if (all || strcmp(only, "pth") == 0)
		bench_pth();
	return 0;
}
