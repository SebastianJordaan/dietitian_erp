#!/bin/sh
set -eu

INBOX_DIR="${INBOX_DIR:-/data/documents/inbox}"
STAGING_DIR="${STAGING_DIR:-/data/documents/.gdrive-staging}"
STATE_FILE="${STATE_FILE:-/data/documents/.gdrive_synced_ids}"
SYNC_INTERVAL_SECONDS="${SYNC_INTERVAL_SECONDS:-30}"
SA_FILE="${RCLONE_CONFIG_GDRIVE_SERVICE_ACCOUNT_FILE:-/config/service-account.json}"

if [ ! -r "$SA_FILE" ]; then
    echo "Service account key not found or unreadable: $SA_FILE" >&2
    exit 1
fi
if [ -z "${RCLONE_CONFIG_GDRIVE_ROOT_FOLDER_ID:-}" ]; then
    echo "RCLONE_CONFIG_GDRIVE_ROOT_FOLDER_ID is required" >&2
    exit 1
fi

mkdir -p "$INBOX_DIR" "$STAGING_DIR" "$(dirname "$STATE_FILE")"
touch "$STATE_FILE"
rm -f "$STAGING_DIR"/*

STOP=0
trap 'STOP=1' TERM INT

unique_inbox_dest() {
    name="$1"
    id="$2"
    candidate="$INBOX_DIR/$name"
    if [ ! -e "$candidate" ]; then
        printf '%s' "$candidate"
        return
    fi
    stem="${name%.*}"
    ext="${name##*.}"
    printf '%s/%s_%s.%s' "$INBOX_DIR" "$stem" "$id" "$ext"
}

sync_once() {
    if ! listing=$(rclone lsf --format "ip" --max-depth 1 --files-only --ignore-case --include "*.pdf" gdrive:); then
        echo "rclone lsf failed; will retry next cycle" >&2
        return 0
    fi

    printf '%s\n' "$listing" | while IFS= read -r line; do
        [ -n "$line" ] || continue
        file_id="${line%%;*}"
        filename="${line#*;}"
        filename="${filename##*/}"
        [ -n "$file_id" ] && [ -n "$filename" ] || continue

        if grep -Fxq "$file_id" "$STATE_FILE"; then
            continue
        fi

        rm -f "$STAGING_DIR"/*
        if ! rclone backend copyid gdrive: "$file_id" "$STAGING_DIR/"; then
            echo "Failed to download $filename ($file_id); will retry" >&2
            rm -f "$STAGING_DIR"/*
            continue
        fi

        staged_file="$STAGING_DIR/$filename"
        if [ ! -f "$staged_file" ]; then
            staged_file=$(find "$STAGING_DIR" -maxdepth 1 -type f | head -n 1 || true)
        fi
        if [ -z "$staged_file" ] || [ ! -f "$staged_file" ]; then
            echo "Downloaded file missing in staging for $filename ($file_id)" >&2
            continue
        fi

        dest=$(unique_inbox_dest "$filename" "$file_id")
        mv "$staged_file" "$dest"
        printf '%s\n' "$file_id" >> "$STATE_FILE"
        echo "Synced $filename ($file_id) -> $(basename "$dest")"
    done
}

echo "Syncing Google Drive folder $RCLONE_CONFIG_GDRIVE_ROOT_FOLDER_ID -> $INBOX_DIR every ${SYNC_INTERVAL_SECONDS}s"
while [ "$STOP" -eq 0 ]; do
    sync_once
    sleep "$SYNC_INTERVAL_SECONDS" &
    wait "$!" || true
done
