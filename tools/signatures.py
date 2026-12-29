#!/usr/bin/env python3
"""Verify every detached module signature with the certificate in the linked kernel."""
import argparse
from compression import zstd
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile

from elftools.elf.elffile import ELFFile
from inventory import BUILD, RELEASE, ROOT
from modules import SIGNED, TRAILER
from translate import SCRATCH


def embedded_certificate(kernel):
    symbols = {}
    for line in (kernel / "System.map").read_text().splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[2] in ("__module_cert_start", "__module_cert_end", "module_cert_size"):
            symbols[parts[2]] = int(parts[0], 16)
    with (kernel / "vmlinux").open("rb") as file:
        elf = ELFFile(file)

        def read(name, count):
            offset, = elf.address_offsets(symbols[name], count)
            file.seek(offset)
            return file.read(count)

        length = symbols["__module_cert_end"] - symbols["__module_cert_start"]
        if length <= 0 or length != int.from_bytes(read("module_cert_size", 8), "little"):
            raise ValueError("inconsistent kernel certificate size")
        return read("__module_cert_start", length)


def split(data):
    if not data.endswith(TRAILER):
        raise ValueError("missing signature trailer")
    end = len(data) - len(TRAILER)
    header = data[end-12:end]
    if header[:8] != bytes([0, 0, 2, 0, 0, 0, 0, 0]):
        raise ValueError("invalid kernel PKCS#7 header")
    size = int.from_bytes(header[-4:], "big")
    start = end - 12 - size
    if size == 0 or start < 64 or not data.startswith(b"\x7fELF"):
        raise ValueError("invalid signature size or module")
    return data[:start], data[start:end-12]


def verify(path, certificate, negative=False):
    content, signature = split(zstd.decompress(path.read_bytes()))
    with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
        payload = Path(folder) / "module.ko"
        payload.write_bytes(content)
        args = ["openssl", "cms", "-verify", "-binary", "-inform", "DER", "-content", payload, "-nointern",
                "-noverify", "-certfile", certificate, "-out", "/dev/null"]
        result = subprocess.run(args, input=signature, capture_output=True)
        if result.returncode:
            raise ValueError(f"{path} failed verification: {result.stderr.decode(errors='replace')}")
        if negative:
            payload.write_bytes(content + b"changed")
            if not subprocess.run(args, input=signature, capture_output=True).returncode:
                raise ValueError("signature verified after modification")
    return sha256(content).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tree", default="blood")
    parser.add_argument("--signed", action="store_true")
    parser.add_argument("--jobs", "-j", type=int, default=2)
    parser.add_argument("--out", type=Path, default=BUILD / "reports")
    parser.add_argument("modules", nargs="*")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.tree):
        parser.error("invalid tree name")
    if args.signed:
        kernel = BUILD / "headers/usr/lib/modules" / RELEASE / "build"
        modules, label = SIGNED, "arch"
    else:
        kernel = BUILD / args.tree
        modules = kernel / "staging/usr/lib/modules" / RELEASE / "kernel"
        label = args.tree
    cert = embedded_certificate(kernel)
    if not args.signed:
        if cert != (modules.parent / "signing_key.x509").read_bytes():
            raise ValueError("staged public certificate differs from the embedded certificate")
    names = args.modules or (ROOT / "evidence/arch.modules").read_text().splitlines()
    if not names or len(names) != len(set(names)):
        raise ValueError("expected a nonempty list of distinct modules")
    args.out.mkdir(parents=True, exist_ok=True)
    report = args.out / ("signatures-" + label)
    with tempfile.TemporaryDirectory(dir=SCRATCH) as folder:
        pem = Path(folder) / "kernel.pem"
        subprocess.run(["openssl", "x509", "-inform", "DER", "-out", pem], input=cert, check=True)
        with ThreadPoolExecutor(max_workers=args.jobs) as pool, report.with_suffix(".tsv").open("w") as out:
            print("module\tverified_payload_sha256", file=out)
            results = pool.map(lambda n: verify(modules / (n + ".zst"), pem, n == names[0]), names, buffersize=32)
            for i, (name, digest) in enumerate(zip(names, results, strict=True), 1):
                print(name, digest, sep="\t", file=out)
                if i % 1000 == 0:
                    print(f"{i}/{len(names)} verified", flush=True)
    summary = dict(release=RELEASE, tree=label, certificate_sha256=sha256(cert).hexdigest(),
                   verified=len(names), modified_payload_rejected=names[0])
    text = json.dumps(summary, sort_keys=True, indent=2)
    report.with_suffix(".json").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
