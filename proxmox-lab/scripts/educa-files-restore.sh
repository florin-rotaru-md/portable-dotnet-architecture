#!/usr/bin/env bash
# educa-files-restore.sh — put Educa's private files back in their bucket from the copy on Digi
# (portable-dotnet-architecture/proxmox-lab/RECOVERY.md#restore-educas-files), one file or all of them.
#
# The database says what is restored, never the copy: <list> is what `Educa.Server.dll stored-files` wrote from the
# database the platform will open with. What was erased has no row that names it, so it is on no list and does not come
# back; the copy may still hold it, and says how many such files it left where they are. One file is a list of one line.
#
# A file is taken from files/, the bucket as the last nightly run found it. One that a run found gone from the bucket,
# under removed/, is only told: named by a database that is up to date, it was lost, and --removed brings it back; named
# by a database restored from a copy, it was deleted since, and stays deleted.
#
# The other way round, a file of the bucket that a whole list does not name has no row: it was stored after the
# database's copy was made, or deleted from the database while this ran. Nobody can open it and nothing will erase it.
#
# NOTHING RUNS THIS FOR YOU: it writes to production storage, with a key made for the occasion and deleted after it.
# Run again after it stopped anywhere, it goes on with what is missing.
#
# Usage: educa-files-restore --erasures [--to <root>]             the lines of the list of erasures the bucket lacks
#        educa-files-restore <list> [--removed] [--to <root>]     the files of the list the bucket lacks, all then read back
#   --to   where the files go: another <remote>:<bucket>/<Storage:Root>, or a local directory for a drill

set -uo pipefail
PATH=/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}
export PATH LC_ALL=C

HERE=$(dirname "$(readlink -f "$0")")
RETENTION=${BACKUP_RETENTION:-$HERE/backup-retention.py}
layout=$HERE/educa-files-layout
[ -r "$layout" ] || layout=$layout.sh
# shellcheck source=educa-files-layout.sh
. "$layout" || exit 1
TO=${EDUCA_BUCKET/r2-educa:/r2-educa-restore:}     # the same bucket, through a remote whose key may write
RCLONE_OPTS=(--retries 3 --low-level-retries 5 --stats 0 --log-level ERROR)

usage() { echo "usage: educa-files-restore --erasures [--to <root>] | <list> [--removed] [--to <root>]" >&2; exit 2; }
LIST="" ERASURES=0 REMOVED=0
while [ $# -gt 0 ]; do
    case "$1" in
        --erasures) ERASURES=1 ;;
        --removed) REMOVED=1 ;;
        --to) shift; TO=${1:-}; [ -n "$TO" ] || usage ;;
        -*) usage ;;
        *) [ -z "$LIST" ] || usage; LIST=$1 ;;
    esac
    shift
done
if [ "$ERASURES" = 1 ]; then [ -z "$LIST" ] && [ "$REMOVED" = 0 ] || usage; else [ -s "$LIST" ] || usage; fi

RC=0
ok()   { printf '[ OK ] %s\n' "$1"; }
note() { printf '[NOTE] %s\n' "$1"; }
fail() { printf '[FAIL] %s\n' "$1"; RC=1; }
rcl()  { rclone "$@" "${RCLONE_OPTS[@]}"; }

# The nightly copy waits behind this lock: half a bucket would look to it like one that lost its files. It holds on this
# node alone, so run this on the one running 1022.
exec 9> "$EDUCA_LOCK"
flock -n 9 || { fail "educa-files-offsite holds $EDUCA_LOCK; run this again once it ended"; exit 1; }
umask 077
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
START=$(date +%s)

if ! rcl mkdir "$TO"; then
    fail "cannot write to $TO"
    exit 1
fi

if [ "$ERASURES" = 1 ]; then
    # Only what is missing: a line that stands in the bucket is at least as new as the copy's.
    if rcl mkdir "$TO/documents" && rcl copy "$EDUCA_COPY/erasures" "$TO/documents" --ignore-existing && files "$EDUCA_COPY/erasures" > "$TMP/copy" \
        && files "$TO/documents" "${EDUCA_ERASURES[@]}" > "$TMP/there" && [ -z "$(comm -23 <(paths < "$TMP/copy") <(paths < "$TMP/there"))" ]; then
        ok "erasures: all $(wc -l < "$TMP/copy") line(s) of the copy are in $TO, which holds $(wc -l < "$TMP/there")"
    else
        fail "erasures: not every line of the copy is in $TO; run this again before erase-restored"
    fi
    exit "$RC"
fi

# ── What the database names, and where each of it is ─────────────────────────
if ! files "$TO" "${EDUCA_PRIVATE[@]}" > "$TMP/there" || ! files "$EDUCA_COPY/files" > "$TMP/files" || ! files "$EDUCA_COPY/removed" > "$TMP/removed"; then
    fail "cannot list $TO, $EDUCA_COPY/files or $EDUCA_COPY/removed"
    exit 1
fi
python3 "$RETENTION" restore-plan "$EDUCA_ROOT" "$LIST" "$TMP/there" "$TMP/files" "$TMP/removed" > "$TMP/plan" || { fail "$LIST cannot be read"; exit 1; }
of() { awk -F'\t' -v from="$1" '$1 == from {print $2}' "$TMP/plan"; }
ok "list: the database names $(wc -l < "$TMP/plan") file(s), of which $(of there | wc -l) are already in $TO"

bring() {   # <where under the copy>
    of "$1" > "$TMP/take"
    [ -s "$TMP/take" ] || return 0
    if rcl copy "$EDUCA_COPY/$1" "$TO" --files-from "$TMP/take" --no-traverse --transfers 8 --header-upload 'Cache-Control: private, no-store'; then
        ok "restore: $(wc -l < "$TMP/take") file(s) brought back from $1"
    else
        fail "restore: not every file came back from $1; run this again"
    fi
}
bring files
GONE=$(awk -F'\t' '$1 ~ "^removed/"' "$TMP/plan" | wc -l)
if [ "$GONE" -gt 0 ] && [ "$REMOVED" = 1 ]; then
    while read -r run; do bring "$run"; done < <(cut -f1 "$TMP/plan" | grep '^removed/' | sort -u)
elif [ "$GONE" -gt 0 ]; then
    fail "removed: $GONE file(s) the database names were deleted from the bucket before the last nightly run, and stay deleted. With a database that is up to date they were lost: run this again with --removed"
fi
if [ -n "$(of nowhere)" ]; then
    of nowhere > "$LIST.missing"
    fail "missing: $(wc -l < "$LIST.missing") file(s) the database names are nowhere in the copy; they are in $LIST.missing"
fi
note "left: $(comm -23 <(paths < "$TMP/files") <(cut -f2 "$TMP/plan" | sort) | wc -l) file(s) of the copy that no row of the database names were not brought back"

# ── Read back: the number, the sizes and the sums the database holds ─────────
grep -Ev "^nowhere$([ "$REMOVED" = 1 ] || printf '|^removed/')" "$TMP/plan" | cut -f2 | sort > "$TMP/expected"
awk -F'\t' -v skip=$((${#EDUCA_ROOT} + 2)) '{print substr($1, skip) "\t" $2 "\t" $3}' "$LIST" | sort -t"$(printf '\t')" -k1,1 > "$TMP/named"
join -t"$(printf '\t')" "$TMP/expected" "$TMP/named" > "$TMP/want"
if ! files "$TO" "${EDUCA_PRIVATE[@]}" | awk -F';' '{size = $1; sub(/^[0-9]+;/, ""); print $0 "\t" size}' | sort -t"$(printf '\t')" -k1,1 > "$TMP/there"; then
    fail "verify: cannot list $TO"
    exit 1
fi
SIZES=$(join -t"$(printf '\t')" "$TMP/want" "$TMP/there" | awk -F'\t' '$2 == "-" || $2 == $4' | wc -l)
awk -F'\t' '$3 != "-" {print $1}' "$TMP/want" > "$TMP/summed"
if ! rcl hashsum sha256 "$TO" --download --files-from "$TMP/summed" --transfers 8 > "$TMP/sums"; then
    fail "verify: cannot read every file of $TO back"
fi
SUMS=$(comm -12 <(awk -F'\t' '$3 != "-" {print $3 "  " $1}' "$TMP/want" | sort) <(sort "$TMP/sums") | wc -l)
BYTES=$(join -t"$(printf '\t')" -o 2.2 "$TMP/want" "$TMP/there" | awk '{b += $1} END {printf "%.0f", b}')
VERDICT="verify: $SIZES of $(wc -l < "$TMP/want") file(s) have the size and $SUMS of $(wc -l < "$TMP/summed") the SHA-256 the database holds; $BYTES bytes, $(($(date +%s) - START)) s"
if [ "$SIZES" -eq "$(wc -l < "$TMP/want")" ] && [ "$SUMS" -eq "$(wc -l < "$TMP/summed")" ]; then ok "$VERDICT"; else fail "$VERDICT"; fi
comm -23 <(cut -f1 "$TMP/there" | sort) <(cut -f2 "$TMP/plan" | sort) > "$LIST.unnamed"
note "unnamed: $(wc -l < "$LIST.unnamed") file(s) of $TO are on no line of the list; they are in $LIST.unnamed"

exit "$RC"
