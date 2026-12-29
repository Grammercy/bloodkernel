# How Linux reaches a Blood program

Arch builds a particular kernel from a much larger source distribution.
A translation of that build has to cover early x86 boot, the built-in
kernel, Rust crates, and loadable modules. A separate source inventory
tracks files outside that configuration. A file can also supply inline
code to several translation units.

The build uses one Blood package per target object. Kbuild determines
the configuration, the compiler options, and the order of linkage.
Each package has a source file, a compressed ABI description, and a
record of the inputs that passed verification. The ABI describes the
interface to the machine, other objects, and the LLVM backend.

## Why the compiler has a freestanding backend

Two designs guided the prototypes. The first used conventional Blood
functions and a handwritten boundary for each kernel interface. The
second translated optimized compiler output using an external service
for operations that Blood cannot express directly.

The stock compiler's hosted exports can refer to C runtime functions
and thread-local storage. The early kernel has neither facility. The
[Blood target documentation](https://github.com/anomalyco/blood/blob/dev/docs/targets.md)
describes the stock targets. The experiments used version 0.0.22.

This project uses both paths. The stock compiler builds three handwritten
integer functions, the assembly emitters, and the kernel symbol-table
generator. A compiler written in Blood translates the generated subset
to freestanding LLVM IR. It treats the service declarations as machine
operations. No hosted Blood runtime runs in kernel space.

## From the release to a source tree

The [Arch recipe](https://gitlab.archlinux.org/archlinux/packaging/packages/linux/-/tree/7.3.11.arch1-2)
specifies the upstream source, the [Arch patch](https://github.com/archlinux/linux/releases/tag/v7.3.11-arch1),
and the x86-64 configuration. The signed binary and header packages
supply the module list, the actual configuration, the exported symbols,
and the reference kernel. The package build records identify the recipe
by its SHA-256 hash.

The local reference build uses Clang 21 for C. Arch used GCC 16. Clang
can write the optimized bitcode that the translator reads. The change
affects compiler options and some conditional code.
[The configuration diff](../evidence/config.diff) lists the differences.
GNU objcopy preserves the x32 ABI. Kbuild requests the DA903x regulator
module explicitly because Kconfig excludes it for Clang.

Arch's Rust compiler matters to the kernel interface. The initial build
with the host's Rust 1.93.1 changed every mangled Rust export. The
translation uses Arch's Rust 1.101.0 with LLVM 23 and bindgen 0.73.2.
The LLVM 23 reader handles Rust bitcode. Both readers emit the same
Blood subset. The loader in [arch-bin](../tools/arch-bin/exec-tool)
keeps the Arch libraries, including those for pahole and objcopy, in a
separate directory. The [toolchain manifest](../profiles/arch-tools.tsv)
pins each package's digest and signing fingerprint.

The compiler driver records each real target invocation. It saves the
optimized bitcode for a C or Rust object and the preprocessed assembly
for an assembly object. These files serve as translation inputs and
test oracles. The isolated rebuild cannot see them.

## What the translation preserves

The translator assigns every definition a Blood function. It emits
arithmetic, casts, comparisons, branches, and return expressions. A loop
dispatches on the current basic block. At a join, the program selects
incoming values using the predecessor block. It calculates all incoming
values before it updates any of them. This order preserves simultaneous
assignments, including loop-carried swaps.

The numeric prefix of a local identifies a value in the optimized
function. Debug records supply names when they agree. Optimizations can
inline a function, combine variables, or remove them entirely. The
generated program therefore has different boundaries from the original
C or Rust text. The preprocessor has already picked configuration
branches and expanded macros.

The external service `Kernel` supplies typed operations for memory,
indirect calls, symbol addresses, atomics, inline assembly, and types
that require target-specific support. Each service binding describes
one operation or constant. Operand values come from the Blood code.
The ABI retains pointer types, structure layouts, alignment, calling
conventions, processor constraints, and LLVM flags. A Blood `u64` can
represent an opaque target value. The backend resolves that value with
the exact type from the ABI.

The source also contains static data, symbol references, and assembly
literals. Byte arrays use strings or hex data. Floating-point
initializers preserve the bits in an integer. `Fill.zero`,
`Fill.undefined`, and `Fill.poison` distinguish aggregate initialization
states. Standalone assembly uses Blood programs that emit labels,
instructions, operands, and directives for the integrated assembler.

The ABI includes LLVM declarations, machine-operation templates, debug
records, and instruction annotations. Its function entries contain slot
types and metadata. The [source audit](../tools/sources.py) rejects
instruction bodies in those entries. This representation ties the
available edits to the operand types and instruction slots. A general
Blood program can use language features outside this subset.

## What changes on relink

Several inputs depend on the new kernel's layout. Reusing them from the
reference image could hide an old executable inside a new one.

- The vDSO image programs take bytes, exception tables, and symbol
  offsets from the newly linked shared libraries.
- The Blood implementation of kallsyms reads the symbol list for each
  link pass and emits a fresh compressed table.
- The boot header and decompressor take offsets and lengths from the
  new link. The compressed payload comes from the new kernel.
- The module metadata program takes its source version from modpost.
  It checks the other metadata against the expected layout. The
  version scanner reads the text record with the ABI digest and skips
  the compressed binary.
- The certificate assembly reads the public certificate for this build.
  Kbuild generates a private signing key in the local object directory.

The support tree retains Kbuild, host programs, headers, and linker
scripts. Small C programs generate layout headers. Host tools also
create module metadata. The target compiler driver rejects unexpected
source languages for target objects. The linker records its inputs
so that a reviewer can follow the object paths through composite links.
The [support audit](../tools/support.py) checks for overlapping original
source paths, prebuilt ELF files, bitcode, archives and symlinks that
escape the directory. A bubblewrap mount namespace hides the captures,
the original kernel tree and previous build products. Only the new
object directory and build receipts persist across invocations.

## What the tests establish

The translator checks each generated package with the stock Blood
compiler. The freestanding backend then reconstructs the LLVM module.
The verifier parses both modules with LLVM and compares their canonical
forms. It ignores the display order of predecessor comments. Object
hashes provide a separate byte comparison before Kbuild post-processing.
The integrated assembler must reproduce the original object during
translation.

The stock compiler tests run eligible arithmetic functions without the
freestanding backend. They compare outputs with independently extracted
LLVM functions. Eligibility excludes memory access, pointer arguments,
and operations for which the input generator cannot ensure a defined
result. The [scalar test](../tests/scalars.py) records the exact sample
count for each function. A separate [memory test](../tests/stock_memory.py)
builds all the functions in the configured string library with the stock
compiler. A [Blood service](../tests/stock/memory.blood) implements the
memory operations on host buffers. The test compares the return value,
cursor, writes and untouched guard bytes against the original functions.
These calls operate on mapped memory. They do not exercise the kernel's
exception handler for a failed word load.

There is also a second way to build nine of the actual kernel objects.
With `BK_STOCK_LIB=1`, the stock Blood compiler generates the control
flow and arithmetic for 39 definitions. The build uses an entry point
to make the selected functions reachable, then extracts the internal
bodies and discards the entry point and the hosted export wrappers.
The [adapter](../compiler/stock_bindings.cpp) checks each operation
against the unit's ABI, supplies addresses and machine instructions,
and binds the functions to the kernel's calling conventions. It handles
the zero byte that represents a Blood unit return, the division guard
and a two-way inline assembly jump. It rejects unknown runtime calls,
unrecognized jumps and missing function definitions. The
[object tests](../tests/math_objects.py) use copies of the GCD object
to exercise both states of its static key.

Object comparison uses three independent inputs. The first is the
original object before objtool changes it. If the bytes differ, the
[comparison tool](../tools/differences.py) repeats the compiler command,
checks that it reproduced the original hash, and compares the results
with debug information removed. It also compiles the captured bitcode
directly. If that differs, it compiles a disassembly produced by LLVM.
The report separates these cases. Fresh file inputs, symbol tables,
module metadata and the three handwritten replacements are tested
separately.

The VM tests exercise the signed image, the local reference, and the
translated kernel under the same workload. The guest creates Binder
devices, uses three userspace ABIs, loads modules and exercises memory,
filesystems and networking. The host checks each writable filesystem
after shutdown. A second guest starts the Arch userspace and exercises
systemd, kmod, namespaces and cgroups. These runs establish behavior on
the virtual hardware and leave physical hardware drivers untested.

## How to count a source file

One path can supply the roots of several objects. A header can contribute
code to many objects. The [tree inventory](../tools/tree_coverage.py)
records the direct input and files named by Kbuild's dependency records.
It keeps the release and supplemental profiles separate. The first
profile to read a file determines its category, and the full list of
readers remains in the table. A file listed as included can contain
conditional branches that no selected build reaches. Counts of input
paths therefore measure file coverage only.
The tests cover the devices and behavior they exercise.
