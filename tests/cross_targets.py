#!/usr/bin/env python3
"""Match real compiler probes to the requested architecture, word size and byte order."""
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from variants import BUILD, ROOT, target


def reject(tree, arch):
    try:
        target(SimpleNamespace(tree=tree, arch=arch))
    except ValueError as exc:
        if "expects " in str(exc):
            print("PASS rejected mismatch", exc)
            return
        raise
    raise AssertionError(f"accepted incompatible compiler for {arch}")


def main():
    subprocess.run([ROOT / "tools/matrix.py", "parisc", "parisc64", "--start", "target", "--end", "target"],
                   cwd=ROOT, check=True)
    with tempfile.TemporaryDirectory(dir=BUILD) as folder:
        tree = Path(folder)
        (tree / "scripts/mod").mkdir(parents=True)
        probe = Path("scripts/mod/empty.o")
        (tree / probe).symlink_to(BUILD / "wide-parisc64" / probe)
        config = tree / ".config"
        config.write_bytes((BUILD / "wide-parisc/.config").read_bytes())
        reject(tree.name, "parisc")
        config.write_text("CONFIG_64BIT=y\nCONFIG_CPU_LITTLE_ENDIAN=y\n")
        reject(tree.name, "parisc")
        config.write_bytes((BUILD / "wide-parisc64/.config").read_bytes())
        reject(tree.name, "powerpc")
        target(SimpleNamespace(tree=tree.name, arch="parisc"))


if __name__ == "__main__":
    main()
