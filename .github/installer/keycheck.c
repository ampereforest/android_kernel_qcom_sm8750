/*
 * Universal static Linux/Android Recovery Volume Key Detector (keycheck)
 * Target: Xiaomi 15 (dada / SM8750) TWRP / OrangeFox / AOSP Recovery
 *
 * Dynamically scans /dev/input/event0..event31 via EVIOCGBIT(0) & EVIOCGBIT(EV_KEY)
 * to monitor ALL input devices advertising KEY_VOLUMEUP (115) or KEY_VOLUMEDOWN (114)
 * (e.g., gpio-keys + pmic_resin regardless of event numbering).
 *
 * Usage:
 *   keycheck [timeout_ms]    Default timeout_ms = 15000 (15s)
 *   keycheck --probe         Print detected volume-key devices to stderr and exit 0 (or 1 if none)
 *
 * Exit codes:
 *   42  KEY_VOLUMEUP pressed (EV_KEY value == 1)
 *   43  KEY_VOLUMEDOWN pressed (EV_KEY value == 1)
 *    1  Timeout, signal interrupted, or no volume-key hardware detected
 */
#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

#define MAX_EVENTS 32
#define BITS_PER_LONG (sizeof(unsigned long) * 8)
#define NLONGS(x) (((x) + BITS_PER_LONG - 1) / BITS_PER_LONG)

static volatile sig_atomic_t g_stop = 0;

static void on_signal(int sig) {
    (void)sig;
    g_stop = 1;
}

static int test_bit(int bit, const unsigned long *arr) {
    return (arr[bit / BITS_PER_LONG] >> (bit % BITS_PER_LONG)) & 1UL;
}

static int64_t now_monotonic_ms(void) {
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0)
        return 0;
    return (int64_t)ts.tv_sec * 1000LL + (int64_t)(ts.tv_nsec / 1000000L);
}

static void drain_fd(int fd) {
    struct input_event ev;
    for (int i = 0; i < 512; i++) {
        ssize_t n = read(fd, &ev, sizeof(ev));
        if (n != (ssize_t)sizeof(ev))
            break;
    }
}

static void close_all(struct pollfd *pfds, int nfds) {
    for (int i = 0; i < nfds; i++) {
        if (pfds[i].fd >= 0) {
            close(pfds[i].fd);
            pfds[i].fd = -1;
        }
    }
}

int main(int argc, char **argv) {
    int probe_only = 0;
    long timeout_ms = 15000;

    if (argc >= 2) {
        if (strcmp(argv[1], "--probe") == 0) {
            probe_only = 1;
        } else {
            char *endp = NULL;
            long v = strtol(argv[1], &endp, 10);
            if (endp && *endp == '\0' && v > 0 && v <= 300000)
                timeout_ms = v;
        }
    }

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_signal;
    sigemptyset(&sa.sa_mask);
    sa.sa_flags = 0; /* Do NOT set SA_RESTART so poll() wakes cleanly on Cancel */
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);

    struct pollfd pfds[MAX_EVENTS];
    int nfds = 0;

    for (int i = 0; i < MAX_EVENTS; i++) {
        char path[64];
        snprintf(path, sizeof(path), "/dev/input/event%d", i);
        int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0)
            continue;

        unsigned long ev_bits[NLONGS(EV_MAX + 1)];
        unsigned long key_bits[NLONGS(KEY_MAX + 1)];
        memset(ev_bits, 0, sizeof(ev_bits));
        memset(key_bits, 0, sizeof(key_bits));

        if (ioctl(fd, EVIOCGBIT(0, sizeof(ev_bits)), ev_bits) < 0 ||
            !test_bit(EV_KEY, ev_bits) ||
            ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(key_bits)), key_bits) < 0) {
            close(fd);
            continue;
        }

        int has_up = test_bit(KEY_VOLUMEUP, key_bits);
        int has_dn = test_bit(KEY_VOLUMEDOWN, key_bits);
        if (!has_up && !has_dn) {
            close(fd);
            continue;
        }

        char name[128];
        memset(name, 0, sizeof(name));
        if (ioctl(fd, EVIOCGNAME(sizeof(name) - 1), name) < 0 || name[0] == '\0')
            snprintf(name, sizeof(name), "unknown");

        fprintf(stderr, "keycheck: %s (%s) [%s%s%s]\n",
                path, name,
                has_up ? "VOL_UP" : "",
                (has_up && has_dn) ? "+" : "",
                has_dn ? "VOL_DOWN" : "");

        drain_fd(fd);
        pfds[nfds].fd = fd;
        pfds[nfds].events = POLLIN;
        pfds[nfds].revents = 0;
        nfds++;
    }

    if (nfds == 0) {
        fprintf(stderr, "keycheck: no volume-key input devices found\n");
        return 1;
    }

    if (probe_only) {
        close_all(pfds, nfds);
        return 0;
    }

    /* Brief debounce settle + second drain so held keys never double-trigger */
    struct timespec settle = {0, 120000000L}; /* 120ms */
    nanosleep(&settle, NULL);
    for (int i = 0; i < nfds; i++)
        drain_fd(pfds[i].fd);

    int64_t deadline = now_monotonic_ms() + timeout_ms;
    int result = 1;

    while (!g_stop) {
        int64_t rem = deadline - now_monotonic_ms();
        if (rem <= 0)
            break;

        int prc = poll(pfds, (nfds_t)nfds, (int)rem);
        if (prc < 0) {
            if (errno == EINTR && !g_stop)
                continue;
            break;
        }
        if (prc == 0)
            break; /* Timed out */

        for (int i = 0; i < nfds; i++) {
            if (!(pfds[i].revents & POLLIN))
                continue;
            struct input_event ev;
            while (read(pfds[i].fd, &ev, sizeof(ev)) == (ssize_t)sizeof(ev)) {
                if (ev.type == EV_KEY && ev.value == 1) {
                    if (ev.code == KEY_VOLUMEUP) {
                        result = 42;
                        goto done;
                    }
                    if (ev.code == KEY_VOLUMEDOWN) {
                        result = 43;
                        goto done;
                    }
                }
            }
        }
    }

done:
    close_all(pfds, nfds);
    return result;
}
