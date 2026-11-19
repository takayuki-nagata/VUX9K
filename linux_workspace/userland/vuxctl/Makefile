# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

# Built by buildroot's package vux9k-vuxctl (linux_workspace/buildroot/package/), which passes
# its toolchain's CC, CFLAGS and LDFLAGS (FLAT: elf2flt's flags are in them)
# The clock's shared code (vuxclock.h): the package passes its place in the source tree
COMMON_DIR ?= ../common

vuxctl: vuxctl.c $(COMMON_DIR)/vuxclock.h
	$(CC) $(CFLAGS) -Wall -Wextra -I$(COMMON_DIR) -o $@ $< $(LDFLAGS)

clean:
	rm -f vuxctl vuxctl.gdb

.PHONY: clean
