// darling-lol: how many RECVMSGs darlingserver's io_uring loop arms on its listener socket.
//
// A host replica of the server's transport (src/server.cpp _ringPass): one SOCK_DGRAM listener with SO_PASSCRED,
// K armed IORING_OP_RECVMSG on it, replies sent as one linked IORING_OP_SENDMSG chain per pass, one io_uring_enter
// per pass; the clients block in sendmsg/recvmsg as the guest's RPC wrappers do. It uses darlingserver's own Ring
// (src/uring.cpp), built by tests/test_darlingserver_receive_herd.py from the patch.
//
//   io-uring-receive-herd check K   every request answered exactly once and in order, with K armed receives,
//                                   with clients that each keep a burst of requests queued (exit 0, 77 = no io_uring)
//   io-uring-receive-herd bench     round-trip median/p99 and kernel time per round trip for K = 32, 4 and 1
//                                   (bounded: 20000 round trips per line, a few seconds in total)
//
// Each armed receive that finds the socket empty leaves a poll entry on the socket's wait queue, and one datagram
// wakes all of them. Measured on the development host (Linux 6.8, i9-12900KF), bench printed:
//   K=32  median 11.4 us, server 7.5 us + client 4.8 us kernel time per round trip
//   K=1   median  5.7 us, server 2.8 us + client 2.8 us kernel time per round trip
// (a plain blocking recvmsg/sendmsg server: 5.0 us), and with 12 concurrent clients 237k vs 601k round trips/s.
#include <darlingserver/uring.hpp>

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <deque>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <string>
#include <sys/eventfd.h>
#include <sys/epoll.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>
#include <vector>

using DarlingServer::Ring;

namespace {

constexpr uint64_t tagReceive = 1ull << 56;
constexpr uint64_t tagSend = 2ull << 56;
constexpr uint64_t tagEpoll = 3ull << 56;
constexpr uint64_t tagMask = 0xffull << 56;

struct Request {
	uint32_t client;
	uint32_t sequence;
	char padding[40]; // 48 bytes, the size of a small RPC call
};

struct Slot {
	struct msghdr header;
	struct iovec vector;
	char buffer[256];
	char control[128];
	struct sockaddr_un name;
};

struct Reply {
	struct msghdr header;
	struct iovec vector;
	Request body;
	struct sockaddr_un to;
	socklen_t toLength;
};

std::string socketPath;
int listener = -1;
size_t armedCount = 1;
std::atomic<bool> stopping{false};
struct rusage serverUsage;
std::atomic<long> serverReceived{0};

long nowNs() {
	struct timespec t;
	clock_gettime(CLOCK_MONOTONIC, &t);
	return t.tv_sec * 1000000000L + t.tv_nsec;
}

int makeListener() {
	unlink(socketPath.c_str());
	int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
	int one = 1;
	setsockopt(fd, SOL_SOCKET, SO_PASSCRED, &one, sizeof(one));
	struct sockaddr_un address{};
	address.sun_family = AF_UNIX;
	strncpy(address.sun_path, socketPath.c_str(), sizeof(address.sun_path) - 1);
	if (bind(fd, reinterpret_cast<struct sockaddr*>(&address), sizeof(address)) != 0) {
		perror("bind");
		exit(1);
	}
	return fd;
}

void armReceive(Ring& ring, std::vector<Slot>& slots, size_t index) {
	Slot& slot = slots[index];
	slot.vector = {slot.buffer, sizeof(slot.buffer)};
	slot.header = {};
	slot.header.msg_name = &slot.name;
	slot.header.msg_namelen = sizeof(slot.name);
	slot.header.msg_iov = &slot.vector;
	slot.header.msg_iovlen = 1;
	slot.header.msg_control = slot.control;
	slot.header.msg_controllen = sizeof(slot.control);
	struct io_uring_sqe* sqe = ring.nextSubmission();
	sqe->opcode = IORING_OP_RECVMSG;
	sqe->fd = listener;
	sqe->addr = reinterpret_cast<uint64_t>(&slot.header);
	sqe->len = 1;
	sqe->msg_flags = MSG_CMSG_CLOEXEC;
	sqe->user_data = tagReceive | index;
}

// The server echoes every request; its replies go out in arrival order, one linked chain at a time.
void* ringServer(void*) {
	std::unique_ptr<Ring> ring = Ring::create(256);
	// timers, monitors and cross-thread wakeups stay in an epoll descriptor the ring polls, as in the server
	int epollFd = epoll_create1(EPOLL_CLOEXEC);
	int wakeFd = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
	struct epoll_event event{};
	event.events = EPOLLIN | EPOLLONESHOT;
	epoll_ctl(epollFd, EPOLL_CTL_ADD, wakeFd, &event);
	struct io_uring_sqe* sqe = ring->nextSubmission();
	sqe->opcode = IORING_OP_POLL_ADD;
	sqe->fd = epollFd;
	sqe->poll32_events = POLLIN;
	sqe->user_data = tagEpoll;

	std::vector<Slot> slots(armedCount);
	for (size_t i = 0; i < armedCount; ++i) {
		armReceive(*ring, slots, i);
	}
	std::deque<Reply> pending;
	std::vector<Reply> inFlight;
	size_t sendsDone = 0;

	while (!stopping.load(std::memory_order_relaxed)) {
		if (inFlight.empty() && !pending.empty()) {
			size_t count = std::min<size_t>(pending.size(), 64);
			inFlight.assign(pending.begin(), pending.begin() + count);
			pending.erase(pending.begin(), pending.begin() + count);
			for (size_t i = 0; i < inFlight.size(); ++i) {
				Reply& reply = inFlight[i];
				reply.vector = {&reply.body, sizeof(reply.body)};
				reply.header = {};
				reply.header.msg_name = &reply.to;
				reply.header.msg_namelen = reply.toLength;
				reply.header.msg_iov = &reply.vector;
				reply.header.msg_iovlen = 1;
				sqe = ring->nextSubmission();
				sqe->opcode = IORING_OP_SENDMSG;
				sqe->fd = listener;
				sqe->addr = reinterpret_cast<uint64_t>(&reply.header);
				sqe->len = 1;
				sqe->msg_flags = MSG_DONTWAIT;
				sqe->flags = (i + 1 < inFlight.size()) ? IOSQE_IO_LINK : 0;
				sqe->user_data = tagSend | i;
			}
		}
		// a bounded wait, so a check that went wrong ends instead of hanging the suite
		int ret = ring->submitAndWait(pending.empty() ? 1 : 0);
		if (ret < 0 && ret != -EINTR && ret != -EAGAIN && ret != -EBUSY && ret != -ETIME) {
			fprintf(stderr, "io_uring_enter: %s\n", strerror(-ret));
			exit(1);
		}
		Ring::Completion completion;
		while (ring->nextCompletion(completion)) {
			uint64_t tag = completion.userData & tagMask;
			uint64_t index = completion.userData & ~tagMask;
			if (tag == tagReceive) {
				if (completion.result >= static_cast<int>(sizeof(Request))) {
					Slot& slot = slots[index];
					Reply reply{};
					memcpy(&reply.body, slot.buffer, sizeof(reply.body));
					memcpy(&reply.to, &slot.name, slot.header.msg_namelen);
					reply.toLength = slot.header.msg_namelen;
					pending.push_back(reply);
					serverReceived.fetch_add(1, std::memory_order_relaxed);
				} else if (completion.result < 0 && completion.result != -EINTR && completion.result != -EAGAIN) {
					fprintf(stderr, "receive: %s\n", strerror(-completion.result));
					exit(1);
				}
				armReceive(*ring, slots, index);
			} else if (tag == tagSend) {
				if (completion.result < 0) {
					fprintf(stderr, "send: %s\n", strerror(-completion.result));
					exit(1);
				}
				if (++sendsDone == inFlight.size()) {
					inFlight.clear();
					sendsDone = 0;
				}
			}
		}
	}
	getrusage(RUSAGE_THREAD, &serverUsage);
	close(wakeFd);
	close(epollFd);
	return nullptr;
}

int clientSocket(struct sockaddr_un& address) {
	int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	sa_family_t family = AF_UNIX;
	bind(fd, reinterpret_cast<struct sockaddr*>(&family), sizeof(family)); // autobind, as mldr does
	address = {};
	address.sun_family = AF_UNIX;
	strncpy(address.sun_path, socketPath.c_str(), sizeof(address.sun_path) - 1);
	struct timeval timeout = {5, 0};
	setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
	return fd;
}

void stopServer(pthread_t server) {
	stopping = true;
	struct sockaddr_un address;
	int fd = clientSocket(address);
	Request request{};
	sendto(fd, &request, sizeof(request), 0, reinterpret_cast<struct sockaddr*>(&address), sizeof(address));
	pthread_join(server, nullptr);
	close(fd);
	close(listener);
	unlink(socketPath.c_str());
}

void startServer(size_t armed, pthread_t* server) {
	armedCount = armed;
	stopping = false;
	serverReceived = 0;
	listener = makeListener();
	pthread_create(server, nullptr, ringServer, nullptr);
}

// ---- check ----

constexpr int checkClients = 6;
constexpr int checkRounds = 300;
constexpr int checkBurst = 8; // requests a client has queued before it reads the replies
std::atomic<int> checkFailures{0};

void* checkClient(void* argument) {
	uint32_t client = static_cast<uint32_t>(reinterpret_cast<uintptr_t>(argument));
	struct sockaddr_un address;
	int fd = clientSocket(address);
	uint32_t sent = 0, expected = 0;
	for (int round = 0; round < checkRounds; ++round) {
		for (int i = 0; i < checkBurst; ++i) {
			Request request{};
			request.client = client;
			request.sequence = sent++;
			if (sendto(fd, &request, sizeof(request), 0, reinterpret_cast<struct sockaddr*>(&address), sizeof(address)) != sizeof(request)) {
				checkFailures++;
				close(fd);
				return nullptr;
			}
		}
		for (int i = 0; i < checkBurst; ++i) {
			Request reply{};
			if (recv(fd, &reply, sizeof(reply), 0) != sizeof(reply) || reply.client != client || reply.sequence != expected++) {
				checkFailures++;
				close(fd);
				return nullptr;
			}
		}
	}
	close(fd);
	return nullptr;
}

int check(size_t armed) {
	pthread_t server;
	startServer(armed, &server);
	std::vector<pthread_t> clients(checkClients);
	for (int i = 0; i < checkClients; ++i) {
		pthread_create(&clients[i], nullptr, checkClient, reinterpret_cast<void*>(static_cast<uintptr_t>(i)));
	}
	for (auto& client: clients) {
		pthread_join(client, nullptr);
	}
	long received = serverReceived.load();
	stopServer(server);
	if (checkFailures != 0) {
		fprintf(stderr, "%d clients saw a lost, duplicated or reordered reply\n", checkFailures.load());
		return 1;
	}
	if (received != static_cast<long>(checkClients) * checkRounds * checkBurst) {
		fprintf(stderr, "server received %ld requests, expected %d\n", received, checkClients * checkRounds * checkBurst);
		return 1;
	}
	return 0;
}

// ---- bench ----

constexpr int benchTrips = 20000;
long samples[benchTrips];

void bench(size_t armed) {
	pthread_t server;
	startServer(armed, &server);
	usleep(20000);
	struct sockaddr_un address;
	int fd = clientSocket(address);
	Request request{};
	struct rusage before, after;
	getrusage(RUSAGE_THREAD, &before);
	for (int i = -200; i < benchTrips; ++i) {
		long start = nowNs();
		// the guest's RPC wrapper blocks signals around every round trip
		sigset_t all, old;
		sigfillset(&all);
		pthread_sigmask(SIG_BLOCK, &all, &old);
		sendto(fd, &request, sizeof(request), 0, reinterpret_cast<struct sockaddr*>(&address), sizeof(address));
		recv(fd, &request, sizeof(request), 0);
		pthread_sigmask(SIG_SETMASK, &old, nullptr);
		if (i >= 0) {
			samples[i] = nowNs() - start;
		}
	}
	getrusage(RUSAGE_THREAD, &after);
	close(fd);
	stopServer(server);
	std::sort(samples, samples + benchTrips);
	auto us = [](const struct timeval& t) { return t.tv_sec * 1e6 + t.tv_usec; };
	printf("K=%-2zu median=%.2f us p99=%.2f us  kernel per round trip: server %.2f us, client %.2f us\n", armed,
		samples[benchTrips / 2] / 1e3, samples[benchTrips * 99 / 100] / 1e3,
		us(serverUsage.ru_stime) / (benchTrips + 201), (us(after.ru_stime) - us(before.ru_stime)) / (benchTrips + 200));
	fflush(stdout);
}

} // namespace

int main(int argc, char** argv) {
	if (argc < 2) {
		fprintf(stderr, "usage: %s check K | bench\n", argv[0]);
		return 2;
	}
	{
		std::unique_ptr<Ring> probe = Ring::create(8);
		if (!probe) {
			perror("io_uring unavailable");
			return 77;
		}
	}
	char directory[] = "./receive-herd-XXXXXX";
	const char* base = getenv("RECEIVE_HERD_DIR");
	std::string dir = base ? base : (mkdtemp(directory) ? directory : ".");
	socketPath = dir + "/server.sock";
	if (socketPath.size() >= sizeof(((struct sockaddr_un*) nullptr)->sun_path)) {
		fprintf(stderr, "socket path too long\n");
		return 77;
	}

	int status = 0;
	if (strcmp(argv[1], "check") == 0 && argc > 2) {
		status = check(strtoul(argv[2], nullptr, 10));
	} else if (strcmp(argv[1], "bench") == 0) {
		for (size_t armed: {32, 4, 1}) {
			bench(armed);
		}
	} else {
		status = 2;
	}
	if (!base) {
		rmdir(dir.c_str());
	}
	return status;
}
