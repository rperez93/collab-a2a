#!/bin/sh
# Makes the pictures and clips again, from this checkout: docs/media/make/make.sh OUT_DIR [TAPE …]
# DOCKER names the client (default `docker`). Look at every picture before it is kept.
#
# The home is in memory: on a disk that others were writing to, one fsync of collab's waited 22 seconds and the
# picture showed a command that seemed to hang.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
src=$(cd "$here/../../../src" && pwd)
docker=${DOCKER:-docker}
out=${1:?where to put them, an empty folder}
shift
[ $# -gt 0 ] || set -- "$here"/*.tape
mkdir -p "$out"; chmod a+rwx "$out"
"$docker" build -q -t collab-docs-media "$here" >/dev/null
for tape in "$@"; do
    name=$(basename "$tape" .tape)
    "$docker" run --rm --hostname workshop --tmpfs /home/demo:uid=1977,gid=1977,mode=755,exec \
        -v "$src":/collab/src:ro -v "$here":/make:ro -v "$out":/out -w /out collab-docs-media \
        sh -c "vhs /make/$name.tape >/home/demo/vhs.log 2>&1 || { cat /home/demo/vhs.log; exit 1; }
               cp /home/demo/stand-in.log /out/$name.log 2>/dev/null || true"
    # What a stand-in ran and collab refused is a story that is not true: stop.
    if grep -E 'rc=[1-9]' "$out/$name.log" 2>/dev/null; then echo "$name: a command in the story failed" >&2; exit 1; fi
    # A clip of 48 seconds is 1.76 MB as recorded, and 1.01 MB at eight frames a second in 64 colours: a terminal
    # has no more of either to lose. The size in rows and columns is not touched.
    if [ -f "$out/$name.gif" ]; then
        "$docker" run --rm -v "$out":/out -w /out collab-docs-media sh -c "ffmpeg -v error -y -i $name.gif -vf \
            'fps=8,split[a][b];[a]palettegen=max_colors=64:stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle' \
            small-$name.gif && mv small-$name.gif $name.gif"
    fi
    echo "$name: done"
done
