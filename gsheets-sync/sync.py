from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from datetime import date, datetime
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
import threading
from urllib.parse import quote

HEADERS = [
    "Patient Name",
    "In",
    "Facility",
    "Referring Dr",
    "M. aid name",
    "Codes/ notes",
    "Dates and time codes. DC or other notes",
]
DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d")
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
SHEETS_SCOPE = ["https://www.googleapis.com/auth/spreadsheets"]
TOKEN_RE = re.compile(r"\([^)]*\)")
SHEET_URL_RE = re.compile(r"/spreadsheets/d/([a-zA-Z0-9_-]+)")


@dataclass
class PatientMonth:
    patient_name: str
    in_facility: str = ""
    facility_name: str = ""
    referring_dr: str = ""
    medical_aid: str = ""
    codes: list[str] = field(default_factory=list)
    tokens: list[str] = field(default_factory=list)


def extract_sheet_id(raw: str) -> str:
    value = raw.strip()
    match = SHEET_URL_RE.search(value)
    return match.group(1) if match else value


def parse_session_date(value: str | None) -> date | None:
    text = (value or "").strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def month_sheet_name(session_date: date) -> str:
    return session_date.strftime("%Y %B")


def format_session_token(session_date: date, session_code: str | None) -> str:
    code = (session_code or "").strip()
    if code:
        return f"({session_date:%d/%m} - {code})"
    return f"({session_date:%d/%m})"


def _split_codes(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def merge_codes(existing: str, incoming: list[str]) -> str:
    parts = _split_codes(existing)
    seen = {p.casefold() for p in parts}
    for code in incoming:
        if code.casefold() not in seen:
            parts.append(code)
            seen.add(code.casefold())
    return ", ".join(parts)


def merge_session_tokens(existing: str, incoming: list[str]) -> str:
    norm = lambda t: " ".join(t.split())
    existing_counts = Counter(norm(t) for t in TOKEN_RE.findall(existing))
    to_add: list[str] = []
    for token in incoming:
        key = norm(token)
        if existing_counts[key] > 0:
            existing_counts[key] -= 1
        else:
            to_add.append(token)
    if not to_add:
        return existing
    base = existing.strip()
    joined = " ".join(to_add)
    return f"{base} {joined}" if base else joined


def load_grouped_sessions(db_path: Path) -> dict[str, dict[str, PatientMonth]]:
    if not db_path.is_file():
        return {}

    with closing(sqlite3.connect(db_path, timeout=30.0)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            '''
            SELECT
                s.rowid AS session_rowid,
                s."InFacility",
                s."FacilityName",
                s."ReferringDr",
                s."MedicalAid",
                s."Codes",
                s."SessionDate",
                s."SessionCode",
                p."FirstNames",
                p."Surname"
            FROM "SessionInfo" s
            JOIN "Patient" p ON p."ID" = s."PatientID"
            ORDER BY s."SessionDate" ASC, s.rowid ASC
            '''
        ).fetchall()

    dated_rows: list[tuple[date, int, sqlite3.Row]] = []
    for row in rows:
        parsed = parse_session_date(row["SessionDate"])
        if parsed is None:
            print(
                f"Skipping SessionInfo rowid={row['session_rowid']}: invalid SessionDate {row['SessionDate']!r}",
                file=sys.stderr,
                flush=True,
            )
            continue
        dated_rows.append((parsed, row["session_rowid"], row))

    # Re-sort after parsing so mixed date string formats still group chronologically.
    dated_rows.sort(key=lambda item: (item[0], item[1]))

    grouped: dict[str, dict[str, PatientMonth]] = {}
    for parsed, rowid, row in dated_rows:
        patient_name = " ".join(
            part for part in ((row["FirstNames"] or "").strip(), (row["Surname"] or "").strip()) if part
        )
        if not patient_name:
            print(f"Skipping SessionInfo rowid={rowid}: empty patient name", file=sys.stderr, flush=True)
            continue

        sheet_title = month_sheet_name(parsed)
        sheet_patients = grouped.setdefault(sheet_title, {})
        key = patient_name.casefold()
        entry = sheet_patients.get(key)
        if entry is None:
            entry = PatientMonth(patient_name=patient_name)
            sheet_patients[key] = entry

        for attr, col in (
            ("in_facility", "InFacility"),
            ("facility_name", "FacilityName"),
            ("referring_dr", "ReferringDr"),
            ("medical_aid", "MedicalAid"),
        ):
            val = (row[col] or "").strip()
            if val:
                setattr(entry, attr, val)

        for code in _split_codes(row["Codes"]):
            if code.casefold() not in {c.casefold() for c in entry.codes}:
                entry.codes.append(code)

        entry.tokens.append(format_session_token(parsed, row["SessionCode"]))

    return grouped


def _a1_range(sheet_title: str, cell_range: str) -> str:
    escaped = sheet_title.replace("'", "''")
    return f"'{escaped}'!{cell_range}"


def _pad_row(row: list[str]) -> list[str]:
    return (row + [""] * len(HEADERS))[: len(HEADERS)]


class GoogleSheetsClient:
    def __init__(self, spreadsheet_id: str, sa_key_path: Path) -> None:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.service_account import Credentials

        creds = Credentials.from_service_account_file(str(sa_key_path), scopes=SHEETS_SCOPE)
        self.session = AuthorizedSession(creds)
        self.base_url = f"{SHEETS_API}/{spreadsheet_id}"

    def _request(self, method: str, url: str, **kwargs):
        resp = self.session.request(method, url, timeout=30, **kwargs)
        if not resp.ok:
            raise RuntimeError(f"Google Sheets API {method} {resp.status_code}: {resp.text}")
        return resp.json()

    def list_sheet_titles(self) -> set[str]:
        data = self._request("GET", self.base_url, params={"fields": "sheets.properties.title"})
        return {sheet["properties"]["title"] for sheet in data.get("sheets", [])}

    def create_sheet(self, title: str) -> None:
        self._request(
            "POST",
            f"{self.base_url}:batchUpdate",
            json={"requests": [{"addSheet": {"properties": {"title": title}}}]},
        )

    def get_values(self, sheet_title: str, cell_range: str = "A:G") -> list[list[str]]:
        encoded = quote(_a1_range(sheet_title, cell_range), safe="")
        data = self._request("GET", f"{self.base_url}/values/{encoded}")
        return data.get("values", [])

    def update_row(self, sheet_title: str, row_number: int, values: list[str]) -> None:
        encoded = quote(_a1_range(sheet_title, f"A{row_number}:G{row_number}"), safe="")
        self._request(
            "PUT",
            f"{self.base_url}/values/{encoded}",
            params={"valueInputOption": "RAW"},
            json={"values": [values]},
        )

    def append_row(self, sheet_title: str, values: list[str]) -> None:
        encoded = quote(_a1_range(sheet_title, "A:G"), safe="")
        self._request(
            "POST",
            f"{self.base_url}/values/{encoded}:append",
            params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
            json={"values": [values]},
        )


def sync_sessions_to_sheets(db_path: Path, client: GoogleSheetsClient) -> tuple[int, int]:
    grouped = load_grouped_sessions(db_path)
    if not grouped:
        return (0, 0)

    existing_titles = client.list_sheet_titles()
    created_count = 0
    updated_count = 0

    for sheet_title, patients in grouped.items():
        if sheet_title not in existing_titles:
            client.create_sheet(sheet_title)
            client.update_row(sheet_title, 1, HEADERS)
            existing_titles.add(sheet_title)
            rows = [HEADERS]
        else:
            rows = client.get_values(sheet_title, "A:G")
            if not rows:
                client.update_row(sheet_title, 1, HEADERS)
                rows = [HEADERS]

        # shortcut: matches rows by patient name and appends missing tokens only; upgrade to a synced-ID column if names collide or edits/deletes must propagate
        # Build lookup from normalized patient name to 1-based sheet row number.
        name_to_row: dict[str, tuple[int, list[str]]] = {}
        for idx, row in enumerate(rows[1:], start=2):
            padded = _pad_row(row)
            key = padded[0].strip().casefold()
            if key and key not in name_to_row:
                name_to_row[key] = (idx, padded)

        for key, entry in patients.items():
            if key not in name_to_row:
                new_row = [
                    entry.patient_name,
                    entry.in_facility,
                    entry.facility_name,
                    entry.referring_dr,
                    entry.medical_aid,
                    ", ".join(entry.codes),
                    " ".join(entry.tokens),
                ]
                client.append_row(sheet_title, new_row)
                created_count += 1
                continue

            row_num, current = name_to_row[key]
            merged = [
                current[0],
                current[1] or entry.in_facility,
                current[2] or entry.facility_name,
                current[3] or entry.referring_dr,
                current[4] or entry.medical_aid,
                merge_codes(current[5], entry.codes),
                merge_session_tokens(current[6], entry.tokens),
            ]
            if merged != current:
                client.update_row(sheet_title, row_num, merged)
                updated_count += 1

    return (created_count, updated_count)


def main() -> int:
    db_path = Path(os.environ.get("DB_PATH", "/data/database/database.db"))
    sheet_id = extract_sheet_id(os.environ.get("GSHEET_ID", ""))
    sa_key_path = Path(os.environ.get("GOOGLE_SA_KEY_PATH", "/config/service-account.json"))
    interval = int(os.environ.get("SYNC_INTERVAL_SECONDS", "300"))

    if not sheet_id:
        print("GSHEET_ID is required", file=sys.stderr, flush=True)
        return 1
    if not sa_key_path.is_file():
        print(f"Service account key not found: {sa_key_path}", file=sys.stderr, flush=True)
        return 1

    client = GoogleSheetsClient(sheet_id, sa_key_path)
    stop_event = threading.Event()

    def stop_handler(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)

    print(f"Syncing {db_path} -> Google Sheet {sheet_id} every {interval}s", flush=True)
    while not stop_event.is_set():
        try:
            created, updated = sync_sessions_to_sheets(db_path, client)
            print(f"Sync complete: {created} added, {updated} updated", flush=True)
        except Exception as exc:
            print(f"Sync failed: {exc}; will retry next cycle", file=sys.stderr, flush=True)
        stop_event.wait(interval)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
