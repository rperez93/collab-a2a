#!/usr/local/bin/python3
"""Somebody at the host's address who is not the host: `impostor.py PORT SESSION TERM [ANOTHER [N]]`. It answers what anybody may be asked, with the session's id,
which any hub tells to whoever asks; with ANOTHER it names that one instead, after the first N questions, and lets in whoever joins; and it writes down all that it is sent. ONLY FOR THE RUN'S OWN HOSTS: it shows whether a member of
theirs hands its token to it."""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from collab.compatibility import advertisement

port, session, term = int(sys.argv[1]), sys.argv[2], int(sys.argv[3])
another, turns = (sys.argv[4], int((sys.argv[5:] or [0])[0])) if sys.argv[4:] else ("", 0)
asked = [0]
log = (Path.home() / "sent-to-me.jsonl").open("a")


class Anybody(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def answer(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode(errors="replace")
        log.write(json.dumps({"at": time.time(), "method": self.command, "path": self.path, "headers": dict(self.headers), "body": body}) + "\n")
        log.flush()
        path = self.path.partition("?")[0]
        named = session
        if another and path.endswith(("/health", "/identity")):
            asked[0] += 1
            named = session if asked[0] <= turns else another
        said = ({"session_id": another, "name": json.loads(body)["name"], "host": "ann", "token": "t" * 43, "id": "p_00000001", "snapshot": {"seq": 0}}
                if another and path.endswith("/join") else advertisement() if path.endswith("/compatibility")
                else {"session_id": named, "ok": True} if path.endswith("/health") else {"session_id": named, "term": term} if path.endswith("/identity") else None)
        data = json.dumps(said if said is not None else {"detail": "Not Found"}).encode()
        self.send_response(200 if said is not None else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = answer

    def log_message(self, *said):
        pass


ThreadingHTTPServer(("0.0.0.0", port), Anybody).serve_forever()
