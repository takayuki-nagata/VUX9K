// Copyright (c) 2026 Takayuki Nagata
// SPDX-License-Identifier: MIT

// vuxctl: what the login user may do as root, in one small setuid-root program
// (/usr/sbin/vuxctl, mode 4750 root:dev: only root and the group dev run it). busybox's su,
// login and passwd would need getpwnam and crypt in busybox, whose exec must stay within an
// order-6 block (docs/agents/linux.md, "Memory budget"); busybox itself runs without its
// setuid bit. It acts by the name it was run by (argv[0]'s last component), or by its first
// argument when that name is vuxctl:
//   reboot, halt, poweroff (/sbin/ links)  SIGTERM, SIGUSR1 or SIGUSR2 to init (process 1),
//                                          which stops every process, syncs, unmounts the card
//                                          and restarts or stops (linux_workspace/userland/init/);
//                                          arguments are ignored
//   root [COMMAND [ARG...]] (/usr/bin/root) COMMAND as root (by the PATH), with the caller's
//                                          environment; without one, a login shell (-sh) as
//                                          root in /root's HOME
//   vuxctl drop N                          N (1 to 3) written to /proc/sys/vm/drop_caches, which
//                                          the login user can't write (MicroPython's launcher)
//   vuxctl sysmon [off | ARG...]           every running sysmon (by /proc/PID/comm) sent
//                                          SIGTERM and its end waited for (it frees the
//                                          button's line), then, but with off, a new sysmon
//                                          with ARGs as root, as init starts it: its own
//                                          session, stdin /dev/null, its output on the console
//                                          (sysmon's reclaim writes drop_caches)
//   settime EPOCH [OFFSET [NAME]] (/usr/bin/settime) the clock set to EPOCH (seconds since
//                                          1970, UTC) and kept on the card with the time
//                                          zone's OFFSET east of UTC in minutes (0 by default)
//                                          and NAME (3 to 6 letters, JST), which init applies
//                                          from the next boot (../common/vuxclock.h; vux_tool
//                                          linux-time types it)
// Anything else prints the usage, status 2. No stdio: see memprobe. Nor libc's opendir/readdir
// (with malloc behind them), execvp, setgroups or strerror: vuxctl is in the initramfs (RAM for
// good) and copied whole at each exec. /proc is read with getdents64 and the PATH walked here.
// uClibc's setgroups on a 32-bit target without setgroups32 (riscv32) copies the list into a
// malloc'd array after a check against sysconf(_SC_NGROUPS_MAX), and sysconf's object counts
// processors with opendir and with config_read, i.e. fopen and stdio's buffers: setgroups(0, 0)
// alone made vuxctl 23.5 KB. The system call takes an empty list as it is. strerror's table
// is ~3 KB of messages: errors say a few common ones and a number otherwise (error_text).

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#include "vuxclock.h"

#define SHELL "/bin/sh"
#define SYSMON "/usr/sbin/sysmon"
#define SYSMON_NAME "sysmon"
#define ROOT_HOME "/root"
#define DROP_CACHES "/proc/sys/vm/drop_caches"
// How long sysmon gets to end after SIGTERM (it turns its LEDs off first), in steps
#define STOP_WAIT_MS 2000
#define STOP_STEP_MS 50
// The sysmons stopped at most (a step cap: there is one, init's, or ledctl's)
#define MAX_SYSMONS 16
// root's COMMAND looked up in this when the caller's environment has no PATH
#define DEFAULT_PATH "/sbin:/usr/sbin:/bin:/usr/bin"

extern char **environ;

static const char USAGE[] =
    "usage: vuxctl drop 1|2|3\n"
    "       vuxctl sysmon [off | SYSMON-ARGS...]\n"
    "       vuxctl reboot|halt|poweroff\n"
    "       settime EPOCH [OFFSET-MINUTES [ZONE-NAME]]\n"
    "       root [COMMAND [ARGS...]]\n";

static void put(int fd, const char *a, const char *b, const char *c) {
    const char *parts[] = {a, b, c};
    for (size_t i = 0; i < sizeof parts / sizeof parts[0]; i++) {
        if (parts[i]) {
            write(fd, parts[i], strlen(parts[i]));
        }
    }
}

// errno's text: the errors vuxctl meets in practice in strerror's words, others by number
// (errno.h's names: 13 is EACCES)
// buf: 18 bytes ("error " and up to 10 digits)
static const char *error_text(int err, char *buf) {
    switch (err) {
    case EPERM:
        return "Operation not permitted";
    case ENOENT:
        return "No such file or directory";
    case EACCES:
        return "Permission denied";
    case ENOEXEC:
        return "Exec format error";
    case ENOMEM:
        return "Cannot allocate memory";
    }
    char *p = buf + 17;
    *p = 0;
    unsigned n = (unsigned)err;
    do {
        *--p = (char)('0' + n % 10);
        n /= 10;
    } while (n);
    memcpy(p - 6, "error ", 6);
    return p - 6;
}

// "a: b: errno's text" on stderr
static void put_error(const char *a, const char *b) {
    char num[18];
    put(2, a, b, ": ");
    put(2, error_text(errno, num), "\n", 0);
}

static int usage(void) {
    write(2, USAGE, sizeof USAGE - 1);
    return 2;
}

// A failure on stderr: "vuxctl: WHAT: the error", status 1
static int fail(const char *what) {
    put_error("vuxctl: ", what);
    return 1;
}

static void sleep_ms(long ms) {
    struct timespec t = {ms / 1000, (ms % 1000) * 1000000L};
    while (nanosleep(&t, &t) < 0 && errno == EINTR) {
    }
}

// Root in all three ids and no supplementary groups: what follows (a shell, a command, sysmon)
// runs as root, not as the caller with root's effective id only. setgroups by its system call:
// libc's brings stdio and malloc (above)
static int become_root(void) {
    if (syscall(SYS_setgroups, 0, 0) < 0 || setgid(0) < 0 || setuid(0) < 0) {
        return fail("cannot become root");
    }
    return 0;
}

static int signal_init(int sig) {
    if (kill(1, sig) < 0) {
        return fail("cannot signal init");
    }
    return 0;
}

// argv[0] executed with the caller's environment: as it is when it has a /, otherwise from each
// of the PATH's directories in turn (execvp's search, without its fallback of running a file
// that isn't an executable through the shell: the kernel runs a #! script itself). Returns
// only when none could be executed, with errno EACCES if a file was found but refused,
// otherwise the last error
static void exec_path(char **argv) {
    const char *name = argv[0];
    if (strchr(name, '/')) {
        execve(name, argv, environ);
        return;
    }
    const char *path = 0;
    for (char **e = environ; *e; e++) {
        if (!strncmp(*e, "PATH=", 5)) {
            path = *e + 5;
            break;
        }
    }
    if (!path) {
        path = DEFAULT_PATH;
    }
    size_t len = strlen(name);
    int refused = 0;
    errno = ENOENT;
    for (;;) {
        const char *end = strchr(path, ':');
        size_t dir = end ? (size_t)(end - path) : strlen(path);
        char file[256];
        // An empty entry is the working directory, as in execvp
        const char *d = dir ? path : ".";
        size_t n = dir ? dir : 1;
        if (n + 1 + len < sizeof file) {
            memcpy(file, d, n);
            file[n] = '/';
            memcpy(file + n + 1, name, len + 1);
            execve(file, argv, environ);
            refused |= errno == EACCES;
        }
        if (!end) {
            break;
        }
        path = end + 1;
    }
    if (refused) {
        errno = EACCES;
    }
}

static int root(char **argv) {
    if (become_root()) {
        return 1;
    }
    if (argv[0]) {
        exec_path(argv);
        put_error("root: ", argv[0]);
        return 127;
    }
    // A login shell (it reads /etc/profile), root's own HOME and names; TERM and PATH kept
    static char *const shell_argv[] = {"-sh", 0};
    char *env[8];
    size_t n = 0;
    env[n++] = "HOME=" ROOT_HOME;
    env[n++] = "USER=root";
    env[n++] = "LOGNAME=root";
    env[n++] = "SHELL=" SHELL;
    for (char **e = environ; *e && n < sizeof env / sizeof env[0] - 1; e++) {
        if (!strncmp(*e, "TERM=", 5) || !strncmp(*e, "PATH=", 5)) {
            env[n++] = *e;
        }
    }
    env[n] = 0;
    if (chdir(ROOT_HOME) < 0) {
        chdir("/");
    }
    execve(SHELL, shell_argv, env);
    put_error("root: ", SHELL);
    return 127;
}

static int drop(char **argv) {
    if (!argv[0] || argv[1] || argv[0][0] < '1' || argv[0][0] > '3' || argv[0][1]) {
        return usage();
    }
    int fd = open(DROP_CACHES, O_WRONLY);
    if (fd < 0) {
        return fail(DROP_CACHES);
    }
    if (write(fd, argv[0], 1) != 1) {
        int err = errno;
        close(fd);
        errno = err;
        return fail(DROP_CACHES);
    }
    close(fd);
    return 0;
}

// The clock set, then kept on the card (CLOCK_FILE) with the offset and the zone's name; without
// the card only set. A new offset or name is init's from the next boot: vfat takes the offset at
// the mount, the shell its TZ at its start
static int settime(char **argv) {
    struct vux_clock c, old;
    int64_t offset = 0;
    const char *p = argv[0];
    if (!p || vux_parse_int(&p, &c.epoch) || *p || c.epoch < 0) {
        return usage();
    }
    c.name[0] = 0;
    if (argv[1]) {
        p = argv[1];
        if (vux_parse_int(&p, &offset) || *p || offset < OFFSET_MIN_LOWEST ||
            offset > OFFSET_MIN_HIGHEST) {
            return usage();
        }
        if (argv[2]) {
            int n = vux_zone_name_len(argv[2]);
            if (argv[3] || !n || argv[2][n]) {
                return usage();
            }
            memcpy(c.name, argv[2], (size_t)n + 1);
        }
    }
    c.offset_min = (int32_t)offset;
    c.mtime = vux_mtime();
    int had = vux_clock_read(&old) == 0;
    if (vux_set_time(c.epoch, 0) < 0) {
        return fail("cannot set the clock");
    }
    if (vux_clock_write(&c, 1) < 0) {
        if (errno == ENOENT) {  // no card: VUX9K/LINUX isn't there
            put(2, "settime: clock set, not kept (no " CLOCK_FILE ")\n", 0, 0);
            return 0;
        }
        return fail(CLOCK_FILE);
    }
    if (!had || old.offset_min != c.offset_min || strcmp(old.name, c.name)) {
        put(1, "settime: time zone offset ", argv[1] ? argv[1] : "0",
            " minutes from the next boot\n");
    }
    return 0;
}

// Reads the small file path into buf (NUL-terminated, at most size - 1 bytes); its length, or
// -1 when it can't be read (a process that is gone)
static ssize_t read_file(const char *path, char *buf, size_t size) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) {
        return -1;
    }
    ssize_t n = read(fd, buf, size - 1);
    close(fd);
    if (n < 0) {
        return -1;
    }
    buf[n] = 0;
    return n;
}

// A /proc directory's name as a process id; 0 when it isn't one
static pid_t pid_of(const char *s) {
    pid_t pid = 0;
    if (!*s || strlen(s) > 9) {
        return 0;
    }
    for (; *s; s++) {
        if (*s < '0' || *s > '9') {
            return 0;
        }
        pid = pid * 10 + (*s - '0');
    }
    return pid;
}

// "/proc/PID/leaf" in buf (32 bytes: a pid has at most 10 digits, leaf is comm or stat)
static const char *proc_path(char *buf, pid_t pid, const char *leaf) {
    char digits[12], *p = digits + sizeof digits - 1;
    *p = 0;
    do {
        *--p = (char)('0' + pid % 10);
        pid /= 10;
    } while (pid);
    strcpy(buf, "/proc/");
    strcat(buf, p);
    strcat(buf, "/");
    strcat(buf, leaf);
    return buf;
}

// Whether process pid has ended: gone, or a zombie its parent has yet to reap (`PID (comm) Z
// ...` in its stat)
static int ended(pid_t pid) {
    char path[32], stat[128];
    if (read_file(proc_path(path, pid, "stat"), stat, sizeof stat) < 0) {
        return 1;
    }
    const char *paren = strrchr(stat, ')');
    return paren && paren[1] == ' ' && paren[2] == 'Z';
}

// One record of getdents64 (the kernel's struct linux_dirent64; libc has no declaration)
struct dirent64_record {
    uint64_t ino;
    int64_t off;
    unsigned short reclen;
    unsigned char type;
    char name[];
};

// Every running sysmon sent SIGTERM; returns once each has ended, or after STOP_WAIT_MS
static void stop_sysmons(void) {
    pid_t pids[MAX_SYSMONS];
    size_t found = 0;
    int proc = open("/proc", O_RDONLY | O_DIRECTORY);
    if (proc < 0) {
        return;
    }
    // The records are 8-byte aligned in the buffer, as the kernel writes them
    uint64_t buf[128];
    long n;
    while (found < MAX_SYSMONS && (n = syscall(SYS_getdents64, proc, buf, sizeof buf)) > 0) {
        for (long at = 0; at < n && found < MAX_SYSMONS;) {
            const struct dirent64_record *d = (const void *)((const char *)buf + at);
            char path[32], comm[32];
            pid_t pid = pid_of(d->name);
            at += d->reclen;
            if (!pid || read_file(proc_path(path, pid, "comm"), comm, sizeof comm) < 0 ||
                strcmp(comm, SYSMON_NAME "\n")) {
                continue;
            }
            if (kill(pid, SIGTERM) == 0) {
                pids[found++] = pid;
            }
        }
    }
    close(proc);
    for (unsigned waited = 0; waited < STOP_WAIT_MS; waited += STOP_STEP_MS) {
        size_t left = 0;
        for (size_t i = 0; i < found; i++) {
            left += !ended(pids[i]);
        }
        if (!left) {
            return;
        }
        sleep_ms(STOP_STEP_MS);
    }
}

// A new sysmon with args (argv[0] its name) as init starts one (linux_workspace/userland/init/):
// in its own session (no signals from the console's keys), stdin /dev/null, stdout and stderr
// a /dev/console of its own, which outlives the login shell's hangup of the console's tty as
// init's does. vuxctl returns at once: the shell doesn't wait for sysmon, and init reaps it
// (an orphan) when it ends.
static int start_sysmon(char **argv) {
    pid_t pid = vfork();
    if (pid == 0) {
        static char *const envp[] = {"PATH=/sbin:/usr/sbin:/bin:/usr/bin", 0};
        setsid();
        int fd = open("/dev/null", O_RDONLY);
        if (fd >= 0 && fd != 0) {
            dup2(fd, 0);
            close(fd);
        }
        fd = open("/dev/console", O_WRONLY | O_NOCTTY);
        if (fd >= 0) {
            dup2(fd, 1);
            dup2(fd, 2);
            if (fd > 2) {
                close(fd);
            }
        }
        execve(SYSMON, argv, envp);
        write(2, "vuxctl: cannot run " SYSMON "\n", sizeof "vuxctl: cannot run " SYSMON "\n" - 1);
        _exit(127);
    }
    if (pid < 0) {
        return fail("cannot start " SYSMON);
    }
    return 0;
}

// argv: sysmon's own arguments, or off alone; argv[-1] is free for sysmon's name
static int sysmon(char **argv) {
    int off = argv[0] && !strcmp(argv[0], "off");
    if (off && argv[1]) {
        return usage();
    }
    if (become_root()) {
        return 1;
    }
    stop_sysmons();
    if (off) {
        return 0;
    }
    argv[-1] = SYSMON_NAME;
    return start_sysmon(argv - 1);
}

int main(int argc, char **argv) {
    (void)argc;
    if (!argv[0]) {
        return usage();
    }
    const char *name = strrchr(argv[0], '/');
    name = name ? name + 1 : argv[0];
    char **args = argv + 1;
    if (!strcmp(name, "vuxctl")) {
        if (!args[0]) {
            return usage();
        }
        name = args[0];
        args++;
        if (!strcmp(name, "drop")) {
            return drop(args);
        }
        if (!strcmp(name, "sysmon")) {
            return sysmon(args);
        }
    }
    if (!strcmp(name, "reboot")) {
        return signal_init(SIGTERM);
    }
    if (!strcmp(name, "halt")) {
        return signal_init(SIGUSR1);
    }
    if (!strcmp(name, "poweroff")) {
        return signal_init(SIGUSR2);
    }
    if (!strcmp(name, "root")) {
        return root(args);
    }
    if (!strcmp(name, "settime")) {
        return settime(args);
    }
    return usage();
}
