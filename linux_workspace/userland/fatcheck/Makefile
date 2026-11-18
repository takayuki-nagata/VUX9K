# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

# Built by buildroot's package vux9k-fatcheck, which passes its toolchain's CC, CFLAGS and
# LDFLAGS (FLAT: -fPIC and elf2flt's flags). The Rust part (src/) is a no_std staticlib for the
# bare RV32IM target, built PIC as that C is (.cargo/config.toml), and linked with main.c by
# gcc; its host tests are make test-fatcheck-host at the repository's top.
# CRATE_DIR: where cargo builds the crate. It depends on firmware/fw_common by a relative
# path, which buildroot's copy of this directory (its rsync into build/buildroot/build/) can't
# follow: the package passes this directory's own path, and cargo's output still goes here
# (CARGO_TARGET_DIR). Its .cargo/config.toml and rust-toolchain.toml are found from there too
RUST_TARGET = riscv32im-unknown-none-elf
CRATE_DIR ?= .
CARGO_TARGET_DIR = $(CURDIR)/target
LIB = $(CARGO_TARGET_DIR)/$(RUST_TARGET)/release/libfatcheck.a

fatcheck: main.c FORCE
	cd $(CRATE_DIR) && cargo build --locked --release --target $(RUST_TARGET) --target-dir $(CARGO_TARGET_DIR)
	$(CC) $(CFLAGS) -Wall -Wextra -o $@ main.c $(LIB) $(LDFLAGS)

clean:
	rm -rf fatcheck fatcheck.gdb target

FORCE:
.PHONY: clean FORCE
