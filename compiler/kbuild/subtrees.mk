# SPDX-License-Identifier: GPL-2.0-only
include $(BK_TARGETS)
.PHONY: all $(subtrees)
all: $(subtrees)
$(subtrees):
	$(Q)$(MAKE) -f $(srctree)/scripts/Makefile.build obj=$@ need-builtin=1 need-modorder=1 $(goals-$@)
