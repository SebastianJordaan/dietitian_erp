from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import re
import shutil
import signal
import sqlite3
import sys
import threading
import time
from pathlib import Path

from extract import extract_fields

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from db_startup.init_db import init_db


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/health":
            body = b'{"status":"ok"}\n'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        return


PROCESSED_NAME_RE = re.compile(r"^(?:[A-Za-z0-9-]+_)?(?:19|20)\d{6}\d{3,}\.pdf$", re.IGNORECASE)


def is_processed_filename(filename: str) -> bool:
    return PROCESSED_NAME_RE.match(filename) is not None


def processed_dest(docs_dir: Path, first_names: str, now: datetime | None = None) -> Path:
    """Build `<FirstNames>_<YYYYMMDD><NNN>.pdf` (or `<YYYYMMDD><NNN>.pdf` if empty)."""
    docs_dir.mkdir(parents=True, exist_ok=True)
    clean_name = re.sub(r"[^A-Za-z0-9-]+", "", first_names)
    date_str = (now or datetime.now()).strftime("%Y%m%d")
    prefix = f"{clean_name}_{date_str}" if clean_name else date_str
    seq_re = re.compile(rf"^{re.escape(prefix)}(\d+)\.pdf$", re.IGNORECASE)

    max_seq = 0
    for entry in docs_dir.iterdir():
        if entry.is_file():
            match = seq_re.match(entry.name)
            if match:
                max_seq = max(max_seq, int(match.group(1)))

    seq = max_seq + 1
    while True:
        candidate = docs_dir / f"{prefix}{seq:03d}.pdf"
        if not candidate.exists():
            return candidate
        seq += 1


def find_synced_file_id(state_file: Path | None, local_filename: str) -> str | None:
    if state_file is None or not state_file.is_file():
        return None
    matched_id: str | None = None
    for line in state_file.read_text(encoding="utf-8", errors="replace").splitlines():
        if "\t" not in line:
            continue
        file_id, synced_name = line.split("\t", 1)
        if synced_name == local_filename and file_id:
            # Take the latest entry in case an earlier file with the same name was already renamed.
            matched_id = file_id
    return matched_id


def queue_online_rename(pending_rename_dir: Path | None, file_id: str | None, new_name: str) -> None:
    if pending_rename_dir is None or not file_id:
        return
    pending_rename_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = pending_rename_dir / f"{file_id}.tmp"
    tmp_path.write_text(f"{new_name}\n", encoding="utf-8")
    os.replace(tmp_path, pending_rename_dir / file_id)


def is_stable_file(path: Path, stability_seconds: float, now: float) -> bool:
    stat = path.stat()
    return stat.st_size > 0 and (now - stat.st_mtime) >= stability_seconds


def process_pdf(
    pdf_path: Path,
    db_path: Path,
    docs_dir: Path,
    state_file: Path | None = None,
    pending_rename_dir: Path | None = None,
) -> Path:
    fields = dict(extract_fields(pdf_path))
    dest = processed_dest(docs_dir, fields.get("First Names", ""))
    with closing(sqlite3.connect(db_path, timeout=30.0)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        with conn:
            cursor = conn.execute(
                'INSERT INTO "Patient" ("FirstNames", "Surname", "IDnumber", "Email", "Cell", "AdmissionDate", "DocumentFile") VALUES (?, ?, ?, ?, ?, ?, ?)',
                (
                    fields.get("First Names", ""),
                    fields.get("Surname", ""),
                    fields.get("ID No.", ""),
                    fields.get("Email", ""),
                    fields.get("Cell", ""),
                    fields.get("Admission Date", ""),
                    dest.name,
                ),
            )
            patient_id = cursor.lastrowid
            conn.execute(
                'INSERT INTO "MedicalAid" ("MedicalAid", "MedAidNumber", "AuthNumber", "ICDCodes", "PatientID") VALUES (?, ?, ?, ?, ?)',
                (
                    fields.get("Medical Aid", ""),
                    fields.get("Med Aid No.", ""),
                    fields.get("Confirmed", ""),
                    fields.get("ICD Codes", ""),
                    patient_id,
                ),
            )
    shutil.move(str(pdf_path), str(dest))
    queue_online_rename(pending_rename_dir, find_synced_file_id(state_file, pdf_path.name), dest.name)
    print(f"Processed {pdf_path.name} -> {dest.name}", flush=True)
    return dest


def process_documents(
    docs_dir: Path,
    db_path: Path,
    stability_seconds: float,
    state_file: Path | None = None,
    pending_rename_dir: Path | None = None,
) -> int:
    docs_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    pdfs = sorted(p for p in docs_dir.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
    processed = 0
    for pdf_path in pdfs:
        try:
            if is_processed_filename(pdf_path.name):
                continue
            if not is_stable_file(pdf_path, stability_seconds, now):
                continue
            process_pdf(pdf_path, db_path, docs_dir, state_file, pending_rename_dir)
            processed += 1
        except Exception as exc:
            print(f"Failed to process {pdf_path.name}: {exc}", file=sys.stderr, flush=True)
    return processed


def main() -> int:
    db_path = Path(os.environ.get("DB_PATH", "/data/database/database.db"))
    popscripts_dir = Path(os.environ.get("POPSCRIPTS_DIR", "/app/popscripts"))
    docs_dir = Path(os.environ.get("OCR_WORK_DIR", "/data/documents"))
    state_file = Path(os.environ.get("STATE_FILE", str(docs_dir / ".gdrive_synced_ids")))
    pending_rename_dir = Path(
        os.environ.get("PENDING_RENAME_DIR", str(docs_dir / ".gdrive_pending_renames"))
    )
    poll_interval = float(os.environ.get("POLL_INTERVAL_SECONDS", "2.0"))
    stability_seconds = float(os.environ.get("FILE_STABILITY_SECONDS", "2.0"))
    health_port = int(os.environ.get("HEALTH_PORT", "8001"))

    init_db(db_path, popscripts_dir)
    docs_dir.mkdir(parents=True, exist_ok=True)
    pending_rename_dir.mkdir(parents=True, exist_ok=True)

    server = ThreadingHTTPServer(("0.0.0.0", health_port), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    stop_event = threading.Event()

    def stop_handler(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)

    print(f"Watching {docs_dir} -> {db_path} (health on :{health_port})", flush=True)
    try:
        while not stop_event.is_set():
            process_documents(docs_dir, db_path, stability_seconds, state_file, pending_rename_dir)
            stop_event.wait(poll_interval)
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
