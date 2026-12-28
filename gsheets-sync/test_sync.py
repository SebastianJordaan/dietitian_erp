from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

import sync


class FakeSheetsClient:
    def __init__(self, initial: dict[str, list[list[str]]] | None = None) -> None:
        self.sheets: dict[str, list[list[str]]] = {
            name: [list(row) for row in rows] for name, rows in (initial or {}).items()
        }
        self.writes = 0

    def list_sheet_titles(self) -> set[str]:
        return set(self.sheets.keys())

    def create_sheet(self, title: str) -> None:
        self.sheets[title] = []

    def get_values(self, sheet_title: str, cell_range: str = "A:G") -> list[list[str]]:
        return [list(row) for row in self.sheets[sheet_title]]

    def update_row(self, sheet_title: str, row_number: int, values: list[str]) -> None:
        rows = self.sheets[sheet_title]
        while len(rows) < row_number:
            rows.append([])
        rows[row_number - 1] = list(values)
        self.writes += 1

    def append_row(self, sheet_title: str, values: list[str]) -> None:
        self.sheets[sheet_title].append(list(values))
        self.writes += 1


class SheetSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        schema_dir = Path(__file__).resolve().parent.parent / "db_startup"
        with closing(sqlite3.connect(self.db_path)) as conn:
            with conn:
                for name in ("001_create_patient.sql", "002_create_medicalAid.sql", "003_create_sessionInfo.sql"):
                    conn.executescript((schema_dir / name).read_text(encoding="utf-8"))
                conn.execute(
                    'INSERT INTO "Patient" ("FirstNames", "Surname") VALUES (?, ?)',
                    ("Ashleigh", "Vadivelu"),
                )

    def tearDown(self):
        self.tmp.cleanup()

    def _add_session(self, session_date: str, session_code: str, codes: str = "I10,E11.9,F31.9", patient_id: int = 1):
        with closing(sqlite3.connect(self.db_path)) as conn:
            with conn:
                conn.execute(
                    '''
                    INSERT INTO "SessionInfo"
                        ("InFacility", "FacilityName", "ReferringDr", "MedicalAid", "Codes", "SessionDate", "SessionCode", "PatientID")
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ''',
                    ("In", "Akeso", "Dr C Crookes", "Gems", codes, session_date, session_code, patient_id),
                )

    def test_extract_sheet_id(self):
        self.assertEqual(sync.extract_sheet_id("abc123_XYZ-9"), "abc123_XYZ-9")
        self.assertEqual(
            sync.extract_sheet_id("https://docs.google.com/spreadsheets/d/abc123_XYZ-9/edit#gid=0"),
            "abc123_XYZ-9",
        )

    def test_creates_month_sheet_with_headers_and_csv_format(self):
        self._add_session("2026-07-21", "205", "I10,E11.9")
        self._add_session("2026-07-30", "204", "E11.9,F31.9")
        self._add_session("2026-12-05", "201", "I10")
        self._add_session("bad-date", "999", "I10")

        client = FakeSheetsClient()
        created, updated = sync.sync_sessions_to_sheets(self.db_path, client)
        self.assertEqual((created, updated), (2, 0))
        self.assertEqual(set(client.sheets.keys()), {"2026 July", "2026 December"})
        self.assertEqual(client.sheets["2026 July"][0], sync.HEADERS)
        self.assertEqual(
            client.sheets["2026 July"][1],
            ["Ashleigh Vadivelu", "In", "Akeso", "Dr C Crookes", "Gems", "I10, E11.9, F31.9", "(21/07 - 205) (30/07 - 204)"],
        )
        self.assertEqual(
            client.sheets["2026 December"][1],
            ["Ashleigh Vadivelu", "In", "Akeso", "Dr C Crookes", "Gems", "I10", "(05/12 - 201)"],
        )

    def test_searches_existing_entry_and_appends_new_session_idempotently(self):
        self._add_session("2026-07-21", "205", "I10,E11.9")
        client = FakeSheetsClient(
            {
                "2026 July": [
                    sync.HEADERS,
                    ["Ashleigh Vadivelu ", "In", "Akeso", "Dr C Crookes", "Gems", "I10, E11.9", "(21/07 - 205) DC"],
                ]
            }
        )

        # First sync with same session should do zero writes.
        self.assertEqual(sync.sync_sessions_to_sheets(self.db_path, client), (0, 0))
        self.assertEqual(client.writes, 0)

        # Adding a second session in the same month updates the existing row in place and keeps DC note.
        self._add_session("2026-07-30", "204", "F31.9")
        self.assertEqual(sync.sync_sessions_to_sheets(self.db_path, client), (0, 1))
        self.assertEqual(len(client.sheets["2026 July"]), 2)
        self.assertEqual(
            client.sheets["2026 July"][1],
            ["Ashleigh Vadivelu ", "In", "Akeso", "Dr C Crookes", "Gems", "I10, E11.9, F31.9", "(21/07 - 205) DC (30/07 - 204)"],
        )

        # Running again does not duplicate the added session.
        writes_before = client.writes
        self.assertEqual(sync.sync_sessions_to_sheets(self.db_path, client), (0, 0))
        self.assertEqual(client.writes, writes_before)

    def test_empty_existing_sheet_gets_headers_and_duplicate_same_day_session(self):
        self._add_session("21/07/2026", "205", "I10")
        self._add_session("2026-07-21", "205", "I10")
        client = FakeSheetsClient({"2026 July": []})

        self.assertEqual(sync.sync_sessions_to_sheets(self.db_path, client), (1, 0))
        self.assertEqual(client.sheets["2026 July"][0], sync.HEADERS)
        self.assertEqual(client.sheets["2026 July"][1][6], "(21/07 - 205) (21/07 - 205)")


if __name__ == "__main__":
    unittest.main()
