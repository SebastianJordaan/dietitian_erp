CREATE TABLE IF NOT EXISTS "Patient" (
    "ID" INTEGER PRIMARY KEY AUTOINCREMENT,
    "FirstNames" TEXT,
    "Surname" TEXT,
    "IDnumber" TEXT,
    "Email" TEXT,
    "Cell" TEXT,
    "AdmissionDate" TEXT,
    "Status" TEXT NOT NULL DEFAULT 'New',
    "DocumentFile" TEXT
);
