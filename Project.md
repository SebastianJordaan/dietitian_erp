Project Goal
Create a website that will hold dietiecian patient information and allow billing and other data recording to be done with it.
Patient info is onboarded using a OCR of patient's submission form.

Infrasturcute
OCR service and website will be hosted in docker containers using docker compose running python.
Running on a arch linux system.
Database is SQLLite

Database location
/home/sebastian/erp-data/database/database.db
PDF document location
/home/sebastian/erp-data/documents
Synced PDFs stay in this single folder; on first sync OCR extracts patient data and renames both the local file and the online Google Drive file.

Create folder called db_startup and in there put the sql scripts located in popscripts that describe the 2 tables required. and have a python script run the queries againts the db.
For database if there is not db in location create a sqlite db and run.

OCR solution
For local confirmation testing on this windows machine a PDF and the results wanted from the PDF are provided
PDF file 
SubmissionForm.pdf
OCRResults.txt

Use this to confrim that the correct results are pulled.

The required OCR data is only on the last page of the PDF file provided