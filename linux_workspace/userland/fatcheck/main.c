// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

// fatcheck's system calls (src/lib.rs is the program: uClibc has no Rust target, so the Rust
// code is a no_std staticlib, built PIC as buildroot builds this C, linked into this
// executable): the device opened once (read-only for -n, otherwise exclusive), whole preads and pwrites at 64-bit
// offsets (a card is larger than 4 GB), fsync, and one write per line on stdout. No stdio, no
// malloc: see memprobe.

#ifndef _FILE_OFFSET_BITS
#define _FILE_OFFSET_BITS 64
#endif
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <unistd.h>

int fatcheck_main(int argc, char **argv);

static int fd = -1;

// The descriptor, -1, or -2 (VUX9K_OPEN_BUSY) when the device is in use. A repair opens it
// O_EXCL: a block device's exclusive open fails with EBUSY while it or a partition of it is
// mounted, so a mounted card is refused instead of written under vfat; -n doesn't need it
int vux9k_open(const char *path, int write) {
    fd = open(path, write ? O_RDWR | O_EXCL : O_RDONLY);
    if (fd < 0 && errno == EBUSY)
        return -2;
    return fd;
}

// len bytes at off, all of them: 0, or -1
int vux9k_pread(unsigned char *buf, size_t len, unsigned long long off) {
    while (len) {
        ssize_t n = pread(fd, buf, len, (off_t)off);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        buf += n;
        len -= (size_t)n;
        off += (unsigned long long)n;
    }
    return 0;
}

int vux9k_pwrite(const unsigned char *buf, size_t len, unsigned long long off) {
    while (len) {
        ssize_t n = pwrite(fd, buf, len, (off_t)off);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        buf += n;
        len -= (size_t)n;
        off += (unsigned long long)n;
    }
    return 0;
}

int vux9k_sync(void) {
    return fsync(fd);
}

// One line in one write (the console puts other processes' output between separate ones)
void vux9k_say(const unsigned char *p, size_t len) {
    char line[128];
    if (len > sizeof line - 1)
        len = sizeof line - 1;
    memcpy(line, p, len);
    line[len] = '\n';
    write(1, line, len + 1);
}

int main(int argc, char **argv) {
    return fatcheck_main(argc, argv);
}
