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
// Anything else prints the usage, status 2. No stdio: see memprobe.

#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <signal.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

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

extern char **environ;

static const char USAGE[] =
    "usage: vuxctl drop 1|2|3\n"
    "       vuxctl sysmon [off | SYSMON-ARGS...]\n"
    "       vuxctl reboot|halt|poweroff\n"
    "       root [COMMAND [ARGS...]]\n";

static void put(int fd, const char *a, const char *b, const char *c) {
    const char *parts[] = {a, b, c};
    for (size_t i = 0; i < sizeof parts / sizeof parts[0]; i++) {
        if (parts[i]) {
            write(fd, parts[i], strlen(parts[i]));
        }
    }
}

static int usage(void) {
    write(2, USAGE, sizeof USAGE - 1);
    return 2;
}

// A failure on stderr: "vuxctl: WHAT: the error", status 1
static int fail(const char *what) {
    put(2, "vuxctl: ", what, ": ");
    put(2, strerror(errno), "\n", 0);
    return 1;
}

static void sleep_ms(long ms) {
    struct timespec t = {ms / 1000, (ms % 1000) * 1000000L};
    while (nanosleep(&t, &t) < 0 && errno == EINTR) {
    }
}

// Root in all three ids and no supplementary groups: what follows (a shell, a command, sysmon)
// runs as root, not as the caller with root's effective id only
static int become_root(void) {
    if (setgroups(0, 0) < 0 || setgid(0) < 0 || setuid(0) < 0) {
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

static int root(char **argv) {
    if (become_root()) {
        return 1;
    }
    if (argv[0]) {
        execvp(argv[0], argv);
        put(2, "root: ", argv[0], ": ");
        put(2, strerror(errno), "\n", 0);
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
    put(2, "root: ", SHELL, ": ");
    put(2, strerror(errno), "\n", 0);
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

// Every running sysmon sent SIGTERM; returns once each has ended, or after STOP_WAIT_MS
static void stop_sysmons(void) {
    pid_t pids[MAX_SYSMONS];
    size_t found = 0;
    DIR *proc = opendir("/proc");
    if (!proc) {
        return;
    }
    struct dirent *d;
    while (found < MAX_SYSMONS && (d = readdir(proc))) {
        char path[32], comm[32];
        pid_t pid = pid_of(d->d_name);
        if (!pid || read_file(proc_path(path, pid, "comm"), comm, sizeof comm) < 0 ||
            strcmp(comm, SYSMON_NAME "\n")) {
            continue;
        }
        if (kill(pid, SIGTERM) == 0) {
            pids[found++] = pid;
        }
    }
    closedir(proc);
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
    return usage();
}
