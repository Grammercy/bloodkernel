#!/usr/bin/env python3
"""Verify direct packaging of BTF metadata against Kbuild's reference object."""
from pathlib import Path
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from inventory import BUILD, ROOT, btf_problem
from translate import SCRATCH, digest


def main():
    original = BUILD / "arch/.tmp_vmlinux1.btf.o"
    kernel = BUILD / "arch/vmlinux"
    objcopy = ROOT / "tools/arch-bin/objcopy"
    text = (BUILD / "support/scripts/gen-btf.sh").read_text()
    start = text.index("gen_btf_o()\n{\n")
    wrapper = text[start:text.index("\n}\n", start) + 3]
    with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
        work = Path(folder)
        payload = work / "sample.BTF"
        result = work / "sample.btf.o"
        subprocess.run([objcopy, "-O", "binary", "--only-section=.BTF", original, payload], check=True)
        env = dict(os.environ, OBJCOPY=str(objcopy), ELF_FILE="sample")

        def wrap():
            subprocess.run(["sh", "-eu", "-c", wrapper + "gen_btf_o"], check=True, env=env, cwd=work)
            return btf_problem(result, kernel)

        if wrap() is not None or result.read_bytes() != original.read_bytes():
            raise AssertionError("BTF wrapper did not reproduce the original")
        print("PASS identical metadata object and linked section", digest(result))
        with payload.open("ab") as file:
            file.write(b"changed")
        if wrap() != "BTF payload does not match the linked kernel":
            raise AssertionError("accepted changed BTF data")
        print("PASS rejected modified BTF payload")
        executable = work / "executable.o"
        subprocess.run([objcopy, "--set-section-flags", ".BTF=alloc,code,readonly", result, executable], check=True)
        if btf_problem(executable, kernel) != "expected an x86-64 data-only BTF object":
            raise AssertionError("accepted executable BTF object")
        print("PASS rejected executable BTF section")


if __name__ == "__main__":
    main()
