<img src="assets/icon.svg" width="64" height="64" alt="">

# Linux 7.3.11.arch1-2 in Blood

This is a mechanical translation of the Arch Linux x86-64 kernel and
its loadable modules into [Blood](https://github.com/anomalyco/blood).
The [source tree](kernel) contains one Blood program per target object
in the [build inventory](evidence/arch.objects).

Start with [integer square root](kernel/lib/math/int_sqrt.blood),
[early initialization](kernel/init/main.blood), or the
[scheduler](kernel/kernel/sched/core.blood). The [design notes](docs/design.md)
explain the generated control flow and how the backend uses LLVM.

The [symbol index](evidence/symbols.tsv) maps 350,178 function
definitions to Blood files and line numbers. To find a function by its
Linux symbol, run this command from the root of the checkout.

```sh
awk -F '\t' '$1 == "schedule" {print "kernel/" $2 ":" $3}' evidence/symbols.tsv
```

## What the translation covers

The reference build produced **25,863 target objects** from 25,726 C,
11 Rust and 126 assembly inputs. It covers all **6,575 module paths**
in the [Arch module list](evidence/arch.modules). These counts describe
one kernel configuration. Code excluded by that configuration, other
architectures and host build tools fall outside that count.

The translator reads optimized compiler output and preprocessed
assembly. Its Blood programs use explicit branches, typed machine
operations and assembly emitters. The stock Blood compiler checks each
program. The [freestanding backend](compiler/lower) uses per-object
ABI data to produce kernel code. The [configuration diff](evidence/config.diff)
records differences between the Clang reference and Arch's GCC build.

## Check the source

With Python 3.14 and GNU Make, run `make check-source` from this checkout.
It checks the source digests against the records in [build/port/results](build/port/results).
No release download is needed to read the code or run this check.

## Build the mechanical version

Install the [host tools](docs/build.md#host-tools), including Blood 0.0.22.
Then run the following commands as an ordinary user.

```sh
make fetch
make check
make kernel BK_NATIVE=0 JOBS=8
make boot
```

`make fetch` verifies and installs about 4.8 GB of
[release files](https://github.com/Grammercy/bloodkernel/releases/tag/v7.3.11.arch1-2).
`BK_NATIVE=0` selects generated implementations for all three math
routines that also have [handwritten alternatives](native/lib/math).
The [build guide](docs/build.md) covers offline setup, a fresh translation
from the Arch recipe and guest tests.

The output is `build/blood/arch/x86/boot/bzImage`. Use QEMU for testing.
This experimental kernel shares the release string `7.3.11-arch1-2`
with Arch's package. Installing it on a host could overwrite that
kernel's modules.

See the [translation summary](evidence/translation.json),
[source audit](evidence/sources.json), [publication notes](docs/publication.md)
and [kernel license](COPYING).
Individual inputs retain their own notices.
