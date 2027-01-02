"""The processor time of one piece of work, as a test may hold it to a bound: what the work costs, and nothing else of the process.

FOR WORK THAT CAN BE DONE AGAIN with the same answer, and ON THE TEST'S OWN THREAD. What another thread does for it is not counted; a wait, and a peer that floods or is silent,
cannot be had five times. It does not see what collecting costs, nor a first call that is dearer than the next. THE COLLECTOR IS HELD OFF FOR THE WHOLE PROCESS, other threads
too, and is put back as it was found."""
from __future__ import annotations

import gc
import time


def least(call):
    """The least of five calls in seconds, and what the last gave back. THIS THREAD'S TIME ALONE, WITH THE COLLECTOR HELD OFF: a full collection looks at every object
    that the process holds, after some thousand tests too, and falls into whichever call makes the one that is too many; and a process's time is that of all its
    threads."""
    spent, answer, collects = [], None, gc.isenabled()
    gc.disable()
    try:
        for _ in range(5):
            began = time.thread_time()
            answer = call()
            spent.append(time.thread_time() - began)
    finally:
        if collects:
            gc.enable()
    return min(spent), answer
