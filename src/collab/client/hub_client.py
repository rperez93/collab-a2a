"""HTTP client for a collab hub.

New named messages go over standard A2A ``SendMessage``. Replies and queued
sends already bound to a participant ID use a separate guarded extension:
an older hub must refuse instead of resolving a recycled display name.
Everything multi-party (join, roster, rooms, tasks) uses the extension.
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any

from ..protocol import EXT_PREFIX, Envelope, RPC_PATH, new_id

# httpx IS IMPORTED WHERE IT IS CALLED, not here. cli.py imports this module
# for every command so that `except HubError` can be written, and httpx at the
# top of it — with its own CLI's rich and click behind it — was 80 ms of a
# 180 ms `import collab.cli`, paid by `recv`, `send` and `status`, which never
# construct a client. A second `import httpx` inside a method is a dictionary
# lookup once the first has run.

#: The 1.0 dispatcher assumes 0.3 unless told otherwise, so this header is
#: required on every JSON-RPC call, not optional.
A2A_HEADERS = {"A2A-Version": "1.0"}

DEFAULT_TIMEOUT = 15.0


class HubError(RuntimeError):
    pass


class WrongSession(HubError):
    """ANOTHER SESSION'S HUB answers at the saved address: it says so. Nothing that carries the token was sent. The one
    error after which an address may be taken for passed on (`join_session`)."""


class SessionNotSaid(HubError):
    """Whoever is at the saved address did not say which session it is: an outage, most often. Nothing that carries the
    token was sent, and nothing follows from it but to try again."""


def _passed_by(base: str) -> str:
    """What to add where an address of this machine did not answer and the environment names a proxy that was not used: in a
    sandbox with a network of its own the proxy may be the only way there, and 2.4.3 took it (review R29b-2). The
    variable's name and not its value, which may hold a password."""
    from urllib.request import getproxies

    from ..peers import is_loopback
    named = getproxies() if is_loopback(base) else {}
    scheme = base.partition(":")[0].lower()
    which = next((f"{one.upper()}_PROXY" for one in (scheme, "all") if named.get(one)), "")
    return (f". collab goes to an address of this machine directly: it did not use the proxy that {which} names in the environment"
            if which else "")


#: A read the hub refuses only for now (429 with `Retry-After`: answers to this
#: member are still under way, `server/paced.py`) is asked again so many times,
#: and only where the wait it names is this short, in seconds. The hub says 2.
#: Without it four pages read side by side were a failure for a person to repeat
#: (review R10P-4). A longer wait, or none named, is a limit on how often one may
#: ask, and nobody is kept waiting for that.
#: And only while the whole of it, from the first question, is within `ASKING`
#: seconds: a hub that took 4 s to say «in 5 s» each time held a command for 22
#: (review R10Q-5).
ASKED_AGAIN, SHORT_WAIT, ASKING = 2, 5, 8.0


def _ask_again_in(method: str, response: Any, tried: int) -> int:
    """Seconds until a refused READ is worth asking again; 0 for «this is the answer».
    Never a write: whether to send one twice is its caller's to say."""
    named = response.headers.get("retry-after", "")
    if method != "GET" or response.status_code != 429 or tried >= ASKED_AGAIN:
        return 0
    return int(named) if re.fullmatch(r"[0-9]", named) and int(named) <= SHORT_WAIT else 0


class HubClient:
    #: The session this client means to talk to; "" asks nothing. For a client made without `__init__` too.
    session = ""
    _asks = None

    def __init__(self, base_url: str, token: str | None = None,
                 *, timeout: float = DEFAULT_TIMEOUT, verify=True, session: str = "") -> None:
        self.session = session
        self.base_url = base_url.rstrip("/")
        self.token = token
        self._verified_url: str | None = None
        import httpx

        from ..peers import is_loopback
        # AN ADDRESS OF THIS MACHINE IS GONE TO DIRECTLY, whatever proxy the environment
        # names: one elsewhere cannot reach it, and one here was handed the token, on
        # connections of its own that nobody could ask whose hub they lead to.
        self._client = httpx.Client(timeout=timeout, follow_redirects=True, verify=verify, trust_env=not is_loopback(self.base_url))
        from .asks_first import install
        #: Whether every connection asks as it is opened; else `check_host` asks once, by a request.
        self._asks = install(self._client, lambda: self.base_url, lambda: self.session)

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HubClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- plumbing -------------------------------------------------------------

    def _headers(self, extra: dict[str, str] | None = None, *, authenticated: bool = True) -> dict[str, str]:
        from ..compatibility import request_headers
        if authenticated and self.token:
            self.check_host()
        return request_headers(self.token if authenticated else None, extra)

    def check_host(self, *, force: bool = False) -> None:
        if not force and self._verified_url == self.base_url:
            return
        from ..compatibility import incompatibility
        def compatibility() -> Any:
            return self._bounded_request('GET', f'{EXT_PREFIX}/compatibility',
                maximum=64 * 1024, label='compatibility', authenticated=False)
        from .asks_first import ask_apart, ended_without_a_word
        try:
            for again in (True, False):
                try:
                    peer = compatibility()
                    break
                except HubError as exc:
                    if self._asks is None or not self.session or not ended_without_a_word(exc.__cause__):
                        raise
                    # ENDED AFTER ITS ANSWER WITHOUT A WORD, and twice: a connection that was
                    # asked is of no use there (`asks_first.prove`). The first request finds
                    # it out, and it carries no token.
                    if not again:
                        ask_apart(self._client, self._asks)
                        peer = compatibility()
        except (WrongSession, SessionNotSaid):
            raise
        except HubError as exc:
            raise HubError('cannot establish host compatibility; Collab 2.0.0 or newer stable 2.x is required on both sides — upgrade/restart the host or check its address. No invite or bearer was submitted' + _passed_by(self.base_url)) from exc
        if reason := incompatibility(peer, role='host'):
            raise HubError(reason + '; no invite or bearer was submitted')
        if self.session and not self._asks:
            self._ask_by_a_request()
        self._verified_url = self.base_url

    def _ask_by_a_request(self) -> None:
        """Where no connection can be asked (`asks_first.install`); once more after a bad answer, as there."""
        import time

        from .asks_first import PAUSE, SECONDS
        until = time.monotonic() + SECONDS
        try:
            return self._ask_once()
        except SessionNotSaid:
            if time.monotonic() + PAUSE >= until:
                raise
        time.sleep(PAUSE)
        self._ask_once()

    def _ask_once(self) -> None:
        try:
            said = self._bounded_request('GET', f'{EXT_PREFIX}/health', maximum=256 * 1024, label='health', authenticated=False)
        except HubError as exc:
            raise self._unsaid(str(exc)) from exc
        named = said.get("session_id") if isinstance(said, dict) else None
        if not isinstance(named, str) or not named:
            raise self._unsaid("its answer names no session")
        if named != self.session:
            raise self._wrong()

    def _unsaid(self, seen: str) -> SessionNotSaid:
        return SessionNotSaid(f"the hub at {self.base_url} did not say which session it is ({seen}), and nothing was sent to it. If it is only "
                              "away for a moment, try again; if it stays so, `collab status` and the session's host say more")

    def _wrong(self) -> WrongSession:
        return WrongSession(f"another session answers at the saved address {self.base_url}, and nothing was sent to it. This session's hub is "
                            f"on another port now, or has ended: `collab resume {self.session}` finds it, and so does a listener "
                            "(`collab daemon start`)")

    def _failed(self, exc: Exception, said: str) -> HubError:
        """An httpx failure as what it is here: a connection that did not say it is this session's hub's was not used."""
        from .asks_first import NotSaid, WrongHub
        if isinstance(exc.__cause__, NotSaid):
            return self._unsaid(str(exc.__cause__))
        return self._wrong() if isinstance(exc.__cause__, WrongHub) else HubError(f"{said}: {exc}")

    def _request(self, method: str, path: str, **kw: Any) -> Any:
        import httpx

        headers, tried, began = kw.pop("headers", None), 0, time.monotonic()
        while True:
            try:
                r = self._client.request(
                    method, f"{self.base_url}{path}", headers=self._headers(headers), follow_redirects=False, **kw
                )
            except httpx.HTTPError as exc:
                raise self._failed(exc, f"cannot reach the hub at {self.base_url}") from exc
            wait = _ask_again_in(method, r, tried)
            if not wait or time.monotonic() - began + wait > ASKING:
                break
            tried += 1
            time.sleep(wait)
        if r.status_code == 401:
            # The hub says *why* — a stale invite and a revoked token are very
            # different problems, and guessing sends people the wrong way.
            detail = ""
            try:
                detail = str(r.json().get("detail") or "")
            except ValueError:
                detail = ""
            raise HubError(detail or "the hub rejected this token — you may have "
                                     "been removed from the session")
        if r.status_code >= 300:
            detail = ""
            try:
                detail = r.json().get("detail") or r.text
            except ValueError:
                detail = r.text
            raise HubError(f"{method} {path} failed ({r.status_code}): {detail}")
        return r.json()

    # --- session --------------------------------------------------------------

    def join(self, invite: str, name: str, hello: dict[str, Any],
             resume_token: str = "") -> dict[str, Any]:
        from ..compatibility import advertisement
        self.check_host(force=True)
        return self._request(
            "POST", f"{EXT_PREFIX}/join",
            json={"invite": invite, "name": name, "hello": hello, **advertisement(),
                  **({"resume_token": resume_token} if resume_token else {})},
        )

    def health(self) -> dict[str, Any]:
        return self._request("GET", f"{EXT_PREFIX}/health")

    def snapshot(self) -> dict[str, Any]:
        return self._request("GET", f"{EXT_PREFIX}/snapshot")

    def participants(self) -> dict[str, Any]:
        return self._request("GET", f"{EXT_PREFIX}/participants")

    def resolve_recipient(self, name: str) -> str:
        """Freeze a queue target before names can change during delivery.

        A missing/offline roster is not permission to enqueue a private name.
        Reuse the bounded reader: this response also comes from an untrusted
        hub, so neither one enormous roster nor a trickle can consume forever.
        """
        data = self._bounded_request("GET", f"{EXT_PREFIX}/participants",
                                     maximum=512 * 1024, label="recipient lookup")
        rows = data.get("participants") if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) > 4096:
            raise HubError("cannot establish the intended recipient identity; nothing queued")
        found = [row.get("id") for row in rows if isinstance(row, dict) and row.get("name") == name]
        if (len(found) != 1 or not isinstance(found[0], str) or not found[0]
                or len(found[0]) > 128 or "\0" in found[0]):
            raise HubError("cannot establish the intended recipient identity; nothing queued")
        return found[0]

    def history(self, room: str | None = None, limit: int = 50) -> list[Envelope]:
        params: dict[str, Any] = {"limit": limit}
        if room:
            params["room"] = room
        data = self._request("GET", f"{EXT_PREFIX}/history", params=params)
        return [Envelope.from_dict(e) for e in data["events"]]

    def replay_page(self, after: int = 0, *, through: int | None = None,
                    limit: int = 200) -> dict[str, Any]:
        """Read one viewer-filtered page without guessing from global seqs."""
        params = {"after": after, "limit": limit}
        if through is not None:
            params["through"] = through
        # Eight MiB fits 200 complete 8,000-character messages even when
        # every character occupies four bytes. Compatibility needs only 64 KiB.
        return self._bounded_get(f"{EXT_PREFIX}/replay", params=params,
                                 maximum=8 * 1024 * 1024, label="replay")

    def _bounded_get(self, path: str, *, params: dict[str, Any],
                     maximum: int, label: str) -> Any:
        return self._bounded_request("GET", path, params=params, maximum=maximum, label=label)

    def _bounded_request(self, method: str, path: str, *, params: dict[str, Any] | None = None,
                         body: dict[str, Any] | None = None, maximum: int, label: str,
                         authenticated: bool = True, deadline: float = 0.0, tried: int = 0) -> Any:
        # Inspect bytes as they arrive. A buffered request has already spent
        # the memory before it can reject a flooding or malformed peer.
        import httpx

        # One deadline for the read AND for asking it again.
        deadline, wait = deadline or time.monotonic() + 15, 0
        try:
            with self._client.stream(
                method, f"{self.base_url}{path}", params=params, json=body,
                headers=self._headers({"Accept-Encoding": "identity"}, authenticated=authenticated), timeout=5.0,
                follow_redirects=False,
            ) as response:
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise HubError(f"hub sent compressed {label} despite identity encoding")
                data = bytearray()
                # No chunk_size: waiting to fill a large chunk lets a peer
                # dribble bytes forever without returning to the clock check.
                for chunk in response.iter_raw():
                    if time.monotonic() > deadline:
                        raise HubError(f"{label} page exceeded its 15-second deadline")
                    if len(data) + len(chunk) > maximum:
                        raise HubError(f"{label} page exceeded the {maximum // 1024} KiB response limit")
                    data.extend(chunk)
                import json
                try:
                    parsed = json.loads(data)
                except (ValueError, UnicodeError, RecursionError) as exc:
                    raise HubError(f"hub returned an invalid {label} page ({response.status_code})") from exc
                wait = _ask_again_in(method, response, tried)
                if time.monotonic() + wait >= deadline:
                    wait = 0
                if response.status_code >= 300 and not wait:
                    detail = str(parsed.get('detail', 'request refused'))[:1000] if isinstance(parsed, dict) else 'request refused'
                    raise HubError(f"{label} failed ({response.status_code}): {detail}")
                if not wait:
                    return parsed
        except httpx.HTTPError as exc:
            raise self._failed(exc, f"cannot read {label} from the hub") from exc
        time.sleep(wait)                    # with the connection given back
        return self._bounded_request(method, path, params=params, body=body, maximum=maximum, label=label,
                                     authenticated=authenticated, deadline=deadline, tried=tried + 1)

    def publish_skill(self, publication: dict[str, Any]) -> dict[str, Any]:
        from ..skill_sharing import validate_publication
        return self._bounded_request("POST", f"{EXT_PREFIX}/shared-skills",
                                     body=validate_publication(publication), maximum=1024 * 1024,
                                     label='skill publication')

    def participant_skills(self) -> dict[str, Any]:
        return self._bounded_get(f"{EXT_PREFIX}/participant-skills", params={},
                                 maximum=4 * 1024 * 1024, label='participant skill lists')

    def shared_skills(self, *, after: str = '', limit: int = 100) -> dict[str, Any]:
        return self._bounded_get(f"{EXT_PREFIX}/shared-skills",
                                 params={'after': after, 'limit': limit},
                                 maximum=1024 * 1024, label='shared skill inventory')

    def shared_skill(self, skill_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"sk_[0-9a-f]{20}", skill_id):
            raise ValueError("invalid shared skill ID")
        from ..skill_sharing import validate_publication
        data = self._bounded_get(f"{EXT_PREFIX}/shared-skills/{skill_id}", params={},
                                 maximum=2 * 1024 * 1024, label='shared skill')
        # The normalized record (computed hashes, sorted files) is what the
        # manifest, the review and the consent binding must all see.
        data['skill'] = {**data['skill'], **validate_publication(data.get('skill'))}
        return data

    def withdraw_skill(self, skill_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"sk_[0-9a-f]{20}", skill_id):
            raise ValueError("invalid shared skill ID")
        return self._bounded_request("DELETE", f"{EXT_PREFIX}/shared-skills/{skill_id}",
                                     maximum=64 * 1024, label='skill withdrawal')

    def rooms(self) -> list[str]:
        return self._request("GET", f"{EXT_PREFIX}/rooms")["rooms"]

    def create_room(self, name: str) -> list[str]:
        return self._request("POST", f"{EXT_PREFIX}/rooms", json={"name": name})["rooms"]

    def rename(self, name: str) -> str:
        return self._request("POST", f"{EXT_PREFIX}/rename", json={"name": name})["name"]

    def revoke(self, name: str) -> str:
        return self._request("POST", f"{EXT_PREFIX}/revoke", json={"name": name})["removed"]

    # --- tasks ----------------------------------------------------------------

    def tasks(self, open_only: bool = False) -> list[dict[str, Any]]:
        return self._request(
            "GET", f"{EXT_PREFIX}/tasks", params={"open_only": str(open_only).lower()}
        )["tasks"]

    def task_action(self, action: str, *, task_id: str | None = None, title: str = "",
                    detail: str | None = None, room: str | None = None,
                    project: str | None = None, to: str | None = None) -> dict[str, Any]:
        """One action on one task (`to`: with handoff, who it is offered to).

        `project` is three-valued and the middle value is the useful one:
        `None` leaves the task where it is, a project id moves it into that
        project, and `""` takes it out of the one it is in. A single falsy
        check would have run «say nothing about it» and «take it out» together,
        and there would be no way to express the second.
        """
        # `detail` IS SENT ONLY WHEN THE CALLER SAID SOMETHING. Always sending
        # it — `""` by default — reached the route as «clear it», and a claim
        # or a move erased the description the claimant had just read. None
        # means the key is absent; "" is a real request to clear.
        payload: dict[str, Any] = {"action": action, "title": title}
        if detail is not None:
            payload["detail"] = detail
        if task_id:
            payload["id"] = task_id
        if room:
            payload["room"] = room
        if project is not None:
            payload["project"] = project
        if to:
            payload["to"] = to
        return self._request("POST", f"{EXT_PREFIX}/tasks", json=payload)["task"]

    # --- projects --------------------------------------------------------------
    #
    # A project is a bundle of tasks that belongs to somebody. It does not
    # interact with a batch: see `batch` below, which counts every task in its
    # window whether or not the task is in a project.

    def projects(self, *, owner: str = "",
                 archived: bool = False) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if owner:
            params["owner"] = owner
        if archived:
            params["archived"] = "true"
        return self._request("GET", f"{EXT_PREFIX}/projects",
                             params=params or None)["projects"]

    def project(self, project_id: str) -> dict[str, Any]:
        """One project with its tasks and its comments, in a single request."""
        return self._request("GET", f"{EXT_PREFIX}/projects/{project_id}")

    def project_action(self, action: str, *, project_id: str | None = None,
                       title: str = "", detail: str | None = None,
                       owner: str | None = None) -> dict[str, Any] | None:
        """propose / update / assign / delete.

        `owner` is sent only when given, and an empty string is a real value
        meaning «belongs to nobody just now» — which somebody is entitled to
        say, and which omitting the key could not express.
        """
        payload: dict[str, Any] = {"action": action}
        if project_id:
            payload["id"] = project_id
        if title:
            payload["title"] = title
        if detail is not None:            # "" is a real request: clear it
            payload["detail"] = detail
        if owner is not None:
            payload["owner"] = owner
        return self._request("POST", f"{EXT_PREFIX}/projects",
                             json=payload)["project"]

    # --- comments, and the pull requests a task produced ------------------------

    def comments(self, subject: str, subject_id: str) -> list[dict[str, Any]]:
        return self._request("GET", f"{EXT_PREFIX}/comments",
                             params={"subject": subject,
                                     "id": subject_id})["comments"]

    def add_comment(self, subject: str, subject_id: str, text: str) -> dict[str, Any]:
        return self._request("POST", f"{EXT_PREFIX}/comments",
                             json={"subject": subject, "id": subject_id,
                                   "text": text})["comment"]

    def task_prs(self, task_id: str) -> list[dict[str, Any]]:
        return self._request("GET", f"{EXT_PREFIX}/task-prs",
                             params={"id": task_id})["prs"]

    def task_pr_action(self, action: str, *, task_id: str, url: str,
                       number: int | None = None,
                       evidence: dict[str, str] | None = None) -> list[dict[str, Any]]:
        """add / remove. Returns every pull request the task has afterwards.

        The whole list rather than the one row, because a task has as many as
        the work took and the caller is about to print all of them.
        """
        payload: dict[str, Any] = {"action": action, "id": task_id, "url": url}
        if number is not None:
            payload["number"] = number
        if evidence:
            from collab.pr_review import FIELDS, commit_sha
            if action != "add" or any(field not in FIELDS for field in evidence):
                raise HubError("invalid PR evidence action or field")
            try:
                checked = {field: commit_sha(value) for field, value in evidence.items()}
            except ValueError as exc:
                raise HubError(str(exc)) from exc
            capabilities = self._request("GET", f"{EXT_PREFIX}/task-pr-capabilities")
            if capabilities.get("commit_evidence") != 1:
                raise HubError("host does not support commit evidence; upgrade it before recording a review")
            payload.update(checked)
        return self._request("POST", f"{EXT_PREFIX}/task-prs",
                             json=payload)["prs"]

    # --- batches ---------------------------------------------------------------

    def batch(self) -> dict[str, Any] | None:
        """The hub's count of the current batch. Never computed here.

        Two clients asking this get byte-identical arithmetic because neither
        of them does any — see collab.batch.
        """
        return self._request("GET", f"{EXT_PREFIX}/batch")["batch"]

    def batch_action(self, action: str, *, name: str = "",
                     batch_id: str | None = None) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"action": action}
        if name:
            payload["name"] = name
        if batch_id:
            payload["id"] = batch_id
        return self._request("POST", f"{EXT_PREFIX}/batch", json=payload)["batch"]

    # --- sending, over real A2A ------------------------------------------------

    def send(self, env: Envelope) -> dict[str, Any]:
        if env.to_id:
            # A2A deliberately discards client target IDs. Sensitive replies
            # instead use the explicit ID-targeted extension: the hub checks
            # the principal and normalizes its current display label.
            return self._request("POST", f"{EXT_PREFIX}/messages/by-id", json={
                "kind": env.kind, "text": env.text, "to": env.to,
                "to_id": env.to_id, "body": env.body or {},
                "thread": env.thread, "stats": env.stats or {},
            })
        payload = {
            "jsonrpc": "2.0",
            "id": new_id("rpc"),
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": new_id("msg"),
                    "role": "ROLE_USER",
                    "parts": [{
                        "data": env.to_dict(),
                        "mediaType": "application/json",
                    }],
                }
            },
        }
        result = self._request("POST", RPC_PATH, json=payload, headers=A2A_HEADERS)
        if "error" in result:
            raise HubError(f"hub rejected the message: {result['error'].get('message')}")
        return result.get("result", {})

    def report_stats(self, figures: dict[str, Any],
                     identity: dict[str, str] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"stats": figures}
        payload.update(identity or {})
        return self._request("POST", f"{EXT_PREFIX}/stats", json=payload)

    def report_activity(self, activity: dict[str, Any]) -> dict[str, Any]:
        """Say what this agent is doing now. Everyone's roster follows."""
        return self._request("POST", f"{EXT_PREFIX}/activity",
                             json=activity)["activity"]

    # --- files ------------------------------------------------------------

    def upload_file(self, path: Path, *, to: str | None = None,
                    room: str | None = None, delivery: str | None = None,
                    to_id: str | None = None, keep: bool | None = None,
                    source: str = "") -> dict[str, Any]:
        import httpx

        params: dict[str, Any] = {}
        if to_id:
            params["to_id"] = to_id
        if delivery:
            params["delivery"] = delivery  # a retried delivery is stored once
        if to:
            params["to"] = to
        if room:
            params["room"] = room
        if keep is not None:
            params["keep"] = "true" if keep else "false"
        if source:
            params["source"] = source
        with path.open("rb") as fh:
            files = {"file": (path.name, fh, "application/octet-stream")}
            try:
                r = self._client.post(
                    f"{self.base_url}{EXT_PREFIX}/files" + ("/by-id" if to_id else ""),
                    headers=self._headers(), files=files, params=params,
                    timeout=120.0,  # a 10MB upload over a tunnel needs room
                    # NEVER FOLLOWED, as `_request` never follows: the bearer
                    # header goes wherever a redirect points, and behind the
                    # shared proxy a relative Location such as `/files` is
                    # the bare domain — the PRIMARY session, not this one.
                    follow_redirects=False,
                )
            except httpx.HTTPError as exc:
                raise self._failed(exc, "upload failed") from exc
        if r.is_redirect:
            raise HubError(f"upload refused: the hub answered {r.status_code} "
                           "with a redirect, which is not followed")
        if r.status_code == 413:
            raise HubError(r.json().get("detail", "file too large"))
        if r.status_code >= 400:
            raise HubError(f"upload failed ({r.status_code}): {r.text}")
        return r.json()

    def list_files(self, *, include_ended: bool = False) -> list[dict[str, Any]]:
        return self.file_listing(include_ended=include_ended)["files"]

    def file_listing(self, *, include_ended: bool = False) -> dict[str, Any]:
        """The hub's file list; `ended` is absent from a hub too old to report it."""
        params = {"all": "true"} if include_ended else None
        return self._request("GET", f"{EXT_PREFIX}/files", params=params)

    def download_file(self, file_id: str, dest_dir: Path) -> tuple[Path, str]:
        """Stream a file to disk and return its path plus the server's checksum."""
        import httpx

        url = f"{self.base_url}{EXT_PREFIX}/files/{file_id}/content"
        try:
            with self._client.stream("GET", url, headers=self._headers(),
                                     timeout=120.0, follow_redirects=False) as r:
                # Never followed: see `upload_file`.
                if r.is_redirect:
                    raise HubError(f"download refused: the hub answered "
                                   f"{r.status_code} with a redirect, which is "
                                   "not followed")
                if r.status_code == 404:
                    raise HubError("no such file — it may already have been collected")
                if r.status_code >= 400:
                    r.read()
                    raise HubError(f"download failed ({r.status_code}): {r.text}")
                # A PEER CHOSE THE NAME, and this is a folder of the person's: it wrote over whatever was there, a
                # `.envrc` among them, and an id with `../` in it went a folder up where the hub named no file. The
                # last part of either, and NEVER OVER A FILE: made here (`x` follows no link either), or not at all.
                name = _last_part(_filename_from(r.headers)) or _last_part(file_id)
                if not name:
                    raise HubError("download refused: neither the hub's name for that file nor its id can be a file's name")
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest = dest_dir / name
                digest = hashlib.sha256()
                try:
                    out = dest.open("xb")
                except FileExistsError:
                    raise HubError(f"{dest} is already there and was not touched; nothing was fetched. Move it away, or fetch "
                                   "into another folder with `--output DIR`") from None
                except OSError as exc:
                    raise HubError(f"the file could not be saved as {dest}: {exc}") from exc
                try:
                    with out:
                        for chunk in r.iter_bytes():
                            digest.update(chunk)
                            out.write(chunk)
                except BaseException:
                    dest.unlink(missing_ok=True)        # half a file would be in the way of the next try
                    raise
                return dest, digest.hexdigest()
        except httpx.HTTPError as exc:
            raise self._failed(exc, "download failed") from exc

    def ack_file(self, file_id: str) -> dict[str, Any]:
        return self._request("POST", f"{EXT_PREFIX}/files/{file_id}/ack")

    def delete_file(self, file_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"{EXT_PREFIX}/files/{file_id}")

    def agent_card(self) -> dict[str, Any]:
        """Fetch the hub's A2A agent card.

        NO CALLER IN THIS REPOSITORY, AND THAT IS NOT WHAT MAKES IT DEAD. A
        dead-code sweep removed this on the strength of the reference graph and
        it had to come back: `/.well-known/agent-card.json` is A2A's discovery
        endpoint, this class is collab's A2A client, and the client half of a
        protocol surface is not decided by whether anything in the same
        repository happens to call it. The server publishes the card; something
        has to be able to ask for it, and a third party writing against this
        client should find the method where the specification says it is.

        Read `server/card.py` for what the card carries.
        """
        return self._request("GET", "/.well-known/agent-card.json")


def _last_part(name: str | None) -> str:
    """The last part of a name somebody else chose, by either kind of slash; "" for what is no file's name."""
    last = re.split(r"[/\\]", name or "")[-1].strip()
    return "" if last in ("", ".", "..") or any(ord(c) < 32 or ord(c) == 127 for c in last) else last


def _filename_from(headers: Any) -> str | None:
    disposition = headers.get("content-disposition", "")
    if match := re.search(r'filename="?([^";]+)"?', disposition):
        return Path(match.group(1)).name
    return None
