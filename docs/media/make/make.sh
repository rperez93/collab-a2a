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
    # A clip of 48 seconds was 1.76 MB as recorded, and 1.01 MB at eight frames a second in 64 colours: a terminal
    # has no more of either to lose. It is
    # shown at half the pixels of the stills, which stay at twice their size to be sharp.
    [ ! -f "$out/raw-$name/$name.gif" ] || "$docker" run --rm -v "$out":/out -w /out "$image" sh -c "
        ffmpeg -v error -y -i raw-$name/$name.gif -vf \
        'fps=8,scale=iw/2:-1:flags=area,split[a][b];[a]palettegen=max_colors=64:stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle' \
        $name.gif"
    [ ! -f "$out/raw-$name/$name.cast" ] || cp "$out/raw-$name/$name.cast" "$out/$name.cast"
    for picture in "$out/raw-$name"/*.png; do
        # In 64 colours a picture of 340 KB has about a fifth of that, and the same letters.
        case $picture in */shot-*) continue ;; esac
        "$docker" run --rm -v "$out":/out -w /out "$image" ffmpeg -v error -y -i "raw-$name/$(basename "$picture")" \
            -vf 'split[a][b];[a]palettegen=max_colors=64[p];[b][p]paletteuse=dither=none' "$(basename "$picture")"
    done
done
