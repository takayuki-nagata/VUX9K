// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

// VUX9K's init (/init in the initramfs, the kernel's first process), in place of busybox's:
// busybox init stayed in RAM as a whole copy of busybox (~370 KB, noMMU FLAT: every process
// has its own copy of its executable), which the kernel with the SD card could not spare.
// This one does without exec what the inittab and buildroot's /init script did:
//   - devtmpfs on /dev (the kernel mounts it only for a root that is not an initramfs), the
//     console on fds 0-2, proc on /proc, sysfs on /sys;
//   - the SD card's FAT32 partition on /mnt/sd, once mmc has found the card (in the
//     background, possibly after init has started: up to CARD_WAIT_MS), its files the login
//     user's; the clock set from the card's CLOCK_FILE (../common/vuxclock.h: the SoC has no
//     RTC), and the card mounted again with its time zone's offset (vfat's time_offset, which
//     a remount doesn't change), which the shell gets as TZ; before that, a card that was not cleanly unmounted (vfat's dirty bit) checked
//     by the card's FATCHECK_ON_CARD, run from a copy in /run; the user's home on it
//     (USER_HOME) created when it is missing, with SKEL's files;
//   - what the login user needs of root's: the console's tty, the LEDs' brightness and trigger
//     (chown), /proc/pagetypeinfo readable (the tests' probe; /proc/sys can't be chowned:
//     drop_caches goes through vuxctl);
//   - the login shell (-/bin/sh, which reads /etc/profile) on the console, in its own session
//     with the console as its controlling tty, as the login user USER_NAME (every id, no
//     supplementary groups) in its home when that is on the card (else in /), started again
//     when it exits (after a pause if it lived less than a second: an exec that fails would
//     loop);
//   - the system monitor (SYSMON, linux_workspace/userland/sysmon/) beside the shell, as root
//     (its reclaim writes /proc/sys/vm/drop_caches), in its own session on the console's output; started again RESTART_S later when it dies (a signal
//     other than SIGTERM or SIGINT, or a status other than 0), twice as late each time it
//     dies within a minute (up to RESTART_MAX_S), not when it was stopped (`kill <pid>`: it
//     ends with status 0); a missing SYSMON is skipped;
//   - reaping every orphan the kernel hands to it;
//   - SIGTERM (reboot), SIGUSR1 (halt) and SIGUSR2 (poweroff), which reboot, halt and poweroff
//     (linux_workspace/userland/vuxctl/, as busybox's applets did) send to process 1: every
//     process sent SIGTERM, then SIGKILL (a shell in /mnt/sd or a program from the card keeps
//     it busy) and their ends waited for, the clock kept in the card's CLOCK_FILE where there
//     is one (settime made it), sync, the card unmounted (or remounted read-only if
//     that fails), the console drained, then the reboot system call.
// Messages go to the console as "init: ..." lines. No stdio: see memprobe.

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#include "vuxclock.h"

#define CARD_DEV "/dev/mmcblk0p1"
#define CARD_DIR "/mnt/sd"
#define CARD_WAIT_MS 5000
// The card's check (linux_workspace/userland/fatcheck/): on the card, run on the whole card
// (it reads the MBR) from a copy in RAM while the card is not mounted; its exit statuses.
// sim/integration/linux_checks.py's CARD_CHECK* follow init's lines about it
#define CARD_WHOLE "/dev/mmcblk0"
#define FATCHECK_ON_CARD CARD_DIR "/VUX9K/LINUX/BIN/fatcheck"
#define FATCHECK "/run/fatcheck"
#define FATCHECK_CLEAN 0
#define FATCHECK_REPAIRED 1
#define FATCHECK_PROBLEMS 2
// FAT32's boot sector: the FAT size of FAT12/16 (0 on FAT32) and the state byte, whose bit 0
// vfat sets while the volume is mounted (FAT_STATE_DIRTY) and clears at its umount
#define FAT16_SIZE_AT 0x16
#define FAT32_STATE_AT 0x41
// The login user (linux_workspace/buildroot/board/users.txt has the same name, ids and home;
// sim/integration/linux_checks.py's USER, USER_ID, HOME and PROMPT follow them;
// docs/agents/linux.md, "Users and root"). vfat keeps no
// owners: the mount's uid and gid make every file on the card the user's, fmask and dmask 0022
// every file executable (the card's scripts) and writable by the user only; utf8: long names as
// UTF-8 (a PC's Japanese names; vfat's utf8 needs no NLS table: iocharset=utf8 is the one
// vfat's documentation advises against)
#define USER_NAME "dev"
#define USER_UID 1000
#define USER_GID 1000
#define USER_HOME CARD_DIR "/home/" USER_NAME
#define CARD_OPTIONS "uid=1000,gid=1000,fmask=0022,dmask=0022,utf8"
// The files a new home gets (board/post-build.sh): the regular files directly in it
#define SKEL "/etc/skel"
#define SHELL "/bin/sh"
#define SYSMON "/usr/sbin/sysmon"
// The LED class and its LEDs, led0 to led<LED_COUNT - 1> (linux_workspace/dts/vux9k.dts's
// gpio-leds: led0-led5)
#define LEDS_DIR "/sys/class/leds"
#define LED_COUNT 6
// The first restart's delay, doubled after each end that came within RESTART_RESET_S of its
// start (an exec that fails, a program that can't run here), up to RESTART_MAX_S
#define RESTART_S 5
#define RESTART_MAX_S 320
#define RESTART_RESET_S 60
// How long init waits for the processes it killed to end before it goes on (one stuck in the
// card's I/O would otherwise keep it from the umount)
#define KILL_WAIT_MS 2000

// The shell's TZ, from the card's CLOCK_FILE ("TZ=IST-5:30" for 330 minutes east of UTC named
// IST: POSIX names the offset west); empty without one. The longest, "TZ=<+0530>-5:30", 16 bytes
static char tz_env[24];

static volatile sig_atomic_t stop_signal;
static volatile sig_atomic_t alarm_rang;
// The signal mask init's children start with: init blocks the signals it waits for, so that
// one can't come between its check of their flags and its sleep (sigsuspend)
static sigset_t child_mask;

// One line, in one write: the console interleaves other processes' writes (the shell's prompt)
// between separate ones
static void say(const char *a, const char *b) {
    char line[160];
    size_t n = 0;
    const char *parts[] = {"init: ", a, b ? b : "", "\n"};
    for (size_t i = 0; i < sizeof parts / sizeof parts[0]; i++) {
        size_t len = strlen(parts[i]);
        if (len > sizeof line - 1 - n) {
            len = sizeof line - 1 - n;
        }
        memcpy(line + n, parts[i], len);
        n += len;
    }
    if (line[n - 1] != '\n') {
        line[n - 1] = '\n';
    }
    write(2, line, n);
}

static void sleep_ms(long ms) {
    struct timespec t = {ms / 1000, (ms % 1000) * 1000000L};
    while (nanosleep(&t, &t) < 0 && errno == EINTR && !stop_signal) {
    }
}

// Milliseconds since boot, wrapping (unsigned): compare differences only
static unsigned long now_ms(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (unsigned long)t.tv_sec * 1000UL + (unsigned long)t.tv_nsec / 1000000UL;
}

static void console_on_stdio(void) {
    int fd = open("/dev/console", O_RDWR | O_NOCTTY);
    if (fd < 0) {
        return;
    }
    for (int i = 0; i < 3; i++) {
        if (fd != i) {
            dup2(fd, i);
        }
    }
    if (fd > 2) {
        close(fd);
    }
}

// One record of getdents64 (the kernel's struct linux_dirent64): opendir/readdir would bring
// libc's malloc into init, which stays in RAM for good
struct dirent64_record {
    uint64_t ino;
    int64_t off;
    unsigned short reclen;
    unsigned char type;
    char name[];
};

// from copied to the new file to with mode (O_EXCL: never over a file that exists); 0, or -1
// with errno
static int copy_file(const char *from, const char *to, mode_t mode) {
    int in = open(from, O_RDONLY);
    if (in < 0) {
        return -1;
    }
    int out = open(to, O_WRONLY | O_CREAT | O_EXCL, mode);
    if (out < 0) {
        int err = errno;
        close(in);
        errno = err;
        return -1;
    }
    char buf[512];
    ssize_t n;
    int ret = 0;
    while ((n = read(in, buf, sizeof buf)) > 0) {
        for (ssize_t done = 0; done < n;) {
            ssize_t w = write(out, buf + done, (size_t)(n - done));
            if (w <= 0) {
                n = -1;
                break;
            }
            done += w;
        }
        if (n < 0) {
            break;
        }
    }
    if (n < 0) {
        ret = -1;
    }
    int err = errno;
    close(in);
    if (close(out) < 0) {
        ret = -1;
    } else {
        errno = err;
    }
    return ret;
}

// Whether the card's partition was not cleanly unmounted: a FAT32 boot sector (its signature,
// no FAT12/16 size) with vfat's dirty bit set
static int card_dirty(void) {
    unsigned char boot[512];
    int fd = open(CARD_DEV, O_RDONLY);
    if (fd < 0) {
        return 0;
    }
    ssize_t n = pread(fd, boot, sizeof boot, 0);
    close(fd);
    return n == (ssize_t)sizeof boot && boot[510] == 0x55 && boot[511] == 0xAA &&
           !boot[FAT16_SIZE_AT] && !boot[FAT16_SIZE_AT + 1] && (boot[FAT32_STATE_AT] & 1);
}

// The check of a card that was not cleanly unmounted (docs/agents/linux.md, "The SD card"):
// FATCHECK_ON_CARD copied to FATCHECK from the card mounted read-only, the card unmounted (the
// check writes the device, which no mount may cache), the copy run on the whole card and
// removed. Its lines go to the console, then init's line with its outcome. Before init blocks
// any signal: the child starts with none blocked and SIGTERM's default (execve resets
// handlers), SIGINT and SIGHUP ignored (^C on the console can't cut a repair short)
static void check_card(void) {
    say("card not cleanly unmounted, checking", 0);
    if (mount(CARD_DEV, CARD_DIR, "vfat", MS_RDONLY, CARD_OPTIONS) < 0) {
        say("card check skipped, " CARD_DEV " not mounted read-only: ", strerror(errno));
        return;
    }
    unlink(FATCHECK);
    int copied = copy_file(FATCHECK_ON_CARD, FATCHECK, 0700), err = errno;
    if (umount2(CARD_DIR, 0) < 0) {
        say("card check skipped, " CARD_DIR " not unmounted: ", strerror(errno));
        unlink(FATCHECK);
        return;
    }
    if (copied < 0) {
        unlink(FATCHECK);
        if (err == ENOENT) {
            say("fatcheck not on the card (VUX9K/LINUX/BIN/fatcheck)", 0);
        } else {
            say("fatcheck not copied from the card: ", strerror(err));
        }
        return;
    }
    int status = -1;
    pid_t pid = vfork();
    if (pid == 0) {
        static char *const argv[] = {"fatcheck", CARD_WHOLE, 0};
        static char *const envp[] = {0};
        execve(FATCHECK, argv, envp);
        write(2, "init: cannot run " FATCHECK "\n", sizeof "init: cannot run " FATCHECK "\n" - 1);
        _exit(127);
    }
    if (pid < 0) {
        say("cannot start " FATCHECK ": ", strerror(errno));
    }
    while (pid > 0 && waitpid(pid, &status, 0) < 0 && errno == EINTR) {
    }
    unlink(FATCHECK);
    int code = pid > 0 && WIFEXITED(status) ? WEXITSTATUS(status) : -1;
    if (code == FATCHECK_CLEAN) {
        say("card check: clean", 0);
    } else if (code == FATCHECK_REPAIRED) {
        say("card check: repaired", 0);
    } else if (code == FATCHECK_PROBLEMS) {
        say("card check: problems, run fsck.fat on a PC", 0);
    } else {
        say("card check: failed", 0);
    }
}

// Whether the card is mounted
static int mount_card(void) {
    struct stat st;
    unsigned long start = now_ms();
    while (stat(CARD_DEV, &st) < 0 || !S_ISBLK(st.st_mode)) {
        if (now_ms() - start >= CARD_WAIT_MS) {
            say("no card (" CARD_DEV ")", 0);
            return 0;
        }
        sleep_ms(100);
    }
    if (card_dirty()) {
        check_card();
    }
    if (mount(CARD_DEV, CARD_DIR, "vfat", 0, CARD_OPTIONS) < 0) {
        say(CARD_DEV " not mounted: ", strerror(errno));
        return 0;
    }
    say(CARD_DEV " mounted on " CARD_DIR, 0);
    return 1;
}

// "TZ=NAME-H[:MM]" for offset_min east of UTC into tz_env. NAME is the time zone's from the
// card (date's %Z); without one, the offset's as tzdata names a zone without an abbreviation
// ("<+09>", "<-0330>": uClibc's tzset takes the quoted form), or UTC for 0
static void set_tz(int32_t offset_min, const char *name) {
    char *e = tz_env;
    int32_t m = offset_min < 0 ? -offset_min : offset_min;
    memcpy(e, "TZ=", 3);
    e += 3;
    if (name[0]) {
        size_t n = strlen(name);
        memcpy(e, name, n);
        e += n;
    } else if (!offset_min) {
        memcpy(e, "UTC", 3);
        e += 3;
    } else {
        *e++ = '<';
        *e++ = offset_min > 0 ? '+' : '-';
        *e++ = (char)('0' + m / 600);
        *e++ = (char)('0' + m / 60 % 10);
        if (m % 60) {
            *e++ = (char)('0' + m % 60 / 10);
            *e++ = (char)('0' + m % 10);
        }
        *e++ = '>';
    }
    *e++ = offset_min > 0 ? '-' : '+';
    e = vux_put_int(e, m / 60);
    if (m % 60) {
        *e++ = ':';
        *e++ = (char)('0' + m % 60 / 10);
        *e++ = (char)('0' + m % 10);
        *e = 0;
    }
}

// The clock from the mounted card's CLOCK_FILE, when it has one: its EPOCH, plus the ticks of
// mtime since its MTIME when there was only a soft reset between (mtime counted on), to the
// tick (save_clock keeps MTIME at EPOCH's whole second), and the card mounted again with the
// file's offset. A card without the file (no settime yet) leaves the clock at 1970 and the
// mount as it is; an unreadable one (a cut while settime first made it; later writes go over
// it in place) too, until settime writes it again. Whether the card is still
// mounted (a mount with the offset and the plain one both failing leave it unmounted)
static int restore_clock(void) {
    struct vux_clock c;
    if (vux_clock_read(&c) < 0) {
        if (errno != ENOENT) {
            say("clock not set, " CLOCK_FILE " unreadable: run settime", 0);
        }
        return 1;
    }
    uint64_t now = vux_mtime();
    uint32_t hz = vux_timebase();
    char num[24];
    int64_t added = -1, nsec = 0;
    if (hz && now >= c.mtime) {
        uint64_t ticks = now - c.mtime;
        added = (int64_t)(ticks / hz);
        nsec = (int64_t)(ticks % hz * 1000000000ull / hz);
    }
    if (vux_set_time(c.epoch + (added > 0 ? added : 0), nsec) < 0) {
        say("clock not set: ", strerror(errno));
        return 1;
    }
    if (added >= 0) {
        vux_put_int(num, added);
        say("clock from the card, +", num);
    } else {
        say("clock from the card, as last saved", 0);
    }
    set_tz(c.offset_min, c.name);
    if (!c.offset_min) {
        return 1;
    }
    char options[sizeof CARD_OPTIONS + 24] = CARD_OPTIONS ",time_offset=";
    vux_put_int(options + sizeof CARD_OPTIONS + 12, c.offset_min);
    // The partition held open across the two: the umount is otherwise its last close, which
    // drops its page cache (block/bdev.c, blkdev_flush_mapping), and every directory and FAT
    // sector read so far comes from the card again (+7 s to the prompt on the board)
    int hold = open(CARD_DEV, O_RDONLY);
    int mounted = 1;
    if (umount2(CARD_DIR, 0) < 0) {
        say(CARD_DIR " not unmounted for the time zone: ", strerror(errno));
    } else if (mount(CARD_DEV, CARD_DIR, "vfat", 0, options) < 0) {
        say(CARD_DEV " not mounted with the time zone: ", strerror(errno));
        if (mount(CARD_DEV, CARD_DIR, "vfat", 0, CARD_OPTIONS) < 0) {
            say(CARD_DEV " not mounted: ", strerror(errno));
            mounted = 0;
        }
    }
    if (hold >= 0) {
        close(hold);
    }
    return mounted;
}

// The clock kept in the card's CLOCK_FILE, with the offset it has, where there is a readable
// one: a card that never had settime gets none (a time from 1970 is no use to the next boot).
// MTIME is back-dated to the start of EPOCH's second, so that restore_clock loses no fraction
static void save_clock(void) {
    struct vux_clock c;
    if (vux_clock_read(&c) < 0) {
        return;
    }
    // The timebase first: its read (sysfs) between the two would back-date MTIME too little
    uint64_t hz = vux_timebase();
    int64_t nsec;
    c.epoch = vux_get_time(&nsec);
    c.mtime = vux_mtime() - (uint64_t)nsec * hz / 1000000000ull;
    if (vux_clock_write(&c, 0) < 0) {
        say("clock not kept: ", strerror(errno));
    }
}

// The login user's home on the card, when it has none: CARD_DIR/home and USER_HOME made, and
// SKEL's regular files copied into it. A card from a PC or the stages has no home; an existing
// one is left as it is. Only on the mounted card: the initramfs' empty USER_HOME, which
// buildroot's mkusers makes under the mount point, is hidden while the card is mounted
static void make_home(void) {
    if (mkdir(CARD_DIR "/home", 0755) < 0 && errno != EEXIST) {
        say("cannot create " CARD_DIR "/home: ", strerror(errno));
        return;
    }
    if (mkdir(USER_HOME, 0755) < 0) {
        if (errno != EEXIST) {
            say("cannot create " USER_HOME ": ", strerror(errno));
        }
        return;
    }
    // One line either way: the home with every file of SKEL, or what is missing from it
    int skel = open(SKEL, O_RDONLY | O_DIRECTORY);
    if (skel < 0) {
        say(USER_HOME " made, " SKEL " not read: ", strerror(errno));
        return;
    }
    // The first file not copied, and whether the directory's read failed
    char failed[96] = "";
    int read_err = 0;
    // The records are 8-byte aligned in the buffer, as the kernel writes them
    uint64_t buf[64];
    long n;
    while ((n = syscall(SYS_getdents64, skel, buf, sizeof buf)) > 0) {
        for (long at = 0; at < n;) {
            const struct dirent64_record *d = (const void *)((const char *)buf + at);
            at += d->reclen;
            char from[96], to[96];
            size_t len = strlen(d->name);
            if (d->type != DT_REG || len > sizeof from - sizeof SKEL - 1 ||
                len > sizeof to - sizeof USER_HOME - 1) {
                continue;
            }
            memcpy(from, SKEL "/", sizeof SKEL);
            memcpy(from + sizeof SKEL, d->name, len + 1);
            memcpy(to, USER_HOME "/", sizeof USER_HOME);
            memcpy(to + sizeof USER_HOME, d->name, len + 1);
            if (copy_file(from, to, 0644) < 0 && !failed[0]) {
                memcpy(failed, from, sizeof failed);
            }
        }
    }
    if (n < 0) {
        read_err = errno;
    }
    close(skel);
    if (read_err) {
        say(USER_HOME " made, " SKEL " not read in full: ", strerror(read_err));
    } else if (failed[0]) {
        say(USER_HOME " made, not copied (the first): ", failed);
    } else {
        say("created " USER_HOME, 0);
    }
}

// What the login user needs of root's files: the console's tty (as login gives a user its
// terminal: the shell's own descriptors are open already, but a program that opens the tty
// again needs it), the LEDs' brightness and trigger (ledctl, sysmon's bar from the user's
// sysmon, MicroPython's LED scripts), /proc/pagetypeinfo readable (0400 from the kernel; the
// tests read it with the shell's builtins). The block devices stay root's (root dd), as
// /proc/sys/vm/drop_caches does: /proc/sys refuses chown and chmod (proc_sys_setattr), so the
// user drops the caches through vuxctl
static void give_to_user(const char *path) {
    if (chown(path, USER_UID, USER_GID) < 0 && errno != ENOENT) {
        say("cannot give to " USER_NAME ": ", path);
    }
}

// The LED's file leaf in the LED's directory led (ledN: the class's links), by fchownat: one
// short walk instead of the whole path's, through sysfs' links, for each file
static void give_led_file(int led, const char *name, const char *leaf) {
    if (fchownat(led, leaf, USER_UID, USER_GID, 0) < 0 && errno != ENOENT) {
        char path[48] = LEDS_DIR "/";
        size_t n = sizeof LEDS_DIR;
        memcpy(path + n, name, 4);
        path[n + 4] = '/';
        memcpy(path + n + 5, leaf, strlen(leaf) + 1);
        say("cannot give to " USER_NAME ": ", path);
    }
}

static void user_files(void) {
    give_to_user("/dev/console");
    give_to_user("/dev/ttyLXU0");
    // The device tree's LEDs only (a walk to one that doesn't exist costs as much as one that
    // does), each directory opened once from the class's, its two files chowned through it
    int leds = open(LEDS_DIR, O_RDONLY | O_DIRECTORY);
    for (int i = 0; leds >= 0 && i < LED_COUNT; i++) {
        char name[] = "led0";
        name[3] = (char)('0' + i);
        int led = openat(leds, name, O_RDONLY | O_DIRECTORY);
        if (led < 0) {
            continue;
        }
        give_led_file(led, name, "brightness");
        give_led_file(led, name, "trigger");
        close(led);
    }
    if (leds >= 0) {
        close(leds);
    }
    if (chmod("/proc/pagetypeinfo", 0444) < 0 && errno != ENOENT) {
        say("cannot chmod /proc/pagetypeinfo: ", strerror(errno));
    }
}

// Whether the login user's home is on the card (a directory on another device than /'s):
// without the card, USER_HOME is the initramfs' empty directory under the mount point (RAM,
// lost at a reset), and the shell starts in / instead
static int home_on_card(void) {
    struct stat home, root;
    return stat(USER_HOME, &home) == 0 && S_ISDIR(home.st_mode) && stat("/", &root) == 0 &&
           home.st_dev != root.st_dev;
}

static pid_t start_shell(void) {
    int in_home = home_on_card();
    // TZ last, when the card's clock gave one (set here: the vfork'd child only execs)
    static char *envp[] = {"HOME=" USER_HOME,
                           "PATH=/sbin:/usr/sbin:/bin:/usr/bin",
                           "SHELL=" SHELL,
                           "USER=" USER_NAME,
                           "LOGNAME=" USER_NAME,
                           "TERM=linux",
                           0,
                           0};
    envp[6] = tz_env[0] ? tz_env : 0;
    pid_t pid = vfork();
    if (pid == 0) {
        static char *const argv[] = {"-sh", 0};
        // init ignores these; the shell and its programs must not (SIG_IGN survives execve,
        // as does the signal mask)
        signal(SIGINT, SIG_DFL);
        signal(SIGHUP, SIG_DFL);
        sigprocmask(SIG_SETMASK, &child_mask, 0);
        setsid();
        int fd = open("/dev/console", O_RDWR);
        if (fd >= 0) {
            ioctl(fd, TIOCSCTTY, 0);
            for (int i = 0; i < 3; i++) {
                dup2(fd, i);
            }
            if (fd > 2) {
                close(fd);
            }
        }
        // The login user in every id (the controlling tty taken as root above), without root's
        // supplementary groups; never a root shell when that fails. setgroups by its system
        // call: uClibc's on riscv32 (no setgroups32) mallocs a copy of the list after a check
        // against sysconf, whose object reads /proc with opendir and stdio (config_read); it
        // doubled init's size to ~27 KB
        if (syscall(SYS_setgroups, 0, 0) < 0 || setgid(USER_GID) < 0 || setuid(USER_UID) < 0) {
            write(2, "init: cannot become " USER_NAME "\n", sizeof "init: cannot become " USER_NAME "\n" - 1);
            _exit(126);
        }
        if (!in_home || chdir(USER_HOME) < 0) {
            chdir("/");
        }
        execve(SHELL, argv, envp);
        // No block of contiguous pages for busybox's copy, typically
        write(2, "init: cannot run " SHELL "\n", sizeof "init: cannot run " SHELL "\n" - 1);
        _exit(127);
    }
    if (pid < 0) {
        say("cannot start " SHELL ": ", strerror(errno));
    }
    return pid;
}

// The daemon in its own session (no signals from the console's keys), stdin /dev/null, its
// output on the console; -1 if vfork failed, -2 if there is no SYSMON
static pid_t start_sysmon(void) {
    if (access(SYSMON, X_OK) < 0) {
        return -2;
    }
    pid_t pid = vfork();
    if (pid == 0) {
        static char *const argv[] = {"sysmon", 0};
        static char *const envp[] = {"PATH=/sbin:/usr/sbin:/bin:/usr/bin", 0};
        signal(SIGINT, SIG_DFL);
        signal(SIGHUP, SIG_DFL);
        sigprocmask(SIG_SETMASK, &child_mask, 0);
        setsid();
        int fd = open("/dev/null", O_RDONLY);
        if (fd > 0) {
            dup2(fd, 0);
            close(fd);
        }
        execve(SYSMON, argv, envp);
        write(2, "init: cannot run " SYSMON "\n", sizeof "init: cannot run " SYSMON "\n" - 1);
        _exit(127);
    }
    if (pid < 0) {
        say("cannot start " SYSMON ": ", strerror(errno));
    }
    return pid;
}

// n in decimal, in buf (12 bytes)
static const char *decimal(char *buf, unsigned n) {
    char *p = buf + 11;
    *p = 0;
    do {
        *--p = (char)('0' + n % 10);
        n /= 10;
    } while (n);
    return p;
}

// The daemon's end: whether init starts it again (it died, or its exec failed)
static int sysmon_died(int status) {
    char num[12];
    int n = WIFSIGNALED(status) ? WTERMSIG(status) : WEXITSTATUS(status);
    if (WIFEXITED(status) && n == 0) {
        say(SYSMON " stopped", 0);
        return 0;
    }
    say(WIFSIGNALED(status) ? SYSMON " killed by signal " : SYSMON " exited with status ",
        decimal(num, (unsigned)n));
    return 1;
}

// Restarts the daemon after delay seconds: its message, and the alarm that ends init's wait
static void restart_sysmon_in(unsigned delay) {
    char line[48] = "restarting " SYSMON " in ", num[12];
    size_t n = strlen(line);
    const char *d = decimal(num, delay);
    memcpy(line + n, d, strlen(d));
    memcpy(line + n + strlen(d), " s", 3);
    say(line, 0);
    alarm(delay);
}

static void on_child(int sig) {
    (void)sig;
}

static void on_stop(int sig) {
    stop_signal = sig;
}

static void on_alarm(int sig) {
    (void)sig;
    alarm_rang = 1;
}

static void stop(void) {
    int how = stop_signal == SIGUSR1   ? RB_HALT_SYSTEM
              : stop_signal == SIGUSR2 ? RB_POWER_OFF
                                       : RB_AUTOBOOT;
    say("stopping every process", 0);
    kill(-1, SIGTERM);
    sleep_ms(1000);
    kill(-1, SIGKILL);
    // Every process gone before init writes again: the login shell, a session leader with the
    // console as its controlling tty, hangs the tty up as it ends, which flushes what the tty
    // holds (the emulator lost the line below so, when the shell ended after it was written)
    for (unsigned waited = 0; waited < KILL_WAIT_MS; waited += 50) {
        pid_t pid;
        while ((pid = waitpid(-1, 0, WNOHANG)) > 0) {
        }
        if (pid < 0) {  // ECHILD: none left
            break;
        }
        sleep_ms(50);
    }
    save_clock();
    say("syncing, unmounting " CARD_DIR, 0);
    sync();
    if (umount2(CARD_DIR, 0) < 0 && errno != EINVAL) {
        say(CARD_DIR " not unmounted: ", strerror(errno));
        if (mount(0, CARD_DIR, 0, MS_REMOUNT | MS_RDONLY, 0) < 0) {
            say(CARD_DIR " not remounted read-only: ", strerror(errno));
        }
    }
    sync();
    // The console's output first: liteuart sends what the tty holds on its poll timer (HZ),
    // and the reboot's soft reset (syscon-reboot) would cut the lines above short
    tcdrain(1);
    reboot(how);
    for (;;) {
        pause();
    }
}

int main(void) {
    struct sigaction sa;
    memset(&sa, 0, sizeof sa);
    sa.sa_handler = on_stop;
    sigaction(SIGTERM, &sa, 0);
    sigaction(SIGUSR1, &sa, 0);
    sigaction(SIGUSR2, &sa, 0);
    sa.sa_handler = on_alarm;
    sigaction(SIGALRM, &sa, 0);
    // A handler, so that a child's end ends sigsuspend (SIGCHLD's default is to ignore it)
    sa.sa_handler = on_child;
    sigaction(SIGCHLD, &sa, 0);
    signal(SIGINT, SIG_IGN);
    signal(SIGHUP, SIG_IGN);

    if (mount("devtmpfs", "/dev", "devtmpfs", 0, 0) < 0 && errno != EBUSY) {
        // stderr may not reach the console yet: no message
    }
    console_on_stdio();
    if (mount("proc", "/proc", "proc", 0, 0) < 0) {
        say("/proc not mounted: ", strerror(errno));
    }
    // The LED class and the GPIO chips' names (sysmon, the shell's echo > .../brightness)
    if (mount("sysfs", "/sys", "sysfs", 0, 0) < 0) {
        say("/sys not mounted: ", strerror(errno));
    }
    if (mount_card() && restore_clock()) {
        make_home();
    }
    user_files();

    // The signals init waits for stay blocked but in sigsuspend, which takes them atomically:
    // a flag is checked, then init sleeps, and a signal between the two still wakes it
    sigset_t waited;
    sigemptyset(&waited);
    sigaddset(&waited, SIGTERM);
    sigaddset(&waited, SIGUSR1);
    sigaddset(&waited, SIGUSR2);
    sigaddset(&waited, SIGALRM);
    sigaddset(&waited, SIGCHLD);
    sigprocmask(SIG_BLOCK, &waited, &child_mask);

    unsigned delay = RESTART_S;
    unsigned long sysmon_started = now_ms();
    pid_t sysmon = start_sysmon();
    if (sysmon == -1) {
        restart_sysmon_in(delay);
    }
    for (;;) {
        unsigned long started = now_ms();
        pid_t shell = start_shell();
        for (;;) {
            if (stop_signal) {
                stop();
            }
            if (alarm_rang) {
                alarm_rang = 0;
                sysmon_started = now_ms();
                sysmon = start_sysmon();
                if (sysmon == -1) {
                    restart_sysmon_in(delay);
                }
            }
            int status;
            pid_t pid = waitpid(-1, &status, WNOHANG);
            if (pid == 0) {
                sigsuspend(&child_mask);
                continue;
            }
            if (pid < 0) {
                if (errno == ECHILD) {
                    break;
                }
                continue;
            }
            if (pid == shell) {
                break;
            }
            if (pid == sysmon) {
                sysmon = -1;
                if (sysmon_died(status)) {
                    if (now_ms() - sysmon_started >= RESTART_RESET_S * 1000UL) {
                        delay = RESTART_S;
                    }
                    restart_sysmon_in(delay);
                    delay = delay * 2 > RESTART_MAX_S ? RESTART_MAX_S : delay * 2;
                }
            }
        }
        if (now_ms() - started < 1000) {
            sleep_ms(1000);
        }
    }
}
