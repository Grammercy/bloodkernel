#!/usr/bin/env python3
"""Record the files that LLD actually consumes in each target link."""
import json
import os
from pathlib import Path
import subprocess
import sys

LINKER = "ld.lld-21"


def main(args):
    if "-o" not in args:
        os.execvp(LINKER, [LINKER, *args])
    tree = Path(os.environ["BK_OBJ"])
    output = Path(args[args.index("-o") + 1]).resolve()
    if not output.is_relative_to(tree):
        os.execvp(LINKER, [LINKER, *args])
    name = output.relative_to(tree)
    if name.parts[0].startswith((".tmp_", ".tmp-")) and not name.name.startswith(".tmp_vmlinux"):
        os.execvp(LINKER, [LINKER, *args])
    ld = subprocess.run([LINKER, "--trace", *args], stdout=subprocess.PIPE, text=True)
    if ld.returncode:
        return ld.returncode
    inputs = []
    for line in ld.stdout.splitlines():
        archive, sep, member = line.partition(".a(")
        path = Path(archive).parent / member.removesuffix(")") if sep else Path(line)
        src = path.resolve()
        if not src.is_relative_to(tree):
            raise ValueError(f"input outside target build while linking {name}: {line}")
        inputs.append(str(src.relative_to(tree)))
    file = tree / ".links" / (str(name) + ".json")
    file.parent.mkdir(exist_ok=True, parents=True)
    tmp = file.with_suffix(".part")
    tmp.write_text(json.dumps(dict(target=str(name), inputs=inputs), sort_keys=True) + "\n")
    os.replace(tmp, file)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
