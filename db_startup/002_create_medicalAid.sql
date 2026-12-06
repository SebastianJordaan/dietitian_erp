CREATE TABLE IF NOT EXISTS "MedicalAid" (
    "MedicalAid" TEXT,
    "MedAidNumber" TEXT,
    "AuthNumber" TEXT,
    "ICDCodes" TEXT,
    "PatientID" INTEGER NOT NULL,
    FOREIGN KEY ("PatientID") REFERENCES "Patient"("ID")
);
