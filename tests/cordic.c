// SPDX-License-Identifier: GPL-2.0-only
#include <inttypes.h>
#include <stdio.h>

struct pair { int32_t i, q; };
extern struct pair cordic_calc_iq(int32_t degrees);
asm(".text\n.globl __fentry__, __x86_return_thunk\n__fentry__:\n__x86_return_thunk:\nret");

int main(void)
{
    int32_t degrees;
    while (scanf("%" SCNd32, &degrees) == 1) {
        struct pair point = cordic_calc_iq(degrees);
        printf("%" PRId32 " %" PRId32 "\n", point.i, point.q);
    }
    return ferror(stdin) || ferror(stdout);
}
