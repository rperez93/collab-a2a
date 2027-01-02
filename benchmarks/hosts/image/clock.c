/* A wall clock that is wrong by WRONG_BY seconds, for every program that has this loaded; the processor's own clock is left alone.
   Not `faketime`: with it `tmux new-session` never came back here. It keeps nothing and waits for nothing, so it cannot. THE TIMES OF
   FILES are the kernel's and stay right, which on a machine with a wrong clock they would not. */
#define _GNU_SOURCE
#include <stdlib.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>
static long by(void) { const char *said = getenv("WRONG_BY"); return said ? atol(said) : 0; }
int clock_gettime(clockid_t which, struct timespec *at) {
    int rc = syscall(SYS_clock_gettime, which, at);
    if (rc == 0 && (which == CLOCK_REALTIME || which == CLOCK_REALTIME_COARSE)) at->tv_sec += by();
    return rc;
}
int gettimeofday(struct timeval *restrict at, void *restrict zone) {
    struct timespec now; (void)zone;
    int rc = clock_gettime(CLOCK_REALTIME, &now);
    if (at) { at->tv_sec = now.tv_sec; at->tv_usec = now.tv_nsec / 1000; }
    return rc;
}
time_t time(time_t *at) { struct timespec now; clock_gettime(CLOCK_REALTIME, &now); if (at) *at = now.tv_sec; return now.tv_sec; }
