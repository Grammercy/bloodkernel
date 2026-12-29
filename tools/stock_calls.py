"""Bind stock Blood functions to the kernel's x86-64 machine operations."""
import re
from translate import BIN, BLOOD, PACKAGE, run

UNITS = {
    "lib/string.o": 28,
    "kernel/time/timeconv.o": 1,
    "lib/math/div64.o": 1,
    "lib/math/gcd.o": 1,
    "lib/math/int_log.o": 2,
    "lib/math/lcm.o": 2,
    "lib/math/polynomial.o": 1,
    "lib/math/rational.o": 1,
    "lib/math/reciprocal_div.o": 2,
}
PROMOTE = ("function(mem2reg,simplifycfg,jump-threading,correlated-propagation,"
           "jump-threading,dfa-jump-threading),default<O2>,strip")
CLEAN = "function(instcombine,simplifycfg,early-cse,instcombine,simplifycfg),verify"


def entry_call(name, params, result):
    args = [] if not params else ["false" if p.endswith(": bool") else "0" for p in params.split(", ")]
    call = name + "(" + ", ".join(args) + ")"
    if not result:
        return call
    if result == "bool":
        call = "if " + call + " { 1u8 } else { 0u8 }"
    elif result != "u8":
        call += ".to_u8()"
    return "v ^= " + call


def program(source, obj):
    ns = re.search(r"^namespace (unit_\w+)$", source, re.M)[1]
    signatures = re.findall(r"^pub fn (k_\w+)\(([^)]*)\)(?: -> (\w+))?", source, re.M)
    if len(signatures) != UNITS[obj]:
        raise ValueError(f"expected {UNITS[obj]} definitions in {obj}")
    calls = "\n".join(entry_call(*s) for s in signatures)
    if "extern service Kernel {" in source:
        calls = "provide { Kernel } {\n" + calls + "\n}"
    source = re.sub(r"^@overflow\(wrap\)\npub fn (k_\w+)\(",
                    r'@export("bk_export_\1")\n@overflow(wrap)\npub fn \1(', source, flags=re.M)
    return ns, source + "\npub fn main() -> u8 {\nlet v: u8 = 0\n" + calls + "\nv\n}\n"


def generate(src, work, kernel, obj):
    project = work / "project"
    project.mkdir()
    ns, data = program(src.read_text(), obj)
    (project / "unit.blood").write_text(data)
    (project / "package.blood").write_text(PACKAGE)
    run("env", "BLOOD_CPU=generic", BLOOD, "--no-color", "build", ns + ".main", "--emit", "ir",
        "-o", work / "shards", cwd=project)
    parts = []
    for shard in sorted((work / "shards").glob("*.ll")):
        if not re.search(r"^define .+ @blood\$linux_unit_" + ns + r"\.k_", shard.read_text(), re.M):
            continue
        part = work / ("raw-" + str(len(parts)) + ".bc")
        run("llvm-extract-21", r"--rfunc=^blood\$linux_unit_.*\.k_.*\$", shard, "-o", part)
        parts.append(part)
    if not parts:
        raise ValueError(f"stock compiler emitted no functions in {obj}")
    run("llvm-link-21", *parts, "-o", work / "raw.bc")
    run("opt-21", "-passes=" + PROMOTE, work / "raw.bc", "-o", work / "stock.bc")
    with (work / "wired.ll").open("wb") as stream:
        run(BIN / "stock-bindings", kernel, work / "stock.bc", work / "unit.abi", stdout=stream)
    run("opt-21", "-passes=" + CLEAN, "-S", work / "wired.ll", "-o", kernel)
