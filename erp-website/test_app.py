from contextlib import closing
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

import app as web_app


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.orig_db_path = os.environ.get("DB_PATH")
        os.environ["DB_PATH"] = str(self.db_path)

        schema_dir = Path(__file__).resolve().parent.parent / "db_startup"
        with closing(sqlite3.connect(self.db_path)) as conn:
            with conn:
                for sql_file in ("001_create_patient.sql", "002_create_medicalAid.sql", "003_create_sessionInfo.sql", "004_create_dropdownOption.sql"):
                    conn.executescript((schema_dir / sql_file).read_text(encoding="utf-8"))
                conn.executemany(
                    'INSERT INTO "Patient" ("FirstNames", "Surname", "IDnumber", "Status") VALUES (?, ?, ?, ?)',
                    [
                        ("Alice Marie", "Van Der Berg", "9001015009087", "New"),
                        ("Bob", "Smith", "8505051234081", "New"),
                        ("100% Real", "User_One", "7701010000080", "New"),
                        ("Alice", "CompletedCase", "9901010000081", "Completed"),
                    ],
                )
        self.client = web_app.app.test_client()

    def tearDown(self):
        if self.orig_db_path is None:
            os.environ.pop("DB_PATH", None)
        else:
            os.environ["DB_PATH"] = self.orig_db_path
        self.tmp.cleanup()

    def test_search_first_surname_id_and_multi_term(self):
        resp = self.client.get("/?q=alice")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Alice Marie", resp.data)
        self.assertNotIn(b"Bob", resp.data)
        self.assertNotIn(b"CompletedCase", resp.data)

        resp = self.client.get("/?q=smith")
        self.assertIn(b"Bob", resp.data)
        self.assertNotIn(b"Alice Marie", resp.data)

        resp = self.client.get("/?q=900101")
        self.assertIn(b"Alice Marie", resp.data)
        self.assertNotIn(b"Bob", resp.data)

        resp = self.client.get("/?q=Alice+Berg")
        self.assertIn(b"Alice Marie", resp.data)
        self.assertNotIn(b"Bob", resp.data)

    def test_search_escapes_like_wildcards(self):
        resp = self.client.get("/?q=%25")
        self.assertIn(b"100% Real", resp.data)
        self.assertNotIn(b"Bob", resp.data)

        resp = self.client.get("/?q=_One")
        self.assertIn(b"User_One", resp.data)
        self.assertNotIn(b"Bob", resp.data)

    def test_status_toggle_and_update_preserve_search(self):
        resp = self.client.get("/?status=New&q=Alice")
        self.assertIn(b"/?status=Completed&amp;q=Alice", resp.data)

        resp = self.client.get("/?status=Completed&q=Alice")
        self.assertIn(b"CompletedCase", resp.data)
        self.assertNotIn(b"Alice Marie", resp.data)

        resp = self.client.post(
            "/patient/2/update",
            data={
                "FirstNames": "Bob",
                "Surname": "Smith",
                "IDnumber": "8505051234081",
                "Status": "New",
                "view_status": "New",
                "q": "Smith",
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("q=Smith", resp.headers["Location"])

    def test_no_match_message(self):
        resp = self.client.get("/?q=NoSuchPerson")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b'No New patient records found matching "NoSuchPerson".', resp.data)


class MaintenanceAndSessionDropdownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.orig_db_path = os.environ.get("DB_PATH")
        os.environ["DB_PATH"] = str(self.db_path)

        schema_dir = Path(__file__).resolve().parent.parent / "db_startup"
        with closing(sqlite3.connect(self.db_path)) as conn:
            with conn:
                for sql_file in ("001_create_patient.sql", "002_create_medicalAid.sql", "003_create_sessionInfo.sql"):
                    conn.executescript((schema_dir / sql_file).read_text(encoding="utf-8"))
                conn.execute(
                    'INSERT INTO "Patient" ("FirstNames", "Surname", "IDnumber", "Status") VALUES (?, ?, ?, ?)',
                    ("Alice", "Smith", "9001015009087", "New"),
                )
        self.client = web_app.app.test_client()

    def tearDown(self):
        if self.orig_db_path is None:
            os.environ.pop("DB_PATH", None)
        else:
            os.environ["DB_PATH"] = self.orig_db_path
        self.tmp.cleanup()

    def test_main_page_has_maintenance_link_and_crud_works_without_premigration(self):
        index_resp = self.client.get("/")
        self.assertIn(b'href="/maintenance"', index_resp.data)

        resp = self.client.post("/maintenance/add", data={"ColumnName": "Codes", "Value": "E34"}, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"E34", resp.data)

        dup = self.client.post("/maintenance/add", data={"ColumnName": "Codes", "Value": "E34"}, follow_redirects=True)
        self.assertIn(b"already exists", dup.data)

        bad_col = self.client.post("/maintenance/add", data={"ColumnName": "UnknownCol", "Value": "X"})
        self.assertEqual(bad_col.status_code, 400)

        upd = self.client.post("/maintenance/1/update", data={"Value": "A678"}, follow_redirects=True)
        self.assertIn(b"A678", upd.data)

        dlt = self.client.post("/maintenance/1/delete", follow_redirects=True)
        self.assertNotIn(b'value="A678"', dlt.data)

    def test_session_dropdowns_and_codes_storage(self):
        for col, val in (
            ("InFacility", "Yes"),
            ("FacilityName", "Netcare"),
            ("ReferringDr", "Dr Jones"),
            ("Codes", "E34"),
            ("Codes", "A678"),
            ("SessionCode", "SC01"),
        ):
            self.client.post("/maintenance/add", data={"ColumnName": col, "Value": val})

        create_resp = self.client.post(
            "/patient/1/sessions/create",
            data={
                "InFacility": "Yes",
                "FacilityName": "Netcare",
                "ReferringDr": "Dr Jones",
                "MedicalAid": "Discovery",
                "Codes": " E34 , A678 ",
                "SessionDate": "2026-12-12",
                "SessionCode": "SC01",
            },
        )
        self.assertEqual(create_resp.status_code, 302)

        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute('SELECT "InFacility", "FacilityName", "ReferringDr", "Codes", "SessionCode" FROM "SessionInfo"').fetchone()
        self.assertEqual(tuple(row), ("Yes", "Netcare", "Dr Jones", "E34,A678", "SC01"))

        # Remove "Netcare" from Maintenance; existing session should still preserve it in dropdown
        with closing(sqlite3.connect(self.db_path)) as conn:
            opt_id = conn.execute('SELECT "ID" FROM "DropDownOption" WHERE "ColumnName" = ? AND "Value" = ?', ("FacilityName", "Netcare")).fetchone()[0]
        self.client.post(f"/maintenance/{opt_id}/delete")

        page = self.client.get("/patient/1/sessions")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'<option value="Netcare" selected>Netcare</option>', page.data)
        self.assertIn(b'data-code="E34"', page.data)
        self.assertIn(b'data-code="A678"', page.data)
        self.assertIn(b'value="E34,A678"', page.data)


if __name__ == "__main__":
    unittest.main()
