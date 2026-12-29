# Build and test the x86-64 kernel

Choose the starting point that matches your files.

| Starting point | First step |
| --- | --- |
| Git checkout or GitHub source archive | [Fetch the release files](#fetch-the-release-files) |
| Source archive created with `make source` | [Build the kernel](#build-the-kernel) |
| Generator checkout without the generated files | [Translate from the Arch recipe](#translate-from-the-arch-recipe) |
| Extracted binary archive with `usr/lib/modules` | [Boot an existing image](#boot-an-existing-image) |

Run the commands from the project root, using a path without whitespace.
The project keeps build products under `build` and downloads under
`${XDG_CACHE_HOME:-$HOME/.cache}/bloodkernel`. Set `KERNEL_CACHE` to an
absolute directory to move the downloads. Use the same location for all
steps. No build or guest test needs root.

## Host tools

The development host runs x86-64 Ubuntu 26.04 with Python 3.14,
Clang and LLVM 21.1.8 and Blood 0.0.22. The Python tools use
`compression.zstd`. The compiler defaults to `$HOME/.blood/bin/blood`.
Set `BLOOD` to the absolute path to a different installation of that
version. The tested binary has SHA-256
`00ef5d447d5caaf6ee633e00cf645aeb4904c7fd9f0e381145721d99067bfc88`.

The Ubuntu packages used for translation, builds, checks and VM tests
include the following.

```sh
sudo apt-get install build-essential python3 python3-pyelftools \
  clang-21 llvm-21 llvm-21-dev lld-21 libclang-21-dev libzstd-dev \
  archlinux-keyring gnupg libarchive-tools curl patch xz-utils zstd \
  bubblewrap rsync flex bison bc gettext libelf-dev libssl-dev openssl \
  dwarves kmod bpftool cpio qemu-system-x86 fakeroot util-linux-extra \
  e2fsprogs btrfs-progs xfsprogs dosfstools exfatprogs squashfs-tools
```

The [Arch toolchain installer](../tools/arch-toolchain) uses a separate
directory under the download cache. It verifies the pinned package
hashes and signing fingerprints in [arch-tools.tsv](../profiles/arch-tools.tsv)
before extraction. It runs the Arch binaries with their own dynamic
loader. It makes no change to the host's Rust compiler, system linker or
package database. The first invocation needs network access or a
populated cache.

The kernel build needs working user namespaces for Bubblewrap. The
default guest uses KVM. The [software emulation option](#boot-an-existing-image)
works without KVM. Allow space for debug objects, the source tree and
dynamic linking. The reference and translated builds occupy separate
directories. Limit concurrent compiler jobs with `JOBS` and translation
workers with `TRANSLATORS`. Keep large temporary files on a filesystem
with enough space. The default translation scratch path is `/dev/shm`.

## Fetch the release files

A Git clone includes the generated source and verification records.
Run `make check-source` for a local integrity check. For a build,
run `make fetch` once from the project root. It downloads four ABI
archives and the Kbuild support archive from
[the release](https://github.com/Grammercy/bloodkernel/releases/tag/v7.3.11.arch1-2).
It checks each SHA-256 digest against
[the pinned manifest](../profiles/release.sha256) before extraction.
Allow roughly 6.5 GB of free space for installation in addition to the
checkout. The kernel build itself needs space for objects and debug data.

For offline setup, place all five release archives in one directory
and run `tools/fetch-release --from-dir /path/to/archives`. The installer
keeps existing `build/support` and `build/port/abi` directories.
Run `make check` afterwards to verify the result. A source archive
created with `make source` already includes these directories.

## Build the kernel

```sh
make check
make kernel BK_NATIVE=0 JOBS=8
make boot
```

`make check` checks the release object inventory, recorded source and
ABI digests, and the support tree. To rerun the stock type checker on
every generated package, use `make check-stock TRANSLATORS=3`. A few
generated files are much larger than ordinary kernel sources. In
particular, the table of kernel exports needs several GiB for type
checking.

`make kernel` builds the Blood compiler in `compiler/lower`, verifies
the private Arch tools, then runs Kbuild in a mount namespace with
network access disabled. The build consumes the generated Blood files
and the reduced Kbuild tree in the support archive. It cannot
read `build/linux`, `build/arch` or `build/arch-units` from the project.
The output paths are `build/blood/arch/x86/boot/bzImage`,
`build/blood/vmlinux` and the module subdirectories of `build/blood`.
The compiler writes a receipt for each target in `build/blood-units`.

The compiler checks an edited unit before building it. The backend
accepts changes within the slot and type layout of that unit.
See [the design](design.md#what-the-translation-preserves) before
editing. For the three handwritten replacements, edit the corresponding
file in [native/lib/math](../native/lib/math). The command above uses
`BK_NATIVE=0` for the generated equivalents. Omitting the flag selects
the three original native replacements.

To compile all the remaining configured `lib/math` functions, the
string library and `time64_to_tm` with the stock compiler, run
`make kernel BK_STOCK_LIB=1`. Return to the default with
`make kernel BK_STOCK_LIB=0`. This option requires the native mode,
which is on by default. [The list of objects](../tools/stock_calls.py)
also gives the expected function count for each. The [compiler
comparison](../tests/stock_build.py) exercises both settings in a
separate build directory when the reference tree is available.

## Translate from the Arch recipe

Use a separate, fresh checkout for this path. Translation writes new
programs and records into the checkout. Run these commands in sequence.

```sh
make reference JOBS=8
make translate TRANSLATORS=3
make support
make check
make kernel JOBS=8
```

The first command downloads the release recipe, kernel tarball,
Arch patch and configuration. It also checks the signed Arch Linux
kernel and header packages. The [preparation script](../tools/prepare)
checks SHA-256 and the BLAKE2 records in the recipe, and applies the
patch with zero fuzz. Use a clean `build/linux` directory. Existing
source trees are reused.

The reference build writes Kbuild output to `build/arch`. Its compiler
driver records commands, pre-processing results or optimized bitcode,
and the object digest before Kbuild's own post-processing. Translation
checks each generated unit with Blood and verifies the result against
the capture. The source link `build/port/src` points to the
top-level `kernel` directory. The two adjacent directories hold ABI
descriptions and verification records. Run `make support` after translating to
refresh Kbuild's lists of assembly and Rust inputs.

The reference uses Clang 21 and the release Rust toolchain. The
[configuration delta](../evidence/config.diff) compares it with Arch's
GCC build. Kbuild warns about the version difference between Clang
and the libclang used by bindgen. The interface and module comparisons
below check the consequences of the toolchain choices.

## Run the comparisons

The following checks require the original build, its captures and the
signed packages in addition to the translated tree.

```sh
make audit
make compare TRANSLATORS=4
make test
tools/boot reference --extended --kaslr --cpus 4 --extra module.sig_enforce=1
tools/boot arch --extended --kaslr --cpus 4
tools/boot blood --extended --kaslr --cpus 4
tests/kernel_edit.py
```

The audit enumerates inputs, follows actual links, examines function
definitions and compares exports, BTF and module metadata. The comparison
step recompiles objects whose bytes differ and records the scope of
each difference. The execution tests include stock Blood arithmetic
and memory operations, linkage and assembly edits, and regeneration of
the vDSOs, boot payload and symbol table.

The final command runs three guest boots. A temporary source overlay
changes the uptime reported by the kernel and the number of interfaces
created by the dummy module. The test checks both effects and then
rebuilds the original objects. Run it on an unedited build with no other
process writing to `build/blood`.

## Stage a signed module tree

```sh
make stage
make packaged-boot
make system-test
make binary
```

Staging strips, signs, compresses and indexes the modules under
`build/blood/staging/usr/lib/modules/7.3.11-arch1-2`. Module signing
uses a new local key. Keep the private key in the object directory.
The binary archive includes the public certificate and excludes private
keys. The signature test checks each module against the certificate in
the kernel and rejects a changed payload. The system test downloads
a signed Arch bootstrap, makes a temporary ext4 image and starts
systemd in a VM. Use `make installed-audit` to compare the staged
modules with both reference builds when those are available.

Use `make source` to package the generated sources and their build
support. Use `make checksums` after packaging. The archives in `dist`
have a top-level directory named after the archive, without the
`.tar.zst` suffix.

## Boot an existing image

The test harness lives in the source archive and the generator checkout.
Set `pkg` to the extracted binary archive directory. Each invocation
creates a new initramfs and disposable disk images. The guest has no
external network interface and no host filesystem mounts.

```sh
modules="$pkg/usr/lib/modules/7.3.11-arch1-2"
tools/boot packaged --image "$modules/vmlinuz" --modules "$modules/kernel" \
  --extended --kaslr --cpus 4 --extra module.sig_enforce=1
```

For software emulation, add `--tcg` and change `--cpus 4` to
`--cpus 1`. Inspect `build/guest/packaged.log` for the serial console.
The command checks the guest results and inspects the writable
filesystems after shutdown.
