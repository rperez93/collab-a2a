"""NO TEST ASKS ANOTHER MACHINE. Five tests of the way to a host had «192.168.1.50» for one that is not there, and really asked it, on the network of whoever ran them
(2026-12-30): at somebody's home it may be anybody's machine, and what a test then says depends on it.

AND GITHUB, by far the most asked: whoever ran the suite, on four Pythons, asked its API for a newer collab each time that a test started `collab host` or `collab join`
without saying otherwise, unseen until that night (`COLLAB_NO_UPDATE_CHECK` in `conftest.py`).

Here is what sees it: a hook on Python's own `connect`, in the suite's process (`conftest.py`) and in every Python that a test starts (`sitecustomize.py`). The connection
is REFUSED before anything leaves, noted, and the test that asked fails (`_no_other_machine_was_asked`): refused alone, it was taken for a host that is off.

NOT REACHED: programs that are no Python; a Python that is started by itself (`-I`, `-E`, `-S`), or by a shell or with an environment that has no PYTHONPATH; and what
Python has no event for, a datagram socket that is connected and THEN sends. Nor is the question of a name server for a name seen, and a datagram to all or to a group
passes for one to this machine, since a socket can be bound to such an address. And who is asked by a NAME, as GitHub is, is not asked at all where no name server
answers: then nothing is noted either.

NOT MEANT: this machine's own addresses, and a datagram socket that is only «connected», which sends nothing and tells which way out there is (`server/tunnel.py`)."""
import os
import sys

#: The file that each refusal is written into, by its name in the environment.
NOTED = "TESTS_OTHER_MACHINES_ASKED"
#: And the file of tests that is being read just now, which has no test yet.
READ = "TESTS_FILE_BEING_READ"


def _is_here(kind, family, address):
    """This machine itself: loopback, or an address that it has, which is one that a socket can be bound to."""
    host = str(address[0])
    if host in ("", "0.0.0.0", "::", "::1", "localhost") or host.startswith(("127.", "::ffff:127.")):
        return True
    from _socket import SOCK_DGRAM, inet_pton
    try:
        inet_pton(family, host.partition("%")[0])
        probe = kind(family, SOCK_DGRAM)
    except (OSError, ValueError, UnicodeError):
        return False                            # a name: where it leads is known only by asking
    try:
        probe.bind((host, 0, *address[2:]))      # one of the link alone is known only together with its interface
        return True
    except OSError:
        return False
    finally:
        probe.close()


def _seen(event, args):
    if event not in ("socket.connect", "socket.sendto", "socket.sendmsg"):
        return
    from _socket import AF_INET, AF_INET6, SOCK_DGRAM, socket as kind
    sock, address = args[0], args[1]
    if sock.family not in (AF_INET, AF_INET6) or not isinstance(address, tuple) or not address:
        return
    if event == "socket.connect" and sock.type == SOCK_DGRAM or _is_here(kind, sock.family, address):
        return
    import errno
    if noted := os.environ.get(NOTED):
        read = os.environ.get(READ)
        test = os.environ.get("PYTEST_CURRENT_TEST", "").rpartition(" (")[0] or ("no test, as " + read + " was read," if read else "no test")
        try:
            with open(noted, "a", encoding="utf-8", errors="replace") as out:
                out.write(f"{address[0]}:{address[1]} by {test} in {' '.join(sys.orig_argv)[:160]!r}\n")
        except OSError:
            pass
    raise OSError(errno.ENETUNREACH, f"tests/conftest.py: no test asks another machine, and {address[0]} is one")


def watch():
    sys.addaudithook(_seen)
