"""Hosts that share no file, on a network that can be cut: what `stories.py` and the test beside it run collab on.

WHAT A «HOST» IS HERE. A container with a file system, a hostname, a user, a process table and an address of its own, and an
install of collab from the package; and between them one private network with no way out. Until this, «another machine» was
in every test a second folder of the first, with another machine id written into it.

WHAT IT IS NOT: A SECOND COMPUTER. All of them have ONE KERNEL, and so one boot id and one processor clock; the wall clock is
one too, unless a host is given another (`clock`). Nothing here shows what two kernels, two networks' equipment or a public
tunnel do. Every record says so (`NOT_TWO_COMPUTERS`), and whoever quotes one is to say it too.

NOTHING IS LEFT, ALSO WHERE THE RUN IS KILLED. A process of its own (`_reap`) waits for the end of a pipe that only the run
holds: the kernel closes that whatever ended the run, SIGKILL included, and it then removes what bears the run's label. A
handler in the run itself would not have seen that. Behind it, every container ends by itself after `LIFE`.
The images are kept, since the next run needs them: `python3 benchmarks/hosts/stories.py clean` removes them.

DOCKER IS `docker-disposable` where that is installed, else `docker`; COLLAB_HOSTS_DOCKER names another.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any, Callable

TREE = Path(__file__).resolve().parents[2]
IMAGE = Path(__file__).resolve().parent / "image"
LABEL = "collab.hosts"
#: Seconds. The longest story waits out a key's ten minutes and a request's fifteen; three hours is past any of them.
LIFE = 3 * 3600
#: Processors for each host. A story of three then takes two at the most, and leaves the rest to whoever else works on the machine.
CPUS = os.environ.get("COLLAB_HOSTS_CPUS", "0.7")
NOT_TWO_COMPUTERS = ("containers on one computer: one kernel, one boot id, one processor clock; each with its own files, hostname, user, "
                     "processes, machine id and address")


def docker_program() -> str | None:
    named = os.environ.get("COLLAB_HOSTS_DOCKER")
    return named or shutil.which("docker-disposable") or shutil.which("docker")


def docker(*args: str, check: bool = True, timeout: float = 120, **how: Any) -> subprocess.CompletedProcess:
    done = subprocess.run([docker_program() or "docker", *args], capture_output=True, text=True, timeout=timeout, **how)
    if check and done.returncode:
        raise RuntimeError(f"docker {shlex.join(args)[:300]}: {(done.stderr or done.stdout).strip()[-1500:]}")
    return done


# --- the install ----------------------------------------------------------------------------------

def _sources(ref: str) -> dict[str, bytes]:
    """The package's files as `ref` has them, or as they lie in this tree now for "". By name, so that a digest is one."""
    wanted = ("pyproject.toml", "README.md", "LICENSE", "src")
    if ref:
        packed = subprocess.run(["git", "-C", str(TREE), "archive", "--format=tar", ref, *wanted], capture_output=True, check=True, timeout=60).stdout
        with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
            return {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}
    paths = [p for name in wanted for p in ([TREE / name] if (TREE / name).is_file() else sorted((TREE / name).rglob("*")))]
    return {str(p.relative_to(TREE)): p.read_bytes() for p in paths
            if p.is_file() and "__pycache__" not in p.parts and not any(part.endswith(".egg-info") for part in p.parts)}


def image(ref: str = "") -> str:
    """The name of an image with collab as `ref` has it (a tag, a commit; "" for this tree as it lies), built where there is none.

    NAMED BY ITS CONTENT: a run after an edit cannot take the image of before it."""
    files = _sources(ref)
    needs = "\n".join(tomllib.loads(files["pyproject.toml"].decode())["project"]["dependencies"]) + "\n"
    context = {**{f"collab/{name}": data for name, data in files.items()}, "needs.txt": needs.encode(),
               **{p.name: p.read_bytes() for p in IMAGE.iterdir() if p.is_file()}}
    digest = hashlib.sha256()
    for name in sorted(context):
        digest.update(f"{name}\0{len(context[name])}\0".encode() + context[name])
    tag = f"collab-hosts:{digest.hexdigest()[:16]}"
    if docker("image", "inspect", tag, check=False).returncode == 0:
        return tag
    with tempfile.TemporaryDirectory(prefix="collab-hosts-") as folder:
        for name, data in context.items():
            path = Path(folder) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        docker("build", "-q", "--label", f"{LABEL}=image", "-t", tag, folder, timeout=900)
    return tag


# --- the record -----------------------------------------------------------------------------------

class Record:
    """What was done and what each side said, in the order it happened, one JSON object a line. On disk at once."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder, self.path, self.began, self.rows = folder, folder / "record.jsonl", time.monotonic(), []

    def __call__(self, host: str, what: str, **more: Any) -> dict[str, Any]:
        row = {"t": round(time.monotonic() - self.began, 2), "wall": time.strftime("%F %T"), "host": host, "what": what, **more}
        self.rows.append(row)
        with self.path.open("a") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row

    def words(self) -> str:
        """The record for a person: one line each, long ones cut."""
        lines = []
        for row in self.rows:
            rest = {k: v for k, v in row.items() if k not in ("t", "wall", "host", "what")}
            said = "  ".join(f"{k}={v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}" for k, v in rest.items() if v not in ("", None))
            lines.append(f"{row['t']:8.2f}  {row['host']:6} {row['what']:9} {' '.join(said.split())[:400]}")
        return "\n".join(lines)


# --- the hosts ------------------------------------------------------------------------------------

class Host:
    """One of them. `name` is the person there, and the user's name; its machine is called by `hostname`."""

    def __init__(self, world: "Hosts", name: str, hostname: str, uid: int, ref: str, clock: int) -> None:
        self.world, self.name, self.hostname, self.ref = world, name, hostname, ref
        self.container = f"{world.run}-{name}"
        self.env = {"COLLAB_NO_TUNNEL": "1", "LANG": "C.UTF-8", "TERM": "xterm-256color", "USER": name, "HOME": f"/home/{name}", "COLLAB_HOME": f"/home/{name}/.collab",
                    "PATH": "/usr/local/bin:/usr/bin:/bin"}
        if clock:
            # A WALL CLOCK THAT IS WRONG, and only that one: a processor clock that jumped is a fault no machine has.
            self.env |= {"LD_PRELOAD": "/opt/clock.so", "WRONG_BY": str(clock)}
        docker("run", "-d", "--rm", "--init", "--name", self.container, "--hostname", hostname, "--network", world.network, "--network-alias", hostname,
               # THEIR HOMES IN MEMORY: every database there waits for the disk at each step, and on a busy one `collab host` took 35 s.
               # `exec` IS SAID, since Docker leaves it out: a station's own launcher lies there, and no agent that it started was ever woken.
               "--tmpfs", "/home:exec,mode=755,size=512m", "--cap-add", "NET_ADMIN", "--cpus", CPUS, "--label", f"{LABEL}={world.run}", image(ref), "sleep", str(LIFE))
        self.root(f"useradd -m -u {uid} {name} && mkdir -p /home/{name}/work && head -c16 /dev/urandom | od -An -tx1 | tr -d ' \\n' > /etc/machine-id"
                  f" && git init -q /home/{name}/work && chown -R {name}: /home/{name}")
        self.address = docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", self.container).stdout.strip()

    # -- what runs there

    def root(self, script: str) -> str:
        return docker("exec", "-u", "0", self.container, "sh", "-c", script).stdout

    def sh(self, *argv: str, timeout: float = 120, stdin: str = "", **env: str) -> subprocess.CompletedProcess:
        """A command of the person's, in their folder. Not in the record: `collab` is."""
        flags = [part for key, value in {**self.env, **env}.items() for part in ("-e", f"{key}={value}")]
        return docker("exec", *(["-i"] if stdin else []), "-u", self.name, "-w", f"/home/{self.name}/work", *flags, self.container, *argv,
                      check=False, timeout=timeout, **({"input": stdin} if stdin else {}))

    def collab(self, *args: str, timeout: float = 120, check: bool = True, program: str = "collab", **env: str) -> subprocess.CompletedProcess:
        began = time.monotonic()
        done = self.sh(program, *args, timeout=timeout, **env)
        self.world.record(self.name, "collab", args=shlex.join(args), rc=done.returncode, took=round(time.monotonic() - began, 2),
                          out=done.stdout.strip()[-4000:], err=done.stderr.strip()[-2000:])
        if check and done.returncode:
            raise AssertionError(f"{self.name}: collab {shlex.join(args)} ended with {done.returncode}: {(done.stderr or done.stdout)[-1500:]}")
        return done

    def python(self, code: str, *args: str, timeout: float = 60, stdin: str = "") -> Any:
        """What a program there prints as JSON, with this host's collab."""
        done = self.sh("python3", "-c", code, *args, timeout=timeout, stdin=stdin)
        if done.returncode:
            raise AssertionError(f"{self.name}: {done.stderr[-1500:]}")
        return json.loads(done.stdout)

    def write(self, path: str, text: str) -> None:
        """A file of the person's; `path` from their home."""
        done = self.sh("sh", "-c", f'mkdir -p "$(dirname "$HOME/{path}")" && cat > "$HOME/{path}"', stdin=text or "\n")
        assert done.returncode == 0, done.stderr

    # -- its terminal, and the agents in it

    def tmux(self, *args: str) -> str:
        done = self.sh("tmux", *args)
        assert done.returncode == 0, done.stderr
        return done.stdout

    def terminal(self) -> None:
        self.tmux("new-session", "-d", "-s", "main", "-x", "160", "-y", "45", "sh")

    def window(self, *argv: str, **env: str) -> str:
        flags = [part for key, value in env.items() for part in ("-e", f"{key}={value}")]
        return self.tmux("new-window", "-d", "-P", "-F", "#{pane_id}", "-t", "main:", *flags, *argv).strip()

    def type(self, pane: str, text: str) -> None:
        self.tmux("send-keys", "-t", pane, "-l", text)
        self.tmux("send-keys", "-t", pane, "Enter")

    def typed(self, *args: str, timeout: float = 120, check: bool = True, close: bool = True, **env: str) -> subprocess.CompletedProcess:
        """`collab ARGS` as the PERSON types it, in a terminal, with a key of their own (`image/person.py`). They say `y` where asked,
        and then close that window, or leave it open (`close`): a station opens its agents beside the window it was begun in."""
        return self.finish(self.start(*args, **env), timeout, check, close)

    def start(self, *args: str, **env: str) -> dict[str, Any]:
        """The same, not waited for."""
        self._typed = getattr(self, "_typed", 0) + 1
        out = f"/home/{self.name}/typed-{self._typed}"
        pane = self.window("sh", "-i", **env)
        # READ FROM THE PANE and through no pipe: a command whose output is one is in no terminal, and collab then takes no key.
        self.tmux("pipe-pane", "-t", pane, f"cat > {out}.out")
        self.type(pane, f"{shlex.join(['/opt/stand-ins/person.py', *args])}; echo $? > {out}.rc")
        self.world.record(self.name, "types", args=shlex.join(args))
        return {"pane": pane, "out": out, "args": args, "said": False}

    def finish(self, begun: dict[str, Any], timeout: float = 120, check: bool = True, close: bool = True) -> subprocess.CompletedProcess:
        pane, out, args = begun["pane"], begun["out"], begun["args"]

        def over() -> str:
            if not begun["said"] and "[y/N]" in self.tmux("capture-pane", "-p", "-t", pane):
                begun["said"] = True
                self.type(pane, "y")
            return self.sh("cat", f"{out}.rc").stdout.strip()
        rc = int(self.world.wait(over, f"{self.name}: collab {shlex.join(args)}", timeout))
        said = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\r", "", self.sh("cat", f"{out}.out").stdout)
        self.world.record(self.name, "typed", args=shlex.join(args), rc=rc, out=said.strip()[-4000:])
        if close:
            self.tmux("kill-pane", "-t", pane)
        if check and rc:
            raise AssertionError(f"{self.name}: typed collab {shlex.join(args)} ended with {rc}: {said[-1500:]}")
        return subprocess.CompletedProcess(args, rc, said, "")

    def agents(self) -> list[dict[str, Any]]:
        """All that every stand-in agent of this host wrote down, in order; `pid` says whose."""
        said = self.sh("sh", "-c", 'cd ~/agents 2>/dev/null && for f in *.jsonl; do [ -e "$f" ] && sed "s/^{/{\\"pid\\": ${f%.jsonl}, /" "$f"; done; true').stdout
        return sorted((json.loads(line) for line in said.splitlines() if line.strip()), key=lambda row: row["at"])

    def background(self, *argv: str) -> None:
        """A program of the machine's own, until the machine ends."""
        flags = [part for key, value in self.env.items() for part in ("-e", f"{key}={value}")]
        docker("exec", "-d", "-u", self.name, "-w", f"/home/{self.name}/work", *flags, self.container, *argv)

    def processes(self) -> list[str]:
        return [line.strip() for line in self.sh("ps", "-eo", "pid,args", "--no-headers").stdout.splitlines() if "ps -eo" not in line]

    # -- its link

    def link(self, state: str, *peers: "Host") -> None:
        """The cable. `cut`: nothing goes either way and NOTHING SAYS SO, as with a cable pulled somewhere in between – the machine's own
        interface stays up. With `peers`, only between them. `deaf`: what it says arrives, and no answer comes back. `unplugged`: this machine's own interface is gone, which it sees at once.
        `up`: whole again. Anything else is netem's, on what leaves here, such as «delay 400ms loss 5%» or «rate 256kbit»."""
        self.world.record(self.name, "link", state=state, **({"to": [p.name for p in peers]} if peers else {}))
        if state == "unplugged":
            docker("network", "disconnect", self.world.network, self.container)
        elif state == "deaf":
            self.root('nft \'add table inet cut; add chain inet cut in { type filter hook input priority 0 ; }; add rule inet cut in iifname != "lo" drop;\'')
        elif state == "cut":
            # LOOPBACK IS LEFT ALONE: the hub and its own listener are one machine.
            rules = "".join(f"add rule inet cut in ip saddr {p.address} drop; add rule inet cut out ip daddr {p.address} drop; " for p in peers) \
                or 'add rule inet cut in iifname != "lo" drop; add rule inet cut out oifname != "lo" drop; '
            self.root("nft '" + "add table inet cut; add chain inet cut in { type filter hook input priority 0 ; }; "
                      "add chain inet cut out { type filter hook output priority 0 ; }; " + rules + "'")
        elif state == "up":
            if not json.loads(docker("inspect", "-f", "{{json .NetworkSettings.Networks}}", self.container).stdout):
                docker("network", "connect", "--ip", self.address, "--alias", self.hostname, self.world.network, self.container)
            self.root("nft delete table inet cut 2>/dev/null; tc qdisc del dev eth0 root 2>/dev/null; true")
        else:
            self.root(f"tc qdisc replace dev eth0 root netem {state}")

    def keep(self) -> None:
        """Its state, its logs and its agents' notes, beside the record. All of it is a stand-in's."""
        into = self.world.record.folder / self.name
        into.mkdir(exist_ok=True)
        # Not `docker cp`, which sees nothing of what lies in memory. Sockets are not files, and tar says so: no fault.
        packed = subprocess.run([docker_program(), "exec", self.container, "tar", "-C", f"/home/{self.name}", "--exclude=software-keys", "-cf", "-", "."],
                                capture_output=True, timeout=120).stdout
        with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
            tar.extractall(into, filter="data")


class Hosts:
    """`with Hosts(folder) as world: a = world.host("ann", "ann-desk") …`"""

    def __init__(self, folder: Path) -> None:
        self.record, self.run, self.hosts = Record(Path(folder)), f"collab-hosts-{os.getpid()}-{os.urandom(3).hex()}", {}
        self.network = self.run + "-net"

    def __enter__(self) -> "Hosts":
        # IN A SESSION OF ITS OWN, so that a Ctrl-C meant for the run does not end what is to clean up after it.
        self._reaper = subprocess.Popen([sys.executable, __file__, "reap", self.run], stdin=subprocess.PIPE, start_new_session=True,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            # ITS OWN RANGE IS NAMED: an address can be asked for again after `unplugged` only on a network whose range somebody named.
            for _ in range(20):
                net = f"10.{200 + os.urandom(1)[0] % 50}.{os.urandom(1)[0]}.0/24"
                if docker("network", "create", "--internal", "--subnet", net, "--label", f"{LABEL}={self.run}", self.network, check=False).returncode == 0:
                    break
            else:
                raise RuntimeError("no free range for a network was found in twenty tries")
        except BaseException:
            self.__exit__()
            raise
        self.record("-", "began", hosts=NOT_TWO_COMPUTERS, tree=subprocess.run(
            ["git", "-C", str(TREE), "describe", "--always", "--dirty"], capture_output=True, text=True).stdout.strip())
        return self

    def host(self, name: str, hostname: str, ref: str = "", clock: int = 0) -> Host:
        made = self.hosts[name] = Host(self, name, hostname, 1000 + 7 * (len(self.hosts) + 1), ref, clock)
        self.record(name, "host", hostname=hostname, address=made.address, collab=made.sh("collab", "--version").stdout.strip(), ref=ref or "this tree", clock=clock)
        return made

    def certificates(self) -> None:
        """An authority of this run's own, which every host made so far trusts and nobody else does, and one certificate for each host's
        name. Its key is made in the first host and is gone with the run."""
        first = next(iter(self.hosts.values()))
        script = "set -e; mkdir -p ~/ca; cd ~/ca; openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 2 -subj /CN=stand-in-authority -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign,cRLSign -keyout ca.key -out ca.pem 2>/dev/null; "
        for host in self.hosts.values():
            script += (f"openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj /CN={host.hostname} -keyout {host.hostname}.key -out r.csr 2>/dev/null; "
                       f"printf 'subjectAltName=DNS:{host.hostname}\\nauthorityKeyIdentifier=keyid\\nsubjectKeyIdentifier=hash\\n' > x; openssl x509 -req -in r.csr -CA ca.pem -CAkey ca.key -CAcreateserial -days 2 -extfile x -out {host.hostname}.pem 2>/dev/null; ")
        assert first.sh("sh", "-c", script).returncode == 0
        for host in self.hosts.values():
            for name, into in (("ca.pem", "ca.pem"), (f"{host.hostname}.pem", "own.pem"), (f"{host.hostname}.key", "own.key")):
                host.write(into, first.sh("sh", "-c", f"cat ~/ca/{name}").stdout)
            # IN THE MACHINE'S OWN STORES, both of them: collab asks some addresses with its environment left aside, SSL_CERT_FILE with it.
            host.root(f'for store in "$(python3 -m certifi)" /usr/lib/ssl/cert.pem; do cat /home/{host.name}/ca.pem >> "$store"; done')

    def wait(self, check: Callable[[], Any], what: str, seconds: float = 60) -> Any:
        until, last = time.monotonic() + seconds, None
        while time.monotonic() < until:
            if last := check():
                return last
            time.sleep(0.25)
        raise AssertionError(f"timed out after {seconds:g} s waiting for {what}; last={last!r}")

    def __exit__(self, *error: Any) -> None:
        if error and error[0] is not None:
            self.record("-", "failed", why=f"{error[0].__name__}: {error[1]}"[:3000])
        for host in self.hosts.values():
            with contextlib.suppress(Exception):
                host.keep()
        with contextlib.suppress(OSError):
            self._reaper.stdin.close()
        self._reaper.wait(timeout=120)
        left = remains(self.run)
        self.record("-", "ended", left=left)
        (self.record.folder / "record.txt").write_text(self.record.words() + "\n")
        if left and not (error and error[0]):
            raise AssertionError(f"left behind: {left}")


def remains(run: str) -> list[str]:
    """What still bears a run's label."""
    return [f"{kind} {name}" for kind, argv in (("container", ("ps", "-a", "--format", "{{.Names}}")), ("network", ("network", "ls", "--format", "{{.Name}}")))
            for name in docker(*argv, "--filter", f"label={LABEL}={run}").stdout.split()]


def _reap(run: str) -> None:
    """Wait for the run's end, whatever it is, and remove what it made. BY ITS LABEL, and that label is this run's alone."""
    sys.stdin.buffer.read()
    for _ in range(5):
        for kind, name in (one.split(" ", 1) for one in remains(run)):
            docker(*(("rm", "-f", "-v", name) if kind == "container" else ("network", "rm", name)), check=False)
        if not remains(run):
            return
        time.sleep(1)


def clean() -> list[str]:
    """Remove the images. One that a run uses is left: docker refuses it."""
    return [name for name in docker("image", "ls", "--filter", f"label={LABEL}=image", "--format", "{{.Repository}}:{{.Tag}}").stdout.split()
            if docker("image", "rm", name, check=False).returncode == 0]


if __name__ == "__main__" and sys.argv[1:2] == ["reap"]:
    _reap(sys.argv[2])
