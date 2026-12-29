#!/usr/bin/env python3
"""Boot temporary edits to a syscall and a loadable module, then restore and boot."""
import subprocess
from rebuild import BUILD, ROOT, SYS, SHIFT, change, digest, overlay_make, receipt, shift_uptime, unchanged
from inputs import VERSION
from modules import info

DUMMY = "drivers/net/dummy.o"


def two_devices(source):
    return change(source, "pub const init_numdummies: u32 = 1\n", "pub const init_numdummies: u32 = 2\n")


def source_version(tree):
    obj = BUILD / tree / DUMMY
    version = info(obj.with_suffix(".ko"))[0]["srcversion"]
    current = [v.decode() for v in VERSION.findall(obj.with_suffix(".mod.c").read_bytes())]
    if len(current) != 1 or current != version:
        raise AssertionError(f"stale srcversion {version}, expected {current}")
    return version[0]


def boot(label, shift, devices):
    subprocess.run([ROOT / "tools/boot", label, "--uptime-shift", str(shift), "--dummies", str(devices),
                    "--image", BUILD / "blood/arch/x86/boot/bzImage", "--modules", BUILD / "blood"],
                   cwd=ROOT, check=True)


def test():
    edits = {SYS: shift_uptime, DUMMY: two_devices}
    before = {name: digest(BUILD / "blood" / name) for name in edits}
    version = source_version("blood")
    if any(receipt("blood", name)["edited"] for name in edits):
        raise ValueError("expected a clean kernel and dummy driver")
    boot("before-edit", 0, 1)
    try:
        overlay_make("blood", edits, "bzImage", "modules")
        for name, original in before.items():
            if not receipt("blood", name)["edited"] or digest(BUILD / "blood" / name) == original:
                raise AssertionError(f"edit did not reach {name}")
        changed = source_version("blood")
        if version == changed:
            raise AssertionError("module source version unchanged")
        boot("with-edit", SHIFT, 2)
    finally:
        overlay_make("blood", dict.fromkeys(edits, unchanged), "bzImage", "modules")
    for name, original in before.items():
        if digest(BUILD / "blood" / name) != original or receipt("blood", name)["edited"]:
            raise AssertionError(f"did not restore {name}")
    if version != source_version("blood"):
        raise AssertionError("module source version did not revert")
    boot("restored", 0, 1)
    print(f"PASS uptime shift 0 -> {SHIFT} -> 0 and module srcversion {version} -> {changed} -> {version}")


if __name__ == "__main__":
    test()
