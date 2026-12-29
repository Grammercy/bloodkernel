"""Keep compiler-visible output identities when writing to a scratch file."""
from pathlib import Path


def redirect(args, cwd, dest):
    result = [x for x in args if not x.startswith(("-Wp,-MMD,", "-Wp,-MD,"))]
    output = result.index("-o") + 1
    if "-fprofile-arcs" in result:
        data = (Path(cwd) / result[output]).with_suffix(".gcda")
        result.extend(["-Xclang", f"-coverage-data-file={data}"])
    result[output] = str(dest)
    return result
