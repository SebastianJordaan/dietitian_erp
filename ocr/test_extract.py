from pathlib import Path

from extract import extract_fields


def test_submission_form_matches_expected() -> None:
    data_dir = Path("/data") if Path("/data/SubmissionForm.pdf").is_file() else Path(__file__).resolve().parent.parent
    expected = (data_dir / "OCRResults.txt").read_text(encoding="utf-8").splitlines()
    actual = [line for pair in extract_fields(data_dir / "SubmissionForm.pdf") for line in pair]
    assert actual == expected, f"Mismatch:\n{actual}\n!=\n{expected}"


if __name__ == "__main__":
    test_submission_form_matches_expected()
    print("PASS: OCR output matches OCRResults.txt")
