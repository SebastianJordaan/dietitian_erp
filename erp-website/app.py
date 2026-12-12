from contextlib import closing
from datetime import date, datetime
import os
import sqlite3
from pathlib import Path

from flask import Flask, abort, redirect, render_template, request, send_from_directory, url_for

app = Flask(__name__)
VALID_STATUSES = ("New", "Completed")
DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%Y/%m/%d")


def normalize_status(value: str | None) -> str:
    cleaned = (value or "").strip()
    return cleaned if cleaned in VALID_STATUSES else "New"


def parse_admission_date(value: str | None) -> date | None:
    text = (value or "").strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def admission_sort_key(row: sqlite3.Row) -> tuple[int, int, int, int]:
    parsed = parse_admission_date(row["AdmissionDate"])
    return (0 if parsed else 1, -parsed.toordinal() if parsed else 0, row["ID"], row["medical_aid_rowid"] or 0)


def get_db_path() -> Path:
    return Path(os.environ.get("DB_PATH", "/data/database/database.db"))


def get_docs_dir() -> Path:
    return Path(os.environ.get("DOCS_DIR", "/data/documents"))


def open_db() -> sqlite3.Connection:
    conn = sqlite3.connect(get_db_path(), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def build_search_clause(query: str) -> tuple[str, list[str]]:
    clauses: list[str] = []
    params: list[str] = []
    for term in query.split():
        escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        clauses.append('(p."FirstNames" LIKE ? ESCAPE \'\\\' OR p."Surname" LIKE ? ESCAPE \'\\\' OR p."IDnumber" LIKE ? ESCAPE \'\\\')')
        params.extend((pattern, pattern, pattern))
    return (" AND " + " AND ".join(clauses), params) if clauses else ("", [])


@app.get("/health")
def health():
    return {"status": "ok"}, 200


@app.get("/")
def index():
    status_filter = normalize_status(request.args.get("status"))
    search_query = request.args.get("q", "").strip()
    if not get_db_path().is_file():
        return render_template("index.html", rows=[], status_filter=status_filter, search_query=search_query, saved=request.args.get("saved"), error=None)
    search_sql, search_params = build_search_clause(search_query)
    try:
        with closing(open_db()) as conn:
            rows = conn.execute(
                f'''
                SELECT
                    p."ID",
                    p."FirstNames",
                    p."Surname",
                    p."IDnumber",
                    p."Email",
                    p."Cell",
                    p."AdmissionDate",
                    p."Status",
                    p."DocumentFile",
                    m.rowid AS "medical_aid_rowid",
                    m."MedicalAid",
                    m."MedAidNumber",
                    m."AuthNumber",
                    m."ICDCodes"
                FROM "Patient" p
                LEFT JOIN "MedicalAid" m ON m."PatientID" = p."ID"
                WHERE p."Status" = ?{search_sql}
                ORDER BY p."ID", m.rowid
                ''',
                (status_filter, *search_params),
            ).fetchall()
    except sqlite3.Error as exc:
        app.logger.exception("Database query failed on /")
        return render_template("index.html", rows=[], status_filter=status_filter, search_query=search_query, saved=None, error=str(exc))
    rows.sort(key=admission_sort_key)
    return render_template("index.html", rows=rows, status_filter=status_filter, search_query=search_query, saved=request.args.get("saved"), error=None)


@app.post("/patient/<int:patient_id>/update")
def update_patient(patient_id: int):
    form = request.form
    med_rowid = form.get("medical_aid_rowid", "").strip()
    med_values = (
        form.get("MedicalAid", "").strip(),
        form.get("MedAidNumber", "").strip(),
        form.get("AuthNumber", "").strip(),
        form.get("ICDCodes", "").strip(),
    )

    with closing(open_db()) as conn:
        with conn:
            cur = conn.execute(
                '''
                UPDATE "Patient"
                SET "FirstNames" = ?, "Surname" = ?, "IDnumber" = ?, "Email" = ?, "Cell" = ?, "AdmissionDate" = ?, "Status" = ?
                WHERE "ID" = ?
                ''',
                (
                    form.get("FirstNames", "").strip(),
                    form.get("Surname", "").strip(),
                    form.get("IDnumber", "").strip(),
                    form.get("Email", "").strip(),
                    form.get("Cell", "").strip(),
                    form.get("AdmissionDate", "").strip(),
                    normalize_status(form.get("Status")),
                    patient_id,
                ),
            )
            if cur.rowcount == 0:
                abort(404)

            if med_rowid:
                conn.execute(
                    '''
                    UPDATE "MedicalAid"
                    SET "MedicalAid" = ?, "MedAidNumber" = ?, "AuthNumber" = ?, "ICDCodes" = ?
                    WHERE rowid = ? AND "PatientID" = ?
                    ''',
                    (*med_values, int(med_rowid), patient_id),
                )
            elif any(med_values):
                conn.execute(
                    '''
                    INSERT INTO "MedicalAid" ("MedicalAid", "MedAidNumber", "AuthNumber", "ICDCodes", "PatientID")
                    VALUES (?, ?, ?, ?, ?)
                    ''',
                    (*med_values, patient_id),
                )

    return redirect(url_for("index", saved=patient_id, status=normalize_status(form.get("view_status")), q=form.get("q", "").strip() or None))


@app.get("/patient/<int:patient_id>/sessions")
def patient_sessions(patient_id: int):
    with closing(open_db()) as conn:
        patient = conn.execute(
            'SELECT "ID", "FirstNames", "Surname", "IDnumber", "Status" FROM "Patient" WHERE "ID" = ?',
            (patient_id,),
        ).fetchone()
        if patient is None:
            abort(404)

        med_aid = conn.execute(
            'SELECT "MedicalAid" FROM "MedicalAid" WHERE "PatientID" = ? ORDER BY rowid LIMIT 1',
            (patient_id,),
        ).fetchone()

        sessions = conn.execute(
            '''
            SELECT rowid, "InFacility", "FacilityName", "ReferringDr", "MedicalAid", "Codes", "SessionDate", "SessionCode"
            FROM "SessionInfo"
            WHERE "PatientID" = ?
            ORDER BY "SessionDate" DESC, rowid DESC
            ''',
            (patient_id,),
        ).fetchall()

    default_medical_aid = med_aid["MedicalAid"] if med_aid else ""
    return render_template(
        "sessions.html",
        patient=patient,
        sessions=sessions,
        default_medical_aid=default_medical_aid,
        saved=request.args.get("saved"),
        deleted=request.args.get("deleted"),
    )


@app.post("/patient/<int:patient_id>/sessions/create")
def create_session(patient_id: int):
    form = request.form
    with closing(open_db()) as conn:
        with conn:
            exists = conn.execute('SELECT 1 FROM "Patient" WHERE "ID" = ?', (patient_id,)).fetchone()
            if exists is None:
                abort(404)
            conn.execute(
                '''
                INSERT INTO "SessionInfo"
                    ("InFacility", "FacilityName", "ReferringDr", "MedicalAid", "Codes", "SessionDate", "SessionCode", "PatientID")
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ''',
                (
                    form.get("InFacility", "").strip(),
                    form.get("FacilityName", "").strip(),
                    form.get("ReferringDr", "").strip(),
                    form.get("MedicalAid", "").strip(),
                    form.get("Codes", "").strip(),
                    form.get("SessionDate", "").strip(),
                    form.get("SessionCode", "").strip(),
                    patient_id,
                ),
            )
    return redirect(url_for("patient_sessions", patient_id=patient_id, saved="new"))


@app.post("/patient/<int:patient_id>/sessions/<int:session_rowid>/update")
def update_session(patient_id: int, session_rowid: int):
    form = request.form
    with closing(open_db()) as conn:
        with conn:
            cur = conn.execute(
                '''
                UPDATE "SessionInfo"
                SET "InFacility" = ?, "FacilityName" = ?, "ReferringDr" = ?, "MedicalAid" = ?, "Codes" = ?, "SessionDate" = ?, "SessionCode" = ?
                WHERE rowid = ? AND "PatientID" = ?
                ''',
                (
                    form.get("InFacility", "").strip(),
                    form.get("FacilityName", "").strip(),
                    form.get("ReferringDr", "").strip(),
                    form.get("MedicalAid", "").strip(),
                    form.get("Codes", "").strip(),
                    form.get("SessionDate", "").strip(),
                    form.get("SessionCode", "").strip(),
                    session_rowid,
                    patient_id,
                ),
            )
            if cur.rowcount == 0:
                abort(404)
    return redirect(url_for("patient_sessions", patient_id=patient_id, saved=session_rowid))


@app.post("/patient/<int:patient_id>/sessions/<int:session_rowid>/delete")
def delete_session(patient_id: int, session_rowid: int):
    with closing(open_db()) as conn:
        with conn:
            cur = conn.execute(
                'DELETE FROM "SessionInfo" WHERE rowid = ? AND "PatientID" = ?',
                (session_rowid, patient_id),
            )
            if cur.rowcount == 0:
                abort(404)
    return redirect(url_for("patient_sessions", patient_id=patient_id, deleted=session_rowid))


@app.get("/patient/<int:patient_id>/pdf")
def patient_pdf(patient_id: int):
    with closing(open_db()) as conn:
        row = conn.execute(
            'SELECT "DocumentFile" FROM "Patient" WHERE "ID" = ?',
            (patient_id,),
        ).fetchone()
    if row is None or not row["DocumentFile"]:
        abort(404)

    filename = Path(row["DocumentFile"]).name
    if filename != row["DocumentFile"]:
        abort(404)

    docs_dir = get_docs_dir().resolve()
    if not (docs_dir / filename).is_file():
        abort(404)
    return send_from_directory(docs_dir, filename, mimetype="application/pdf", as_attachment=False)
