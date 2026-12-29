BIN ?= build
CXX := clang++-21
LLVM_CONFIG := llvm-config-21
BLOOD ?= $(HOME)/.blood/bin/blood
JOBS ?= 8
TRANSLATORS ?= 3
STAGING := build/blood/staging/usr/lib/modules/7.3.11-arch1-2
export JOBS BLOOD
CXXFLAGS = $(shell $(LLVM_CONFIG) --cxxflags) -std=c++20 -O2 -Wall -Wextra -Wno-unused-parameter
LDLIBS = $(shell $(LLVM_CONFIG) --ldflags --libs core irreader --system-libs)
.PHONY: all prepare reference stock
all: $(BIN)/lift $(BIN)/lower $(BIN)/verify
$(BIN)/lift: compiler/lift/main.cpp $(wildcard compiler/lift/*.h)
	mkdir -p $(BIN)
	$(CXX) $(CXXFLAGS) $< -o $@ $(LDLIBS)
prepare:
	tools/prepare
reference: prepare arch-tools
	tools/arch-toolchain --enable
	tools/reference
	tools/kbuild olddefconfig
	tools/kbuild bzImage modules
	tools/inventory.py --stage captured --out build/capture-audit
stock:
	cd native && $(BLOOD) test && $(BLOOD) check && $(BLOOD) lint
	tools/stock.py
$(BIN)/lower: $(wildcard compiler/lower/*.blood)
	mkdir -p $(BIN)
	cd compiler/lower && $(BLOOD) build kb.main -o $(abspath $@)
$(BIN)/verify: compiler/verify.cpp
	mkdir -p $(BIN)
	$(CXX) $(CXXFLAGS) $< -o $@ $(LDLIBS)

$(BIN)/scalar-oracle: tests/scalar_oracle.cpp compiler/lift/types.h
	mkdir -p $(BIN)
	$(CXX) $(CXXFLAGS) $< -o $@ $(LDLIBS) -lzstd

.PHONY: arch-compiler arch-tools
arch-tools:
	tools/arch-toolchain
arch-compiler: $(BIN)/llvm23/lift $(BIN)/llvm23/verify
$(BIN)/llvm23/lift: compiler/lift/main.cpp $(wildcard compiler/lift/*.h) tools/compile-arch | arch-tools
	tools/compile-arch $< $@
$(BIN)/llvm23/verify: compiler/verify.cpp tools/compile-arch | arch-tools
	tools/compile-arch $< $@
$(BIN)/llvm23/scalar-oracle: tests/scalar_oracle.cpp compiler/lift/types.h tools/compile-arch | arch-tools
	tools/compile-arch $< $@ -lzstd

.PHONY: translate support kernel check check-stock audit compare test boot stage packaged-boot system-test
.PHONY: source binary extra checksums installed-audit selftests test-extra
translate: all arch-compiler
	tools/translate.py -j$(TRANSLATORS)
	tools/assembly.py -j$(TRANSLATORS)
	tools/inventory.py --stage translated --out build/translation-audit
support:
	tools/support.py
kernel: $(BIN)/lower arch-tools
	test -s build/arch-rust
	tools/isolated olddefconfig
	tools/isolated bzImage modules
ifeq ($(BK_STOCK_LIB),1)
kernel: $(BIN)/stock-bindings
endif
.PHONY: fetch check-source
fetch:
	tools/fetch-release
check-source:
	tools/check.py --source-only -j$(TRANSLATORS)
check:
	tools/check.py -j$(TRANSLATORS)
	tools/support.py --audit
check-stock:
	tools/check.py --stock -j$(TRANSLATORS)
audit:
	tools/inventory.py
	tools/linkage.py
	tools/sources.py
	tools/interfaces.py
	tools/modules.py
	tools/loadable.py --expect lib/math/cordic.ko
compare:
	tools/differences.py -j$(TRANSLATORS)
test: $(BIN)/scalar-oracle $(BIN)/llvm23/scalar-oracle $(BIN)/stock-bindings
	tests/native.py build/blood/lib/math/int_pow.o build/blood/lib/math/int_sqrt.o
	tests/cordic.py build/arch/lib/math/cordic.o build/blood/lib/math/cordic.o
	tests/scalars.py
	tests/stock_memory.py --count 4096
	tests/string_object.py
	tests/math_objects.py
	tests/stock_build.py
	tests/module_comparison.py
	tests/edits.py
	tests/grouped_assembly.py
	tests/btf_wrapper.py
	tests/boot_layout.py
	tests/vdso.py
	tests/rebuild.py
	tests/kallsyms.py
test-extra:
	tests/assembly_dialects.py
	tests/cross_targets.py
	tests/linked_replay.py
boot:
	tools/boot blood --extended --kaslr --cpus 4
stage:
	tools/package.py stage
installed-audit:
	tools/modules.py --installed $(STAGING)/kernel
	tools/loadable.py --installed $(STAGING)/kernel
packaged-boot:
	tools/boot packaged --image $(STAGING)/vmlinuz --modules $(STAGING)/kernel --extended --kaslr --cpus 4 --extra module.sig_enforce=1
system-test:
	tools/arch-bootstrap
	tools/system blood
selftests: prepare
	tools/selftests
	tools/system blood --selftests
source binary extra checksums:
	tools/package.py $@

$(BIN)/stock-bindings: compiler/stock_bindings.cpp compiler/lift/services.h compiler/lift/types.h
	mkdir -p $(BIN)
	$(CXX) $(CXXFLAGS) $< -o $@ $(LDLIBS)
