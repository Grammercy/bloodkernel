// SPDX-License-Identifier: GPL-2.0-only
typedef unsigned int word;
typedef unsigned short half;
typedef unsigned char byte;

_Static_assert(sizeof(void *) == 4, "compatibility ABI required");

struct header {
    byte ident[16];
    half type, machine;
    word version, entry, phoff, shoff, flags;
    half ehsize, phsize, phnum;
};

struct program {
    word type, offset, vaddr, paddr, filesz, memsz, flags, align;
};

struct symbol {
    word name, value, size;
    byte info, other;
    half shndx;
};

struct stamp {
    long long seconds, nanos;
};

#ifdef __x86_64__
#define MACHINE 62
#define TIMECALL 0x400000e4
#define FUNCTION "__vdso_clock_gettime"
__asm__(".globl _start\n_start:\n mov %esp,%edi\n and $-16,%rsp\n call test\n"
        "mov %eax,%edi\n mov $0x4000003c,%eax\n syscall\n ud2");
#else
#define MACHINE 3
#define TIMECALL 403
#define FUNCTION "__vdso_clock_gettime64"
__asm__(".globl _start\n_start:\n mov %esp,%eax\n and $-16,%esp\n sub $12,%esp\n push %eax\n call test\n"
        "mov %eax,%ebx\n mov $1,%eax\n int $0x80\n ud2");
#endif

static int sys_clock(struct stamp *out) {
    int rc;
#ifdef __x86_64__
    __asm__ volatile("syscall" : "=a"(rc) : "0"(TIMECALL), "D"(1), "S"(out) : "rcx", "r11", "memory");
#else
    __asm__ volatile("int $0x80" : "=a"(rc) : "0"(TIMECALL), "b"(1), "c"(out) : "memory");
#endif
    return rc;
}

static int ordered(struct stamp a, struct stamp b) {
    return a.nanos >= 0 && a.nanos < 1000000000 &&
           (a.seconds < b.seconds || (a.seconds == b.seconds && a.nanos <= b.nanos));
}

static int equal(const char *a, const char *b) {
    while (*a && *a == *b) { a++; b++; }
    return *a == *b;
}

int test(word *stack) {
    word *p = stack + *stack + 2;
    while (*p++) {}
    while (*p && *p != 33) p += 2;
    if (*p != 33) return 10;
    byte *base = (byte *)p[1];
    struct header *h = (struct header *)base;
    if (h->ident[0] != 127 || h->ident[4] != 1 || h->type != 3 || h->machine != MACHINE) return 11;
    struct program *programs = (struct program *)(base + h->phoff);
    word *dynamic = 0, count = 0;
    struct symbol *symbols = 0;
    const char *strings = 0;
    for (int i = 0; i < h->phnum; i++)
        if (programs[i].type == 2) dynamic = (word *)(base + programs[i].vaddr);
    if (!dynamic) return 12;
    for (; *dynamic; dynamic += 2) {
        if (*dynamic == 4) count = ((word *)(base + dynamic[1]))[1];
        if (*dynamic == 6) symbols = (struct symbol *)(base + dynamic[1]);
        if (*dynamic == 5) strings = (const char *)(base + dynamic[1]);
    }
    if (!symbols || !strings || !count) return 13;
    int (*clock)(int, struct stamp *) = 0;
    for (word i = 0; i < count; i++)
        if (equal(strings + symbols[i].name, FUNCTION))
            clock = (int (*)(int, struct stamp *))(base + symbols[i].value);
    if (!clock) return 14;
    for (int i = 0; i < 64; i++) {
        struct stamp a, b, c;
        if (sys_clock(&a) || clock(1, &b) || sys_clock(&c)) return 15;
        if (!ordered(a, b) || !ordered(b, c)) return 16;
    }
    return 0;
}
