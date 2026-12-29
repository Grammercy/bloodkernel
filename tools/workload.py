"""Build disposable test disks and collect their driver dependency trees."""
from pathlib import Path
import shutil
import subprocess

from modules import info, ROOT

DRIVERS = """xfs squashfs overlay vfat exfat nls_utf8 nls_iso8859_1 zram loop dm_zero dm_snapshot
raid1 virtio_rng virtio_balloon virtio_net veth bridge bonding tun 8021q ipvlan macvtap can_raw vcan
snd_dummy da903x_regulator""".split()
DISKS = {
    "ext4": (48, ["mkfs.ext4", "-F", "-q"], ["e2fsck", "-fn"]),
    "btrfs": (160, ["mkfs.btrfs", "-q", "-f"], ["btrfs", "check", "--readonly"]),
    "xfs": (384, ["mkfs.xfs", "-q", "-K", "-f"], ["xfs_repair", "-n", "-m", "256"]),
    "vfat": (64, ["mkfs.fat", "-F", "32"], ["fsck.fat", "-n"]),
    "exfat": (64, ["mkfs.exfat"], ["fsck.exfat", "-n"]),
}
CHECKS = ["driver dependency tree {total}", "DA903x platform registration and unload",
          "virtio devices", "threads and CPU affinity",
          "memfd descriptor passing", "TUN network device", "zram compressed block I/O",
          "overlay copy-up", *(f"{name} write remount read" for name in DISKS), "squashfs zstd read"]


def modules(directory, tree):
    paths = {}
    for item in (ROOT / "evidence/arch.modules").read_text().splitlines():
        key = Path(item).stem.replace("-", "_")
        if key in paths:
            raise ValueError(f"ambiguous module name {key}")
        paths[key] = directory / item
    ordered = {}
    visiting = set()

    def add(name):
        name = name.replace("-", "_")
        if name in ordered:
            return
        if name in visiting:
            raise ValueError(f"cyclic dependency at {name}")
        visiting.add(name)
        path = paths[name]
        if not path.is_file():
            path = Path(str(path) + ".zst")
        values, _ = info(path)
        if values["name"] != [name]:
            raise ValueError(f"unexpected module name at {path}")
        for deps in values.get("depends", []):
            for dep in deps.split(","):
                if dep:
                    add(dep)
        visiting.remove(name)
        ordered[name] = path

    for driver in DRIVERS:
        add(driver)
    with (tree / "extra.list").open("w") as file:
        for i, (name, path) in enumerate(ordered.items()):
            shutil.copyfile(path, tree / f"driver-{i}")
            print(name, int(path.suffix == ".zst"), file=file)
    return len(ordered)


def run(*args):
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if proc.returncode:
        raise RuntimeError(f"{args[0]} failed ({proc.returncode})\n{proc.stdout.decode(errors='replace')}")


def disks(folder):
    images = []
    for name, (size, mkfs, _) in DISKS.items():
        path = folder / name
        with path.open("xb") as file:
            file.truncate(size << 20)
        run(*mkfs, path)
        images.append(path)
    src = folder / "root"
    src.mkdir()
    (src / "proof").write_bytes(b"Linux 7.3.11 on Blood\n" * 8192)
    squash = folder / "squashfs"
    run("mksquashfs", src, squash, "-noappend", "-processors", "1", "-comp", "zstd", "-quiet", "-no-progress")
    images.append(squash)
    args = ["-device", "virtio-rng-pci", "-device", "virtio-balloon-pci"]
    for i, image in enumerate(images):
        path = str(image).replace(",", ",,")
        args += ["-drive", f"if=none,id=d{i},file={path},format=raw,cache=none",
                 "-device", f"virtio-blk-pci,drive=d{i},serial=bk-{image.name}"]
    return args


def verify(folder):
    for name, (_, _, check) in DISKS.items():
        run(*check, folder / name)
        print(f"Verified {name} after shutdown with {check[0]}")
