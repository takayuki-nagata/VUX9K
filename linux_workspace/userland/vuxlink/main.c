// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

// vuxlink's system calls (src/lib.rs is the program: uClibc has no Rust target, so the Rust
// code is a no_std staticlib, built PIC as buildroot builds this C, linked into this
// executable): the console raw and back, its bytes in and out, the file, and the tree list
// walks. No stdio, no malloc: see memprobe (so no opendir, which mallocs its buffer).

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <termios.h>
#include <unistd.h>

int vuxlink_main(int argc, char **argv);

static struct termios saved;
static int raw_on;

// The console's bytes, read a few at a time (one system call for each would be 3,000 a second)
static unsigned char in[64];
static int in_n, in_at;

// The file received: written to part, renamed to path when the CRC matched
static char path[256], part[sizeof path + 5];
static int fd = -1, receiving;

static void say(const char *a, const char *b, const char *c) {
    char line[384];
    size_t n = 0;
    const char *s[] = {"vuxlink: ", a, b, c, "\n"};
    for (unsigned i = 0; i < sizeof s / sizeof *s; i++) {
        size_t len = strlen(s[i]);
        if (n + len > sizeof line)
            len = sizeof line - n;
        memcpy(line + n, s[i], len);
        n += len;
    }
    write(2, line, n);
}

// The console raw: bytes as they come (no echo, no line editing, no ^C), LF out as it is
int vux9k_raw(void) {
    struct termios t;
    if (tcgetattr(0, &saved) < 0) {
        say("the console: ", strerror(errno), "");
        return -1;
    }
    t = saved;
    cfmakeraw(&t);
    t.c_cc[VMIN] = 1;
    t.c_cc[VTIME] = 0;
    if (tcsetattr(0, TCSANOW, &t) < 0) {
        say("the console: ", strerror(errno), "");
        return -1;
    }
    raw_on = 1;
    return 0;
}

// The shell's console again, after what was written has gone out
void vux9k_restore(void) {
    if (raw_on) {
        tcsetattr(0, TCSADRAIN, &saved);
        raw_on = 0;
    }
}

// The next byte, or -1 once timeout_ms passes without one
int vux9k_recv(unsigned timeout_ms) {
    if (in_at == in_n) {
        struct pollfd p = {0, POLLIN, 0};
        int r;
        do {
            r = poll(&p, 1, (int)timeout_ms);
        } while (r < 0 && errno == EINTR);
        if (r <= 0)
            return -1;
        ssize_t n = read(0, in, sizeof in);
        if (n <= 0)
            return -1;
        in_n = (int)n;
        in_at = 0;
    }
    return in[in_at++];
}

void vux9k_drain(void) {
    tcflush(0, TCIFLUSH);
    in_n = in_at = 0;
}

static int write_all(int to, const unsigned char *p, size_t len) {
    while (len) {
        ssize_t n = write(to, p, len);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

void vux9k_out(const unsigned char *p, size_t len) {
    write_all(1, p, len);
}

void vux9k_err(const unsigned char *p, size_t len) {
    write_all(2, p, len);
}

// PATH.part opened for the file received (before the console goes raw, so that a path that
// can't be written is said on the console as it is; an existing PATH.part is written over):
// 0, or -1. A PATH that exists and is no file (a directory) is refused here, before the
// transfer, rather than at its end
int vux9k_open_recv(const char *p) {
    size_t len = strlen(p);
    struct stat st;
    if (len >= sizeof path) {
        say(p, ": ", strerror(ENAMETOOLONG));
        return -1;
    }
    if (stat(p, &st) == 0 && !S_ISREG(st.st_mode)) {
        say(p, ": ", "not a file");
        return -1;
    }
    memcpy(path, p, len + 1);
    memcpy(part, p, len);
    memcpy(part + len, ".part", 6);
    fd = open(part, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) {
        say(part, ": ", strerror(errno));
        return -1;
    }
    receiving = 1;
    return 0;
}

// The file to send opened: its length, or -1
long long vux9k_open_send(const char *p) {
    struct stat st;
    fd = open(p, O_RDONLY);
    if (fd < 0 || fstat(fd, &st) < 0) {
        say(p, ": ", strerror(errno));
        return -1;
    }
    if (!S_ISREG(st.st_mode) || st.st_size > 0xFFFFFFFFLL) {
        say(p, ": ", S_ISREG(st.st_mode) ? "too large" : "not a file");
        return -1;
    }
    return st.st_size;
}

int vux9k_begin(unsigned len) {
    (void)len;
    return 0;
}

int vux9k_block(const unsigned char *p, size_t len) {
    return write_all(fd, p, len);
}

// After the last block: the file kept (ok) or removed. Kept: PATH.part synced, PATH removed,
// PATH.part renamed to it, and both on the card (should the removal or the rename fail, the
// bytes received stay as PATH.part). Not a rename over PATH: vfat's rename over a
// file writes its entry and removes the other in two writes, and a cut between them leaves
// two names on one chain of clusters (fs/fat/namei_vfat.c, vfat_rename); this way a cut leaves
// the old file, or the new one as PATH.part. 0, or -1
int vux9k_finish(int ok) {
    if (!receiving)
        return 0;
    receiving = 0;
    int ret = ok && fsync(fd) == 0 ? 0 : -1;
    close(fd);
    fd = -1;
    if (ret < 0) {
        unlink(part);
        return -1;
    }
    // rename by its system call: rename is stdio.h's, and riscv32 has only renameat2. Should
    // either fail, PATH.part stays: the bytes received, under that name
    if ((unlink(path) < 0 && errno != ENOENT) ||
        syscall(SYS_renameat2, AT_FDCWD, part, AT_FDCWD, path, 0) < 0)
        ret = -1;
    sync();
    return ret;
}

// The next len bytes of the file sent: 0, or -1
int vux9k_read(unsigned char *p, size_t len) {
    while (len) {
        ssize_t n = read(fd, p, len);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return -1;
        p += n;
        len -= (size_t)n;
    }
    return 0;
}

// list and sum: what a path is, a directory's names and a file's bytes, for src/lib.rs's
// Tree. A failure leaves its errno in err, which vux9k_why says
static int err;

// What p is: 0 nothing (ENOENT), 1 a file (its size in *size), 2 a directory, 3 something else
// (a symlink when !follow, a device); -1 failed
int vux9k_stat(const char *p, int follow, unsigned *size) {
    struct stat st;
    if ((follow ? stat(p, &st) : lstat(p, &st)) < 0) {
        err = errno;
        return errno == ENOENT ? 0 : -1;
    }
    if (S_ISDIR(st.st_mode))
        return 2;
    if (!S_ISREG(st.st_mode))
        return 3;
    if (st.st_size > 0xFFFFFFFFLL) {
        err = EFBIG;
        return -1;
    }
    *size = (unsigned)st.st_size;
    return 1;
}

// The directories being listed, one open at each depth of the walk, read by getdents64 into one
// buffer: it holds one depth's entries at a time (dents_depth), and a depth that reads again
// after a deeper one had it seeks back to the entry after the last it handed out (its d_off,
// as seekdir does) rather than keep a buffer for each depth
#define DIR_DEPTH 16
struct dent64 {
    unsigned long long d_ino;
    long long d_off;
    unsigned short d_reclen;
    unsigned char d_type;
    char d_name[];
};
static int dir_fd[DIR_DEPTH];
static long long dir_pos[DIR_DEPTH];
static long long dents_buf[1024 / sizeof(long long)];
static int dents_n, dents_at, dents_depth = -1;

// The directory p opened at depth: 0, or -1
int vux9k_dir_open(int depth, const char *p) {
    if (depth < 0 || depth >= DIR_DEPTH) {
        err = ELOOP;
        return -1;
    }
    dir_fd[depth] = open(p, O_RDONLY | O_DIRECTORY);
    if (dir_fd[depth] < 0) {
        err = errno;
        return -1;
    }
    dir_pos[depth] = 0;
    if (dents_depth == depth)
        dents_depth = -1;
    return 0;
}

void vux9k_dir_close(int depth) {
    if (depth < 0 || depth >= DIR_DEPTH)
        return;
    close(dir_fd[depth]);
    if (dents_depth == depth)
        dents_depth = -1;
}

// The next name in depth's directory, but . and .., into name (no NUL): its length, 0 at the
// directory's end, -1 failed (a name longer than cap too)
int vux9k_dir_next(int depth, unsigned char *name, size_t cap) {
    char *buf = (char *)dents_buf;
    if (depth < 0 || depth >= DIR_DEPTH) {
        err = EBADF;
        return -1;
    }
    for (;;) {
        if (dents_depth != depth || dents_at == dents_n) {
            if (dents_depth != depth && lseek(dir_fd[depth], dir_pos[depth], SEEK_SET) < 0) {
                err = errno;
                return -1;
            }
            long n = syscall(SYS_getdents64, dir_fd[depth], buf, sizeof dents_buf);
            if (n < 0) {
                err = errno;
                dents_depth = -1;
                return -1;
            }
            dents_depth = depth;
            dents_n = (int)n;
            dents_at = 0;
            if (n == 0)
                return 0;
        }
        struct dent64 *d = (struct dent64 *)(buf + dents_at);
        dents_at += d->d_reclen;
        dir_pos[depth] = d->d_off;
        size_t len = strlen(d->d_name);
        if ((len == 1 && d->d_name[0] == '.') ||
            (len == 2 && d->d_name[0] == '.' && d->d_name[1] == '.'))
            continue;
        if (len > cap) {
            err = ENAMETOOLONG;
            return -1;
        }
        memcpy(name, d->d_name, len);
        return (int)len;
    }
}

// The file p opened for its bytes (vux9k_read_some): 0, or -1
int vux9k_open_read(const char *p) {
    fd = open(p, O_RDONLY);
    if (fd < 0) {
        err = errno;
        return -1;
    }
    return 0;
}

// Up to len bytes of that file: how many, 0 at its end, -1 failed
long vux9k_read_some(unsigned char *p, size_t len) {
    for (;;) {
        ssize_t n = read(fd, p, len);
        if (n >= 0)
            return (long)n;
        if (errno != EINTR) {
            err = errno;
            return -1;
        }
    }
}

// Why the last of the calls above failed
const char *vux9k_why(void) {
    return strerror(err);
}

int main(int argc, char **argv) {
    int status = vuxlink_main(argc, argv);
    // A transfer that ended before its first block (the length's timeout) leaves PATH.part
    vux9k_finish(0);
    return status;
}
