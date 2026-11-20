// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

// The wall clock kept on the card (docs/agents/linux.md, "Time"). The SoC has no RTC: Linux's
// clock starts at 1970 at every boot. The card's CLOCK_FILE holds one line,
//   EPOCH OFFSET MTIME [NAME]
// the time in seconds since 1970 (UTC), the time zone's offset east of UTC in minutes (vfat's
// time_offset, the shell's TZ), the CLINT's mtime when EPOCH was taken, and the time zone's
// name (the host's abbreviation, JST: the name date's %Z shows; without one, init names the
// zone by its offset, as tzdata does a zone without an abbreviation). vuxctl's settime
// writes it (vux_tool linux-time types that command), init writes it again at a reboot, halt or
// poweroff and reads it at boot: an mtime at or past the saved one means only a soft reset came
// between the two (it keeps the CLINT counting), and the ticks since are added; a lower one
// means the board lost power or its bitstream was loaded again, and the clock starts at EPOCH.
// Shared by init and vuxctl (their packages put this directory on the include path). No stdio:
// both stay small (vuxctl.c's header).

#ifndef VUXCLOCK_H
#define VUXCLOCK_H

#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

#define CLOCK_FILE "/mnt/sd/VUX9K/LINUX/CLOCK"
// Every write is this long (the line padded with spaces before its newline) and goes over the
// file in place: after the first, no cluster is allocated or freed and the size stays, so a
// cut leaves the old sector or the new one. Not a new file renamed over it: vfat's rename
// writes the old entry's slot and removes the new one's in two writes, and a cut between them
// leaves two files on one cluster (fs/fat/namei_vfat.c, vfat_rename)
#define CLOCK_LEN 48
// mtime's frequency: the device tree's (linux_workspace/dts/vux9k.dts), a big-endian cell
#define TIMEBASE_FILE "/sys/firmware/devicetree/base/cpus/timebase-frequency"
// The CLINT's mtime (fw_common::map::MTIME_LO/MTIME_HI; docs/agents/sync-points.md, the CLINT's
// row). noMMU: a process reads the physical address, and the CPU has no PMP, so U-mode reaches
// the CLINT as M-mode does. The ticks of the clock, not the kernel's: the kernel's clocks start
// at its boot
#define MTIME_LO_ADDR 0x2000BFF8u
#define MTIME_HI_ADDR 0x2000BFFCu
// The offsets settime takes, in minutes (UTC-12:00 to UTC+14:00)
#define OFFSET_MIN_LOWEST (-12 * 60)
#define OFFSET_MIN_HIGHEST (14 * 60)
// A time zone's name: ASCII letters, as POSIX's TZ takes one unquoted, at least 3 and at most
// uClibc's TZNAME_MAX (_POSIX_TZNAME_MAX, 6: a longer one makes uClibc's tzset take the whole
// TZ as UTC). vux_tool's LINUX_ZONE_NAME is the same
#define ZONE_NAME_MIN 3
#define ZONE_NAME_MAX 6

struct vux_clock {
    int64_t epoch;
    int32_t offset_min;
    uint64_t mtime;
    char name[ZONE_NAME_MAX + 1];  // empty: none
};

// The length of the zone name at s, which ends at a NUL, a space or a newline; 0 when it isn't one
static inline int vux_zone_name_len(const char *s) {
    int n = 0;
    while ((s[n] >= 'A' && s[n] <= 'Z') || (s[n] >= 'a' && s[n] <= 'z')) {
        if (++n > ZONE_NAME_MAX) {
            return 0;
        }
    }
    if (n < ZONE_NAME_MIN || (s[n] && s[n] != ' ' && s[n] != '\n')) {
        return 0;
    }
    return n;
}

// riscv32's 64-bit time system calls; a 64-bit host (a syntax check) has only the plain ones,
// which take the same struct there
#if !defined(SYS_clock_settime64) && defined(__NR_clock_settime64)
#define SYS_clock_settime64 __NR_clock_settime64
#define SYS_clock_gettime64 __NR_clock_gettime64
#elif !defined(SYS_clock_settime64) && __SIZEOF_LONG__ == 8
#define SYS_clock_settime64 SYS_clock_settime
#define SYS_clock_gettime64 SYS_clock_gettime
#endif

// The kernel's struct __kernel_timespec: riscv32 has only the 64-bit time system calls
struct vux_timespec64 {
    int64_t sec;
    int64_t nsec;
};

static inline uint64_t vux_mtime(void) {
    volatile uint32_t *lo = (volatile uint32_t *)MTIME_LO_ADDR;
    volatile uint32_t *hi = (volatile uint32_t *)MTIME_HI_ADDR;
    uint32_t h, l;
    do {
        h = *hi;
        l = *lo;
    } while (h != *hi);
    return (uint64_t)h << 32 | l;
}

// CLOCK_REALTIME by the 64-bit system calls themselves (uClibc's time_t is 32 bits here)
static inline int vux_set_time(int64_t sec, int64_t nsec) {
    struct vux_timespec64 t = {sec, nsec};
    return (int)syscall(SYS_clock_settime64, 0 /* CLOCK_REALTIME */, &t);
}

// The seconds, and their fraction in *nsec
static inline int64_t vux_get_time(int64_t *nsec) {
    struct vux_timespec64 t = {0, 0};
    syscall(SYS_clock_gettime64, 0 /* CLOCK_REALTIME */, &t);
    *nsec = t.nsec;
    return t.sec;
}

// A decimal integer (a leading -) at *p, which is moved past it and one following space or
// newline; 0, or -1 when there is none
static inline int vux_parse_int(const char **p, int64_t *out) {
    const char *s = *p;
    int neg = *s == '-';
    s += neg;
    if (*s < '0' || *s > '9') {
        return -1;
    }
    int64_t v = 0;
    for (int digits = 0; *s >= '0' && *s <= '9'; s++) {
        if (++digits > 18) {
            return -1;
        }
        v = v * 10 + (*s - '0');
    }
    if (*s == ' ' || *s == '\n') {
        s++;
    } else if (*s) {
        return -1;
    }
    *out = neg ? -v : v;
    *p = s;
    return 0;
}

// Decimal digits of v (a leading - if negative) at buf, NUL-terminated; its end
static inline char *vux_put_int(char *buf, int64_t v) {
    char tmp[20];
    int n = 0;
    uint64_t u = v < 0 ? (uint64_t)(-(v + 1)) + 1 : (uint64_t)v;
    do {
        tmp[n++] = (char)('0' + u % 10);
        u /= 10;
    } while (u);
    if (v < 0) {
        *buf++ = '-';
    }
    while (n) {
        *buf++ = tmp[--n];
    }
    *buf = 0;
    return buf;
}

// CLOCK_FILE read; 0, or -1 (errno ENOENT: there is none; EINVAL: it isn't one line of three
// numbers with an offset in range and, optionally, a zone name)
static inline int vux_clock_read(struct vux_clock *c) {
    char buf[64];
    int fd = open(CLOCK_FILE, O_RDONLY);
    if (fd < 0) {
        return -1;
    }
    ssize_t n = read(fd, buf, sizeof buf - 1);
    close(fd);
    if (n <= 0) {
        errno = EINVAL;
        return -1;
    }
    buf[n] = 0;
    const char *p = buf;
    int64_t epoch, offset, mtime;
    int bad = vux_parse_int(&p, &epoch) || vux_parse_int(&p, &offset) || vux_parse_int(&p, &mtime);
    while (*p == ' ') {
        p++;
    }
    int name_len = bad ? 0 : vux_zone_name_len(p);
    if (name_len) {
        memcpy(c->name, p, (size_t)name_len);
        p += name_len;
    }
    c->name[name_len] = 0;
    while (*p == ' ' || *p == '\n') {
        p++;
    }
    if (bad || *p || epoch < 0 || mtime < 0 || offset < OFFSET_MIN_LOWEST ||
        offset > OFFSET_MIN_HIGHEST) {
        errno = EINVAL;
        return -1;
    }
    c->epoch = epoch;
    c->offset_min = (int32_t)offset;
    c->mtime = (uint64_t)mtime;
    return 0;
}

// CLOCK_FILE written in place, CLOCK_LEN bytes (created when create is set, otherwise only
// where it exists, errno ENOENT if not), and synced; 0, or -1 with errno
static inline int vux_clock_write(const struct vux_clock *c, int create) {
    // Room for the longest numbers and a name; a line past CLOCK_LEN (an EPOCH far beyond
    // today's 10 digits with a name) isn't written: EOVERFLOW
    char line[CLOCK_LEN + 8 + ZONE_NAME_MAX];
    char *e = vux_put_int(line, c->epoch);
    *e++ = ' ';
    e = vux_put_int(e, c->offset_min);
    *e++ = ' ';
    e = vux_put_int(e, (int64_t)(c->mtime & 0x7fffffffffffffffull));
    if (c->name[0]) {
        *e++ = ' ';
        for (const char *n = c->name; *n && n < c->name + ZONE_NAME_MAX; n++) {
            *e++ = *n;
        }
    }
    if (e > line + CLOCK_LEN - 1) {
        errno = EOVERFLOW;
        return -1;
    }
    while (e < line + CLOCK_LEN - 1) {
        *e++ = ' ';
    }
    *e = '\n';
    int fd = open(CLOCK_FILE, O_WRONLY | (create ? O_CREAT : 0), 0644);
    if (fd < 0) {
        return -1;
    }
    int ret = write(fd, line, CLOCK_LEN) == CLOCK_LEN && fsync(fd) == 0 ? 0 : -1;
    int err = errno;
    if (close(fd) < 0) {
        return -1;
    }
    errno = err;
    return ret;
}

// mtime's ticks a second from the device tree, or 0
static inline uint32_t vux_timebase(void) {
    unsigned char b[4];
    int fd = open(TIMEBASE_FILE, O_RDONLY);
    if (fd < 0) {
        return 0;
    }
    ssize_t n = read(fd, b, sizeof b);
    close(fd);
    return n == 4 ? (uint32_t)b[0] << 24 | (uint32_t)b[1] << 16 | (uint32_t)b[2] << 8 | b[3] : 0;
}

#endif
