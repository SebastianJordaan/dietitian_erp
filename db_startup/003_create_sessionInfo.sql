CREATE TABLE IF NOT EXISTS "SessionInfo" (
    "InFacility" TEXT,
    "FacilityName" TEXT,
    "ReferringDr" TEXT,
    "MedicalAid" TEXT,
    "Codes" TEXT,
    "SessionDate" DATE,
    "SessionCode" TEXT,
    "PatientID" INTEGER NOT NULL,
    FOREIGN KEY ("PatientID") REFERENCES "Patient"("ID")
);
