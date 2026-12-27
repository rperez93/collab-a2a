# The machine the pictures are taken on. It holds nobody's name, path or session: the user is `demo`, the host
# is `workshop`, and collab is the checkout mounted at /collab, read-only.
# Pinned by digest: a recorder that changes its font changes every picture at once.
FROM ghcr.io/charmbracelet/vhs@sha256:e88ed3faa06183a197fd44ded83e706098d9e4038b72da94bcdb9cb9b67e3527
# The image says `stable`, which was bookworm when it was built and is not now.
RUN sed -i -E 's/\b(old)?stable/bookworm/g' $(find /etc/apt -name '*.list' -o -name '*.sources'); \
    apt-get update && apt-get install -y --no-install-recommends asciinema tmux git python3-venv python3-pip procps \
    && rm -rf /var/lib/apt/lists/*
RUN python3 -m venv /opt/py && /opt/py/bin/pip install --no-cache-dir "cryptography>=46" "a2a-sdk[fastapi]>=1.1.2,<1.2" \
    "uvicorn>=0.30" "httpx>=0.28.1" "httpx-sse>=0.4" "packaging>=23" "Pillow>=12.1.1" "python-multipart>=0.0.18" "websockets>=14"
# WHAT DRAWS A CLIP, from its cast. The recorder left frames out where the machine was busy: a minute came out as twenty seconds.
RUN /opt/py/bin/python -c "import urllib.request as u; u.urlretrieve('https://github.com/asciinema/agg/releases/download/v1.9.0/agg-x86_64-unknown-linux-musl', '/usr/local/bin/agg')" \
    && echo "ddcbf6ca044c8ac3a434dcb9ee89fb9e3be87209982b7c2adb55f782e8f0f390  /usr/local/bin/agg" | sha256sum -c && chmod 755 /usr/local/bin/agg
RUN useradd -u 1977 -m -s /bin/bash demo && mkdir /out && chown demo /out
COPY world/ /opt/world/
RUN chmod -R a+rX /opt/world && chmod a+x /opt/world/bin/*
USER demo
ENV HOME=/home/demo USER=demo LOGNAME=demo LANG=C.UTF-8 PYTHONPATH=/collab/src PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/world/bin:/usr/bin:/bin COLLAB_CONFIG=/home/demo/.config/collab/config.json \
    COLLAB_STATE_DIR=/home/demo/.local/state/collab COLLAB_PEERS_DIR=/home/demo/.local/state/peers \
    XDG_RUNTIME_DIR=/home/demo/.run VHS_NO_SANDBOX=true
WORKDIR /home/demo
ENTRYPOINT []
