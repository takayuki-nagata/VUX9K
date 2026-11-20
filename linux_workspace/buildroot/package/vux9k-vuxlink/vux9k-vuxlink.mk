################################################################################
#
# vux9k-vuxlink
#
################################################################################

# A file between Linux and the host over the console (docs/agents/linux.md, "vuxlink"). Built
# as vux9k-fatcheck is: Rust (cargo, the host's rustup toolchain from rust-toolchain.toml, no
# crates to fetch) that depends on firmware/fw_common by a relative path, so cargo builds the
# crate where it is in the source tree (the userland Makefile's CRATE_DIR), its output into
# $(@D)/target, and a C main from buildroot's toolchain
VUX9K_VUXLINK_VERSION = 1.0
VUX9K_VUXLINK_SITE = $(BR2_EXTERNAL_VUX9K_PATH)/../userland/vuxlink
VUX9K_VUXLINK_SITE_METHOD = local
VUX9K_VUXLINK_LICENSE = MIT
VUX9K_VUXLINK_CRATE_DIR = $(BR2_EXTERNAL_VUX9K_PATH)/../userland/vuxlink
VUX9K_VUXLINK_INSTALL_IMAGES = YES
# Not the host's cargo output (make test-vuxlink-host, the Stop hook's cargo check)
VUX9K_VUXLINK_OVERRIDE_SRCDIR_RSYNC_EXCLUSIONS = --exclude target
# FLAT's stack is fixed at link time: the console's buffer and a block each way are on it
VUX9K_VUXLINK_FLAT_STACKSIZE = 0x2000
# The highest order of its exec's block (flthdr.sh, vux9k-bbtools')
VUX9K_VUXLINK_ORDER = 5

define VUX9K_VUXLINK_BUILD_CMDS
	$(TARGET_MAKE_ENV) $(MAKE) $(TARGET_CONFIGURE_OPTS) -C $(@D) \
		CRATE_DIR=$(VUX9K_VUXLINK_CRATE_DIR) vuxlink
	sh $(BR2_EXTERNAL_VUX9K_PATH)/../userland/bbtools/flthdr.sh $(TARGET_CROSS)flthdr $(@D) \
		vuxlink:$(VUX9K_VUXLINK_ORDER) > $(@D)/flthdr.txt || { cat $(@D)/flthdr.txt; exit 1; }
endef

# On the card only (VUX9K/LINUX/BIN/, on the login shell's PATH): the initramfs is RAM for good
VUX9K_VUXLINK_INSTALL_TARGET = NO

define VUX9K_VUXLINK_INSTALL_IMAGES_CMDS
	$(INSTALL) -D -m 0755 $(@D)/vuxlink $(BINARIES_DIR)/sd/VUX9K/LINUX/BIN/vuxlink
	$(INSTALL) -D -m 0644 $(@D)/flthdr.txt $(BINARIES_DIR)/vuxlink-flthdr.txt
endef

$(eval $(generic-package))
