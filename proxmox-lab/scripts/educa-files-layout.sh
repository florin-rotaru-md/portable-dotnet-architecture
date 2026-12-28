#!/usr/bin/env bash
# Sourced by educa-files-offsite, educa-files-restore and backup-verify: where Educa's private files are, where their
# copy is, and which of the bucket's files they are. The caller defines rcl(), its own way of running rclone.
# shellcheck disable=SC2034  # read by the scripts that source this
EDUCA_ROOT=educa                                        # Storage:Root: the first segment of every key
EDUCA_BUCKET=r2-educa:educa-storage/$EDUCA_ROOT         # the remote's key only reads
EDUCA_COPY=digi-crypt:educa
EDUCA_LOCK=${EDUCA_FILES_LOCK:-/run/educa-files.lock}   # the nightly copy and a restore, never at once

# Storage:Paths of platform/Apps/Educa/Educa.Server/appsettings.json: the public pictures are not private files, the
# probes live seconds, and the list of erasures, a folder for each kind of line, is copied apart. Whatever else the
# bucket holds is a private file.
EDUCA_PRIVATE=(--exclude '/media/**' --exclude '/probes/**' --exclude '/documents/erased-*/**')
EDUCA_ERASURES=(--include '/erased-*/*')

# "<size>;<path>" of every file under a root, sorted; more filters may follow it.
files() { rcl lsf -R --files-only --fast-list --format sp --separator ';' "$@" | sort; }
# The paths alone, sorted, of such lines on stdin.
paths() { cut -d';' -f2- | sort; }
