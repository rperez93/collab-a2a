# One install of collab as another person's machine has it: from the package, in a system of its own. Built by ../harness.py.
FROM debian:trixie-slim AS clock
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev
COPY clock.c /
RUN gcc -O1 -shared -fPIC -o /clock.so /clock.c

FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends git iproute2 nftables openssl procps tmux \
    && rm -rf /var/lib/apt/lists/*
# WHAT IT NEEDS BEFORE ITS OWN CODE, so that a tree with one line changed builds in seconds and asks nobody anything.
COPY needs.txt /tmp/needs.txt
RUN pip install --no-cache-dir --root-user-action=ignore setuptools wheel -r /tmp/needs.txt
COPY collab /opt/collab
# COMPILED ALL OF IT: this Python comes without its library's compiled files, and a user here can keep none.
RUN pip install --no-cache-dir --root-user-action=ignore --no-deps --no-build-isolation /opt/collab \
    && python -m compileall -q /usr/local/lib/python3.13
COPY --from=clock /clock.so /opt/clock.so
COPY agent.py person.py entrance.py ngrok.py impostor.py counting.py proxy.py wire.py relay.py /opt/stand-ins/
# NAMED AS THE CLI EACH STANDS FOR: collab knows an agent by its process's name. No real one is in the image.
RUN cd /opt/stand-ins && for name in codex claude; do cp agent.py $name; done && chmod 755 /opt/stand-ins/*
