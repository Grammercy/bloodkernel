#!/usr/bin/env python3
"""Run translated pointer-based functions through an unmodified stock Blood compiler."""
import argparse
import ctypes as ct
from pathlib import Path
import random
import re
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from translate import BLOOD, BUILD, PACKAGE, ROOT, SCRATCH, expand, run

MEMORY = ROOT / "tests/stock/memory.blood"
SPECS = {
    "strlcat": "abn", "sized_strscpy": "abn",
    "strncasecmp": "abn", "strcasecmp": "ab", "strcpy": "ab", "stpcpy": "ab", "strcat": "ab", "strncat": "abn",
    "strlen": "a", "strcmp": "ab", "strncmp": "abn", "strchr": "ac", "strchrnul": "ac", "strnchrnul": "anc",
    "strrchr": "ac", "strnchr": "anc", "strnlen": "an", "strspn": "ab", "strcspn": "ab", "strpbrk": "ab",
    "strsep": "pb", "memcmp": "abn", "bcmp": "abn", "memscan": "acn", "strstr": "ab", "strnstr": "abn",
    "memchr": "acn", "memchr_inv": "acn",
}
POINTER = set("strcpy stpcpy strcat strncat strchr strchrnul strnchrnul strrchr strnchr strpbrk strsep memscan "
              "strstr strnstr memchr memchr_inv".split())
INTEGER = set("strncasecmp strcasecmp strcmp strncmp memcmp bcmp".split())


def stock(port, folder):
    project = folder / "project"
    project.mkdir()
    source = (port / "src/lib/string.blood").read_text()
    available = set(re.findall(r"^pub fn k_(\w+)\(", source, re.M))
    if available != SPECS.keys():
        raise ValueError(f"unmatched string functions: {available ^ SPECS.keys()}")
    ctype = (port / "src/lib/ctype.blood").read_text()
    table = bytes.fromhex(re.search(r'^pub const init_ctype: str = "([A-F0-9]+)"$', ctype, re.M)[1])
    if len(table) != 256:
        raise ValueError("wrong character table length")
    functions = {}
    operations = set()
    for name in SPECS:
        body = re.search(r"^@overflow\(wrap\)\npub fn k_" + name + r"\(.*?^}", source, re.M | re.S)[0]
        operations.update(re.findall(r"\bKernel\.(\w+)\(", body))
        functions[name] = f'@export("bk_test_{name}")\n' + body
    bindings = [line for line in source.splitlines()
                if (match := re.match(r'^    fn (\w+)\(', line)) and match[1] in operations]
    service = MEMORY.read_text()
    supplied = set(re.findall(r'@export\("bk_(\w+)"\)', service))
    if supplied != operations or len(bindings) != len(operations):
        raise ValueError(f"hosted memory service does not match {operations ^ supplied}")
    program = ["namespace linux_unit", "extern service Kernel {\n" + "\n".join(bindings) + "\n}",
               "pub const ctype: [u8; 256] = [" + ", ".join(map(str, table)) + "]", *functions.values()]
    (project / "unit.blood").write_text("\n\n".join(program) + "\n")
    (project / "package.blood").write_text(PACKAGE)
    shutil.copyfile(MEMORY, project / "memory.blood")
    output = folder / "stock.so"
    run(BLOOD, "--no-color", "check", cwd=project)
    run(BLOOD, "--no-color", "build", "linux_unit", "--emit", "cdylib", "-o", output, cwd=project)
    return ct.CDLL(str(output))


def original(tree, folder):
    for name in ("string", "ctype"):
        expand(BUILD / (tree + "-units") / "lib" / (name + ".o.bc.zst"), folder / (name + ".bc"))
    run("llvm-extract-21", *("--func=" + name for name in SPECS),
        "--glob=.str", "--glob=.str.1", "--glob=.str.2", "string.bc", "-o", "functions.bc", cwd=folder)
    run("llvm-extract-21", "--glob=_ctype", "ctype.bc", "-o", "table.bc", cwd=folder)
    run("llvm-link-21", "functions.bc", "table.bc", "-o", "all.bc", cwd=folder)
    text = run("opt-21", "-passes=strip", "-S", "all.bc", cwd=folder)
    text = re.sub(r"^attributes #.*$| #[0-9]+", "", text, flags=re.M)
    for name in SPECS:
        text = text.replace("@" + name + "(", "@ref_" + name + "(")
    (folder / "host.ll").write_text(text)
    run("clang-21", "-fPIC", "-shared", "-Wno-override-module", "-O0", "host.ll", "-o", "ref.so", cwd=folder)
    return ct.CDLL(str(folder / "ref.so"))


def vectors(rng, count):
    sizes = [0, 1, 2, 3, 7, 8, 9, 15, 16, 17, 31, 32, 33, 63, 64, 65, 127, 128, 129, 255]
    samples = [b"", b"hello", b"ABC", b"\x80A", b"\xff", b"abca", b"ab\0c", b"0\n", b"A" * 256]
    for i in range(count):
        if i < len(samples)**2:
            a, b = samples[i // len(samples)], samples[i % len(samples)]
        else:
            a = rng.randbytes(rng.choice(sizes))
            if i % 5 == 0:
                b = a
            elif i % 5 == 1:
                b = a[rng.randrange(len(a)+1):]
            elif i % 5 == 2:
                b = a.swapcase()
            else:
                b = rng.randbytes(rng.choice(sizes))
        n = rng.choice(sizes + [len(a), len(b), len(a)+1, len(b)+1])
        c = rng.choice([0, 1, 10, 65, 127, 128, 255, 256, -1, rng.randrange(256), rng.choice(a or b"\0")])
        yield a, b, n, c, rng.randrange(8), rng.randrange(8)


def prepare(name, data, buffer):
    a, b, n, c, left, right = data
    if name == "strlcat":
        n += len(a.partition(b"\0")[0]) + 1
    base = ct.addressof(buffer)
    first = base + 32 + left
    second = base + 640 + right
    ct.memset(base, 0xa5, len(buffer))
    ct.memmove(first, a + b"\0", len(a) + 1)
    ct.memmove(second, b + b"\0", len(b) + 1)
    return first - base, second - base, n, c


def execution(function, name, data, buffer):
    a, b, n, c = prepare(name, data, buffer)
    base = ct.addressof(buffer)
    first, second = base + a, base + b
    ptr = ct.c_uint64(first)
    args = dict(a=first, b=second, p=ct.addressof(ptr), c=c, n=n)
    result = function(*(args[key] for key in SPECS[name]))
    if name in POINTER and result:
        result -= base
    return result, ptr.value - base if ptr.value else None, buffer.raw


def test(options):
    rng = random.Random(7311)
    with tempfile.TemporaryDirectory(dir=SCRATCH) as temp:
        folder = Path(temp)
        expected, actual = original(options.tree, folder), stock(options.port, folder)
        trap = actual.blood_last_trap_code
        trap.restype = ct.c_int
        refbuf, testbuf = (ct.create_string_buffer(1024) for _ in range(2))
        for name, spec in SPECS.items():
            before = getattr(expected, "ref_" + name)
            after = getattr(actual, "bk_test_" + name)
            before.argtypes = after.argtypes = [ct.c_uint32 if key == "c" else ct.c_uint64 for key in spec]
            before.restype = after.restype = ct.c_uint32 if name in INTEGER else ct.c_uint64
            for i, data in enumerate(vectors(rng, options.count)):
                a = execution(before, name, data, refbuf)
                b = execution(after, name, data, testbuf)
                status = trap()
                if a != b or status:
                    raise AssertionError(f"{name} case {i}, trap {status}, return and cursor {a[:2]} vs {b[:2]}")
            print("PASS", name, options.count, flush=True)
        print(f"PASS {len(SPECS)} functions, {len(SPECS) * options.count} comparisons")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--tree", default="arch")
    p.add_argument("--port", type=Path, default=BUILD / "port")
    p.add_argument("--count", type=int, default=1024)
    options = p.parse_args()
    if options.count < 1:
        p.error("positive count required")
    test(options)


if __name__ == "__main__":
    main()
