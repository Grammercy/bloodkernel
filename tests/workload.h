// SPDX-License-Identifier: GPL-2.0-only
#include <linux/if_tun.h>
#include <linux/module.h>
#include <pthread.h>
#include <stdatomic.h>
#include <sched.h>

static void extra_drivers(void) {
    FILE *list = fopen("/extra.list", "r");
    CHECK(list);
    int compressed, count = 0;
    char name[64], path[128];
    while (fscanf(list, "%63s %d", name, &compressed) == 2) {
        snprintf(path, sizeof(path), "/driver-%d", count++);
        int fd = open(path, O_RDONLY);
        CHECK(fd >= 0);
        if (syscall(SYS_finit_module, fd, "", compressed ? MODULE_INIT_COMPRESSED_FILE : 0)) {
            int err = errno;
            printf("BK FAIL driver %s errno=%d %s\n", name, err, strerror(err));
            stop();
        }
        CHECK(close(fd) == 0 && unlink(path) == 0);
        snprintf(path, sizeof(path), "/sys/module/%s", name);
        CHECK(access(path, F_OK) == 0);
    }
    CHECK(feof(list) && fclose(list) == 0 && count == BK_EXTRA);
    printf("BK PASS driver dependency tree %d\n", count);
    const char *driver = "/sys/bus/platform/drivers/da903x-regulator";
    CHECK(access(driver, F_OK) == 0);
    CHECK(syscall(SYS_delete_module, "da903x_regulator", O_NONBLOCK) == 0);
    CHECK(access(driver, F_OK) < 0 && errno == ENOENT);
    CHECK(access("/sys/module/da903x_regulator", F_OK) < 0 && errno == ENOENT);
    puts("BK PASS DA903x platform registration and unload");
}

static void await_path(const char *path) {
    for (int i = 0; i < 300; i++) {
        if (access(path, F_OK) == 0) return;
        usleep(10000);
    }
    printf("BK FAIL missing %s\n", path);
    stop();
}

static void devices(void) {
    await_path("/sys/block/vdf/serial");
    await_path("/sys/bus/virtio/drivers/virtio_balloon");
    await_path("/sys/bus/virtio/drivers/virtio_rng");
    await_path("/dev/hwrng");
    int fd = open("/dev/hwrng", O_RDONLY);
    unsigned char sample[32];
    CHECK(fd >= 0 && read(fd, sample, sizeof(sample)) > 0 && close(fd) == 0);
    puts("BK PASS virtio devices");
}

static pthread_barrier_t barrier;
static atomic_uint shared;

static void *worker(void *arg) {
    int core = (int)(uintptr_t)arg;
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(core, &set);
    CHECK(pthread_setaffinity_np(pthread_self(), sizeof(set), &set) == 0);
    for (int j = 0; j < 50; j++) {
        int rc = pthread_barrier_wait(&barrier);
        CHECK(rc == 0 || rc == PTHREAD_BARRIER_SERIAL_THREAD);
        CHECK(sched_getcpu() == core);
        for (int i = 0; i < 1000; i++) atomic_fetch_add(&shared, 1);
    }
    return arg;
}

static void threads(void) {
    pthread_t workers[BK_CPUS];
    CHECK(pthread_barrier_init(&barrier, NULL, BK_CPUS) == 0);
    for (uintptr_t i = 0; i < BK_CPUS; i++)
        CHECK(pthread_create(&workers[i], NULL, worker, (void *)i) == 0);
    for (uintptr_t i = 0; i < BK_CPUS; i++) {
        void *value;
        CHECK(pthread_join(workers[i], &value) == 0 && (uintptr_t)value == i);
    }
    CHECK(pthread_barrier_destroy(&barrier) == 0 && atomic_load(&shared) == BK_CPUS * 50000);
    puts("BK PASS threads and CPU affinity");
}

static void descriptors(void) {
    int fds[2];
    CHECK(socketpair(AF_UNIX, SOCK_SEQPACKET, 0, fds) == 0);
    int mem = memfd_create("blood", MFD_ALLOW_SEALING);
    CHECK(mem >= 0 && write(mem, "shared", 6) == 6);
    CHECK(fcntl(mem, F_ADD_SEALS, F_SEAL_WRITE | F_SEAL_SEAL) == 0);
    char payload[6] = "ok";
    struct iovec io = { .iov_base = payload, .iov_len = 2 };
    union { char data[CMSG_SPACE(sizeof(int))]; struct cmsghdr align; } control = {0};
    struct msghdr msg = { .msg_iov = &io, .msg_iovlen = 1,
                           .msg_control = control.data, .msg_controllen = sizeof(control) };
    struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
    c->cmsg_level = SOL_SOCKET;
    c->cmsg_type = SCM_RIGHTS;
    c->cmsg_len = CMSG_LEN(sizeof(mem));
    memcpy(CMSG_DATA(c), &mem, sizeof(mem));
    CHECK(sendmsg(fds[0], &msg, 0) == 2 && close(mem) == 0);
    memset(&control, 0, sizeof(control));
    memset(payload, 0, sizeof(payload));
    CHECK(recvmsg(fds[1], &msg, MSG_CMSG_CLOEXEC) == 2 && !memcmp(payload, "ok", 2));
    c = CMSG_FIRSTHDR(&msg);
    CHECK(c && c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_RIGHTS);
    CHECK(c->cmsg_len == CMSG_LEN(sizeof(mem)));
    memcpy(&mem, CMSG_DATA(c), sizeof(mem));
    CHECK(fcntl(mem, F_GETFD) & FD_CLOEXEC);
    CHECK(pread(mem, payload, 6, 0) == 6 && !memcmp(payload, "shared", 6));
    CHECK(write(mem, "x", 1) < 0 && errno == EPERM);
    CHECK(close(mem) == 0 && close(fds[0]) == 0 && close(fds[1]) == 0);
    puts("BK PASS memfd descriptor passing");
}

static void tun(void) {
    struct ifreq req = { .ifr_name = "bk%d", .ifr_flags = IFF_TUN | IFF_NO_PI };
    int fd = open("/dev/net/tun", O_RDWR);
    CHECK(fd >= 0 && ioctl(fd, TUNSETIFF, &req) == 0);
    CHECK(if_nametoindex(req.ifr_name) > 0);
    CHECK(close(fd) == 0 && if_nametoindex(req.ifr_name) == 0);
    puts("BK PASS TUN network device");
}

static void zram(void) {
    int size = open("/sys/block/zram0/disksize", O_WRONLY);
    CHECK(size >= 0 && write(size, "8M", 2) == 2 && close(size) == 0);
    int disk = open("/dev/zram0", O_RDWR | O_DIRECT);
    void *a, *b;
    CHECK(disk >= 0 && posix_memalign(&a, 4096, 4096) == 0 && posix_memalign(&b, 4096, 4096) == 0);
    for (int i = 0; i < 4096; i++) ((unsigned char *)a)[i] = i % 157;
    CHECK(pwrite(disk, a, 4096, 4096) == 4096 && pread(disk, b, 4096, 4096) == 4096);
    CHECK(!memcmp(a, b, 4096) && close(disk) == 0);
    free(a);
    free(b);
    FILE *stats = fopen("/sys/block/zram0/mm_stat", "r");
    unsigned long long raw, compressed;
    CHECK(stats && fscanf(stats, "%llu %llu", &raw, &compressed) == 2 && fclose(stats) == 0);
    CHECK(raw == 4096 && compressed > 0 && compressed < raw);
    puts("BK PASS zram compressed block I/O");
}

static void check_text(const char *path, const char *expected) {
    char data[16];
    int fd = open(path, O_RDONLY);
    CHECK(fd >= 0 && read(fd, data, sizeof(data)) == (ssize_t)strlen(expected));
    CHECK(!memcmp(data, expected, strlen(expected)) && close(fd) == 0);
}

static void overlay(void) {
    CHECK(mkdir("/mnt/down", 0755) == 0 && mkdir("/mnt/up", 0755) == 0);
    CHECK(mkdir("/mnt/work", 0755) == 0 && mkdir("/view", 0755) == 0);
    int fd = open("/mnt/down/a", O_CREAT | O_WRONLY, 0644);
    CHECK(fd >= 0 && write(fd, "original", 8) == 8 && close(fd) == 0);
    CHECK(mount("overlay", "/view", "overlay", 0,
                "lowerdir=/mnt/down,upperdir=/mnt/up,workdir=/mnt/work") == 0);
    check_text("/view/a", "original");
    fd = open("/view/a", O_WRONLY | O_TRUNC);
    CHECK(fd >= 0 && write(fd, "changed", 7) == 7 && fsync(fd) == 0 && close(fd) == 0);
    check_text("/view/a", "changed");
    CHECK(umount("/view") == 0);
    check_text("/mnt/down/a", "original");
    check_text("/mnt/up/a", "changed");
    puts("BK PASS overlay copy-up");
}

static void find_disk(char *dev, size_t size, const char *name) {
    for (char i = 'a'; i <= 'f'; i++) {
        char path[64], serial[64];
        snprintf(path, sizeof(path), "/sys/block/vd%c/serial", i);
        await_path(path);
        FILE *file = fopen(path, "r");
        CHECK(file && fscanf(file, "%63s", serial) == 1 && fclose(file) == 0);
        if (!strncmp(serial, "bk-", 3) && !strcmp(serial + 3, name)) {
            snprintf(dev, size, "/dev/vd%c", i);
            await_path(dev);
            return;
        }
    }
    printf("BK FAIL disk %s missing\n", name);
    stop();
}

static void filesystem(const char *name, const char *options) {
    static unsigned char data[128 * 1024], copy[sizeof(data)];
    char dev[32];
    find_disk(dev, sizeof(dev), name);
    CHECK(mount(dev, "/mnt", name, 0, options) == 0);
    if (!strcmp(name, "ext4")) overlay();
    for (size_t i = 0; i < sizeof(data); i++) data[i] = (i * 37) ^ (i >> 8) ^ name[0];
    int fd = open("/mnt/test", O_WRONLY | O_CREAT | O_EXCL, 0600);
    CHECK(fd >= 0 && write(fd, data, sizeof(data)) == sizeof(data));
    CHECK(fsync(fd) == 0 && close(fd) == 0 && rename("/mnt/test", "/mnt/result") == 0);
    CHECK(umount("/mnt") == 0 && mount(dev, "/mnt", name, MS_RDONLY, options) == 0);
    fd = open("/mnt/result", O_RDONLY);
    CHECK(fd >= 0 && read(fd, copy, sizeof(copy)) == sizeof(copy));
    CHECK(!memcmp(data, copy, sizeof(copy)) && read(fd, copy, 1) == 0 && close(fd) == 0);
    CHECK(access("/mnt/test", F_OK) == -1 && errno == ENOENT);
    CHECK(umount("/mnt") == 0);
    printf("BK PASS %s write remount read\n", name);
}

static void squashfs(void) {
    const char text[] = "Linux 7.3.11 on Blood\n";
    char dev[32], buf[(sizeof(text) - 1) * 128];
    find_disk(dev, sizeof(dev), "squashfs");
    CHECK(mount(dev, "/mnt", "squashfs", MS_RDONLY, NULL) == 0);
    int fd = open("/mnt/proof", O_RDONLY);
    CHECK(fd >= 0);
    for (int i = 0; i < 64; i++) {
        CHECK(read(fd, buf, sizeof(buf)) == sizeof(buf));
        for (int j = 0; j < 128; j++)
            CHECK(!memcmp(buf + j * (sizeof(text) - 1), text, sizeof(text) - 1));
    }
    CHECK(read(fd, buf, 1) == 0 && close(fd) == 0 && umount("/mnt") == 0);
    puts("BK PASS squashfs zstd read");
}

static void extended(void) {
    extra_drivers();
    devices();
    threads();
    descriptors();
    tun();
    zram();
    filesystem("ext4", NULL);
    filesystem("btrfs", NULL);
    filesystem("xfs", NULL);
    filesystem("vfat", "iocharset=iso8859-1");
    filesystem("exfat", "iocharset=utf8");
    squashfs();
}
