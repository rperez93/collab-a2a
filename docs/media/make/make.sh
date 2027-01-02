#!/bin/sh
# Makes the pictures and clips again, from this checkout: docs/media/make/make.sh OUT_DIR [STORY …]
# DOCKER names the client (default `docker`), COLLAB_SRC another checkout's src/. Look at every picture before it is kept.
#
# The home is in memory: on a disk that others were writing to, one fsync of collab's waited 22 seconds and the
# picture showed a command that seemed to hang.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
src=${COLLAB_SRC:-$(cd "$here/../../../src" && pwd)}
docker=${DOCKER:-docker}
out=${1:?where to put them, a new folder}
shift
if [ $# -eq 0 ]; then for story in "$here"/stories/*.json; do set -- "$@" "$(basename "$story" .json)"; done; fi
mkdir -p "$out"; chmod a+rwx "$out"
image=${COLLAB_MEDIA_IMAGE:-collab-docs-media}
"$docker" build -q -t "$image" "$here" >/dev/null
for name in "$@"; do
    raw=$out/raw-$name
    mkdir -p "$raw"; chmod a+rwx "$raw"
    # Three machines and not one: their terminal is recorded here, and drawn below as the others' are.
    if [ "$name" = handoff ]; then
        ${PYTHON:-python3} "$here/handoff.py" "$out" --hosts "${COLLAB_HOSTS:?the folder benchmarks/hosts of the tree to be shown}"
        chmod a+r "$raw"/*.cast "$raw"/*.json
    fi
    "$docker" run --rm --hostname workshop --tmpfs /home/demo:uid=1977,gid=1977,mode=755,exec \
        -v "$src":/collab/src:ro -v "$here":/make:ro -v "$raw":/out -w /out "$image" \
        /opt/py/bin/python /opt/world/record.py "$name"
    # What a stand-in ran and collab refused is a story that is not true: stop.
    if grep -E '^[a-z0-9-]+ rc=[1-9]' "$raw/$name.log" 2>/dev/null; then echo "$name: a command in the story failed" >&2; exit 1; fi
    rm -f "$raw/draw.cast" "$raw/still.gif"
    for made in "$raw"/*.png "$raw/$name.gif" "$raw/$name.cast"; do
        case $made in */last-seen.png) continue ;; esac
        [ ! -f "$made" ] || cp "$made" "$out/"
    done
done
