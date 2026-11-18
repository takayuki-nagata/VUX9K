################################################################################
#
# vux9k-vuxctl
#
################################################################################

# This tree's setuid helper (linux_workspace/userland/vuxctl/), in the initramfs: the login
# user's reboot, halt and poweroff (busybox's applets are off, board/busybox.config), root, and
# vuxctl drop/sysmon
VUX9K_VUXCTL_VERSION = 1.0
VUX9K_VUXCTL_SITE = $(BR2_EXTERNAL_VUX9K_PATH)/../userland/vuxctl
VUX9K_VUXCTL_SITE_METHOD = local
VUX9K_VUXCTL_LICENSE = MIT
VUX9K_VUXCTL_FLAT_STACKSIZE = 0x2000
# Installed after busybox, so that its links replace any busybox left in the target directory
# from a build with those applets (buildroot keeps it between builds)
VUX9K_VUXCTL_DEPENDENCIES = busybox

define VUX9K_VUXCTL_BUILD_CMDS
	$(TARGET_MAKE_ENV) $(MAKE) $(TARGET_CONFIGURE_OPTS) -C $(@D) vuxctl
endef

# Its other names are hard links, not symbolic ones: in the initramfs (ramfs) a symbolic link's
# target takes a page of its own (page_symlink), 4 KB of RAM for good each, where a hard link is
# a directory entry. The cpio keeps them (buildroot's rsync -H, cpio's newc), and the kernel's
# unpacking links them (init/initramfs.c, maybe_link). ln -f replaces the symbolic links an
# earlier build left in the target directory
define VUX9K_VUXCTL_INSTALL_TARGET_CMDS
	$(INSTALL) -D -m 0755 $(@D)/vuxctl $(TARGET_DIR)/usr/sbin/vuxctl
	ln -f $(TARGET_DIR)/usr/sbin/vuxctl $(TARGET_DIR)/sbin/reboot
	ln -f $(TARGET_DIR)/usr/sbin/vuxctl $(TARGET_DIR)/sbin/halt
	ln -f $(TARGET_DIR)/usr/sbin/vuxctl $(TARGET_DIR)/sbin/poweroff
	ln -f $(TARGET_DIR)/usr/sbin/vuxctl $(TARGET_DIR)/usr/bin/root
endef

# vuxctl setuid root, run by root and the group dev only (board/users.txt: gid 1000). And
# busybox without the setuid bit buildroot's busybox.mk gives it (BUSYBOX_PERMISSIONS, 4755):
# with it, and busybox's FEATURE_SUID off, every applet ran with the effective id root, the
# login user's shell too. makedevs applies the table's lines in order, and this package's come
# after busybox's: buildroot evaluates its own package/*/*.mk before an external tree's
# (Makefile: `include $(sort $(wildcard package/*/*.mk))`, then BR2_EXTERNAL_MKS), and each
# package appends its PERMISSIONS to the table as it is evaluated (package/pkg-generic.mk)
define VUX9K_VUXCTL_PERMISSIONS
	/usr/sbin/vuxctl f 4750 0 1000 - - - - -
	/bin/busybox f 755 0 0 - - - - -
endef

$(eval $(generic-package))
