#!/usr/bin/env python3
"""Assemble labeled data and quoted separators on x86, ARC and PA-RISC."""
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from assembly import SCRATCH, SEPARATORS, generate, render


def check(prefix, delimiter):
    comment = ";" if prefix else "#"
    src = (f'{comment} a whole comment\n.data\n.ascii "x;!{chr(96)}"\n'
           f'entry: .byte 42 {delimiter} .byte 119 {comment} .byte 9\n')
    code, counts = generate(src, "", hash_comments=not prefix, separator=SEPARATORS.get(prefix, ";"))
    if dict(counts) != {"directive": 4, "label": 1}:
        raise ValueError(f"{prefix}: {counts}")
    with tempfile.TemporaryDirectory(dir=SCRATCH) as scratch:
        work = Path(scratch)
        source = work / "data.blood"
        source.write_text(code)
        render(source, work / "data.s", work)
        driver = prefix + "-" if prefix else ""
        subprocess.run([driver + "gcc", "-c", "data.s", "-o", "data.o"], cwd=work, check=True)
        subprocess.run([driver + "objcopy", "-O", "binary", "-j", ".data", "data.o", "bytes"], cwd=work, check=True)
        payload = (work / "bytes").read_bytes()
        if payload.rstrip(b"\0") != b"x;!\x60*w":
            raise ValueError(f"{prefix}: {payload!r}")
        print("PASS", prefix or "x86_64", payload.hex())


if __name__ == "__main__":
    for target, separator in [("", ";"), ("arc-linux-gnu", chr(96)), ("hppa-linux-gnu", "!"), ("hppa64-linux-gnu", "!")]:
        check(target, separator)
