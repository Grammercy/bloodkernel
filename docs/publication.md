# Mechanical translation snapshot

This release covers the Arch Linux x86-64 package `7.3.11.arch1-2`.
The [object list](../evidence/arch.objects) defines the scope. The
[translation report](../evidence/translation.json) records the original
capture and translation run. Experimental configurations for other
architectures and the later source-level rewrite are separate work.

## File layout

The [kernel directory](../kernel) contains 25,863 generated Blood programs.
Kbuild reaches them through the relative link `build/port/src`. Each
program has a [JSON record](../build/port/results) with the same relative
name. The `origin` field gives the original input and `source_hash` is the
SHA-256 digest of the published file.

The four ABI archives contain 25,737 compressed descriptions for C and
Rust inputs. The 126 assembly programs use the emitter instead. The
support archive holds Kbuild, host and layout generators, headers and
linker scripts. The [release manifest](../profiles/release.sha256)
lists the SHA-256 digests of all five archives. Each archive is
independently extractable. Use [the installer](../tools/fetch-release)
to put the files in their expected locations.

## Changes for distribution

The publication copy replaces machine-specific project and toolchain
prefixes with `/usr/src/bloodkernel/v7.3.11.arch1-2` and
`/var/cache/kernels`. These are fixed-width substitutions in debug
information, assembly source locations and Rust diagnostic strings.
They preserve string lengths and offsets. The build does not need
directories at either location.

The substitutions affect 123 assembly programs, four Rust programs
and the ABI descriptions. Their records retain `original_source_hash`
or `original_abi_hash` alongside the new digests. Capture hashes,
canonical LLVM hashes and original object hashes describe the original
run. Paths, module metadata and locally generated certificates can
change the bytes of a rebuilt kernel.

This snapshot packages the compiler, build scripts, original native math
alternatives and tests from the mechanical project. It restores the
shared Kbuild and guest-test scripts for that project and adds release
download and source-only verification commands. The [experiment log](../decisions.tsv)
ends with the mechanical work. Some of its references describe temporary
builds and measurements that are outside this release.

## Verification

Run `make check-source` to check the file inventory and hashes from a
Git checkout. After `make fetch`, run `make check` to verify ABI digests
and audit the support tree. `make check-stock` runs Blood again on every
package. `tools/sources.py` inspects the source and ABI structure and
writes a function index under `build/reports`.

When compiling selected assembly objects directly, use `JOBS=1`.
Kbuild can schedule the same x86 object through two directories and
race while producing the dependency file. The following commands
exercise examples from all three input languages after setup.

```sh
make all arch-tools
BK_NATIVE=0 tools/isolated olddefconfig
BK_NATIVE=0 JOBS=1 tools/isolated init/main.o lib/math/int_sqrt.o \
  rust/kernel.o arch/x86/lib/putuser.o kernel/sched/core.o drivers/net/dummy.o
```
