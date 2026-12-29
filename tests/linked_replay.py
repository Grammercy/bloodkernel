#!/usr/bin/env python3
"""Require matching linked images and output hashes on the real RISC-V wrappers."""
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from replay import BUILD, SCRATCH, read_recipes, rebuild, verified


def reject(port, recipe, inputs, expected, message):
    try:
        rebuild(port, recipe, inputs, None, expected)
    except ValueError as error:
        if message in str(error):
            return
        raise
    raise AssertionError(f"accepted {recipe['obj']} despite {message}")


def main():
    profile = "wide-riscv"
    port = BUILD / "extra" / profile
    inputs = BUILD / profile
    checks = verified(port)
    linked = [rec for rec in read_recipes(port).values() if rec["inputs"]]
    if not linked:
        raise AssertionError("no linked wrappers found")
    for rec in linked:
        expected = checks[rec["obj"]]["sha256_or_error"]
        rebuild(port, rec, inputs, None, expected)
        wrong = next(iter(rec["inputs"].values()))
        if wrong == expected:
            raise AssertionError("input and object need distinct hashes")
        reject(port, rec, inputs, wrong, "relocated object hash differs")
        with tempfile.TemporaryDirectory(dir=SCRATCH) as d:
            for path in rec["inputs"]:
                file = Path(d) / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes((inputs / path).read_bytes() + b"changed")
            reject(port, rec, Path(d), expected, "expected matching link input")
        print("PASS", rec["obj"], "valid replay, wrong output digest, corrupted linked image")


if __name__ == "__main__":
    main()
