#!/usr/bin/env python3
"""Build reproducible supplemental Kbuild profiles, checking the selected architecture and ABI."""
import argparse
import csv
import subprocess
import sys

from translate import BUILD, ROOT

TOOLS = ROOT / "tools"
STEPS = ("prepare", "target", "scan", "plan", "capture", "translate", "verify", "compare", "audit", "replay")


def commands(profile, earlier, jobs):
    name = profile["profile"]
    tree = "wide-" + name
    port = BUILD / "extra" / tree
    audit = port / "audit"
    variant = [TOOLS / "variants.py", tree]
    parallel = ["-j", str(jobs)]
    flags = ["--arch", profile["arch"], *parallel]
    prep = [*flags, "--preset", profile["preset"]]
    if profile["gnu"].startswith("as:"):
        prep += ["--external-as", profile["gnu"].removeprefix("as:")]
    elif profile["gnu"] != "-":
        prep += ["--gnu", profile["gnu"]]
    if "=" in profile["fragment"]:
        for item in profile["fragment"].split(","):
            prep += ["--set", "CONFIG_" + item]
    elif profile["fragment"] != "-":
        prep += ["--fragment", ROOT / "profiles" / (profile["fragment"] + ".config")]
    excluded = []
    for other in earlier:
        if other == "m68k" and name == "m68kgcc":
            excluded += ["--covered", "wide-m68k"]
        elif (BUILD / ("wide-" + other) / "requested.tsv").is_file():
            excluded += ["--planned", "wide-" + other]
        elif (BUILD / ("wide-" + other) / "selected/dir-.").is_file():
            excluded += ["--exclude", "wide-" + other]
    also = ROOT / "profiles" / (name + ".roots")
    if also.is_file():
        excluded += ["--also", also]
    explicit = (ROOT / "profiles" / (name + ".goals")).is_file()
    if also.is_file() and explicit:
        raise ValueError(f"{name} must choose scanned roots or explicit Kbuild goals")
    return {
        "prepare": [*variant, "prepare", *prep],
        "target": [*variant, "target", *flags],
        "scan": None if explicit else [*variant, "scan", *flags],
        "plan": [*variant, "direct"] if explicit else [*variant, "plan", *excluded],
        "capture": [*variant, "capture", *flags],
        "translate": [*variant, "translate", *parallel],
        "verify": [*variant, "verify", *parallel],
        "compare": [TOOLS / "differences.py", "--ref", tree, "--variant", "--out", audit, *parallel],
        "audit": [TOOLS / "sources.py", "--port", port, "--out", audit],
        "replay": [TOOLS / "replay.py", tree, "--prepare", *parallel],
    }


def check_profile(profile):
    tree = BUILD / ("wide-" + profile["profile"])
    enabled = set((tree / ".config").read_text().splitlines())
    for key in profile["required"].split(","):
        if f"CONFIG_{key}=y" not in enabled:
            raise ValueError(f"{tree.name}: Kconfig did not enable CONFIG_{key}")
    tool = tree / "gnu-target"
    prefix = tool.read_text().strip() if tool.exists() else "-"
    assembler = tree / "external-as"
    if assembler.exists():
        if tool.exists():
            raise ValueError(f"{tree.name}: ambiguous cross compiler")
        prefix = "as:" + assembler.read_text().strip()
    if profile["gnu"] != prefix:
        raise ValueError(f"{tree.name}: compiler mismatch, found {prefix}")


def main():
    with (ROOT / "profiles/targets.tsv").open() as stream:
        profiles = list(csv.DictReader(stream, delimiter="\t"))
    names = [p["profile"] for p in profiles]
    if len(names) != len(set(names)):
        raise ValueError("repeated profile")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profiles", nargs="+", choices=names)
    parser.add_argument("--start", choices=STEPS, default="prepare")
    parser.add_argument("--end", choices=STEPS, default="replay")
    parser.add_argument("-j", "--jobs", type=int, default=2)
    parser.add_argument("--keep-going", action="store_true", help="continue with other profiles after a failure")
    opts = parser.parse_args()
    steps = STEPS[STEPS.index(opts.start):STEPS.index(opts.end) + 1]
    if not steps or opts.jobs <= 0 or len(set(opts.profiles)) != len(opts.profiles):
        parser.error("choose distinct profiles, a forward range of stages and a positive job count")
    failed = []
    for index, profile in enumerate(profiles):
        name = profile["profile"]
        if name not in opts.profiles:
            continue
        cmds = commands(profile, names[:index], opts.jobs)
        for step in steps:
            if cmds[step] is None:
                continue
            print(f"== {name} {step} ==", flush=True)
            try:
                if step != "prepare" and step == opts.start:
                    check_profile(profile)
                subprocess.run(cmds[step], check=True, cwd=ROOT)
                if step == "prepare":
                    check_profile(profile)
            except (OSError, ValueError, subprocess.CalledProcessError) as exc:
                if not opts.keep_going:
                    raise
                print(f"Failed at {name} {step}: {exc}", file=sys.stderr, flush=True)
                failed.append(name)
                break
    if failed:
        raise SystemExit("Failed profiles: " + ", ".join(failed))


if __name__ == "__main__":
    main()
