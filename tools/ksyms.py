"""Generate a link-time symbol table with the Blood implementation."""
from pathlib import Path
import re
import shutil

from translate import BLOOD, ROOT, run

SOURCES = ROOT / "compiler/ksyms"
KALLSYMS = re.compile(r"\.tmp_vmlinux[0-3]\.kallsyms\.o$")


def is_kallsyms(obj):
    return bool(KALLSYMS.fullmatch(str(obj)))


def program():
    text = (SOURCES / "map.blood").read_text()
    for name in ("tokens", "main"):
        text += (SOURCES / f"{name}.blood").read_text().split("namespace ksyms\n", 1)[1]
    return text


def render(obj, tree, src, dest, work):
    symbols = tree / obj.with_suffix("").with_suffix(".syms")
    project = work / "ksyms"
    project.mkdir()
    shutil.copyfile(SOURCES / "package.blood", project / "package.blood")
    shutil.copyfile(src, project / "unit.blood")
    exe = work / "generate"
    run(BLOOD, "--no-color", "check", cwd=project)
    run(BLOOD, "build", "ksyms.main", "-o", exe, cwd=project)
    with dest.open("wb") as stream:
        stream.write(f'# 1 "{obj.with_suffix(".S")}"\n'.encode())
        stream.flush()
        run(exe, symbols, cwd=work, stdout=stream)
    return [str(symbols)]
