#!/usr/bin/env python3
"""Create an x86 Kbuild tree with Blood as the input for target objects."""
import argparse
from collections import Counter
from fnmatch import fnmatchcase
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from inventory import HOST, SUFFIXES
from stock_calls import UNITS
from translate import BUILD, ROOT

HOST_FILES = [
    "arch/um/scripts/Makefile.rules",
    "arch/x86/kernel/asm-offsets*.c", "kernel/bounds.c",
    "certs/extract-cert.c", "security/selinux/genheaders.c",
    "kernel/sched/rq-offsets.c", "arch/x86/kvm/kvm-asm-offsets.c",
    "arch/x86/boot/compressed/mkpiggy.c", "lib/crc/gen_crc*table.c", "lib/raid/raid6/mktables.c",
    "usr/gen_init_cpio.c", "drivers/tty/vt/conmakehash.c", "drivers/accessibility/speakup/makemapdata.c",
    "drivers/accessibility/speakup/genmap.c", "drivers/video/logo/pnmtologo.c",
    "drivers/gpu/drm/radeon/mkregtable.c", "drivers/gpu/drm/xe/xe_gen_wa_oob.c",
]
KBUILD = ROOT / "compiler/kbuild"


def copy_support(source, dest):
    includes = ["scripts/***", "tools/", "tools/Makefile", "tools/arch/***", "tools/bpf/resolve_btfids/***",
                "tools/build/***", "tools/include/***", "tools/lib/***", "tools/scripts/***", "tools/objtool/***",
                "arch/x86/tools/***", "arch/x86/boot/tools/***", "arch/x86/", "arch/Kconfig*",
                "drivers/accessibility/speakup/*.h", *HOST_FILES]
    rules = [f"--include=/{name}" for name in includes]
    rules += ["--include=/tools/bpf/", "--exclude=/tools/bpf/*", "--exclude=/tools/*",
              "--exclude=/drivers/**/*.h", "--exclude=/drivers/**/*.c_shipped",
              "--include=*.lds.S", "--include=Kconfig*", "--exclude=/arch/*/",
              "--exclude=*.c", "--exclude=*.rs", "--exclude=*.S", "--exclude=*.s",
              "--exclude=/Documentation/**", "--exclude=/samples/**", "--exclude=/.git"]
    subprocess.run(["rsync", "-a", *rules, str(source) + "/", str(dest) + "/"], check=True)
    copy_config(source, dest)


def copy_config(source, dest):
    for pattern in HOST_FILES:
        for src in source.glob(pattern):
            target = dest / src.relative_to(source)
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, target)
    for name in ("arch", "samples", "Documentation"):
        for config in (source / name).rglob("Kconfig*"):
            if config.is_file():
                target = dest / config.relative_to(source)
                if not target.exists():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(config, target)


def write(path, text):
    if not path.exists() or path.read_text() != text:
        path.write_text(text)


def patch_support(dest):
    source = BUILD / "linux"

    def replace(name, before, after):
        raw = (source / name).read_text()
        if raw.count(before) != 1:
            raise ValueError(f"unexpected Kbuild input in {name}")
        write(dest / name, raw.replace(before, after))

    def replace_tail(name, begin, after):
        raw = (source / name).read_text()
        if raw.count(begin) != 1:
            raise ValueError(f"missing {begin} in {name}")
        write(dest / name, raw.partition(begin)[0] + after)

    replace("tools/objtool/sync-check.sh", "test -f $file2 && {", 'test -f "$file2" || return 0\n  {')
    btf = "scripts/gen-btf.sh"
    raw = (source / btf).read_text()
    start = raw.index("gen_btf_o()\n{\n")
    end = raw.index("\n}\n", start) + 3
    wrapper = """gen_btf_o()
{
	${OBJCOPY} -I binary -O elf64-x86-64 -B i386:x86-64 \\
		--rename-section .data=.BTF,alloc,readonly,contents --strip-all \\
		"${ELF_FILE}.BTF" "${ELF_FILE}.btf.o"
}
"""
    write(dest / btf, raw[:start] + wrapper + raw[end:])
    replace_tail("arch/x86/entry/vdso/common/Makefile.include", "VDSO2C =",
                 "$(foreach x,$(vdsos-y),$(eval $(obj)/vdso$(x)-image.o: $(obj)/vdso$(x).so))\n")
    boot = "arch/x86/boot/Makefile"
    raw = (source / boot).read_text()
    start = raw.index("hostprogs\t+= mkcpustr\n")
    end = raw.index("targets += cpustr.h\n", start) + len("targets += cpustr.h\n")
    write(dest / boot, raw[:start] + raw[end:])
    replace("arch/x86/boot/compressed/Makefile", "targets += piggy.S",
            "$(obj)/piggy.o: $(obj)/vmlinux.bin.$(suffix-y)\ntargets += piggy.S")
    replace("arch/x86/purgatory/Makefile",
            "$(obj)/string.o: $(srctree)/arch/x86/boot/compressed/string.c FORCE\n"
            "\t$(call if_changed_rule,cc_o_c)\n\n"
            "$(obj)/sha256.o: $(srctree)/lib/crypto/sha256.c FORCE\n"
            "\t$(call if_changed_rule,cc_o_c)\n\n", "")
    replace("drivers/firmware/efi/libstub/Makefile",
            "$(obj)/lib-%.o: $(srctree)/lib/%.c FORCE\n\t$(call if_changed_rule,cc_o_c)\n", "")
    replace("drivers/gpu/drm/xe/Makefile",
            "# Rule to build display code shared with i915\n"
            "$(obj)/i915-display/%.o: $(srctree)/drivers/gpu/drm/i915/display/%.c FORCE\n"
            "\t$(call cmd,force_checksrc)\n\t$(call if_changed_rule,cc_o_c)\n", "")
    replace_tail("drivers/tty/vt/Makefile", "# Files generated that shall be removed", "")
    replace_tail("drivers/scsi/aic7xxx/Makefile", "$(addprefix $(obj)/,$(aic7xxx-y)):", "")
    replace_tail("fs/unicode/Makefile", "$(obj)/utf8-data.o:", "")
    replace("scripts/Makefile.build", "# Built-in and composite module parts",
            "include $(srctree)/scripts/Makefile.blood")
    replace("scripts/mod/sumversion.c", "if ((strstr(line, dir)+strlen(dir)-1) == strrchr(line, '/')) {",
            "if (p - line >= 8 && !strcmp(p - 8, \".abi.zst\"))\n\t\t\tcontinue;\n"
            "\t\tif ((strstr(line, dir)+strlen(dir)-1) == strrchr(line, '/')) {")
    replace("scripts/Makefile.modfinal",
            "%.mod.o: %.mod.c FORCE\n\t$(call if_changed_rule,cc_o_c)\n\n"
            ".module-common.o: $(srctree)/scripts/module-common.c FORCE",
            "$(modules:%.o=%.mod.o): %.mod.o: $(BK_PORT)/src/%.mod.blood %.mod.c FORCE\n"
            "\t$(call if_changed_rule,cc_o_c)\n\n"
            ".module-common.o: $(BK_PORT)/src/.module-common.blood FORCE")
    replace("scripts/Makefile.vmlinux", "targets :=\n",
            "targets :=\n.vmlinux.export.o: $(BK_PORT)/src/.vmlinux.export.blood FORCE\n"
            "\t$(call if_changed_rule,cc_o_c)\n")
    replace("scripts/Makefile", "hostprogs-always-$(CONFIG_KALLSYMS)\t\t\t+= kallsyms\n", "")
    link = "scripts/link-vmlinux.sh"
    raw = (source / link).read_text()
    start = raw.index("\nkallsyms()\n") + 1
    end = raw.index("\n}\n", start) + 3
    write(dest / link, raw[:start] + (KBUILD / "kallsyms.sh").read_text() + raw[end:])
    for target in ("scripts/module-common.c", "scripts/mod/empty.c", "scripts/kallsyms.c", "arch/x86/boot/mkcpustr.c",
                   "drivers/tty/vt/defkeymap.c_shipped", "fs/unicode/utf8data.c_shipped"):
        (dest / target).unlink(missing_ok=True)


def adapt(dest, port):
    patch_support(dest)
    for link in [dest / "scripts/kernel-doc", *(dest / "scripts/dtc/include-prefixes").iterdir()]:
        if link.is_symlink() and not link.exists():
            link.unlink()
    write(dest / "scripts/Makefile.blood", (KBUILD / "Makefile.blood").read_text())
    write(dest / "rust/Makefile", (KBUILD / "rust.mk").read_text())
    kinds = {"asm": [], "rust": []}
    for entry in sorted((port / "results").rglob("*.json")):
        rec = json.loads(entry.read_text())
        if rec["kind"] in kinds:
            kinds[rec["kind"]].append(str(Path(rec["obj"]).with_suffix(".blood")))
    with (dest / "scripts/blood-kinds.mk").open("w") as stream:
        print("blood-stock :=", *sorted(UNITS), file=stream)
        for kind, names in kinds.items():
            print(f'blood-{kind} := $(addprefix $(BK_PORT)/src/,{" ".join(names)})', file=stream)
            print(f"Found {len(names)} {kind} units")


def audit(dest, port):
    roots = {json.loads(p.read_text())["origin"] for p in (port / "results").rglob("*.json")}
    counts = Counter()
    for path in dest.rglob("*"):
        name = str(path.relative_to(dest))
        if path.is_symlink():
            if not path.resolve(strict=True).is_relative_to(dest):
                raise ValueError(f"external symlink {path}")
            counts["links"] += 1
        elif path.is_file():
            if name in roots:
                raise ValueError(f"original translation input in support tree: {path}")
            with path.open("rb") as stream:
                prefix = stream.read(32)
            if prefix.startswith((b"\x7fELF", b"BC\xc0\xde", b"!<arch>\n", b"!<thin>\n", b"-----BEGIN PRIVATE KEY")):
                raise ValueError(f"unexpected binary or secret in support tree: {path}")
            if name.endswith(".lds.S"):
                counts["linker_scripts"] += 1
            elif path.suffix in SUFFIXES:
                if not name.startswith(HOST) and not any(fnmatchcase(name, mask) for mask in HOST_FILES):
                    raise ValueError(f"unexpected source file in support tree: {path}")
                counts["host_or_layout_inputs"] += 1
            elif path.suffix in {".h", ".inc"}:
                counts["headers"] += 1
            else:
                counts["other"] += 1
    print(json.dumps(dict(support=counts, distinct_origins=len(roots)), sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=Path, default=BUILD / "port")
    parser.add_argument("--dest", type=Path, default=BUILD / "support")
    parser.add_argument("--audit", action="store_true", help="inspect an existing support tree without updating it")
    args = parser.parse_args()
    dest = args.dest.resolve()
    if args.audit:
        if not (dest / "scripts/Makefile.blood").is_file() or not (args.port / "results").is_dir():
            parser.error("expected both a generated support tree and a Blood translation")
        audit(dest, args.port.resolve())
        return
    if dest.exists():
        if not (dest / "scripts/Makefile.blood").exists():
            parser.error("refusing to overwrite a directory other than a generated Kbuild support tree")
        copy_config(BUILD / "linux", dest)
        adapt(dest, args.port.resolve())
    else:
        with tempfile.TemporaryDirectory(dir=BUILD) as staging:
            scratch = Path(staging) / "support"
            copy_support(BUILD / "linux", scratch)
            adapt(scratch, args.port.resolve())
            scratch.rename(dest)
    audit(dest, args.port.resolve())
    print(dest)


if __name__ == "__main__":
    main()
