# SPDX-License-Identifier: GPL-2.0-only
obj-$(CONFIG_RUST) += core.o compiler_builtins.o ffi.o zerocopy.o helpers/helpers.o
obj-$(CONFIG_RUST) += bindings.o pin_init.o kernel.o uapi.o
ifdef CONFIG_RUST_BUILD_ASSERT_ALLOW
obj-$(CONFIG_RUST) += build_error.o
else
always-$(CONFIG_RUST) += build_error.o
endif
obj-$(CONFIG_RUST) += exports.o

redirect-intrinsics = \
	__addsf3 __eqsf2 __extendsfdf2 __gesf2 __lesf2 __ltsf2 __mulsf3 __nesf2 __truncdfsf2 __unordsf2 \
	__adddf3 __eqdf2 __ledf2 __ltdf2 __muldf3 __unorddf2 \
	__muloti4 __multi3 __udivmodti4 __udivti3 __umodti3
$(obj)/core.o: private blood-objcopy = $(foreach sym,$(redirect-intrinsics),--redefine-sym $(sym)=__rust$(sym))
$(obj)/compiler_builtins.o: private blood-objcopy = -w -W '__*'
CFLAGS_REMOVE_helpers/helpers.o = -Wmissing-prototypes -Wmissing-declarations
