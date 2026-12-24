"""S2.7, A6: a request built from the answer goes the whole way that one typed by hand goes, with the same approval."""
from __future__ import annotations

import asyncio

from collab import remote_delivery, remote_requests
from collab.client import remote_targets
from collab.protocol import KIND_CHAT, Envelope
from test_remote_strong_client import accept, remote, world  # noqa: F401  (fixtures)
from test_strong_approval_client import no_real_prompt  # noqa: F401  (fixture)


def test_a_request_built_from_the_answer_is_reviewed_approved_and_delivered(remote, monkeypatch):  # noqa: F811
    w = remote.world
    [name] = remote_targets.names(remote.profile)
    sender = w.store.participant_for_token(w.host_token)
    offer = remote_requests.make_offer(session_id="s_test", sender_id=sender.id, recipient_id=w.bob.id,
                                       target=name, kind="prompt", text="BUILT_FROM_THE_ANSWER")
    env = w.store.append(Envelope(kind=KIND_CHAT, sender=sender.name, sender_id=sender.id, to="bob",
                                  to_id=w.bob.id, room=None, text=remote_requests.wire_text(offer)))
    remote_requests.receive_envelope(remote.profile, env)
    # BEING TOLD APPROVED NOTHING: it waits, and is not delivered.
    states = {row["id"]: row["state"] for row in remote.inbox.list()}
    assert states[offer["id"]] == "pending" and remote_delivery.prepare(remote.profile) is None and w.hello.windows == []
    remote.offer = offer
    assert accept(remote) == 0 and len(w.hello.windows) == 1
    sent = []

    async def exchange(command, prompt, cwd, env, timeout, callback):
        sent.append(prompt)
    monkeypatch.setattr(remote_delivery, "_exchange", exchange)
    assert asyncio.run(remote_delivery.deliver(remote.profile, remote_delivery.prepare(remote.profile))) is True
    assert len(sent) == 1 and b"BUILT_FROM_THE_ANSWER" in sent[0]
