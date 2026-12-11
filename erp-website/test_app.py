from contextlib import closing
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from app import app


ROOT = Path(__file__).resolve().parent.parent


class ErpWebsiteStatusTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test.db"
        os.environ["DB_PATH"] = str(self.db_path)

        with closing(sqlite3.connect(self.db_path)) as conn:
            with conn:
                for sql_file in ("001_create_patient.sql", "002_create_medicalAid.sql"):
                    conn.executescript((ROOT / "db_startup" / sql_file).read_text(encoding="utf-8"))
                conn.execute(
                    'INSERT INTO "Patient" ("FirstNames", "Surname", "Status") VALUES (?, ?, ?)',
                    ("Alice", "NewOne", "New"),
                )
                conn.execute(
                    'INSERT INTO "Patient" ("FirstNames", "Surname", "Status") VALUES (?, ?, ?)',
                    ("Bob", "DoneOne", "Completed"),
                )

        self.client = app.test_client()

    def tearDown(self):
        os.environ.pop("DB_PATH", None)
        self.tmpdir.cleanup()

    def test_index_filters_by_status_and_renders_dropdown_and_switch(self):
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        self.assertIn("Alice", html)
        self.assertNotIn("Bob", html)
        self.assertIn('href="/?status=Completed"', html)
        self.assertIn("Show Completed", html)
        self.assertIn('<select form="patient-form-1-0" class="short" name="Status">', html)
        self.assertIn('<option value="New" selected>New</option>', html)

        resp_completed = self.client.get("/?status=Completed")
        self.assertEqual(resp_completed.status_code, 200)
        html_completed = resp_completed.get_data(as_text=True)
        self.assertIn("Bob", html_completed)
        self.assertNotIn("Alice", html_completed)
        self.assertIn('href="/?status=New"', html_completed)
        self.assertIn("Show New", html_completed)
        self.assertIn('<option value="Completed" selected>Completed</option>', html_completed)

        resp_invalid = self.client.get("/?status=Bogus")
        self.assertIn("Alice", resp_invalid.get_data(as_text=True))
        self.assertNotIn("Bob", resp_invalid.get_data(as_text=True))

    def test_update_patient_status_and_redirect(self):
        resp = self.client.post(
            "/patient/1/update",
            data={"FirstNames": "Alice", "Surname": "NewOne", "Status": "Completed", "view_status": "New"},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("status=New", resp.headers["Location"])

        with closing(sqlite3.connect(self.db_path)) as conn:
            status = conn.execute('SELECT "Status" FROM "Patient" WHERE "ID" = 1').fetchone()[0]
        self.assertEqual(status, "Completed")

        resp_invalid = self.client.post(
            "/patient/1/update",
            data={"FirstNames": "Alice", "Surname": "NewOne", "Status": "Invalid", "view_status": "Completed"},
        )
        self.assertEqual(resp_invalid.status_code, 302)
        self.assertIn("status=Completed", resp_invalid.headers["Location"])
        with closing(sqlite3.connect(self.db_path)) as conn:
            status = conn.execute('SELECT "Status" FROM "Patient" WHERE "ID" = 1').fetchone()[0]
        self.assertEqual(status, "New")


if __name__ == "__main__":
    unittest.main()
