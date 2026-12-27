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
    mkdir -p "$out/raw-$name"; chmod a+rwx "$out/raw-$name"
    # Three machines and not one: their terminal is recorded here, as text, and drawn below as the others are.
    if [ "$name" = handoff ]; then
        ${PYTHON:-python3} "$here/handoff.py" "$out" --hosts "${COLLAB_HOSTS:?the folder benchmarks/hosts of the tree to be shown}"
        chmod a+rw "$out/raw-$name"/*.cast "$out/raw-$name"/*.json
    fi
    "$docker" run --rm --hostname workshop --tmpfs /home/demo:uid=1977,gid=1977,mode=755,exec \
        -v "$src":/collab/src:ro -v "$here":/make:ro -v "$out/raw-$name":/out -w /out "$image" \
        /opt/py/bin/python /opt/world/record.py "$name"
    # What a stand-in ran and collab refused is a story that is not true: stop.
    if grep -E '^[a-z0-9-]+ rc=[1-9]' "$out/raw-$name/$name.log" 2>/dev/null; then echo "$name: a command in the story failed" >&2; exit 1; fi
    # A clip is drawn from its cast, in the colours of the stills and at half their size; where nothing moves for longer, a second and a half stand for it.
    [ ! -f "$out/raw-$name/$name.cast" ] || "$docker" run --rm -v "$out":/out -w /out "$image" agg -q --font-family "DejaVu Sans Mono" --font-size 14 \
        --line-height 1.21 --fps-cap 8 --idle-time-limit 1.5 --last-frame-duration 3 \
        --theme 1e1e2e,cdd6f4,45475a,f38ba8,a6e3a1,f9e2af,89b4fa,f5c2e7,94e2d5,bac2de,585b70,f38ba8,a6e3a1,f9e2af,89b4fa,f5c2e7,94e2d5,a6adc8 \
        "raw-$name/$name.cast" "$name.gif"
    [ ! -f "$out/raw-$name/$name.cast" ] || cp "$out/raw-$name/$name.cast" "$out/$name.cast"
    for picture in "$out/raw-$name"/*.png; do
        # In 64 colours a picture of 340 KB has about a fifth of that, and the same letters.
        case $picture in */shot-*) continue ;; esac
        "$docker" run --rm -v "$out":/out -w /out "$image" ffmpeg -v error -y -i "raw-$name/$(basename "$picture")" \
            -vf 'split[a][b];[a]palettegen=max_colors=64[p];[b][p]paletteuse=dither=none' "$(basename "$picture")"
    done
done
