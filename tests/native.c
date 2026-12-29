// SPDX-License-Identifier: GPL-2.0-only
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>

extern uint64_t int_pow(uint64_t base, unsigned int exp);
extern uint64_t int_sqrt(uint64_t value);
asm(".text\n.globl __fentry__, __x86_return_thunk\n__fentry__:\n__x86_return_thunk:\nret");

int main(void)
{
    uint64_t value;
    unsigned exp;
    while (scanf("%" SCNu64 " %u", &value, &exp) == 2)
        printf("%" PRIu64 " %" PRIu64 "\n", int_pow(value, exp), int_sqrt(value));
    return ferror(stdin) || ferror(stdout);
}
