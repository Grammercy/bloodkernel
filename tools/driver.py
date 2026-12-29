#!/usr/bin/env python3
"""Kbuild compiler shim. Refuse target objects without matching Blood sources."""
import json
import os
from pathlib import Path
import sys


def passthrough(tool, args):
    os.execvp(tool, [tool, *args])


def opt(args, prefix):
    return next((a[len(prefix):] for a in args if a.startswith(prefix)), None)


def invocation(args, rust):
    tool = "rustc" if rust else "clang-21"
    if rust:
        obj = opt(args, "--emit=obj=") or opt(args, "--emit=llvm-bc=")
        if not obj:
            passthrough(tool, args)
    else:
        if "-c" not in args or "-E" in args or "-S" in args or "-o" not in args:
            passthrough(tool, args)
        obj = args[args.index("-o") + 1]
    root = Path(os.environ["BK_OBJ"]).resolve()
    target = Path(obj).resolve()
    if target.parent.name.startswith(".tmp_") and ("/dev/null" in args or "-" in args):
        passthrough(tool, args)
    if obj == "/dev/null" or not target.is_relative_to(root) or target.suffix != ".o":
        if obj.endswith((".o", ".bc")) and not obj.startswith("/tmp/") and "-" not in args:
            raise ValueError(f"unexpected target outside the object rules: {obj}")
        passthrough(tool, args)
    sources = [x for x in args if not x.startswith("-") and x.endswith((".c", ".rs", ".S", ".s", ".bc", ".blood"))]
    if len(sources) != 1:
        raise ValueError(f"expected one input for {obj}, found {sources}")
    source = sources[0]
    unit = target.relative_to(root)
    port = Path(os.environ["BK_PORT"]).resolve()
    if Path(source).resolve() != (port / "src" / unit.with_suffix(".blood")).resolve():
        raise ValueError(f"expected a Blood source for {unit}, got {source}")
    stamp = json.loads((port / "results" / unit.with_suffix(".json")).read_text())
    kind = stamp["kind"]
    if (kind == "rust") != rust:
        raise ValueError(f"wrong Kbuild rule for {unit}")
    return dict(kind=kind, source=source, obj=str(unit), cwd=str(Path.cwd().relative_to(root)), args=args)


def dependencies(rec, port, obj, status):
    from inputs import binding_key
    import stock
    from translate import BIN, ROOT
    args = rec["args"]
    dep = opt(args, "-Wp,-MMD,") or opt(args, "-Wp,-MD,") or opt(args, "--emit=dep-info=")
    if not dep:
        return
    source = port / "src" / obj.with_suffix(".blood")
    inputs = [source, port / "results" / obj.with_suffix(".json"), Path(__file__).resolve(),
              ROOT / "tools/backend.py"]
    if rec["kind"] == "asm":
        inputs.extend([ROOT / "compiler/asm/runtime.blood", ROOT / "tools/assembly.py", ROOT / "tools/bootdata.py"])
    else:
        inputs.extend([port / "abi" / obj.with_suffix(".abi.zst"), BIN / "lower"])
        if binding_key(obj):
            inputs.extend([ROOT / "tools/inputs.py", ROOT / "tools/bootdata.py"])
    if (status["native"] or "").startswith("stock:"):
        inputs.extend([ROOT / "tools/stock_calls.py", BIN / "stock-bindings"])
    elif status["native"]:
        inputs.extend([stock.NATIVE / obj.with_suffix(".blood"), stock.OUTPUT / (status["native"] + ".body")])
    inputs.extend(status.get("dependencies", []))
    Path(dep).write_text(str(obj) + ": " + " ".join(map(str, inputs)) + "\n")


def main():
    rec = invocation(sys.argv[1:], Path(sys.argv[0]).name == "rustc")
    from backend import compile_object
    root = Path(os.environ["BK_OBJ"]).resolve()
    port = Path(os.environ["BK_PORT"]).resolve()
    obj = Path(rec["obj"])
    report = Path(os.environ["BK_UNITS"]) / (str(obj) + ".json")
    dest = root / obj
    result = compile_object(rec, port, dest, root, os.environ.get("BK_NATIVE", "1") == "1")
    dependencies(rec, port, obj, result)
    report.parent.mkdir(parents=True, exist_ok=True)
    tmp = report.with_suffix(".part")
    tmp.write_text(json.dumps(result, sort_keys=True) + "\n")
    os.replace(tmp, report)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(f"blood-kbuild: {exc}")
