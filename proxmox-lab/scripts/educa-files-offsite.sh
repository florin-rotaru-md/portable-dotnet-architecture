#!/usr/bin/env bash
# educa-files-offsite.sh — Educa's private files (contracts, dossiers, archives, onboarding documents), from their R2
# bucket to Digi Storage, encrypted on this node before they leave it
# (portable-dotnet-architecture/proxmox-lab/RECOVERY.md#educas-private-files). offsite-sync runs it each night; of the
# two nodes, the one running 1022 does the work, as for the database.
#
# What it keeps under digi-crypt:educa:
#   files/              the private files, as the last run found them in the bucket
#   removed/<stamp>/    what the run of that moment found gone from the bucket, for REMOVED_DAYS
#   erasures/           the list of erasures a restored database is erased again by
#                       (platform/docs/educa/ARCHITECTURE.md#studio-erasure). It stands apart: a line is added or written
#                       anew, never taken out because the bucket lost it, and no restore of files brings one back older
#   last-complete-run   "<stamp> <files> <bytes>", written last of all; backup-verify reads it each morning
#
# A run stopped anywhere is taken up by the next: what already arrived is not sent again. An object's key names one
# content for good (it is a uid), so its name and its size say whether it is here.
#
# Output: [ OK ] / [FAIL] lines, counts and uids alone. rclone's own words name files, so they stay on this node, in
# $LOG. Exit: 0 when the copy is whole, 1 otherwise.
#
# Usage: educa-files-offsite                     the nightly copy
#        educa-files-offsite --erasures          the list of erasures alone, every 15 minutes: silent unless it fails
#        educa-files-offsite --accept-removals   the nightly copy, once a person knows why most of the files are gone

set -uo pipefail
PATH=/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}
export PATH LC_ALL=C

HERE=$(dirname "$(readlink -f "$0")")
RETENTION=${BACKUP_RETENTION:-$HERE/backup-retention.py}
layout=$HERE/educa-files-layout
[ -r "$layout" ] || layout=$layout.sh
# shellcheck source=educa-files-layout.sh
. "$layout" || exit 1
VMID=1022
REMOVED_DAYS=192                # past the oldest database copy that may still name a removed file: two quarterly images
ERASURE_DAYS=288                # the platform takes a line out 257 days after it was written (Studio:BackupErasureDays)
REMOVALS_FREE=64                # a night may lose this many files, or half of them, before a person is asked
LOG=${EDUCA_FILES_LOG:-/var/log/educa-files-offsite.log}
RCLONE_OPTS=(--retries 3 --low-level-retries 5 --stats 0 --log-level ERROR --log-file "$LOG")

MODE=${1:-}
case "$MODE" in
    '' | --erasures | --accept-removals) ;;
    *) echo "usage: educa-files-offsite [--erasures | --accept-removals]" >&2; exit 2 ;;
esac

RC=0
ok()   { [ "$MODE" = --erasures ] || printf '[ OK ] educa-files: %s\n' "$1"; }
fail() { [ "$MODE" = --erasures ] && printf '%s ' "$(date '+%F %T')"; printf '[FAIL] educa-files: %s\n' "$1"; RC=1; }
rcl()  { timeout 7200 rclone "$@" "${RCLONE_OPTS[@]}"; }

if [ "$(qm status "$VMID" 2> /dev/null | awk '{print $2}')" != running ]; then
    ok "the node running $VMID copies them"
    exit 0
fi
umask 077
if ! command -v rclone > /dev/null; then
    fail "rclone is not installed; see RECOVERY.md#digi-storage-and-rclone"
    exit 1
fi
for remote in "${EDUCA_BUCKET%%:*}:" "${EDUCA_COPY%%:*}:"; do
    if ! grep -qx "$remote" <<< "$(rclone listremotes 2> /dev/null)"; then
        fail "rclone remote '$remote' is missing; see RECOVERY.md#educas-private-files"
        exit 1
    fi
done

exec 9> "$EDUCA_LOCK"
if [ "$MODE" = --erasures ]; then
    flock -n 9 || exit 0
elif ! flock -w "${EDUCA_FILES_LOCK_WAIT_S:-900}" 9; then
    fail "another run or a restore holds $EDUCA_LOCK; nothing was copied"
    exit 1
fi
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# ── What has been kept long enough ───────────────────────────────────────────
# First, and whatever becomes of the rest: a bucket that does not answer keeps nothing here past its term.
if [ "$MODE" != --erasures ]; then
    for tree in files removed erasures; do
        if ! rcl mkdir "$EDUCA_COPY/$tree"; then
            fail "cannot write $EDUCA_COPY/$tree; see $LOG"
            exit 1
        fi
    done
    if rcl lsf --dirs-only "$EDUCA_COPY/removed" > "$TMP/runs"; then
        while read -r run; do
            rcl purge "$EDUCA_COPY/removed/${run%/}" || fail "could not delete $EDUCA_COPY/removed/${run%/}, past its $REMOVED_DAYS days; see $LOG"
        done < <(python3 "$RETENTION" older-than "$REMOVED_DAYS" < "$TMP/runs")
    else
        fail "cannot list $EDUCA_COPY/removed; see $LOG"
    fi
    rcl delete "$EDUCA_COPY/erasures" --min-age "${ERASURE_DAYS}d" || fail "the lines past their term are still in $EDUCA_COPY/erasures; see $LOG"
fi

# ── The list of erasures ─────────────────────────────────────────────────────
# "copy", never "sync": the bucket may lose lines, this may not. A line is written anew as its erasure goes on, so here
# the time counts too.
if ! rcl copy "$EDUCA_BUCKET/documents" "$EDUCA_COPY/erasures" "${EDUCA_ERASURES[@]}" --use-server-modtime; then
    fail "the list of erasures did not reach $EDUCA_COPY/erasures; see $LOG"
fi
[ "$MODE" = --erasures ] && exit "$RC"

# ── The files ────────────────────────────────────────────────────────────────
STAMP=$(date +%Y%m%d-%H%M%S)
if ! files "$EDUCA_BUCKET" "${EDUCA_PRIVATE[@]}" > "$TMP/bucket"; then
    fail "cannot list $EDUCA_BUCKET, so nothing was copied or removed; see $LOG"
    exit 1
fi
if ! files "$EDUCA_COPY/files" > "$TMP/copy"; then
    fail "cannot list $EDUCA_COPY/files, so nothing was copied or removed; see $LOG"
    exit 1
fi
comm -13 <(paths < "$TMP/bucket") <(paths < "$TMP/copy") > "$TMP/gone"
HAS=$(wc -l < "$TMP/bucket")
HAD=$(wc -l < "$TMP/copy")
GONE=$(wc -l < "$TMP/gone")

# A bucket emptied by mistake must not empty its copy: with most of the files gone, what is new is still added and
# nothing leaves the copy until a person says why. An empty bucket is no reason anybody can give.
if [ "$GONE" -gt 0 ] && { [ "$HAS" -eq 0 ] \
    || { [ "$MODE" != --accept-removals ] && [ "$GONE" -gt "$REMOVALS_FREE" ] && [ $((GONE * 2)) -gt "$HAD" ]; }; }; then
    rcl copy "$EDUCA_BUCKET" "$EDUCA_COPY/files" --size-only --fast-list "${EDUCA_PRIVATE[@]}" || fail "the new files did not reach $EDUCA_COPY/files; see $LOG"
    MOST=$(cut -d/ -f1-3 "$TMP/gone" | sort | uniq -c | sort -rn | awk 'NR <= 3 {printf "%s%s (%s)", sep, $2, $1; sep = ", "}')
    fail "$GONE of the copy's $HAD file(s) are gone from the bucket, which holds $HAS; nothing left the copy. Most of them are of: $MOST. $(
        [ "$HAS" -eq 0 ] || printf 'An erased space explains it: educa-files-offsite --accept-removals. '
    )Nothing explains it: RECOVERY.md#restore-educas-files"
    exit 1
fi

# --max-delete is what the listing above found and a few: a bucket emptied since then stops the run, too.
if ! rcl sync "$EDUCA_BUCKET" "$EDUCA_COPY/files" --backup-dir "$EDUCA_COPY/removed/$STAMP" --max-delete $((GONE + REMOVALS_FREE)) \
    --size-only --fast-list --transfers 8 "${EDUCA_PRIVATE[@]}"; then
    fail "the copy stopped before its end and the next run goes on from there; see $LOG"
    exit 1
fi

# ── Said last, of the copy itself ────────────────────────────────────────────
if ! files "$EDUCA_COPY/files" > "$TMP/copy"; then
    fail "cannot list $EDUCA_COPY/files after the copy; see $LOG"
    exit 1
fi
read -r COUNT BYTES < <(awk -F';' '{n++; b += $1} END {printf "%d %.0f\n", n, b}' "$TMP/copy")
if printf '%s %s %s\n' "$STAMP" "$COUNT" "$BYTES" | rcl rcat "$EDUCA_COPY/last-complete-run"; then
    ok "$COUNT file(s), $(numfmt --to=iec "$BYTES")B, are on Digi; $GONE left the bucket since the last run and are kept $REMOVED_DAYS days"
else
    fail "could not write $EDUCA_COPY/last-complete-run; see $LOG"
fi

exit "$RC"
