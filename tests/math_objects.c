// SPDX-License-Identifier: GPL-2.0-only
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

asm(".text\n.globl __fentry__, __x86_return_thunk\n__fentry__:\n__x86_return_thunk:\nret");
const uintptr_t __SCK__WARN_trap = 0;
void __SCT__WARN_trap(void) { __builtin_trap(); }

struct reciprocal { uint32_t m; uint8_t sh1, sh2; };
struct advanced { uint32_t m; uint8_t sh, exp; _Bool wide; };
struct term { unsigned degree; long coefficient, divider, leftover; };
struct polynomial { long divisor; struct term terms[4]; };
struct date { int sec, min, hour, day, month; long year; int weekday, yearday; };

#define DECLARE(prefix) \
    extern uint64_t prefix##gcd(uint64_t, uint64_t); \
    extern uint64_t prefix##lcm(uint64_t, uint64_t); \
    extern uint64_t prefix##lcm_not_zero(uint64_t, uint64_t); \
    extern uint32_t prefix##iter_div_u64_rem(uint64_t, uint32_t, uint64_t *); \
    extern uint32_t prefix##intlog2(uint32_t); \
    extern uint32_t prefix##intlog10(uint32_t); \
    extern void prefix##rational_best_approximation(uint64_t, uint64_t, uint64_t, uint64_t, uint64_t *, uint64_t *); \
    extern struct reciprocal prefix##reciprocal_value(uint32_t); \
    extern struct advanced prefix##reciprocal_value_adv(uint32_t, uint8_t); \
    extern long prefix##polynomial_calc(const struct polynomial *, long); \
    extern void prefix##time64_to_tm(int64_t, int, struct date *)

DECLARE(ref_);
DECLARE(port_);

static uint64_t next(void)
{
    static uint64_t state = 7311;
    state ^= state << 13;
    state ^= state >> 7;
    state ^= state << 17;
    return state;
}

static uint64_t divisor(uint64_t a, uint64_t b)
{
    while (b) {
        uint64_t rem = a % b;
        a = b;
        b = rem;
    }
    return a;
}

#define REQUIRE(expr) do { \
    if (!(expr)) { fprintf(stderr, "case %u failed at %s\n", index, #expr); return 1; } \
} while (0)

static int compare(unsigned index)
{
    static const uint64_t edge[] = { 0, 1, 2, 3, 4, UINT32_MAX, 1ULL << 32, 1ULL << 63, UINT64_MAX };
    uint64_t a = index < 81 ? edge[index / 9] : next();
    uint64_t b = index < 81 ? edge[index % 9] : next();
    uint64_t gcd = divisor(a, b);
    uint64_t lcm = gcd ? (a / gcd) * b : 0;
    uint64_t nonzero = lcm ? lcm : (b ? b : a);
    REQUIRE(ref_gcd(a, b) == gcd && port_gcd(a, b) == gcd);
    REQUIRE(ref_lcm(a, b) == lcm && port_lcm(a, b) == lcm);
    REQUIRE(ref_lcm_not_zero(a, b) == nonzero && port_lcm_not_zero(a, b) == nonzero);

    uint32_t d = (uint32_t)(a ? a : 1);
    if (!d) d = 1;
    uint64_t n = (uint64_t)d * (b % 1024) + (next() % d);
    uint64_t r1 = UINT64_MAX, r2 = 0;
    REQUIRE(ref_iter_div_u64_rem(n, d, &r1) == n / d);
    REQUIRE(port_iter_div_u64_rem(n, d, &r2) == n / d);
    REQUIRE(r1 == n % d && r2 == r1);
    REQUIRE(ref_intlog2(d) == port_intlog2(d));
    REQUIRE(ref_intlog10(d) == port_intlog10(d));

    uint64_t max_n = 1 + (next() % 65536), max_d = 1 + (next() % 65536);
    uint64_t n1 = UINT64_MAX, n2 = 0;
    ref_rational_best_approximation(a, b, max_n, max_d, &n1, &r1);
    port_rational_best_approximation(a, b, max_n, max_d, &n2, &r2);
    REQUIRE(n1 == n2 && r1 == r2 && n1 <= max_n && r1 <= max_d);

    struct reciprocal v1 = ref_reciprocal_value(d), v2 = port_reciprocal_value(d);
    REQUIRE(v1.m == v2.m && v1.sh1 == v2.sh1 && v1.sh2 == v2.sh2);
    uint32_t value = (uint32_t)b;
    uint32_t t = ((uint64_t)value * v2.m) >> 32;
    REQUIRE(((t + ((value - t) >> v2.sh1)) >> v2.sh2) == value / d);
    uint8_t precision = 1 + next() % 32;
    d = (d - 1) % (1U << 31) + 1;
    struct advanced w1 = ref_reciprocal_value_adv(d, precision), w2 = port_reciprocal_value_adv(d, precision);
    REQUIRE(w1.m == w2.m && w1.sh == w2.sh && w1.exp == w2.exp && w1.wide == w2.wide);

    struct polynomial p = { .divisor = next() % 19 };
    for (int i = 0; i < 4; ++i) {
        p.terms[i] = (struct term){ 3U - i, (long)(next() % 10001) - 5000,
                                    1L + (long)(next() % 13), 1L + (long)(next() % 29) };
    }
    long x = (long)(next() % 1025) - 512;
    REQUIRE(ref_polynomial_calc(&p, x) == port_polynomial_calc(&p, x));

    static const int64_t epochs[] = { -2203891201, -1, 0, 1, 951782400, 2147483647, 2147483648, 4107542400 };
    int64_t epoch = index < 8 ? epochs[index] : (int64_t)(next() % 315537897600ULL) - 62135596800LL;
    int offset = index < 8 ? 0 : (int)(next() % 100801) - 50400;
    struct date first = {0}, second = {0};
    ref_time64_to_tm(epoch, offset, &first);
    port_time64_to_tm(epoch, offset, &second);
    REQUIRE(!memcmp(&first, &second, sizeof(first)));
    struct tm utc;
    time_t local = epoch + offset;
    REQUIRE(gmtime_r(&local, &utc));
    REQUIRE(second.year == utc.tm_year && second.month == utc.tm_mon && second.day == utc.tm_mday);
    REQUIRE(second.hour == utc.tm_hour && second.min == utc.tm_min && second.sec == utc.tm_sec);
    REQUIRE(second.weekday == utc.tm_wday && second.yearday == utc.tm_yday);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc != 2) return 2;
    unsigned count = strtoul(argv[1], NULL, 10);
    for (unsigned index = 0; index < count; ++index)
        if (compare(index)) return 1;
    printf("PASS 11 functions, %u input sets\n", count);
    return 0;
}
