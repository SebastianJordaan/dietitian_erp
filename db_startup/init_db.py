from contextlib import closing
import os
import sqlite3
from pathlib import Path


def init_db(db_path: Path, scripts_dir: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    sql_files = sorted(scripts_dir.glob("*.sql"))
    if not sql_files:
        raise FileNotFoundError(f"No .sql files found in {scripts_dir}")

    with closing(sqlite3.connect(db_path, timeout=30.0)) as conn:
        for sql_file in sql_files:
            conn.executescript(sql_file.read_text(encoding="utf-8"))
        conn.commit()
    print(f"Initialized database at {db_path} ({len(sql_files)} scripts)")


def main() -> int:
    db_path = Path(os.environ.get("DB_PATH", "/data/database/database.db"))
    scripts_dir = Path(__file__).resolve().parent
    init_db(db_path, scripts_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
