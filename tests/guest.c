// SPDX-License-Identifier: GPL-2.0-only
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/android/binder.h>
#include <linux/android/binderfs.h>
#include <linux/magic.h>
#include <net/if.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <sys/syscall.h>
#include <sys/sysinfo.h>
#include <sys/timerfd.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <sys/xattr.h>
#include <time.h>
#include <unistd.h>

static void stop(void) {
    sync();
    reboot(RB_POWER_OFF);
    _exit(1);
}

#define CHECK(expr) do { if (!(expr)) { \
    printf("BK FAIL %s:%d %s errno=%d %s\n", __FILE__, __LINE__, #expr, errno, strerror(errno)); \
    stop(); \
} } while (0)

static void uptime(void) {
    struct sysinfo info;
    struct timespec before, after;
    CHECK(clock_gettime(CLOCK_BOOTTIME, &before) == 0);
    CHECK(syscall(SYS_sysinfo, &info) == 0);
    CHECK(syscall(SYS_clock_gettime, CLOCK_BOOTTIME, &after) == 0);
    CHECK(info.uptime >= before.tv_sec + BK_SHIFT);
    CHECK(info.uptime <= after.tv_sec + BK_SHIFT + (BK_SHIFT == 0));
    CHECK(info.totalram > 0 && info.mem_unit > 0 && info.procs > 0);
    printf("BK PASS sysinfo offset %d\n", BK_SHIFT);
}

static void binder(void) {
    CHECK(mount("binder", "/binder", "binder", 0, NULL) == 0);
    int ctl = open("/binder/binder-control", O_RDWR);
    struct binderfs_device dev = { .name = "blood" };
    CHECK(ctl >= 0 && ioctl(ctl, BINDER_CTL_ADD, &dev) == 0 && dev.major != 0);
    CHECK(close(ctl) == 0);
    int fd = open("/binder/blood", O_RDWR);
    struct binder_version v = {0};
    CHECK(fd >= 0 && ioctl(fd, BINDER_VERSION, &v) == 0);
    CHECK(v.protocol_version == BINDER_CURRENT_PROTOCOL_VERSION);
    unsigned threads = 3;
    CHECK(ioctl(fd, BINDER_SET_MAX_THREADS, &threads) == 0);
    void *page = mmap(NULL, 131072, PROT_READ, MAP_PRIVATE, fd, 0);
    CHECK(page != MAP_FAILED && munmap(page, 131072) == 0);
    CHECK(close(fd) == 0 && umount("/binder") == 0);
    puts("BK PASS Binder protocol and mmap");
}

static void files(void) {
    struct statfs st;
    CHECK(mount("tmpfs", "/tmp", "tmpfs", 0, "size=8M") == 0);
    CHECK(statfs("/tmp", &st) == 0 && st.f_type == TMPFS_MAGIC);
    int fd = open("/tmp/a", O_RDWR | O_CREAT | O_EXCL, 0600);
    CHECK(fd >= 0 && ftruncate(fd, 8192) == 0);
    CHECK(fsetxattr(fd, "user.test", "abc", 3, 0) == 0);
    char buf[8] = {0};
    CHECK(fgetxattr(fd, "user.test", buf, sizeof(buf)) == 3 && !strcmp(buf, "abc"));
    char *map = mmap(NULL, 8192, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    CHECK(map != MAP_FAILED);
    memcpy(map + 4094, "kernel", 6);
    CHECK(pread(fd, buf, 6, 4094) == 6 && !memcmp(buf, "kernel", 6));
    CHECK(munmap(map, 8192) == 0 && close(fd) == 0);
    CHECK(rename("/tmp/a", "/tmp/b") == 0 && unlink("/tmp/b") == 0);
    CHECK(umount("/tmp") == 0);
    puts("BK PASS tmpfs mmap xattr rename");
}

static void processes(void) {
    int *mem = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    CHECK(mem != MAP_FAILED);
    *mem = 123;
    pid_t pid = fork();
    CHECK(pid >= 0);
    if (pid == 0) {
        *(volatile int *)mem = 456;
        execl("/init", "init", "child", NULL);
        _exit(99);
    }
    int status;
    CHECK(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && WEXITSTATUS(status) == 42);
    CHECK(*(volatile int *)mem == 123);
    CHECK(munmap(mem, 4096) == 0);
    puts("BK PASS fork copy-on-write exec wait");
}

static void compat(const char *program) {
    pid_t pid = fork();
    CHECK(pid >= 0);
    if (pid == 0) {
        execl(program, program, NULL);
        _exit(100 + errno);
    }
    int status;
    CHECK(waitpid(pid, &status, 0) == pid);
    if (status != 0) printf("BK FAIL %s wait status %#x\n", program, status);
    CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0);
    printf("BK PASS %s vDSO and clock syscall\n", program + 1);
}

static void events(void) {
    int timer = timerfd_create(CLOCK_MONOTONIC, TFD_CLOEXEC);
    int ep = epoll_create1(EPOLL_CLOEXEC);
    struct epoll_event evt = { .events = EPOLLIN, .data.fd = timer };
    struct itimerspec when = { .it_value.tv_nsec = 5000000 };
    CHECK(timer >= 0 && ep >= 0);
    CHECK(epoll_ctl(ep, EPOLL_CTL_ADD, timer, &evt) == 0);
    CHECK(timerfd_settime(timer, 0, &when, NULL) == 0);
    CHECK(epoll_wait(ep, &evt, 1, 2000) == 1 && evt.data.fd == timer);
    uint64_t expirations;
    CHECK(read(timer, &expirations, sizeof(expirations)) == sizeof(expirations) && expirations == 1);
    CHECK(close(timer) == 0 && close(ep) == 0);
    puts("BK PASS timerfd epoll");
}

static void network(void) {
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    struct ifreq iface = { .ifr_name = "lo" };
    CHECK(fd >= 0 && ioctl(fd, SIOCGIFFLAGS, &iface) == 0);
    iface.ifr_flags |= IFF_UP;
    CHECK(ioctl(fd, SIOCSIFFLAGS, &iface) == 0);
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    socklen_t n = sizeof(addr);
    CHECK(bind(fd, (struct sockaddr *)&addr, n) == 0);
    CHECK(getsockname(fd, (struct sockaddr *)&addr, &n) == 0);
    CHECK(sendto(fd, "blood", 5, 0, (struct sockaddr *)&addr, n) == 5);
    struct pollfd pfd = { .fd = fd, .events = POLLIN };
    CHECK(poll(&pfd, 1, 2000) == 1);
    char buf[6] = {0};
    CHECK(recv(fd, buf, sizeof(buf), 0) == 5 && strcmp(buf, "blood") == 0);
    CHECK(close(fd) == 0);
    puts("BK PASS IPv4 loopback UDP");
}

static void load(const char *name, const char *args) {
    char file[80];
    snprintf(file, sizeof(file), "/%s.ko", name);
    int fd = open(file, O_RDONLY | O_CLOEXEC);
    CHECK(fd >= 0 && syscall(SYS_finit_module, fd, args, 0) == 0);
    CHECK(close(fd) == 0);
    snprintf(file, sizeof(file), "/sys/module/%s", name);
    CHECK(access(file, F_OK) == 0);
}

static void unload(const char *name) {
    int rc;
    for (int i = 0; i < 50; ++i) {
        rc = syscall(SYS_delete_module, name, O_NONBLOCK);
        if (rc == 0 || errno != EAGAIN) break;
        usleep(10000);
    }
    CHECK(rc == 0);
    printf("BK PASS module %s\n", name);
}

static void minix(int disk) {
    int input = open("/minix.img", O_RDONLY);
    CHECK(input >= 0);
    char data[16384];
    ssize_t n;
    while ((n = read(input, data, sizeof(data))) > 0)
        CHECK(write(disk, data, n) == n);
    CHECK(n == 0 && close(input) == 0 && fsync(disk) == 0 && close(disk) == 0);
    CHECK(mount("/dev/ram0", "/mnt", "minix", 0, NULL) == 0);
    int file = open("/mnt/kernel", O_WRONLY | O_CREAT | O_EXCL, 0644);
    CHECK(file >= 0 && write(file, "blood", 5) == 5 && fsync(file) == 0 && close(file) == 0);
    CHECK(umount("/mnt") == 0);
    CHECK(mount("/dev/ram0", "/mnt", "minix", MS_RDONLY, NULL) == 0);
    file = open("/mnt/kernel", O_RDONLY);
    CHECK(file >= 0 && read(file, data, sizeof(data)) == 5 && !memcmp(data, "blood", 5));
    CHECK(close(file) == 0 && umount("/mnt") == 0);
    puts("BK PASS Minix write remount read");
}

static void modules(void) {
    load("cordic", "");
    unload("cordic");
    load("dummy", "");
    CHECK(if_nametoindex("dummy0") != 0);
    CHECK((if_nametoindex("dummy1") != 0) == (BK_DUMMIES == 2));
    CHECK(if_nametoindex("dummy2") == 0);
    printf("BK PASS default dummy interfaces %d\n", BK_DUMMIES);
    unload("dummy");
    CHECK(if_nametoindex("dummy0") == 0 && if_nametoindex("dummy1") == 0);
    load("brd", "rd_nr=1 rd_size=4096");
    int fd = open("/dev/ram0", O_RDWR);
    CHECK(fd >= 0);
    unsigned char expected[4096], got[4096];
    for (size_t i = 0; i < sizeof(expected); ++i) expected[i] = i * 17 ^ (i >> 4);
    CHECK(pwrite(fd, expected, sizeof(expected), 4096) == sizeof(expected));
    CHECK(fsync(fd) == 0);
    CHECK(pread(fd, got, sizeof(got), 4096) == sizeof(got));
    CHECK(memcmp(expected, got, sizeof(got)) == 0);
    load("minix", "");
    minix(fd);
    unload("minix");
    unload("brd");
}

#if BK_EXTRA
#include "workload.h"
#endif

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "child")) return getppid() == 1 ? 42 : 41;
    if (getpid() != 1) return 2;
    setvbuf(stdout, NULL, _IONBF, 0);
    struct utsname u;
    CHECK(uname(&u) == 0);
    printf("BK BOOT %s %s %s\n", u.release, u.machine, u.version);
    CHECK(!strcmp(u.release, "7.3.11-arch1-2") && !strcmp(u.machine, "x86_64"));
    CHECK(mount("proc", "/proc", "proc", 0, NULL) == 0);
    CHECK(mount("sysfs", "/sys", "sysfs", 0, NULL) == 0);
    CHECK(mount("devtmpfs", "/dev", "devtmpfs", 0, NULL) == 0);
    CHECK(access("/sys/kernel/btf/vmlinux", R_OK) == 0);
    CHECK(sysconf(_SC_NPROCESSORS_ONLN) == BK_CPUS);
    puts("BK PASS SMP proc sysfs BTF devtmpfs");
    uptime();
    binder();
    processes();
    compat("/i386");
    compat("/x32");
    files();
    events();
    network();
    if (!BK_BUILTIN_ONLY) modules();
#if BK_EXTRA
    extended();
#endif
    puts("BK COMPLETE");
    stop();
}
