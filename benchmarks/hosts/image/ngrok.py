#!/usr/local/bin/python3
"""A stand-in for a tunnel's agent, by the name collab looks for: `ngrok http PORT …`. NOTHING PUBLIC: it takes https connections on this
host's own port 8443, on the run's private network, and carries them to PORT; and it answers collab's question for its address.

WHAT IT HAS IN COMMON WITH A REAL ONE is what the hub sees: every member's connection comes from this machine, from a process that is
alive. WHAT IT HAS NOT: a service in between with rules of its own for a member that has gone silent. How long such a member stays
online behind a real tunnel cannot be told from this. At a real one it was for more than 471 s, when the watching ended (one run, 2026-12-27)."""
import json
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socket import gethostname

port, home = next(word for word in sys.argv[2:] if word.isdigit()), Path.home()
print("stand-in: no tunnel, a forwarder on this host", flush=True)


class Api(BaseHTTPRequestHandler):
    def do_GET(self):
        said = json.dumps({"tunnels": [{"name": "stand-in", "proto": "https", "public_url": f"https://{gethostname()}:8443",
                                        "config": {"addr": f"http://localhost:{port}", "inspect": False}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    def log_message(self, *said):
        pass


carries = subprocess.Popen(["/opt/stand-ins/entrance.py", "8443", port, str(home / "own.pem"), str(home / "own.key")])
try:
    ThreadingHTTPServer(("127.0.0.1", 4040), Api).serve_forever()
finally:
    carries.terminate()
