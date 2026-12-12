#!/bin/sh
set -eu

DOCS_DIR="${DOCS_DIR:-${INBOX_DIR:-/data/documents}}"
STAGING_DIR="${STAGING_DIR:-/data/documents/.gdrive-staging}"
STATE_FILE="${STATE_FILE:-/data/documents/.gdrive_synced_ids}"
PENDING_RENAME_DIR="${PENDING_RENAME_DIR:-/data/documents/.gdrive_pending_renames}"
SYNC_INTERVAL_SECONDS="${SYNC_INTERVAL_SECONDS:-600}"
SA_FILE="${RCLONE_CONFIG_GDRIVE_SERVICE_ACCOUNT_FILE:-/config/service-account.json}"

if [ ! -r "$SA_FILE" ]; then
    echo "Service account key not found or unreadable: $SA_FILE" >&2
    exit 1
fi
if [ -z "${RCLONE_CONFIG_GDRIVE_ROOT_FOLDER_ID:-}" ]; then
    echo "RCLONE_CONFIG_GDRIVE_ROOT_FOLDER_ID is required" >&2
    exit 1
fi

mkdir -p "$DOCS_DIR" "$STAGING_DIR" "$PENDING_RENAME_DIR" "$(dirname "$STATE_FILE")"
touch "$STATE_FILE"
rm -f "$STAGING_DIR"/*

STOP=0
trap 'STOP=1' TERM INT

unique_dest() {
    name="$1"
    id="$2"
    candidate="$DOCS_DIR/$name"
    if [ ! -e "$candidate" ]; then
        printf '%s' "$candidate"
        return
    fi
    stem="${name%.*}"
    ext="${name##*.}"
    printf '%s/%s_%s.%s' "$DOCS_DIR" "$stem" "$id" "$ext"
}

is_synced() {
    tab=$(printf '\t')
    grep -Eq "^${1}(${tab}|$)" "$STATE_FILE"
}

process_pending_renames() {
    listing="$1"
    for pending_file in "$PENDING_RENAME_DIR"/*; do
        [ -f "$pending_file" ] || continue
        case "$pending_file" in
            *.tmp) continue ;;
        esac

        file_id=$(basename "$pending_file")
        new_name=$(tr -d '\r\n' < "$pending_file")
        if [ -z "$new_name" ]; then
            rm -f "$pending_file"
            continue
        fi

        current_line=$(printf '%s\n' "$listing" | grep -E "^${file_id};" | head -n 1 || true)
        current_name="${current_line#*;}"
        current_name="${current_name##*/}"

        if [ -z "$current_line" ] || [ -z "$current_name" ]; then
            echo "Pending rename skipped: $file_id no longer in Google Drive folder" >&2
            rm -f "$pending_file"
            continue
        fi

        if [ "$current_name" = "$new_name" ]; then
            rm -f "$pending_file"
            continue
        fi

        # shortcut: renames by filename via rclone moveto; upgrade to Drive API PATCH by file_id if duplicate source names occur
        if rclone moveto "gdrive:$current_name" "gdrive:$new_name"; then
            rm -f "$pending_file"
            echo "Renamed online ($file_id): $current_name -> $new_name"
        else
            echo "Failed to rename online ($file_id): $current_name -> $new_name; will retry" >&2
        fi
    done
}

sync_once() {
    if ! listing=$(rclone lsf --format "ip" --max-depth 1 --files-only --ignore-case --include "*.pdf" gdrive:); then
        echo "rclone lsf failed; will retry next cycle" >&2
        return 0
    fi

    process_pending_renames "$listing"

    tab=$(printf '\t')
    printf '%s\n' "$listing" | while IFS= read -r line; do
        [ -n "$line" ] || continue
        file_id="${line%%;*}"
        filename="${line#*;}"
        filename="${filename##*/}"
        [ -n "$file_id" ] && [ -n "$filename" ] || continue

        if is_synced "$file_id"; then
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

        dest=$(unique_dest "$filename" "$file_id")
        # Refresh mtime so ocr/worker.py waits FILE_STABILITY_SECONDS while STATE_FILE is written.
        touch "$staged_file"
        mv "$staged_file" "$dest"
        printf '%s%s%s\n' "$file_id" "$tab" "$(basename "$dest")" >> "$STATE_FILE"
        echo "Synced $filename ($file_id) -> $(basename "$dest")"
    done
}

echo "Syncing Google Drive folder $RCLONE_CONFIG_GDRIVE_ROOT_FOLDER_ID -> $DOCS_DIR every ${SYNC_INTERVAL_SECONDS}s"
while [ "$STOP" -eq 0 ]; do
    sync_once
    sleep "$SYNC_INTERVAL_SECONDS" &
    wait "$!" || true
done
