# Copyright (c) 2026 Takayuki Nagata
# SPDX-License-Identifier: MIT

# ===== Toolchain Variables & Setup =====

VERYL = veryl
RUFF = ruff
MYPY = mypy
YOSYS = yosys
GOWIN_PACK = gowin_pack
NEXTPNR ?= nextpnr-himbaechel
OPENFPGALOADER ?= openFPGALoader
CST_FILE ?= tangnano9k.cst
CARGO = cargo
PYTHON = python3
# cocotb testbenches run through pytest + cocotb_tools.runner (sim/runners/).
# Short tests are dominated by compile time -> Icarus; long SoC/GLS runs by simulation
# speed -> Verilator (~25-140x faster there). Override with SIM_UNIT= / SIM_SOC=.
SIM_UNIT ?= icarus
SIM_SOC ?= verilator
SIM_TESTS = sim/runners/test_sim.py
PYTEST_SIM = $(PYTHON) -m pytest -s -q
UV = uv

VENV_PATH ?= .venv
ZEPHYR_BASE ?= $(HOME)/zephyrproject/zephyr
ZEPHYR_SDK_INSTALL_DIR ?= $(HOME)/.local/zephyr-sdk-0.16.8
OSS_CAD_SUITE_BIN ?= $(HOME)/.local/oss-cad-suite/bin
CARGO_BIN ?= $(HOME)/.cargo/bin

export PATH := $(CURDIR)/$(VENV_PATH)/bin:$(OSS_CAD_SUITE_BIN):$(CARGO_BIN):$(ZEPHYR_SDK_INSTALL_DIR)/riscv64-zephyr-elf/bin:$(PATH)

# Unified build output tree: every generated/build artifact lives under $(BUILD_DIR),
# keeping source directories (soc/cpu/, soc/, soc/uart/, firmware/, ...) generated-file-free.
BUILD_DIR := build
VERYL_OUT_DIR := $(BUILD_DIR)/veryl
FIRMWARE_BUILD_DIR := $(BUILD_DIR)/firmware
HACK_BUILD_DIR := $(BUILD_DIR)/hack
ZEPHYR_BUILD_DIR ?= $(BUILD_DIR)/zephyr
SYNTH_DIR := $(BUILD_DIR)/synth

.PHONY: all hello apps micropython-src linux-src linux-rootfs linux linux-dist linux-sweep test-linux-emu test-sysmon-host test-fatcheck-host test-vuxlink-host prev-release build-micropython sim-stage2 sim-zephyr-demo-gls sim-hw-suite-emu lint-rtl check-rtl-syntax coverage-fcov mutation act4-elfs test-act4 test-act4-gls test-act4-emu test-isa-waits emu emu-py emu-test emu-bench test-isa-emu test-emu test-fw-host test-fat firmware-size coverage-fw coverage-rust coverage-rust-tool sim-lockstep sim-lockstep-slow veryl check check-paths fmt test test-ci test-hw test-hw-dist test-hw-irq-echo test-hw-irq-echo-dist test-hw-linux test-hw-linux-dist test-hw-upgrade dist check-dist test-hardware build synth-top pnr bitstream build-hw prog-sram prog-flash clean venv setup firmware hwtest hw-smoke sim-unit sim-psram-contract sim-psram-icarus sim-unit-random sim-boot sim-soc sim test-isa test-isa-gls zephyr-bc-lib build-zephyr build-zephyr-demo build-zephyr-irq-echo sim-zephyr-repl sim-zephyr-demo-rtl sim-zephyr-irq-echo-rtl sim-zephyr submodule-sync install-hack-tools install-has install-msp430-gcc python-deps build-hack sim-hack-emu sim-hack-pytest sim-hack-rtl sim-hack sim-hw-flow sim-gls-hw-flow sim-soc-fast sim-soc-fast-icarus sim-soc-gls-fast sim-gls-unit sim-gls sim-soc-mmio sim-sd-quirks sim-hw-flow-icarus test-slow test-sim sta coverage eqy timing FORCE

all: test-ci

venv: $(VENV_PATH)/bin/activate

$(VENV_PATH)/bin/activate:
	@if [ ! -d "$(VENV_PATH)" ]; then \
		echo "Creating virtual environment using uv..."; \
		$(UV) venv $(VENV_PATH) --python 3.13; \
	fi

# The Python packages, every one checked against the sha256 in the lock (CI installs the same;
# docs/agents/dist-release.md, "Pinning external inputs")
python-deps: venv
	$(UV) pip install --python $(VENV_PATH)/bin/python --require-hashes -r scripts/requirements-ci.txt

setup: python-deps
	@if [ -d ".git" ]; then \
		echo "Configuring Git core.hooksPath to .githooks..."; \
		git config core.hooksPath .githooks; \
	fi

check-paths:
	$(PYTHON) scripts/check_no_absolute_paths.py

check: check-paths
	$(PYTHON) scripts/check_pins.py
	$(PYTHON) scripts/check_agent_docs.py
	$(VERYL) fmt --check
	$(VERYL) check
	$(RUFF) format --check
	$(RUFF) check
	$(MYPY)
	cd firmware && $(CARGO) fmt --check
	cd linux_workspace/userland/sysmon && $(CARGO) fmt --check
	cd linux_workspace/userland/fatcheck && $(CARGO) fmt --check
	cd linux_workspace/userland/vuxlink && $(CARGO) fmt --check

fmt:
	$(VERYL) fmt
	$(RUFF) format

# ===== Veryl Build =====

VERYL_SRCS = $(wildcard soc/*.veryl) $(wildcard soc/cpu/*.veryl) $(wildcard soc/uart/*.veryl) $(wildcard sim/*.veryl) \
	$(wildcard vendor/psram_controller/rtl/*.veryl) Veryl.toml

$(VERYL_OUT_DIR)/.stamp: $(VERYL_SRCS)
	@mkdir -p $(VERYL_OUT_DIR)
	$(VERYL) build --out-dir $(VERYL_OUT_DIR)
	@touch $(VERYL_OUT_DIR)/.stamp

veryl: $(VERYL_OUT_DIR)/.stamp

# Generated RTL (read order: packages first). SOC_RTL_SRCS, further down, adds the rest of the SoC.
CPU_RTL_SRCS = $(addprefix $(VERYL_OUT_DIR)/soc/cpu/,rv32i_pkg.sv hack_translator.sv \
	rv32i_alu.sv rv32i_decode.sv rv32i_regfile.sv rv32i_csrs.sv rv32i_lsu.sv rv32i_trap_unit.sv next_pc_unit.sv \
	rv32m_muldiv.sv rv32a_unit.sv unified_cpu.sv)

# verilator -Wall on the generated .sv: the SoC as synthesized (board_top, with the PLL's
# cell model) and the Veryl testbenches. Waivers, each with its reason: soc/verilator_lint.vlt
LINT_VLT = soc/verilator_lint.vlt
VERILATOR_LINT = verilator --lint-only -Wall $(LINT_VLT)
GOWIN_CELLS_SV = $(VERYL_OUT_DIR)/sim/gowin_cells_sim.sv

lint-rtl: veryl
	$(VERILATOR_LINT) --top-module board_top $(SOC_RTL_SRCS) $(GOWIN_CELLS_SV)
	$(VERILATOR_LINT) --top-module tb_hex_runner $(CPU_RTL_SRCS) $(VERYL_OUT_DIR)/sim/tb_hex_runner.sv
	$(VERILATOR_LINT) --top-module tb_gowin_bram $(GOWIN_CELLS_SV) $(VERYL_OUT_DIR)/sim/tb_gowin_bram.sv

# The generated SoC RTL read by Yosys and compiled by Icarus, nothing else: catches in seconds
# the Veryl constructs these tools reject though veryl build accepts them (docs/agents/veryl.md,
# "Veryl constructs the toolchain rejects"). soc_rom is left out of the Yosys read: its
# $$readmemh needs firmware.hex.
check-rtl-syntax: veryl
	$(YOSYS) -q -p "read_verilog -sv $(filter-out %/soc_rom.sv,$(SOC_RTL_SRCS))"
	iverilog -g2012 -o /dev/null -s board_top $(SOC_RTL_SRCS) $(GOWIN_CELLS_SV)

# ===== Firmware (Rust: the two-stage boot's first and second stage) =====

# The first stage (firmware/stage1), the boot ROM (soc_rom): build/firmware/firmware.{bin,hex}.
# The second stage (firmware/stage2: file manager and launcher) as the v4 file \VUX9K\STAGE2.BIN
# for the card, linked at fw_common::map::STAGE2_BASE, its header's version STAGE2_VERSION from
# its main.rs: build/firmware/stage2/STAGE2.BIN
STAGE2_DIR = $(FIRMWARE_BUILD_DIR)/stage2
STAGE2_BASE = 0x80700000
STAGE2_VERSION = $(shell sed -n 's/^const STAGE2_VERSION: u32 = \([0-9]*\);.*/\1/p' firmware/stage2/src/main.rs)
FW_LIB_SRCS = $(wildcard firmware/fw_common/src/*.rs firmware/fw_common/src/*/*.rs) firmware/fw_common/Cargo.toml \
	$(wildcard firmware/fw_drivers/src/*.rs) firmware/fw_drivers/Cargo.toml firmware/Cargo.toml
FIRMWARE_SRCS = $(wildcard firmware/stage1/src/*.rs firmware/stage1/bootstrap/*) firmware/stage1/Cargo.toml $(FW_LIB_SRCS)
STAGE2_SRCS = $(wildcard firmware/stage2/src/*.rs firmware/stage2/bootstrap/*) firmware/stage2/Cargo.toml $(FW_LIB_SRCS)

$(FIRMWARE_BUILD_DIR)/firmware.hex: $(FIRMWARE_SRCS)
	@mkdir -p $(FIRMWARE_BUILD_DIR)
	cd firmware/stage1 && $(CARGO) build --release
	$(PYTHON) scripts/elf2bin.py firmware/target/riscv32im-unknown-none-elf/release/stage1 $(FIRMWARE_BUILD_DIR)/firmware.bin
	$(PYTHON) scripts/merge_firmware_hex.py $(FIRMWARE_BUILD_DIR)/firmware.bin $(FIRMWARE_BUILD_DIR)/firmware.hex
	@# soc_rom.veryl's $$readmemh() resolves this bare filename relative to each tool's own
	@# process cwd. yosys/nextpnr run from the repo root, so they need this symlink (not cp, to stay
	@# identical to build/firmware/); cocotb tests get their own per-run symlink from sim/runners/sim_runner.py.
	ln -sf $(CURDIR)/$(FIRMWARE_BUILD_DIR)/firmware.hex ./firmware.hex

# (Built with the coverage profile, the release code plus line tables: with debug info, rustc
# orders the second stage's functions differently, so coverage-fw maps the very ELF that runs)
$(STAGE2_DIR)/STAGE2.BIN: $(STAGE2_SRCS) tools/vux_tool.py
	@mkdir -p $(STAGE2_DIR)
	cd firmware/stage2 && $(CARGO) build --profile coverage
	$(PYTHON) scripts/elf2bin.py --base $(STAGE2_BASE) firmware/target/riscv32im-unknown-none-elf/coverage/stage2 $(STAGE2_DIR)/stage2.bin
	@[ -n "$(STAGE2_VERSION)" ] || { echo "STAGE2_VERSION not found in firmware/stage2/src/main.rs"; exit 1; }
	$(PYTHON) tools/vux_tool.py mkv4 --load-addr $(STAGE2_BASE) --version $(STAGE2_VERSION) --name "VUX9K stage 2" $(STAGE2_DIR)/stage2.bin $@

firmware: $(FIRMWARE_BUILD_DIR)/firmware.hex $(STAGE2_DIR)/STAGE2.BIN

# The demos as v4 files for the card's \VUX9K\APPS\, started by the second stage's `run`
# (fw_common::launch picks the target from the header): build/firmware/apps/
#   HELLO.BIN    firmware/hello, RV32 linked at the PSRAM's start (0x80000000): runs in place
#   ZEPHYR.BIN   the Zephyr Rust demo, RV32 linked at the PSRAM's start (board vux9k): in place
#   IRQECHO.BIN  the Zephyr interrupt-driven UART echo, RV32 at the PSRAM's start: in place
#   BC.BIN       bc_clone_rs on Zephyr (~260 KB), RV32 at the PSRAM's start: in place
#   MPY.BIN      MicroPython's Zephyr port (its REPL), RV32 at the PSRAM's start: in place
#   HACK.BIN     the Hack demo, Hack at 0: an offset in its segment in the PSRAM (soft-resets back to the first stage)
# Without Zephyr (its builds skip) ZEPHYR.BIN, IRQECHO.BIN, BC.BIN and MPY.BIN are left out, saying so.
APPS_DIR = $(FIRMWARE_BUILD_DIR)/apps
# The PSRAM's start, where RV32 applications are linked (the Zephyr board vux9k's flash)
HELLO_BASE = 0x80000000
HELLO_SRCS = $(wildcard firmware/hello/src/*.rs firmware/hello/bootstrap/*) firmware/hello/Cargo.toml $(FW_LIB_SRCS)
# mkv4 of $(1) (if it exists; else fail if $(5) is "required") as $(APPS_DIR)/$(2), mode $(3), name $(4),
# loading at $(6)
define app_v4
	@if [ -f $(1) ]; then \
		$(PYTHON) tools/vux_tool.py mkv4 --mode $(3) --load-addr $(6) --name "$(4)" $(1) $(APPS_DIR)/$(2); \
	elif [ "$(5)" = required ]; then echo "$(1) missing"; exit 1; \
	else rm -f $(APPS_DIR)/$(2); echo "$(1) missing (no Zephyr): $(APPS_DIR)/$(2) left out"; fi
endef

$(APPS_DIR)/HELLO.BIN: $(HELLO_SRCS) tools/vux_tool.py
	@mkdir -p $(APPS_DIR)
	cd firmware/hello && $(CARGO) build --release
	$(PYTHON) scripts/elf2bin.py --base $(HELLO_BASE) firmware/target/riscv32im-unknown-none-elf/release/hello $(APPS_DIR)/hello.bin
	$(PYTHON) tools/vux_tool.py mkv4 --load-addr $(HELLO_BASE) --name "VUX9K hello" $(APPS_DIR)/hello.bin $@

hello: $(APPS_DIR)/HELLO.BIN

apps: $(APPS_DIR)/HELLO.BIN build-hack build-zephyr-demo build-zephyr-irq-echo build-zephyr build-micropython
	$(call app_v4,$(HACK_BUILD_DIR)/firmware.bin,HACK.BIN,hack,Hack demo,required,0)
	$(call app_v4,$(ZEPHYR_DEMO_BUILD_DIR)/zephyr/zephyr.bin,ZEPHYR.BIN,riscv,Zephyr Rust demo,,$(HELLO_BASE))
	$(call app_v4,$(ZEPHYR_IRQ_ECHO_BUILD_DIR)/zephyr/zephyr.bin,IRQECHO.BIN,riscv,Zephyr irq_echo,,$(HELLO_BASE))
	$(call app_v4,$(ZEPHYR_BUILD_DIR)/zephyr/zephyr.bin,BC.BIN,riscv,bc_clone_rs,,$(HELLO_BASE))
	$(call app_v4,$(MICROPY_BUILD_DIR)/zephyr/zephyr.bin,MPY.BIN,riscv,MicroPython,,$(HELLO_BASE))

# Board self-test (firmware/hw_test), a ROM image in place of the first stage for
# `make hw-smoke`
HWTEST_DIR = $(FIRMWARE_BUILD_DIR)/hw_test
HWTEST_SRCS = $(wildcard firmware/hw_test/src/*) firmware/hw_test/Cargo.toml firmware/hw_test/link.x \
	$(wildcard firmware/fw_common/src/*.rs)

$(HWTEST_DIR)/hw_test.hex: $(HWTEST_SRCS)
	@mkdir -p $(HWTEST_DIR)
	cd firmware/hw_test && $(CARGO) build --release
	$(PYTHON) scripts/elf2bin.py firmware/target/riscv32im-unknown-none-elf/release/hw_test $(HWTEST_DIR)/hw_test.bin
	$(PYTHON) scripts/merge_firmware_hex.py $(HWTEST_DIR)/hw_test.bin $(HWTEST_DIR)/hw_test.hex

hwtest: $(HWTEST_DIR)/hw_test.hex

# Real board: run hw_test on every routed seed's placement (build/synth/pnr/seed_*; `make
# timing` routes them all), with only the block-RAM contents changed. See scripts/hw_smoke.py.
hw-smoke: hwtest firmware
	$(PYTHON) scripts/hw_smoke.py --hex $(HWTEST_DIR)/hw_test.hex --base-hex $(FIRMWARE_BUILD_DIR)/firmware.hex \
		--seed-dir $(SYNTH_DIR)/pnr --out $(BUILD_DIR)/hw_smoke

# Line coverage of the firmware and demos from the emulator tests (sim/emu): see
# scripts/coverage_fw.py. Minimums in coverage/thresholds.toml; report in build/coverage/fw/
FW_COV_DIR = $(BUILD_DIR)/coverage/fw
FW_TARGET = firmware/target/riscv32im-unknown-none-elf
coverage-fw: emu-py firmware build-hack build-zephyr-demo build-zephyr apps
	rm -rf $(FW_COV_DIR) && mkdir -p $(FW_COV_DIR)
	cd firmware/stage1 && $(CARGO) build --profile coverage
	$(PYTHON) scripts/elf2bin.py $(FW_TARGET)/coverage/stage1 $(FW_COV_DIR)/stage1.bin > /dev/null
	cmp $(FW_COV_DIR)/stage1.bin $(FIRMWARE_BUILD_DIR)/firmware.bin
	@# (the second stage's image is built from its coverage ELF: see STAGE2.BIN above)
	$(PYTHON) scripts/elf2bin.py --base $(STAGE2_BASE) $(FW_TARGET)/coverage/stage2 $(FW_COV_DIR)/stage2.bin > /dev/null
	cmp $(FW_COV_DIR)/stage2.bin $(STAGE2_DIR)/stage2.bin
	@# The Hack demo's assembly, made the way hack_demo/Makefile made the binary
	if command -v msp430-gcc >/dev/null 2>&1 && [ -f $(VENV_PATH)/bin/hcc ]; then \
		$(VENV_PATH)/bin/hcc -S hack_demo/src/main.c -o $(FW_COV_DIR)/hack_demo.asm; \
	else cp hack_demo/src/main.asm $(FW_COV_DIR)/hack_demo.asm; fi
	VUX9K_COV_DIR=$(FW_COV_DIR)/hits $(PYTHON) -m pytest -q sim/emu
	$(PYTHON) scripts/coverage_fw.py --hits $(FW_COV_DIR)/hits \
		--elf stage1=$(FW_TARGET)/coverage/stage1=firmware/stage1/,firmware/fw_common/,firmware/fw_drivers/ \
		--elf stage2=$(FW_TARGET)/coverage/stage2=firmware/stage2/,firmware/fw_common/,firmware/fw_drivers/ \
		--elf zephyr_demo=$(ZEPHYR_DEMO_BUILD_DIR)/zephyr/zephyr.elf=zephyr_workspace/app/ \
		--hack hack_demo=$(FW_COV_DIR)/hack_demo.asm=$(HACK_BUILD_DIR)/firmware.bin \
		--lcov $(FW_COV_DIR)/fw.info --summary $(FW_COV_DIR)/summary.md --thresholds coverage/thresholds.toml

# Host tests of the firmware's hardware-independent logic (firmware/fw_common)
HOST_TARGET ?= $(shell rustc -vV | sed -n 's/^host: //p')
# (with fat-full and fat-check, so the FAT writes and the check are tested; again with fat-write
# alone, which the second stage's install without the file manager uses, and with fat-check alone,
# Linux's card checker's; the plain build, the first stage's, is built too)
test-fw-host:
	cd firmware && $(CARGO) test -p fw_common --target $(HOST_TARGET) --features fat-full,fat-check,link
	cd firmware && $(CARGO) test -p fw_common --target $(HOST_TARGET) --features fat-write
	cd firmware && $(CARGO) test -p fw_common --target $(HOST_TARGET) --features fat-check
	cd firmware && $(CARGO) build -p fw_common --target $(HOST_TARGET)

# The FAT32 images fw_common's host tests read (from mkfs.fat/mtools and vux_tool), rebuilt and
# checked with fsck.fat and mtools, also after fw_common's writes (sim/emu/test_fat_images.py).
# Fails, rather than skips, without dosfstools/mtools.
test-fat:
	VUX9K_REQUIRE_FAT_TOOLS=1 $(PYTHON) -m pytest -q sim/emu/test_fat_images.py

# Line coverage of the host Rust code (cargo-llvm-cov): the emulator from its cargo tests and
# from the Python-driven runs of an instrumented build (sim/emu incl. the lockstep trace, the
# riscv-tests and ACT4 on the emu backend), fw_common from its host tests. Minimums in
# coverage/thresholds.toml's [rust]; report in build/coverage/rust/. See docs/agents/quality.md.
RUST_COV_DIR = $(BUILD_DIR)/coverage/rust
RUST_COV_REPORT = $(CURDIR)/$(RUST_COV_DIR)/report
RUST_COV_EMU_TARGET = $(CURDIR)/$(RUST_COV_DIR)/emu-target
# The instrumentation environment (RUSTC_WRAPPER, LLVM_PROFILE_FILE, ...) for the emulator workspace
# (assigned first: `eval "$(...)"` alone would hide a failing show-env and run uninstrumented)
RUST_COV_EMU_ENV = export CARGO_TARGET_DIR=$(RUST_COV_EMU_TARGET) PYO3_PYTHON=$$(command -v $(PYTHON)) && \
	cov_env=$$(cd emu && $(CARGO) llvm-cov show-env --sh --release) && eval "$$cov_env"
# fw_common unoptimized: the test profile inherits dev's opt-level "z", whose line counts change
# with the codegen split (CARGO_INCREMENTAL=0, as on the Actions runner, lost 22 lines). And not
# incremental anywhere, as the Actions runner's toolchain step sets it: an inlined function's
# counts depended on it (LineBuf::feed, 12 lines, 2026-11), so every machine measures the same
RUST_COV_FW_ENV = CARGO_PROFILE_TEST_OPT_LEVEL=0 CARGO_INCREMENTAL=0
# Checked before the (long) prerequisites below
coverage-rust-tool:
	@$(CARGO) llvm-cov --version >/dev/null 2>&1 || \
		{ echo "coverage-rust needs cargo-llvm-cov: cargo install cargo-llvm-cov --version <ci.yml's> --locked"; exit 1; }
coverage-rust: coverage-rust-tool firmware hwtest build-hack build-zephyr build-zephyr-demo apps act4-elfs sim-lockstep
	rm -rf $(RUST_COV_DIR)/python $(RUST_COV_REPORT) && mkdir -p $(RUST_COV_DIR)/python $(RUST_COV_REPORT)
	$(RUST_COV_EMU_ENV) && cd emu && $(CARGO) llvm-cov clean --workspace && \
		$(CARGO) test --release && $(CARGO) build --release
	cp $(RUST_COV_EMU_TARGET)/release/libvux9k_emu.so $(RUST_COV_DIR)/python/vux9k_emu.abi3.so
	$(RUST_COV_EMU_ENV) && export VUX9K_EMU_PY_DIR=$(CURDIR)/$(RUST_COV_DIR)/python \
		VUX9K_EMU_BIN=$(RUST_COV_EMU_TARGET)/release/vux9k-emu && \
		LOCKSTEP_TRACE=$(LOCKSTEP_TRACE_FILE) $(PYTHON) -m pytest -q sim/emu && \
		$(PYTHON) scripts/run_riscv_tests.py --backend emu && \
		$(PYTHON) scripts/run_riscv_tests.py --suite act4 --backend emu
	$(RUST_COV_EMU_ENV) && cd emu && \
		$(CARGO) llvm-cov report --release --json --summary-only --output-path $(RUST_COV_REPORT)/emu.json && \
		$(CARGO) llvm-cov report --release --lcov --output-path $(RUST_COV_REPORT)/emu.info
	cd firmware && export CARGO_TARGET_DIR=$(CURDIR)/$(RUST_COV_DIR)/fw-target $(RUST_COV_FW_ENV) && \
		$(CARGO) llvm-cov test -p fw_common --target $(HOST_TARGET) --features fat-full,fat-check,link \
			--json --summary-only --output-path $(RUST_COV_REPORT)/fw_common.json && \
		$(CARGO) llvm-cov report -p fw_common --target $(HOST_TARGET) --lcov --output-path $(RUST_COV_REPORT)/fw_common.info
	$(PYTHON) scripts/coverage_rust.py $(RUST_COV_REPORT)/emu.json $(RUST_COV_REPORT)/fw_common.json \
		--thresholds coverage/thresholds.toml --summary $(RUST_COV_DIR)/summary.md

# Size budget: the first stage fills at most the 16 KB ROM it runs from (a ROM of 8 KB
# would take half the block RAM: keep it small)
S1_MAX_BYTES = 16384
firmware-size: firmware
	@s1=$$(stat -c %s $(FIRMWARE_BUILD_DIR)/firmware.bin); \
	echo "First stage     $$s1 / $(S1_MAX_BYTES) bytes"; \
	[ $$s1 -le $(S1_MAX_BYTES) ] || { echo "firmware over its size budget"; exit 1; }
	@# The second stage has room in its 1 MB window; its size is what a RAM boot sends (RTL: ~1550
	@# cycles a byte at 115200 baud) and what the first stage reads from the card
	@echo "Second stage    $$(stat -c %s $(STAGE2_DIR)/stage2.bin) bytes"

# ===== Emulator (emu/: host-only Rust workspace, toolchain pinned by emu/rust-toolchain.toml) =====

EMU_TARGET_DIR = $(BUILD_DIR)/emu/target
EMU_PY_DIR = $(BUILD_DIR)/emu/python
# PYO3_PYTHON: the pyo3 build script inspects this interpreter (abi3, so any >= 3.10 works)
EMU_CARGO = cd emu && CARGO_TARGET_DIR=$(CURDIR)/$(EMU_TARGET_DIR) PYO3_PYTHON=$$(command -v $(PYTHON)) $(CARGO)

emu:
	$(EMU_CARGO) build --release

# Python module: plain cargo build of the cdylib, copied under the name Python imports
emu-py: emu
	mkdir -p $(EMU_PY_DIR)
	cp $(EMU_TARGET_DIR)/release/libvux9k_emu.so $(EMU_PY_DIR)/vux9k_emu.abi3.so

# Emulator speed (MIPS driven from Python) and final-state digests: scripts/emu_bench.py.
# Prints only; speed never fails a run (EMU_BENCH_ARGS: e.g. --compare base.json). Workloads
# whose image hasn't been built are skipped: in test-sim the targets before it build them all
# (serially), and --compare fails unless every workload ran on both sides
emu-bench: emu-py
	$(PYTHON) scripts/emu_bench.py $(EMU_BENCH_ARGS)

emu-test:
	$(EMU_CARGO) test
	$(EMU_CARGO) clippy --all-targets -- -D warnings
	$(EMU_CARGO) fmt --check

# ===== Zephyr (bc_clone_rs Out-of-Tree App) =====

BC_APP_DIR ?= vendor/bc_clone_rs/examples/zephyr_app

submodule-sync:
	git submodule update --init --recursive

zephyr-bc-lib:
	cd vendor/bc_clone_rs/crates/bc_zephyr && $(CARGO) build --release --target riscv32im-unknown-none-elf --no-default-features

# west build <board> <app dir> <build dir> [extra cmake args]; skipped without Zephyr
define west_build
	@if [ -d "$(ZEPHYR_BASE)" ] && [ -d "$(ZEPHYR_SDK_INSTALL_DIR)" ]; then \
		export PATH=$(CURDIR)/$(VENV_PATH)/bin:$(ZEPHYR_SDK_INSTALL_DIR)/riscv64-zephyr-elf/bin:$(PATH) && \
		export ZEPHYR_BASE=$(ZEPHYR_BASE) && \
		export ZEPHYR_SDK_INSTALL_DIR=$(ZEPHYR_SDK_INSTALL_DIR) && \
		export ZEPHYR_TOOLCHAIN_VARIANT=zephyr && \
		west build -p auto -b $(1) $(2) -d $(3) -- \
			-DBOARD_ROOT=$(CURDIR)/zephyr_workspace \
			-DSOC_ROOT=$(CURDIR)/zephyr_workspace \
			-DEXTRA_ZEPHYR_MODULES=$(CURDIR)/zephyr_workspace $(4); \
	else \
		echo "Zephyr or Zephyr SDK not found. Skipping the Zephyr build of $(2)."; \
	fi
endef

# bc (~260 KB) for the real board, linked into the PSRAM like the demos (make apps' BC.BIN)
build-zephyr:
	@echo "=== Building Zephyr bc_clone_rs Application (vux9k) ==="
	$(call west_build,vux9k,$(BC_APP_DIR),$(ZEPHYR_BUILD_DIR),-DRUST_TARGET=riscv32im-unknown-none-elf)

# The Rust demo on Zephyr for the real board, linked into the PSRAM (zephyr_workspace/boards)
ZEPHYR_DEMO_BUILD_DIR ?= $(BUILD_DIR)/zephyr-demo
build-zephyr-demo:
	@echo "=== Building the Zephyr Rust demo (vux9k) ==="
	$(call west_build,vux9k,zephyr_workspace/app,$(ZEPHYR_DEMO_BUILD_DIR),)

# Interrupt-driven UART echo on Zephyr for the real board (the driver's IRQ API)
ZEPHYR_IRQ_ECHO_BUILD_DIR ?= $(BUILD_DIR)/zephyr-irq-echo
build-zephyr-irq-echo:
	@echo "=== Building the Zephyr interrupt-driven UART echo (vux9k) ==="
	$(call west_build,vux9k,zephyr_workspace/irq_echo,$(ZEPHYR_IRQ_ECHO_BUILD_DIR),)

# Upstream sources fetched on demand into vendor/ (gitignored, like vendor/riscv-tests): not in
# the repository, no submodule. fetch_archive URL,SHA256,DIR,STAMP: checked against the sha256,
# unpacked beside DIR and moved into place, so a failed fetch leaves no tree; curl gives up on a
# stalled download. The stamp names the pin, so a new one fetches again.
define fetch_archive
	@mkdir -p $(BUILD_DIR)/downloads
	curl -fsSL --retry 3 --connect-timeout 30 --max-time 900 -o $(BUILD_DIR)/downloads/$(notdir $(3)).part $(1)
	echo "$(2)  $(BUILD_DIR)/downloads/$(notdir $(3)).part" | sha256sum -c -
	rm -rf $(3) $(3).part && mkdir -p $(3).part
	tar -xf $(BUILD_DIR)/downloads/$(notdir $(3)).part -C $(3).part --strip-components=1
	touch $(3).part/$(notdir $(4))
	mv $(3).part $(3)
	rm -f $(BUILD_DIR)/downloads/$(notdir $(3)).part
endef

# MicroPython's release tarball (lib/'s submodules included)
MICROPY_VERSION = 1.29.0
MICROPY_SHA256 = d925a7c664e79a2bdf3dfcb285ba5e2237041cc35a0bd4ee573b6c5711efeca0
MICROPY_URL = https://github.com/micropython/micropython/releases/download/v$(MICROPY_VERSION)/micropython-$(MICROPY_VERSION).tar.xz
MICROPY_DIR = vendor/micropython-$(MICROPY_VERSION)
MICROPY_STAMP = $(MICROPY_DIR)/.vux9k-fetched-$(MICROPY_SHA256)
# bc_clone_py (the bc calculator in Python, frozen into MPY.BIN): a commit's GitHub archive,
# at the path zephyr_workspace/micropython/manifest.py names
BC_PY_COMMIT = 4e5f33959135a8171c35909317e8cab2cc85729b
BC_PY_SHA256 = f7b882f9c96271c7e670e50ba040809cac2666f412af409bb6e1232175a91c41
BC_PY_URL = https://codeload.github.com/takayuki-nagata/bc_clone_py/tar.gz/$(BC_PY_COMMIT)
BC_PY_DIR = vendor/bc_clone_py
BC_PY_STAMP = $(BC_PY_DIR)/.vux9k-fetched-$(BC_PY_COMMIT)
micropython-src: $(MICROPY_STAMP) $(BC_PY_STAMP)

$(MICROPY_STAMP):
	$(call fetch_archive,$(MICROPY_URL),$(MICROPY_SHA256),$(MICROPY_DIR),$(MICROPY_STAMP))

$(BC_PY_STAMP):
	$(call fetch_archive,$(BC_PY_URL),$(BC_PY_SHA256),$(BC_PY_DIR),$(BC_PY_STAMP))

# noMMU Linux: the kernel's release tarball and buildroot's (its toolchain and the
# busybox initramfs), both unpacked into vendor/ like MicroPython's; linux_workspace/ holds this
# repository's configurations for them (docs/agents/linux.md)
LINUX_VERSION = 7.3
LINUX_SHA256 = 87363c24f10e06321eb362765521094e94471f6bff8bce2d6b3e40f39f004953
LINUX_URL = https://cdn.kernel.org/pub/linux/kernel/v7.x/linux-$(LINUX_VERSION).tar.xz
LINUX_DIR = vendor/linux-$(LINUX_VERSION)
LINUX_STAMP = $(LINUX_DIR)/.vux9k-fetched-$(LINUX_SHA256)
BUILDROOT_VERSION = 2026.08.1
BUILDROOT_SHA256 = 34fb7bea8a213ffde39cc02e61703391560f26e0850f03138c722d0b09880f2b
BUILDROOT_URL = https://buildroot.org/downloads/buildroot-$(BUILDROOT_VERSION).tar.xz
BUILDROOT_DIR = vendor/buildroot-$(BUILDROOT_VERSION)
BUILDROOT_STAMP = $(BUILDROOT_DIR)/.vux9k-fetched-$(BUILDROOT_SHA256)
linux-src: $(LINUX_STAMP) $(BUILDROOT_STAMP)

$(LINUX_STAMP):
	$(call fetch_archive,$(LINUX_URL),$(LINUX_SHA256),$(LINUX_DIR),$(LINUX_STAMP))

$(BUILDROOT_STAMP):
	$(call fetch_archive,$(BUILDROOT_URL),$(BUILDROOT_SHA256),$(BUILDROOT_DIR),$(BUILDROOT_STAMP))

# The toolchain (riscv32 uClibc-ng, FLAT) and the busybox initramfs, built by buildroot out of
# its tree into build/ (its downloads too, checked against its hashes). FORCE_UNSAFE_CONFIGURE:
# host-tar's configure refuses to run as root, which a CI container is
BUILDROOT_OUT = $(BUILD_DIR)/buildroot
BUILDROOT_MAKE = FORCE_UNSAFE_CONFIGURE=1 $(MAKE) -C $(BUILDROOT_DIR) O=$(CURDIR)/$(BUILDROOT_OUT) \
	BR2_EXTERNAL=$(CURDIR)/linux_workspace/buildroot BR2_DL_DIR=$(CURDIR)/$(BUILD_DIR)/downloads/buildroot
LINUX_ROOTFS = $(BUILDROOT_OUT)/images/rootfs.cpio
# This tree's own packages (linux_workspace/buildroot/package/), rebuilt from their sources in
# linux_workspace/userland/ on every run: buildroot keeps a package it has built, and those
# sources are outside CI's cache key for build/buildroot (docs/agents/linux.md, "Userland packages")
VUX9K_BR_PACKAGES = vux9k-bbtools vux9k-fatcheck vux9k-init vux9k-memprobe vux9k-micropython vux9k-scripts vux9k-sysmon \
	vux9k-vuxctl vux9k-vuxlink
# The version board/post-build.sh writes into /etc/os-release and the motd: the same
# `git describe` as make linux-dist's MANIFEST.json (git_describe). post-build runs on every
# build, so the initramfs follows each commit (and the Image is linked again)
linux-rootfs: export VUX9K_VERSION = $(shell git describe --tags --always --dirty)
# The commit's time, for buildroot's BR2_REPRODUCIBLE (every rootfs file's mtime, so the cpio's)
# and the kernel's banner: the same commit builds the same Image (docs/agents/linux.md,
# "Reproducible builds")
LINUX_SOURCE_DATE_EPOCH := $(shell git log -1 --format=%ct)
linux-rootfs: export SOURCE_DATE_EPOCH = $(LINUX_SOURCE_DATE_EPOCH)
linux-rootfs: $(BUILDROOT_STAMP)
	$(BUILDROOT_MAKE) vux9k_nommu_defconfig
	$(BUILDROOT_MAKE) $(addsuffix -rebuild,$(VUX9K_BR_PACKAGES))
	$(BUILDROOT_MAKE)

# The kernel from vendor/linux-*, built with that toolchain: rv32_nommu_virt_defconfig with
# linux_workspace/kernel/vux9k_nommu.config merged over it and the initramfs built in (Image), and
# the emulator's device tree. A fragment's value the final .config lacks (a dependency left it
# out) stops the build; an "is not set" line only if the option ended up set (an option whose
# dependencies are off is left out of .config altogether).
LINUX_OUT = $(BUILD_DIR)/linux
LINUX_FRAGMENT = linux_workspace/kernel/vux9k_nommu.config
# The banner's #N, user@host and date fixed (Kbuild's own: a count of the links in this build
# directory, the container's name, the time of the link): their lengths moved .data, and so
# every pc-relative reference to it in .text, from one build of a commit to the next
LINUX_BUILD_TIMESTAMP := $(shell LC_ALL=C TZ=UTC date -d @$(LINUX_SOURCE_DATE_EPOCH))
LINUX_MAKE = $(MAKE) -C $(LINUX_DIR) O=$(CURDIR)/$(LINUX_OUT) ARCH=riscv \
	CROSS_COMPILE=$(CURDIR)/$(BUILDROOT_OUT)/host/bin/riscv32-buildroot-linux-uclibc- \
	KBUILD_BUILD_VERSION=1 KBUILD_BUILD_USER=vux9k KBUILD_BUILD_HOST=vux9k \
	KBUILD_BUILD_TIMESTAMP='$(LINUX_BUILD_TIMESTAMP)'
# This tree's kernel patches (linux_workspace/kernel/patches/*.patch, in name order, patch -p1)
# go onto a fresh unpack of the tarball, once: the stamp names the set's hash, and a tree that
# holds another set is unpacked again (docs/agents/linux.md, "Kernel patches")
LINUX_PATCHES = $(sort $(wildcard linux_workspace/kernel/patches/*.patch))
LINUX_PATCHED = $(LINUX_DIR)/.vux9k-patched-$(shell cat $(LINUX_PATCHES) /dev/null | sha256sum | cut -c1-16)
$(LINUX_PATCHED): $(LINUX_STAMP)
	@if ls $(LINUX_DIR)/.vux9k-patched-* >/dev/null 2>&1; then \
		echo "$(LINUX_DIR) holds another patch set: unpacking it again"; \
		rm -rf $(LINUX_DIR) && $(MAKE) --no-print-directory $(LINUX_STAMP); fi
	for p in $(LINUX_PATCHES); do patch -d $(LINUX_DIR) -p1 --forward --batch < $$p || \
		{ echo "$$p failed: $(LINUX_DIR) removed, as it holds part of the set"; rm -rf $(LINUX_DIR); exit 1; }; done
	touch $@
# The objects in $(LINUX_OUT) belong to one tree, the tarball's with this patch set: a tree unpacked
# again has the tarball's old mtimes, older than objects built from another set, which Kbuild would
# then keep. A tree patched since the stamp, or another version or set, empties $(LINUX_OUT) first.
LINUX_TREE_STAMP = $(LINUX_OUT)/.vux9k-tree-$(LINUX_VERSION)-$(notdir $(LINUX_PATCHED))
$(LINUX_TREE_STAMP): $(LINUX_PATCHED)
	rm -rf $(LINUX_OUT)
	mkdir -p $(LINUX_OUT)
	touch $@
linux: linux-rootfs $(LINUX_PATCHED) $(LINUX_TREE_STAMP)
	@mkdir -p $(LINUX_OUT)
	echo 'CONFIG_INITRAMFS_SOURCE="$(CURDIR)/$(LINUX_ROOTFS)"' > $(LINUX_OUT)/initramfs.config
	$(LINUX_MAKE) rv32_nommu_virt_defconfig
	ARCH=riscv $(LINUX_DIR)/scripts/kconfig/merge_config.sh -m -O $(LINUX_OUT) \
		$(LINUX_OUT)/.config $(LINUX_FRAGMENT) $(LINUX_OUT)/initramfs.config
	$(LINUX_MAKE) olddefconfig
	@grep -hE '^CONFIG_' $(LINUX_FRAGMENT) $(LINUX_OUT)/initramfs.config | \
		while read -r line; do grep -qxF "$$line" $(LINUX_OUT)/.config || \
		{ echo "$(LINUX_FRAGMENT): not in the final .config: $$line"; exit 1; }; done
	@sed -n 's/^# \(CONFIG_[A-Za-z0-9_]*\) is not set$$/\1/p' $(LINUX_FRAGMENT) | \
		while read -r opt; do ! grep -q "^$$opt=" $(LINUX_OUT)/.config || \
		{ echo "$(LINUX_FRAGMENT): set in the final .config: $$opt"; exit 1; }; done
	$(LINUX_MAKE) Image
	dtc -I dts -O dtb -o $(LINUX_OUT)/vux9k.dtb linux_workspace/dts/vux9k.dts
	@ls -l $(LINUX_OUT)/arch/riscv/boot/Image $(LINUX_ROOTFS) $(LINUX_OUT)/vux9k.dtb

# That kernel as it goes on the card (VUX9K/LINUX/Image and vux9k.dtb) with its .config,
# MANIFEST.json and SHA256SUMS in build/linux-dist/: CI's vux9k-linux-<sha> artifact, which
# test-hw-linux takes (LINUX=) and a release attaches
LINUX_DIST = $(BUILD_DIR)/linux-dist
linux-dist: linux
	$(PYTHON) scripts/make_linux_dist.py --linux-out $(LINUX_OUT) --buildroot-out $(BUILDROOT_OUT) --out $(LINUX_DIST) \
		--linux-version $(LINUX_VERSION) --buildroot-version $(BUILDROOT_VERSION)

# The previous release's archive, as GitHub publishes it, for the upgrade tests from it
# (sim/emu/test_upgrade.py, test-hw-upgrade); a build input, so in build/. PREV_RELEASE: the
# latest release; the next patch release must keep its cards and applications working.
# V03_RELEASE: the last release before RV32M, the CLINT and liteuart's UART; its upgrade is
# docs/APP_DEVELOPMENT.md's "Upgrading from v0.3.x"
PREV_RELEASE = v0.4.0
PREV_SHA256 = 841c4b39317b24407331df8823352aac99a40b6adfc04cc5f3f8971e5c6e60a7
V03_RELEASE = v0.3.0
V03_SHA256 = d743cba65941e6f61bd422178e3d5288a68f2573796650c9a8931e7715477112
release_url = https://github.com/takayuki-nagata/VUX9K/releases/download/$(1)/vux9k-$(1)-linux-x86_64.tar.gz
PREV_DIR = $(BUILD_DIR)/previous/vux9k-$(PREV_RELEASE)
PREV_STAMP = $(PREV_DIR)/.vux9k-fetched-$(PREV_SHA256)
V03_DIR = $(BUILD_DIR)/previous/vux9k-$(V03_RELEASE)
V03_STAMP = $(V03_DIR)/.vux9k-fetched-$(V03_SHA256)
prev-release: $(PREV_STAMP) $(V03_STAMP)

$(PREV_STAMP):
	$(call fetch_archive,$(call release_url,$(PREV_RELEASE)),$(PREV_SHA256),$(PREV_DIR),$(PREV_STAMP))

$(V03_STAMP):
	$(call fetch_archive,$(call release_url,$(V03_RELEASE)),$(V03_SHA256),$(V03_DIR),$(V03_STAMP))

# mpy-cross (compiles the frozen modules) built into build/ from the same tree: MicroPython's
# CMake would build it inside the vendor tree
# (one directory per version: a new tree's sources are older than the last build's objects)
MPY_CROSS = $(BUILD_DIR)/mpy-cross-$(MICROPY_VERSION)/mpy-cross
$(MPY_CROSS): $(MICROPY_STAMP)
	$(MAKE) -C $(MICROPY_DIR)/mpy-cross BUILD=$(CURDIR)/$(dir $(MPY_CROSS))

# MicroPython's Zephyr port (the REPL on the board's UART) for the real board, linked into the
# PSRAM like the demos (make apps' MPY.BIN), with this repository's prj.conf in place of the port's,
# its configuration header around the port's and its manifest of frozen modules (bc_clone_py),
# both absolute paths, so given here, not in prj.conf
MICROPY_BUILD_DIR ?= $(BUILD_DIR)/micropython
# The banner's version and date: without them py/makeversionhdr.py takes `git describe` of the
# tree it sits in, which is this repository's (its commit and -dirty in the image), and today
build-micropython: export MICROPY_GIT_TAG = v$(MICROPY_VERSION)
build-micropython: export SOURCE_DATE_EPOCH = $(shell git log -1 --format=%ct)
build-micropython: export MICROPY_MPYCROSS = $(CURDIR)/$(MPY_CROSS)
# A configuration change (ours, or the board's and SoC's: their ISA) starts the build again
# from scratch: MicroPython's scan for its modules re-reads only the sources newer than its
# output, so a module the new configuration turns off would stay registered (an undefined
# reference at the link). So does a new pin of
# bc_clone_py or MicroPython (their stamps are touched at the fetch): the archive keeps its
# files' commit times, and the frozen modules are recompiled only when newer. The sources are
# fetched only where Zephyr is, so that a build without it (MPY.BIN left out) needs no network.
build-micropython:
	@echo "=== Building MicroPython $(MICROPY_VERSION) (Zephyr port, vux9k) ==="
	@if [ -d "$(ZEPHYR_BASE)" ] && [ -d "$(ZEPHYR_SDK_INSTALL_DIR)" ]; then \
		$(MAKE) --no-print-directory micropython-src $(MPY_CROSS); fi
	@if [ -f $(MICROPY_BUILD_DIR)/zephyr/.config ] && \
		[ -n "$$(find zephyr_workspace/micropython zephyr_workspace/soc zephyr_workspace/boards $(MICROPY_STAMP) $(BC_PY_STAMP) -newer $(MICROPY_BUILD_DIR)/zephyr/.config 2>/dev/null)" ]; then \
		echo "zephyr_workspace/{micropython,soc,boards}/ or a pin changed: building MicroPython from scratch"; \
		rm -rf $(MICROPY_BUILD_DIR); fi
	$(call west_build,vux9k,$(MICROPY_DIR)/ports/zephyr,$(MICROPY_BUILD_DIR),-DCONF_FILE=$(CURDIR)/zephyr_workspace/micropython/prj.conf \
		-DCONFIG_MICROPY_CONFIGFILE=\"$(CURDIR)/zephyr_workspace/micropython/mpconfigport_vux9k.h\" \
		-DCONFIG_MICROPY_FROZEN_MANIFEST=\"$(CURDIR)/zephyr_workspace/micropython/manifest.py\")

# ===== Hack 16-bit Toolchain & Firmware =====

# The Hack toolchain's downloads, each checked against its sha256 before it is unpacked (the
# URLs stay literal: make_dist.py's PINS read the versions from them). m2h, the same hack_tools
# release, comes from the Python lock (python-deps). An installed `has` or msp430-gcc is kept.
HAS_URL = https://github.com/takayuki-nagata/hack_tools/releases/download/v0.2.0/has-v0.2.0-linux-x86_64.tar.gz
HAS_SHA256 = 19427ad58f15f065c21483f7ab4469c8b80094edad0375a6913e66a44150d6dc
MSP430_GCC_URL = https://dr-download.ti.com/software-development/ide-configuration-compiler-or-debugger/MD-LlCjWuAbzH/9.3.1.2/msp430-gcc-9.3.1.11_linux64.tar.bz2
MSP430_GCC_SHA256 = b60851b61565e3ddd2193298a3fac5120c2402597174106cc5f8482b9e9986e6
LOCAL_MSP430_DIR ?= $(HOME)/.local/msp430-gcc

# fetch_checked URL,SHA256,FILE (shell, inside a recipe's `if`): FILE only once it matches
fetch_checked = mkdir -p $(dir $(3)) && \
	curl -fsSL --retry 3 --connect-timeout 30 --max-time 900 -o $(3).part $(1) && \
	echo "$(2)  $(3).part" | sha256sum -c - && mv $(3).part $(3)

install-has:
	@mkdir -p $(HOME)/.local/bin
	@if [ ! -f "$(HOME)/.local/bin/has" ]; then \
		$(call fetch_checked,$(HAS_URL),$(HAS_SHA256),$(BUILD_DIR)/downloads/has.tar.gz) && \
		TMP_DIR=$$(mktemp -d) && tar -xzf $(BUILD_DIR)/downloads/has.tar.gz -C "$$TMP_DIR" && \
		cp "$$TMP_DIR"/has*/has $(HOME)/.local/bin/has && \
		chmod +x $(HOME)/.local/bin/has && \
		rm -rf "$$TMP_DIR" $(BUILD_DIR)/downloads/has.tar.gz; \
	fi

install-msp430-gcc:
	@mkdir -p $(HOME)/.local/bin
	@if ! which msp430-gcc >/dev/null 2>&1 && ! which msp430-elf-gcc >/dev/null 2>&1 && [ ! -x "$(LOCAL_MSP430_DIR)/bin/msp430-elf-gcc" ]; then \
		echo "Installing MSP430 GCC toolchain to $(LOCAL_MSP430_DIR)..."; \
		if [ -e "$(LOCAL_MSP430_DIR)" ]; then echo "$(LOCAL_MSP430_DIR) exists without bin/msp430-elf-gcc: remove it first"; exit 1; fi; \
		$(call fetch_checked,$(MSP430_GCC_URL),$(MSP430_GCC_SHA256),$(BUILD_DIR)/downloads/msp430-gcc.tar.bz2) && \
		rm -rf $(BUILD_DIR)/downloads/msp430-gcc && mkdir -p $(BUILD_DIR)/downloads/msp430-gcc && \
		tar -xjf $(BUILD_DIR)/downloads/msp430-gcc.tar.bz2 -C $(BUILD_DIR)/downloads/msp430-gcc --strip-components=1 && \
		mkdir -p $(dir $(LOCAL_MSP430_DIR)) && mv $(BUILD_DIR)/downloads/msp430-gcc $(LOCAL_MSP430_DIR) && \
		rm -f $(BUILD_DIR)/downloads/msp430-gcc.tar.bz2; \
	fi
	@if [ -x "$(LOCAL_MSP430_DIR)/bin/msp430-elf-gcc" ]; then \
		ln -sf $(LOCAL_MSP430_DIR)/bin/msp430-elf-gcc $(HOME)/.local/bin/msp430-gcc && \
		ln -sf $(LOCAL_MSP430_DIR)/bin/msp430-elf-gcc $(HOME)/.local/bin/msp430-elf-gcc; \
	fi

install-hack-tools: install-has install-msp430-gcc python-deps
	@echo "=== Hack Toolchain installed (has, msp430-gcc; m2h from the Python lock) ==="

build-hack:
	@echo "=== Building Hack 16-bit C/Asm Firmware ==="
	$(MAKE) -C hack_demo

# ===== Simulation - Unit Tests =====

sim-unit: veryl
	@echo "=== Running RTL Unit Tests (cocotb) ==="
	rm -f $(BUILD_DIR)/sim/$(SIM_UNIT)/*/run_*/fcov.yml
	SIM=$(SIM_UNIT) $(PYTEST_SIM) "$(SIM_TESTS)::test_unit"

# sim/psram_word_model.veryl against the real PSRAM controller on its pin-level model
# (sim/unit/test_psram_contract.py). Icarus only, whatever SIM_UNIT is: the model is timed
# in real time.
sim-psram-contract: veryl
	@echo "=== Running the PSRAM word model contract test (Icarus) ==="
	rm -f $(BUILD_DIR)/sim/psram_contract/run_*/fcov.yml
	$(PYTEST_SIM) "$(SIM_TESTS)::test_psram_contract"

# The real PSRAM controller on the W955D8MBYA pin model beyond the contract test (test-slow):
# the SoC's window checks (test_soc_rv32i) on Icarus RTL, where the W955 model must count no
# protocol/timing error, and the contract test on the controller's netlist. Full-SoC Icarus
# GLS (test_soc_gls_fast with the W955 model) did not finish in 30 min, so the controller's
# netlist is simulated alone.
sim-psram-icarus: veryl synth-units
	@echo "=== Running the SoC window checks (Icarus RTL) and the PSRAM contract on the controller's netlist ==="
	SIM=icarus $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_rv32i]" "$(SIM_TESTS)::test_psram_contract_gls"

# Functional coverage of sim-unit's (fixed-seed) run and of sim-psram-contract: every cover
# group at its minimum in coverage/thresholds.toml's [fcov]. Summary in
# build/coverage/fcov/summary.md
coverage-fcov: sim-unit sim-psram-contract
	$(PYTHON) scripts/fcov_report.py $(BUILD_DIR)/sim/$(SIM_UNIT)/*/run_*/fcov.yml \
		$(BUILD_DIR)/sim/psram_contract/run_*/fcov.yml \
		--thresholds coverage/thresholds.toml --summary $(BUILD_DIR)/coverage/fcov/summary.md

# ===== Simulation - RV32I ISA Tests (riscv-tests) =====

# The same riscv-tests on the Rust emulator (isa-test profile): must match test-isa
test-isa-emu: emu-py
	$(PYTHON) scripts/run_riscv_tests.py --backend emu

# noMMU Linux to busybox's shell on the emulator's real profile (sim/emu/test_linux.py, which
# skips without make linux's Image), from load_linux and through both stages from a card: not
# in test-sim (make linux builds buildroot), CI's linux job runs it; also scripts/hw_linux.py,
# the board's test, against the emulator's CLI (emu-py builds it) with make linux-dist's tree
test-linux-emu: emu-py firmware linux-dist test-sysmon-host test-fatcheck-host test-vuxlink-host
	VUX9K_LINUX_TEST=1 VUX9K_REQUIRE_FAT_TOOLS=1 $(PYTHON) -m pytest -s sim/emu/test_linux.py

# The Linux tests on SWEEP_COUNT builds of this commit that differ only in their date
# (scripts/linux_sweep.py: LINUX_SOURCE_DATE_EPOCH = the commit's time + k): the memory's layout
# moves from one to the next, and the tests near its edge show how often they fail. SWEEP_K is
# pytest's -k (empty: every test). Not in any tier: a build and a run each, ~20 min a build for
# the whole file (docs/agents/linux.md, "Reproducible builds")
SWEEP_COUNT ?= 8
SWEEP_K ?=
linux-sweep: emu-py firmware
	+$(PYTHON) scripts/linux_sweep.py --make "$(MAKE)" --count $(SWEEP_COUNT) $(if $(SWEEP_K),-k "$(SWEEP_K)")

# sysmon's logic (linux_workspace/userland/sysmon/src/: its parsers, the bar, the loop on a fake
# system) on the host; test-linux-emu runs it, as CI's linux job does
test-sysmon-host:
	cd linux_workspace/userland/sysmon && $(CARGO) test --lib --target $(HOST_TARGET)

# fatcheck's glue (linux_workspace/userland/fatcheck/src/: the card's reads, its lines and exit
# statuses on fw_common's FAT fixtures; the check itself is fw_common's, make test-fw-host) on
# the host; test-linux-emu runs it, as CI's linux job does
test-fatcheck-host:
	cd linux_workspace/userland/fatcheck && $(CARGO) test --lib --target $(HOST_TARGET)

# vuxlink's glue (linux_workspace/userland/vuxlink/src/: its arguments, the console's writes,
# both transfers on fake files; the transfers themselves are fw_common's, make test-fw-host) on
# the host; test-linux-emu runs it, as CI's linux job does
test-vuxlink-host:
	cd linux_workspace/userland/vuxlink && $(CARGO) test --lib --target $(HOST_TARGET)

LOCKSTEP_TRACE_FILE = $(BUILD_DIR)/sim/verilator/tb_soc_top/run_test_soc_lockstep/lockstep.trace

# RTL <-> emulator lockstep: trace the programs on the RTL (Verilator), compare on the emulator
sim-lockstep: veryl firmware build-hack hello emu-py
	SIM=verilator $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_lockstep]"
	LOCKSTEP_TRACE=$(LOCKSTEP_TRACE_FILE) $(PYTHON) -m pytest sim/emu/test_lockstep.py

# The long programs, plus random ones for LOCKSTEP_SEEDS (default 101,102,103)
LOCKSTEP_SEEDS ?= 101,102,103
sim-lockstep-slow: veryl firmware build-hack hello emu-py
	LOCKSTEP_SEEDS=$(LOCKSTEP_SEEDS) LOCKSTEP_SLOW=1 SIM=verilator $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_lockstep]"
	LOCKSTEP_SEEDS=$(LOCKSTEP_SEEDS) LOCKSTEP_SLOW=1 LOCKSTEP_TRACE=$(LOCKSTEP_TRACE_FILE) $(PYTHON) -m pytest sim/emu/test_lockstep.py

test-emu: emu-py firmware hwtest build-hack build-zephyr build-zephyr-demo build-zephyr-irq-echo build-micropython apps prev-release
	@echo "=== Running firmware and demo tests on the emulator ==="
	$(PYTHON) -m pytest sim/emu

test-isa: veryl
	@echo "=== Running riscv-tests (rv32ui/rv32um/rv32mi) on tb_hex_runner ==="
	SIM=$(SIM_UNIT) $(PYTHON) scripts/run_riscv_tests.py

# Same tests on the gate-level unified_cpu netlist: catches what Yosys reads differently
test-isa-gls: veryl synth-units
	@echo "=== Running riscv-tests (rv32ui/rv32um/rv32mi) on the unified_cpu netlist (GLS) ==="
	SIM=$(SIM_SOC) $(PYTHON) scripts/run_riscv_tests.py --gls

# riscv-arch-test's ACT4 tests (self-checking, Sail's results built in): generated with the
# upstream image (docker, podman or podman-remote: ACT4_ENGINE) into build/act4/<hash of
# scripts/act4>/ only when the configuration changed; then run like test-isa on the RTL, the
# netlist and the emulator
act4-elfs:
	$(PYTHON) scripts/act4/act4_elfs.py

test-act4: veryl act4-elfs
	@echo "=== Running the ACT4 tests (riscv-arch-test) on tb_hex_runner ==="
	SIM=$(SIM_UNIT) $(PYTHON) scripts/run_riscv_tests.py --suite act4

test-act4-gls: veryl synth-units act4-elfs
	@echo "=== Running the ACT4 tests on the unified_cpu netlist (GLS) ==="
	SIM=$(SIM_SOC) $(PYTHON) scripts/run_riscv_tests.py --suite act4 --gls

test-act4-emu: emu-py act4-elfs
	$(PYTHON) scripts/run_riscv_tests.py --suite act4 --backend emu

# riscv-tests and ACT4 on the RTL with pseudo-random wait cycles on both buses (tb_hex_runner's
# wait_mode): every instruction also through the CPU's stall logic
test-isa-waits: veryl act4-elfs
	@echo "=== Running riscv-tests and ACT4 on tb_hex_runner with wait cycles ==="
	SIM=$(SIM_UNIT) $(PYTHON) scripts/run_riscv_tests.py --waits
	SIM=$(SIM_UNIT) $(PYTHON) scripts/run_riscv_tests.py --suite act4 --waits

# ===== Simulation - SoC Integration =====

sim-boot: veryl firmware
	@echo "=== Running First Stage & Bridge Cocotb Tests ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_boot]"

sim-soc: veryl firmware sim-boot test-emu
	@echo "=== Running SoC Top RISC-V Integration Tests ==="
	SIM=$(SIM_UNIT) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_rv32i]"
	@echo "=== Running SoC Top Hack Integration Tests ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_hack]"

sim-zephyr-repl: emu-py firmware apps
	@echo "=== Running Zephyr bc_clone_rs self-tests & REPL from the PSRAM on the emulator ==="
	$(PYTHON) -m pytest sim/emu/test_zephyr_bc.py

sim-zephyr-demo-rtl: veryl firmware build-zephyr-demo
	@echo "=== Running the Zephyr Rust demo from the PSRAM on the RTL ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_zephyr_demo]"

sim-zephyr-irq-echo-rtl: veryl firmware build-zephyr-irq-echo
	@echo "=== Running the Zephyr interrupt-driven UART echo from the PSRAM on the RTL ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_zephyr_irq_echo]"

# The Zephyr Rust demo as the board starts it, on the netlist (test-slow): the first stage
# boots the second from the card, whose `run VUX9K/APPS/ZEPHYR.BIN` loads it into the PSRAM and
# jumps to it (~16.4M cycles)
sim-zephyr-demo-gls: synth-top firmware apps
	@echo "=== Running the Zephyr Rust demo through the second stage's run on the GLS netlist ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc_gls[test_soc_zephyr_s2]"

# The board suite (scripts/test_hardware.py) against the emulator at the board's speed (~3 min,
# wall-clock timeouts, so test-slow): catches the suite drifting from the second stage's commands
sim-hw-suite-emu: emu firmware apps
	@echo "=== Running the board test suite against the emulator ==="
	VUX9K_HW_SUITE_EMU=1 $(PYTHON) -m pytest sim/emu/test_hw_dist.py -k test_suite_on_the_emulator

sim-zephyr: sim-zephyr-repl sim-zephyr-demo-rtl sim-zephyr-irq-echo-rtl

sim-hack-emu: emu build-hack
	@echo "=== Running the Hack demo on the emulator (vux9k-emu) ==="
	$(EMU_TARGET_DIR)/release/vux9k-emu --no-firmware --no-card --load $(HACK_BUILD_DIR)/firmware.bin --mode hack --until "(100%)!"

sim-hack-pytest: emu-py build-hack
	@echo "=== Running the Hack demo tests on the emulator ==="
	$(PYTHON) -m pytest sim/emu/test_hack_demo.py

sim-hack-rtl: veryl build-hack
	@echo "=== Running Hack 16-bit SoC RTL Simulation ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_hack]"

sim-hack: sim-hack-emu sim-hack-pytest sim-hack-rtl

# The real second stage booted from the card on the RTL: ls, run HELLO.BIN (PSRAM) and
# HACK.BIN (its PSRAM segment, Hack; back to the first stage); ~12.4M + ~15.5M cycles in two tests
sim-stage2: veryl firmware apps
	@echo "=== Running the second stage from the card and its run on the RTL ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_stage2]"

sim-hw-flow: veryl firmware build-hack
	@echo "=== Running SoC Top End-to-End Hardware Verification Flow (RTL Simulation) ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_hardware_flow]"

sim-gls-hw-flow: synth-top firmware build-hack
	@echo "=== Running SoC Top End-to-End Hardware Verification Flow (GLS Simulation) ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc_gls[test_soc_hardware_flow]"

sim: sim-unit test-isa sim-gls-unit test-isa-gls sim-soc-fast sim-soc-mmio sim-boot sim-hack-rtl sim-sd-quirks sim-hw-flow

# ===== Synthesis / PnR / STA / Bitstream / Programming =====

# synth_gowin options, shared by the SoC and the unit gate-level netlists (docs/agents/rtl-workflow.md, "Synthesis flags").
# -nowidelut: no MUX2_LUT5..8 wide-LUT muxes. Behavior-neutral; they made the mapping (and timing)
#   swing by hundreds of LUTs on small RTL changes and routed worse.
# -no-rw-check: no collision emulation for BSRAM read/write to the same address in one cycle. The
#   ROM has no write port; the window's caches (soc_icache/soc_dcache) need it: without it yosys adds
#   ~215 flops of read-first/transparency logic to their tag and word RAMs, and a read colliding with
#   a write there is harmless by design (their headers).
SYNTH_GOWIN_OPTS = -nowidelut -no-rw-check
SYNTH_OPTS_STAMP := $(SYNTH_DIR)/.synth_gowin_opts

# Rewritten only when SYNTH_GOWIN_OPTS changes, so new options re-synthesize soc.json
$(SYNTH_OPTS_STAMP): FORCE
	@mkdir -p $(SYNTH_DIR)
	@echo "$(SYNTH_GOWIN_OPTS)" | cmp -s - $@ || echo "$(SYNTH_GOWIN_OPTS)" > $@

synth-units: veryl
	@echo "=== Synthesizing Submodules to Gowin Netlists for GLS Unit Tests ==="
	@mkdir -p $(SYNTH_DIR)
	$(YOSYS) -p "read_verilog -sv $(CPU_RTL_SRCS); synth_gowin -top unified_cpu $(SYNTH_GOWIN_OPTS); write_verilog -noattr $(SYNTH_DIR)/unified_cpu_syn.v"
	$(YOSYS) -p "read_verilog -sv $(VERYL_OUT_DIR)/soc/uart/clk_timer.sv $(VERYL_OUT_DIR)/soc/uart/shift_registers.sv $(VERYL_OUT_DIR)/soc/uart/fifo_sync.sv $(VERYL_OUT_DIR)/soc/uart/uart_tx.sv $(VERYL_OUT_DIR)/soc/uart/uart_rx.sv $(VERYL_OUT_DIR)/soc/uart/uart_controller.sv; synth_gowin -top uart_controller $(SYNTH_GOWIN_OPTS); write_verilog -noattr $(SYNTH_DIR)/uart_controller_syn.v"
	$(YOSYS) -p "read_verilog -sv $(VERYL_OUT_DIR)/soc/uart/uart_regs.sv; synth_gowin -top uart_regs $(SYNTH_GOWIN_OPTS); write_verilog -noattr $(SYNTH_DIR)/uart_regs_syn.v"
	$(YOSYS) -p "read_verilog -sv $(VERYL_OUT_DIR)/soc/soc_xmem_bridge.sv; synth_gowin -top soc_xmem_bridge $(SYNTH_GOWIN_OPTS); write_verilog -noattr $(SYNTH_DIR)/soc_xmem_bridge_syn.v"
	$(YOSYS) -p "read_verilog -sv $(VERYL_OUT_DIR)/soc/soc_icache.sv; synth_gowin -top soc_icache $(SYNTH_GOWIN_OPTS); write_verilog -noattr $(SYNTH_DIR)/soc_icache_syn.v"
	$(YOSYS) -p "read_verilog -sv $(VERYL_OUT_DIR)/soc/soc_pkg.sv $(VERYL_OUT_DIR)/soc/soc_dcache.sv; synth_gowin -top soc_dcache $(SYNTH_GOWIN_OPTS); write_verilog -noattr $(SYNTH_DIR)/soc_dcache_syn.v"
	$(YOSYS) -p "read_verilog -sv $(PSRAM_RTL_SRCS); chparam -set CLK_HZ $(SOC_CLK_HZ) -set MAX_BURST_WORDS $(XMEM_MAX_BURST_WORDS) psram_psram_controller; synth_gowin -top psram_psram_controller $(SYNTH_GOWIN_OPTS); write_verilog -noattr $(SYNTH_DIR)/psram_controller_syn.v"

# soc_pkg::CLK_HZ, for the PSRAM controller's netlist above (soc_top's instance sets it; a
# netlist keeps no parameters, so tb_psram_contract's GLS build can't)
SOC_CLK_HZ := $(shell sed -n 's/^ *const CLK_HZ *: *u32 *= *\([0-9_]*\);.*/\1/p' soc/soc_pkg.veryl | tr -d _)
XMEM_MAX_BURST_WORDS := $(shell sed -n 's/^ *const XMEM_MAX_BURST_WORDS *: *u32 *= *\([0-9]*\);.*/\1/p' soc/soc_pkg.veryl)
ifeq ($(SOC_CLK_HZ),)
$(error CLK_HZ not found in soc/soc_pkg.veryl)
endif
ifeq ($(XMEM_MAX_BURST_WORDS),)
$(error XMEM_MAX_BURST_WORDS not found in soc/soc_pkg.veryl)
endif

# The unit tests with another random seed each day (test-slow); the seed is in the log
sim-unit-random: veryl
	COCOTB_RANDOM_SEED=$$(date +%Y%m%d) SIM=$(SIM_UNIT) $(PYTEST_SIM) "$(SIM_TESTS)::test_unit"

sim-gls-unit: synth-units
	@echo "=== Running Gowin Primitive GLS Unit Tests (cocotb) ==="
	SIM=$(SIM_UNIT) $(PYTEST_SIM) "$(SIM_TESTS)::test_unit_gls"

sim-soc-fast: veryl firmware
	@echo "=== Running Fast SoC Top Boot & Execution Verification (RTL) ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_fast]"

# Same test on Icarus: 4-state simulation keeps X-propagation (e.g. a missing reset)
# visible on the boot path, which 2-state Verilator would hide
sim-soc-fast-icarus: veryl firmware
	@echo "=== Running Fast SoC Top Boot & Execution Verification (RTL, Icarus 4-state) ==="
	SIM=icarus $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_fast]"

sim-soc-mmio: veryl
	@echo "=== Running SoC Memory Map / MMIO Peripheral Tests (RTL) ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_rv32i]" "$(SIM_TESTS)::test_soc[test_soc_hack_mmio]"

sim-sd-quirks: veryl firmware
	@echo "=== Running SD Card Edge-Case Tests (strict / SDSC SD model, RTL) ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_sd_quirks]"

# Formal equivalence of the working tree's RTL against EQY_BASE (scripts/run_eqy.py), for
# behavior-preserving refactors: `make eqy EQY_BASE=<commit> EQY_TOP=unified_cpu|soc_top`.
# soc_rom is a black box on both sides. Not part of test-sim (it depends on the base commit).
# EQY_GATE_TIE="name=1 ..." ties new top inputs of the gate to constants (run_eqy.py --gate-tie).
# EQY_RENAME="old=new ..." pairs a renamed register's flattened names (run_eqy.py --rename).
EQY_BASE ?= HEAD
EQY_TOP ?= unified_cpu
EQY_NOMATCH ?=
EQY_GATE_TIE ?=
EQY_RENAME ?=

eqy: veryl
	$(PYTHON) scripts/run_eqy.py --base $(EQY_BASE) --top $(EQY_TOP) --veryl $(VERYL) $(if $(EQY_NOMATCH),--nomatch $(EQY_NOMATCH)) \
		$(if $(EQY_GATE_TIE),--gate-tie $(EQY_GATE_TIE)) $(if $(EQY_RENAME),--rename $(EQY_RENAME))

# Mutation testing with mcy (scripts/mcy/mutation.py): manual only, not in any tier.
# `make mutation MCY_TOP=rv32i_alu` (or all); results in build/mcy/<module>/summary.md
MCY_TOP ?= all
MCY_SIZE ?= 100
MCY_JOBS ?= $(shell nproc)

mutation: veryl
	$(PYTHON) scripts/mcy/mutation.py $(MCY_TOP) --size $(MCY_SIZE) --jobs $(MCY_JOBS)

# Line + toggle coverage of the Verilator RTL runs (unit + SoC, incl. the slow hw-flow,
# and the riscv-tests), merged and annotated onto the generated .sv under build/coverage/.
# GLS isn't measured. The merge also runs when a test fails; the target still fails then.
COVERAGE_DIR := $(BUILD_DIR)/coverage

coverage: veryl firmware build-hack apps
	@echo "=== Measuring Verilator line/toggle coverage (RTL unit + SoC tests + riscv-tests) ==="
	@rm -rf $(COVERAGE_DIR) && mkdir -p $(COVERAGE_DIR)
	@rm -rf $(BUILD_DIR)/riscv_tests/runs-cov
	HDL_COVERAGE=1 SIM=verilator $(PYTEST_SIM) "$(SIM_TESTS)::test_unit" "$(SIM_TESTS)::test_soc"; rc=$$?; \
	HDL_COVERAGE=1 SIM=verilator $(PYTHON) scripts/run_riscv_tests.py || rc=1; \
	verilator_coverage --write $(COVERAGE_DIR)/merged.dat --write-info $(COVERAGE_DIR)/merged.info \
		$(BUILD_DIR)/sim/verilator-cov/*/run_*/coverage.dat $(BUILD_DIR)/riscv_tests/runs-cov/*/coverage.dat && \
	verilator_coverage --annotate $(COVERAGE_DIR)/annotated --annotate-min 1 $(COVERAGE_DIR)/merged.dat && \
	echo "=== Annotated sources: $(COVERAGE_DIR)/annotated ===" && exit $$rc

# Full flashing flow on Icarus: 4-state coverage of the longest RTL run (hours; test-slow only)
sim-hw-flow-icarus: veryl firmware build-hack
	@echo "=== Running SoC Top End-to-End Hardware Verification Flow (RTL, Icarus 4-state) ==="
	SIM=icarus $(PYTEST_SIM) "$(SIM_TESTS)::test_soc[test_soc_hardware_flow]"

sim-soc-gls-fast: synth-top firmware
	@echo "=== Running Fast SoC Top Boot & Execution Verification (GLS Netlist) ==="
	SIM=$(SIM_SOC) $(PYTEST_SIM) "$(SIM_TESTS)::test_soc_gls[test_soc_gls_fast]"

# The PSRAM controller (Veryl dependency psram, vendor/psram_controller), package first
PSRAM_RTL_SRCS = $(addprefix $(VERYL_OUT_DIR)/dependencies/psram/rtl/,psram_pkg.sv psram_core.sv psram_phy.sv psram_controller.sv)
SOC_RTL_SRCS = $(VERYL_OUT_DIR)/soc/soc_pkg.sv $(CPU_RTL_SRCS) $(VERYL_OUT_DIR)/soc/uart/clk_timer.sv $(VERYL_OUT_DIR)/soc/uart/fifo_sync.sv $(VERYL_OUT_DIR)/soc/uart/shift_registers.sv \
               $(VERYL_OUT_DIR)/soc/uart/uart_tx.sv $(VERYL_OUT_DIR)/soc/uart/uart_rx.sv $(VERYL_OUT_DIR)/soc/uart/uart_controller.sv $(VERYL_OUT_DIR)/soc/uart/uart_regs.sv \
               $(VERYL_OUT_DIR)/soc/timer_core.sv \
               $(VERYL_OUT_DIR)/soc/sdcard_spi.sv $(VERYL_OUT_DIR)/soc/gpio_controller.sv $(VERYL_OUT_DIR)/soc/soc_rom.sv $(VERYL_OUT_DIR)/soc/soc_addr_decoder.sv \
               $(PSRAM_RTL_SRCS) $(VERYL_OUT_DIR)/soc/soc_xmem_bridge.sv $(VERYL_OUT_DIR)/soc/soc_icache.sv $(VERYL_OUT_DIR)/soc/soc_dcache.sv \
               $(VERYL_OUT_DIR)/soc/soc_top.sv $(VERYL_OUT_DIR)/soc/board_top.sv

$(SYNTH_DIR)/soc.json $(SYNTH_DIR)/soc_syn.v: $(VERYL_OUT_DIR)/.stamp $(FIRMWARE_BUILD_DIR)/firmware.hex $(SOC_RTL_SRCS) $(SYNTH_OPTS_STAMP)
	@mkdir -p $(SYNTH_DIR)
	$(YOSYS) -p "\
		read_verilog -sv $(SOC_RTL_SRCS); \
		synth_gowin -top board_top $(SYNTH_GOWIN_OPTS) -json $(SYNTH_DIR)/soc.json; \
		write_verilog -noattr $(SYNTH_DIR)/soc_syn.v; \
	"

synth-top: $(SYNTH_DIR)/soc.json

sim-gls: sim-gls-unit sim-soc-gls-fast

# nextpnr seeds, tried in parallel (scripts/run_pnr.py): the first seed to meet timing is adopted
# (else the best finished one) and recorded in pnr_seed.json. A seed finishing below
# PNR_ABORT_SLACK stops the rest (PNR_ABORT_SLACK=none: keep going); `make timing` routes every seed.
PNR_SEEDS ?= 2 3 5 7 11
# STA target for the SoC clock (board_top's PLL output, soc_pkg::CLK_HZ = 18 MHz): 1.5x.
# nextpnr's delays proved optimistic on the board: placements with a 33-39 MHz STA Fmax
# failed at 27 MHz and passed at 24 MHz (README, "Clock"). nextpnr applies --freq to the
# PLL output net as well; the 27 MHz crystal net itself only feeds the PLL.
STA_FREQ ?= 27.0
PNR_ABORT_SLACK ?= -1.5
PNR_SEEDS_STAMP := $(SYNTH_DIR)/.pnr_seeds

FORCE:

# Rewritten only when PNR_SEEDS or STA_FREQ changes, so a different seed list or target re-runs PnR
$(PNR_SEEDS_STAMP): FORCE
	@mkdir -p $(SYNTH_DIR)
	@echo "$(PNR_SEEDS) @ $(STA_FREQ)" | cmp -s - $@ || echo "$(PNR_SEEDS) @ $(STA_FREQ)" > $@

PNR_ARGS = --device GW1NR-LV9QN88PC6/I5 --vopt family=GW1N-9C --vopt cst=$(CST_FILE) --json $(SYNTH_DIR)/soc.json \
	--write $(SYNTH_DIR)/soc_pnr.json --report $(SYNTH_DIR)/soc_sta.json --freq $(STA_FREQ) --seeds $(PNR_SEEDS) \
	--seed-dir $(SYNTH_DIR)/pnr --seed-info $(SYNTH_DIR)/pnr_seed.json

$(SYNTH_DIR)/soc_pnr.json $(SYNTH_DIR)/soc_sta.json $(SYNTH_DIR)/pnr_seed.json &: $(SYNTH_DIR)/soc.json $(CST_FILE) $(PNR_SEEDS_STAMP)
	$(PYTHON) scripts/run_pnr.py $(PNR_ARGS) --abort-slack $(PNR_ABORT_SLACK)

pnr: $(SYNTH_DIR)/soc_pnr.json
	@echo "=== Routed with nextpnr seed $$($(PYTHON) -c 'import json,sys; print(json.load(open(sys.argv[1]))["seed"])' $(SYNTH_DIR)/pnr_seed.json) ==="

sta: $(SYNTH_DIR)/soc_sta.json
	@echo "=== Generating Static Timing Analysis (STA) Report (Target: $(STA_FREQ) MHz, 1.5x the 18 MHz SoC clock) ==="
	$(PYTHON) scripts/report_sta.py $(SYNTH_DIR)/soc_sta.json --freq $(STA_FREQ) --seed-info $(SYNTH_DIR)/pnr_seed.json --netlist $(SYNTH_DIR)/soc_pnr.json --strict

# Area + timing record for one RTL commit of the timing work: always routes every seed
# (--all-seeds: no early stop, not even on closure), then prints cell counts, per-seed slack and the worst path's end points and
# appends a row to build/timing/history.tsv. Leaves soc_pnr/soc_sta/pnr_seed.json consistent.
timing: $(SYNTH_DIR)/soc.json $(CST_FILE) $(PNR_SEEDS_STAMP)
	$(PYTHON) scripts/run_pnr.py $(PNR_ARGS) --all-seeds
	$(PYTHON) scripts/timing_summary.py --synth-dir $(SYNTH_DIR) --seeds $(PNR_SEEDS) --freq $(STA_FREQ) \
		--history $(BUILD_DIR)/timing/history.tsv

$(SYNTH_DIR)/pack.fs: $(SYNTH_DIR)/soc_pnr.json
	$(GOWIN_PACK) -d GW1N-9C -o $(SYNTH_DIR)/pack.fs $(SYNTH_DIR)/soc_pnr.json

bitstream: $(SYNTH_DIR)/pack.fs
	@echo "=== pack.fs routed with nextpnr seed $$($(PYTHON) -c 'import json,sys; print(json.load(open(sys.argv[1]))["seed"])' $(SYNTH_DIR)/pnr_seed.json) ==="

build-hw: $(SYNTH_DIR)/pack.fs
	@echo "=== Hardware Bitstream pack.fs Built Successfully! ==="

prog-sram: $(SYNTH_DIR)/pack.fs
	$(OPENFPGALOADER) -b tangnano9k $(SYNTH_DIR)/pack.fs

prog-flash: $(SYNTH_DIR)/pack.fs
	$(OPENFPGALOADER) -b tangnano9k -f $(SYNTH_DIR)/pack.fs

# ===== Aggregate Test Targets =====

# Every push/PR (CI). Long SoC runs are on Verilator (SIM_SOC); timings: docs/agents/sim.md,
# "Verilator".
test-sim: check lint-rtl emu-test test-isa-emu firmware test-fw-host test-fat firmware-size build-zephyr-demo build-zephyr-irq-echo zephyr-bc-lib build-micropython build-hack test-emu coverage-fw sim-lockstep build-zephyr emu-bench sim-unit sim-psram-contract coverage-fcov test-isa test-act4 test-act4-emu test-isa-waits coverage-rust sim-gls-unit test-isa-gls test-act4-gls sim-soc-fast sim-soc-fast-icarus sim-soc-mmio sim-boot sim-hack-rtl sim-sd-quirks sim-hw-flow sim-stage2 sim-zephyr-demo-rtl sim-zephyr-irq-echo-rtl synth-top sim-soc-gls-fast
	@echo "========================================================================"
	@echo "  [SIM] ALL RTL, GLS NETLIST, ISA & SOC SIMULATION TESTS PASSED!        "
	@echo "========================================================================"

# Nightly / on demand (CI schedule + workflow_dispatch): the gate-level flashing flow, the
# full flow on 4-state Icarus, the real PSRAM controller on its pin model (SoC RTL, controller
# netlist), and the unit tests with a new random seed
test-slow: sim-gls-hw-flow sim-hw-flow-icarus sim-lockstep-slow sim-zephyr-demo-gls sim-hw-suite-emu sim-psram-icarus sim-unit-random
	@echo "========================================================================"
	@echo "  [SLOW] GLS FLOW, ICARUS FLOW, PSRAM ON ICARUS & LONG LOCKSTEP PASSED!    "
	@echo "========================================================================"

test: test-sim sta
	@echo "========================================================================"
	@echo "  [TEST] ALL SIMULATION & STATIC TIMING ANALYSIS (STA) PASSED 100%!     "
	@echo "========================================================================"

test-ci: test

test-hardware: test-hw

# The demos (make apps) are put on the card by the suite; the ones that never return end with the
# bitstream loaded into SRAM again with $(OPENFPGALOADER), as prog-sram does
test-hw: firmware apps build-hw prog-sram
	@echo "=== Running Automated End-to-End Hardware Test Suite on Tang Nano 9K ==="
	$(PYTHON) scripts/test_hardware.py --loader $(OPENFPGALOADER)
	@echo "========================================================================"
	@echo "  [HW] ALL REAL TANG NANO 9K HARDWARE & SD CARD TESTS PASSED 100%!     "
	@echo "========================================================================"

# The application-developer distribution (docs/APP_DEVELOPMENT.md) in build/dist/;
# check-dist runs its demos on its own emulator, away from the repository
dist: bitstream firmware emu-py build-hack build-zephyr-demo build-zephyr build-micropython apps
	$(PYTHON) scripts/make_dist.py --out $(BUILD_DIR)/dist --micropython-dir $(MICROPY_DIR) --bc-clone-py-dir $(BC_PY_DIR)

check-dist:
	$(PYTHON) scripts/check_dist.py $(BUILD_DIR)/dist
	$(PYTHON) scripts/release_check.py selftest $(BUILD_DIR)/dist

# test-hw on a `make dist` tree (e.g. CI's vux9k-dist-<sha> artifact): nothing is rebuilt
DIST ?= $(BUILD_DIR)/dist
test-hw-dist:
	$(OPENFPGALOADER) -b tangnano9k $(DIST)/bitstream/pack.fs
	$(PYTHON) scripts/test_hardware.py --dist $(DIST) --loader $(OPENFPGALOADER)

# The upgrade from the previous release on the board, its bitstream half (the card half is
# sim/emu/test_upgrade.py): v0.3.x's pack.fs, the previous release's, then the candidate's
# (DIST), all into SRAM; the card is not written
test-hw-upgrade: prev-release
	$(PYTHON) scripts/test_hw_upgrade.py --old $(PREV_DIR) --v03 $(V03_DIR) --new $(DIST) --loader $(OPENFPGALOADER)

# The interrupt-driven UART echo on the board: put on the card and started by the second
# stage that is running (bitstream and card as test-hw left them), then the bitstream loaded
# into SRAM again
test-hw-irq-echo: apps
	$(PYTHON) scripts/hw_irq_echo.py --bin $(APPS_DIR)/IRQECHO.BIN --loader $(OPENFPGALOADER)

# The same with a `make dist` tree's IRQECHO.BIN, its pack.fs loaded afterwards (after
# test-hw-dist on the same tree)
test-hw-irq-echo-dist:
	$(PYTHON) scripts/hw_irq_echo.py --dist $(DIST) --loader $(OPENFPGALOADER)

# The noMMU Linux kernel on the board (scripts/hw_linux.py): make linux-dist's tree (LINUX=, e.g.
# CI's vux9k-linux-<sha>) put on the card in \VUX9K\LINUX\ and booted by the second stage to
# busybox's shell, timed from the bitstream's load into SRAM; the bitstream is loaded again at
# the end. HW_LINUX_FLAGS=--keep-card boots the files already on the card (the put of the whole tree takes ~9 min)
LINUX = $(LINUX_DIST)
test-hw-linux:
	$(PYTHON) scripts/hw_linux.py --linux $(LINUX) --loader $(OPENFPGALOADER) $(HW_LINUX_FLAGS)

# The same with a `make dist` tree's pack.fs (after test-hw-dist on the same tree)
test-hw-linux-dist:
	$(PYTHON) scripts/hw_linux.py --linux $(LINUX) --dist $(DIST) --loader $(OPENFPGALOADER) $(HW_LINUX_FLAGS)

# ===== Clean =====

clean:
	$(VERYL) clean
	cd firmware && $(CARGO) clean
	cd vendor/bc_clone_rs/crates/bc_zephyr 2>/dev/null && $(CARGO) clean || true
	$(MAKE) -C hack_demo clean
	rm -rf $(BUILD_DIR) ./firmware.hex ./firmware_d*.hex zephyr_workspace/app/build
