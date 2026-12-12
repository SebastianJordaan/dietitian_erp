CREATE TABLE IF NOT EXISTS "DropDownOption" (
    "ID" INTEGER PRIMARY KEY AUTOINCREMENT,
    "ColumnName" TEXT NOT NULL,
    "Value" TEXT NOT NULL,
    UNIQUE("ColumnName", "Value")
);
