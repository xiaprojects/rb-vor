#!/usr/bin/env bash
# List the IQ captures under a folder that hold no fix, so they can be removed.
#
# Every *.cu8 found recursively is judged by `tools/vor_replay.py --check`
# (issue #10): the daemon's own DSP chain and validity flags, with the
# configuration in use. A capture with no valid window is printed together
# with its .json sidecar, one path per line. Nothing is deleted here.
#
# A capture that cannot be judged (no sidecar, unreadable, bad config) is
# reported on stderr and NOT listed: an error is never "no fix".
#
# Usage:
#   tools/prune_captures.sh [-0] [-v] DIR [-- vor_replay.py options]
#     -0   separate paths with NUL instead of newline (for xargs -0)
#     -v   also report every verdict on stderr, kept files included
#   Options after "--" go to vor_replay.py, e.g. --config FILE, --min-valid 3.
#   PYTHON selects the interpreter (default python3; on the Pi the venv's).
#
# Examples:
#   tools/prune_captures.sh captures/
#   tools/prune_captures.sh -0 ../roastbeef/test-data/20261128 | xargs -0 rm -v
#   PYTHON=/opt/addons/rb-vor/bin/python tools/prune_captures.sh /var/lib/rb-vor/captures \
#       -- --config /etc/rb-vor/rb-vor.json
#
# Exit status: 0 when every capture was judged, 2 when at least one could not
# be (those are on stderr), 64 on a usage error.

set -u

fmt='%s\n'          # a bash variable cannot hold a NUL, a format can
verbose=0
while getopts ":0vh" opt; do
    case $opt in
        0) fmt='%s\0' ;;
        v) verbose=1 ;;
        h) sed -n '2,27p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "usage: $0 [-0] [-v] DIR [-- vor_replay.py options]" >&2; exit 64 ;;
    esac
done
shift $((OPTIND - 1))

if [ $# -lt 1 ] || [ ! -d "$1" ]; then
    echo "usage: $0 [-0] [-v] DIR [-- vor_replay.py options]" >&2
    exit 64
fi
dir=$1
shift
[ "${1:-}" = "--" ] && shift

python=${PYTHON:-python3}
replay="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/vor_replay.py"

total=0 nofix=0 errors=0
while IFS= read -r -d '' f; do
    total=$((total + 1))
    verdict=$("$python" "$replay" "$f" --check "$@" 2>&1)
    rc=$?
    case $rc in
        0)  [ $verbose -eq 1 ] && printf '%s\n' "$verdict" >&2 ;;
        1)  nofix=$((nofix + 1))
            [ $verbose -eq 1 ] && printf '%s\n' "$verdict" >&2
            # shellcheck disable=SC2059
            printf "$fmt" "$f"
            side="${f%.cu8}.json"
            # shellcheck disable=SC2059
            [ -e "$side" ] && printf "$fmt" "$side" ;;
        *)  errors=$((errors + 1))
            printf 'not judged (exit %d): %s\n' "$rc" "$verdict" >&2 ;;
    esac
done < <(find "$dir" -type f -name '*.cu8' -print0 | sort -z)

printf '%d captures: %d with a fix, %d without (listed), %d not judged\n' \
    "$total" "$((total - nofix - errors))" "$nofix" "$errors" >&2
[ $errors -eq 0 ] || exit 2
exit 0
