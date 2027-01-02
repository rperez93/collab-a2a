# The machine the pictures are taken on. It holds nobody's name, path or session: the user is `demo`, the host
# is `workshop`, and collab is the checkout mounted at /collab, read-only.
# Pinned by digest, and what draws by its checksum: one that changes its font changes every picture at once.
FROM debian@sha256:8fc23199a66929a35c183c2592c022cd5a99f07fd512fc0e1b9cee4b7329fe2c
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates ffmpeg fonts-dejavu-core git procps python3-pip python3-venv tmux \
    && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /opt/py && /opt/py/bin/pip install --no-cache-dir "cryptography>=46" "a2a-sdk[fastapi]>=1.1.2,<1.2" \
    "uvicorn>=0.30" "httpx>=0.28.1" "httpx-sse>=0.4" "packaging>=23" "Pillow>=12.1.1" "python-multipart>=0.0.18" "websockets>=14"
# WHAT DRAWS, from the recorded text: https://github.com/asciinema/agg
RUN /opt/py/bin/python -c "import urllib.request as u; u.urlretrieve('https://github.com/asciinema/agg/releases/download/v1.9.0/agg-x86_64-unknown-linux-musl', '/usr/bin/agg')" \
    && echo "ddcbf6ca044c8ac3a434dcb9ee89fb9e3be87209982b7c2adb55f782e8f0f390  /usr/bin/agg" | sha256sum -c && chmod 755 /usr/bin/agg
RUN useradd -u 1977 -m -s /bin/bash demo && mkdir /out && chown demo /out
COPY world/ /opt/world/
RUN chmod -R a+rX /opt/world && chmod a+x /opt/world/bin/*
USER demo
ENV HOME=/home/demo USER=demo LOGNAME=demo LANG=C.UTF-8 PYTHONPATH=/collab/src PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/world/bin:/usr/bin:/bin COLLAB_CONFIG=/home/demo/.config/collab/config.json \
    COLLAB_STATE_DIR=/home/demo/.local/state/collab COLLAB_PEERS_DIR=/home/demo/.local/state/peers \
    XDG_RUNTIME_DIR=/home/demo/.run
WORKDIR /home/demo
ENTRYPOINT []
