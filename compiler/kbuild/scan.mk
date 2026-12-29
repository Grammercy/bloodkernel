# SPDX-License-Identifier: GPL-2.0-only
include $(srctree)/scripts/Makefile.build

subtrees := $(addprefix bk-sub/,$(subdir-ym))
overlaps := $(foreach dir,$(subdir-ym),$(filter $(dir)/%,$(subdir-ym)))
.PHONY: bk-scan $(subtrees)
bk-scan: $(subtrees)
	@$(file >$(BK_LIST)/$(subst /,:,dir-$(obj)),$(sort $(filter %.o,$(real-obj-y) $(real-obj-m) $(lib-y) $(always-y)))):
	@$(if $(strip $(overlaps)),$(file >$(BK_LIST)/$(subst /,:,overlap-$(obj)),$(sort $(overlaps)))):

$(subtrees):
	$(Q)$(MAKE) -f $(BK_SCAN) obj=$(@:bk-sub/%=%) need-builtin=1 need-modorder=1 bk-scan
