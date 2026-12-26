"""A refused A2A send leaves nothing behind in the hub (review R6).

The one-shot handler closed every ANSWERED SendMessage, but a send the
executor REFUSED — a message over the limit, a kind a client may not send —
ended as a failed Task the SDK saved in its in-memory task store, whole
message included, for the hub's whole life. Measured before the fix by the
independent read: 100 refused 8,001-character sends kept 10.5 MB, 20 refused
1 MB sends 81.5 MB. Any participant could do it. Measured after, here: no task
kept, 0.22 MB traced after the first hundred and 0.21 MB after the twenty
megabyte-sized ones (Python's own allocations, unchanged by the sends).
"""

from __future__ import annotations

import gc
import tracemalloc


def _send(client, headers, text, n, tag):
    for i in range(n):
        client.post("/a2a", headers=headers, json={
            "jsonrpc": "2.0", "id": i, "method": "SendMessage", "params": {
                "message": {"messageId": f"{tag}{i}", "role": "ROLE_USER",
                            "parts": [{"text": text}]}}})


def test_refused_sends_keep_no_task_and_no_memory(client, session):
    headers = {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
               "Authorization": f"Bearer {session['host_token']}", "A2A-Version": "1.0"}
    store = session["app"].state.a2a_handler.task_store._impl
    _send(client, headers, "warm up", 3, "w")
    gc.collect()
    # LOGGING OFF while measuring: pytest's log capture keeps every record in
    # memory, and the SDK logs each refusal, so traced memory under pytest
    # measured the capture (1.5 MB per hundred), not the hub. In a running hub
    # those records go to the capped hub.log.
    import logging
    logging.disable(logging.CRITICAL)
    tracemalloc.start()
    try:
        _send(client, headers, "x" * 8001, 100, "a")          # each refused: over 8,000
        gc.collect()
        after_small = tracemalloc.get_traced_memory()[0]
        _send(client, headers, "x" * 1_000_000, 20, "b")      # refused, a megabyte each
        gc.collect()
        after_large = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
        logging.disable(logging.NOTSET)
    assert sum(len(v) for v in store.tasks.values()) == 0, "a refused send's task was kept"
    assert after_small < 2_000_000, f"{after_small / 1e6:.1f} MB after 100 refused sends"
    assert after_large < 4_000_000, f"{after_large / 1e6:.1f} MB after 20 refused 1 MB sends"


def test_an_accepted_send_keeps_no_task_either(client, session):
    headers = {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
               "Authorization": f"Bearer {session['host_token']}", "A2A-Version": "1.0"}
    _send(client, headers, "hello", 5, "ok")
    store = session["app"].state.a2a_handler.task_store._impl
    assert sum(len(v) for v in store.tasks.values()) == 0
