# Port Linux 7.3.11.arch1-2 to Blood

The release is the Arch x86-64 kernel, including modules. A full source
translation also covers code this configuration leaves out. Track those
two scopes separately. A successful boot alone cannot establish either.

## Acceptance checks

1. Verify the source tarball, Arch patch and config against the release recipe.
   Check the kernel release and record the actual config differences.
2. Inventory target inputs. Track each object, its source, format, and whether
   the output depends on original executable code. Keep host build tools
   separate. Count any unsupported constructs and untranslated files.
3. Test the stock build and translated build under the same guest workload.
   Inspect machine code and symbols. Edit a Blood function and check the
   change reaches the target, then restore it.
4. Require the translated sources to rebuild independently of original
   function bodies. Check that unsupported input fails visibly.
5. Verify the kernel image and modules. Report what still needs the original
   C, Rust, assembly, or another compiler, and what ran under stock Blood.

## Design experiments

Compare ordinary Blood exports to a freestanding backend. Judge by editable
Blood semantics, target ABI and metadata fidelity, complete object coverage,
independent rebuilds, and feasibility on this machine. Retain evidence for
each decision. Do not install the experimental kernel on the host.
