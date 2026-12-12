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
                for sql_file in ("001_create_patient.sql", "002_create_medicalAid.sql"):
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


if __name__ == "__main__":
    unittest.main()
