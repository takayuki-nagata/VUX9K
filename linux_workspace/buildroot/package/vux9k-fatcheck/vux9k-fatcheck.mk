################################################################################
#
# vux9k-fatcheck
#
################################################################################

# The card's check (docs/agents/linux.md, "The SD card"): init copies it from the card to /run
# and runs it when the card was not cleanly unmounted. Rust (cargo, the host's rustup toolchain
# from rust-toolchain.toml, no crates to fetch) and a C main from buildroot's toolchain (the
# userland's Makefile), as vux9k-sysmon, but the crate depends on firmware/fw_common by a
# relative path, which the rsynced copy in $(@D) can't follow: cargo builds the crate where it
# is in the source tree (the userland Makefile's CRATE_DIR), its output into $(@D)/target. So a
# change to fw_common is built on the next make linux-rootfs, as one to this package's own
# source is (its -rebuild in the Makefile's VUX9K_BR_PACKAGES)
VUX9K_FATCHECK_VERSION = 1.0
VUX9K_FATCHECK_SITE = $(BR2_EXTERNAL_VUX9K_PATH)/../userland/fatcheck
VUX9K_FATCHECK_SITE_METHOD = local
VUX9K_FATCHECK_LICENSE = MIT
VUX9K_FATCHECK_CRATE_DIR = $(BR2_EXTERNAL_VUX9K_PATH)/../userland/fatcheck
VUX9K_FATCHECK_INSTALL_IMAGES = YES
# Not the host's cargo output (make test-fatcheck-host, the Stop hook's cargo check)
VUX9K_FATCHECK_OVERRIDE_SRCDIR_RSYNC_EXCLUSIONS = --exclude target
# FLAT's stack is fixed at link time; the FAT's chunk and the cluster bitmap are static (.bss)
VUX9K_FATCHECK_FLAT_STACKSIZE = 0x2000
# The highest order of its exec's block (flthdr.sh, vux9k-bbtools'): .bss holds 72 KB
VUX9K_FATCHECK_ORDER = 5

define VUX9K_FATCHECK_BUILD_CMDS
	$(TARGET_MAKE_ENV) $(MAKE) $(TARGET_CONFIGURE_OPTS) -C $(@D) \
		CRATE_DIR=$(VUX9K_FATCHECK_CRATE_DIR) fatcheck
	sh $(BR2_EXTERNAL_VUX9K_PATH)/../userland/bbtools/flthdr.sh $(TARGET_CROSS)flthdr $(@D) \
		fatcheck:$(VUX9K_FATCHECK_ORDER) > $(@D)/flthdr.txt || { cat $(@D)/flthdr.txt; exit 1; }
endef

# On the card only (VUX9K/LINUX/BIN/): init needs it only for a card that was not cleanly
# unmounted, and the initramfs is RAM for good
VUX9K_FATCHECK_INSTALL_TARGET = NO

define VUX9K_FATCHECK_INSTALL_IMAGES_CMDS
	$(INSTALL) -D -m 0755 $(@D)/fatcheck $(BINARIES_DIR)/sd/VUX9K/LINUX/BIN/fatcheck
	$(INSTALL) -D -m 0644 $(@D)/flthdr.txt $(BINARIES_DIR)/fatcheck-flthdr.txt
endef

$(eval $(generic-package))
