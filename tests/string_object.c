// SPDX-License-Identifier: GPL-2.0-only
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

asm(".text\n.globl __fentry__, __x86_return_thunk\n__fentry__:\n__x86_return_thunk:\nret");

struct input {
    uint32_t method, first, second, length, character;
    unsigned char data[1024];
};

struct result {
    uintptr_t value, cursor;
    _Alignas(64) unsigned char data[1024];
};

static int execute(const struct input *in, struct result *out, int port)
{
    memcpy(out->data, in->data, sizeof(out->data));
    uintptr_t base = (uintptr_t)out->data;
    uintptr_t a = base + in->first, b = base + in->second;
    uintptr_t cursor = a, p = (uintptr_t)&cursor;
    uint32_t c = in->character;
    uint64_t n = in->length;
    switch (in->method) {
#include "functions.h"
        default:
            return 0;
    }
    out->cursor = cursor ? cursor - base : 0;
    return 1;
}

int main(void)
{
    struct input input;
    struct result ref, port;
    size_t i = 0;
    while (fread(&input, sizeof(input), 1, stdin) == 1) {
        if (!execute(&input, &ref, 0) || !execute(&input, &port, 1))
            return 2;
        if (ref.value != port.value || ref.cursor != port.cursor ||
            memcmp(ref.data, port.data, sizeof(ref.data))) {
            fprintf(stderr, "method %u case %zu returned %" PRIuPTR " vs %" PRIuPTR
                    ", cursor %" PRIuPTR " vs %" PRIuPTR "\n",
                    input.method, i, ref.value, port.value, ref.cursor, port.cursor);
            return 1;
        }
        ++i;
    }
    printf("%zu\n", i);
    return ferror(stdin);
}
