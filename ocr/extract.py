from difflib import SequenceMatcher
import re
import sys
from pathlib import Path

import pymupdf
from PIL import Image, ImageOps
import pytesseract

# Field specs: (output_label, label_tokens, max_x_frac, stop_pattern)
FIELDS = [
    ("Surname", ("surname",), 0.50, None),
    ("First Names", ("first", "names"), 0.50, None),
    ("Email", ("email",), 1.0, None),
    ("Cell", ("cell",), 1.0, None),
    ("ID No.", ("id", "no."), 1.0, None),
    ("Medical Aid", ("medical", "aid"), 1.0, None),
    ("Med Aid No.", ("med", "aid", "no."), 1.0, re.compile(r"^dep$", re.I)),
    ("Confirmed", ("confirmed",), 1.0, re.compile(r"^\d{2}/\d{2}/\d{4}$|^days$", re.I)),
    ("ICD Codes", ("icd", "codes"), 1.0, None),
]

DATE_RE = re.compile(r"\b(?:\d{2}[/-]\d{2}[/-]\d{4}|\d{4}[/-]\d{2}[/-]\d{2})\b")
OCR_CHAR_FIXES = str.maketrans({"0": "o", "1": "i", "|": "i", "!": "i", "5": "s"})


def norm_token(text: str) -> str:
    return text.strip().rstrip(":").lower()


def render_page(page: pymupdf.Page, dpi: int = 300) -> Image.Image:
    pix = page.get_pixmap(matrix=pymupdf.Matrix(dpi / 72, dpi / 72), alpha=False)
    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
    return ImageOps.autocontrast(img.convert("L"))


def is_admission_form_text(text: str) -> bool:
    """Detect an ADMISSION FORM header despite wide letter spacing or minor OCR noise."""
    for candidate in (*text.splitlines(), text):
        cleaned = re.sub(r"[^a-z0-9]", "", candidate.lower().translate(OCR_CHAR_FIXES))
        if "admissionform" in cleaned:
            return True
        pos = 0
        while (pos := cleaned.find("form", pos)) != -1:
            for start in range(max(0, pos - 12), max(0, pos - 1)):
                if (
                    cleaned[start : start + 2] == "ad"
                    and SequenceMatcher(None, cleaned[start:pos], "admission").ratio() >= 0.65
                ):
                    return True
            pos += 4
    return False


def ocr_words(img: Image.Image) -> list[dict]:
    data = pytesseract.image_to_data(img, config="--psm 3", output_type=pytesseract.Output.DICT)
    words = []
    for text, left, top, width, height, conf in zip(
        data["text"], data["left"], data["top"], data["width"], data["height"], data["conf"]
    ):
        clean = text.strip()
        if not clean or int(float(conf)) < 50:
            continue
        words.append(
            {
                "text": clean,
                "norm": norm_token(clean),
                "left": left,
                "right": left + width,
                "top": top,
                "height": height,
                "cy": top + height / 2,
            }
        )
    return words


def find_label_match(words: list[dict], tokens: tuple[str, ...]) -> dict | None:
    for i, first in enumerate(words):
        if first["norm"] != tokens[0]:
            continue
        matched = [first]
        row_tol = max(18.0, first["height"] * 0.75)
        for token in tokens[1:]:
            prev = matched[-1]
            # Match adjacent label words on the same horizontal line.
            candidates = [
                w
                for w in words[i + 1 :]
                if w["norm"] == token
                and abs(w["cy"] - prev["cy"]) <= row_tol
                and -5 <= w["left"] - prev["right"] <= prev["height"] * 2.5
            ]
            if not candidates:
                break
            matched.append(min(candidates, key=lambda w: w["left"]))
        if len(matched) == len(tokens):
            return {
                "right": matched[-1]["right"],
                "cy": sum(w["cy"] for w in matched) / len(matched),
                "height": max(w["height"] for w in matched),
            }
    return None


def extract_admission_date(img: Image.Image, words: list[dict]) -> str:
    """Extract the admission date from the top-right corner of the page."""
    min_x = img.width * 0.60
    max_y = img.height * 0.15
    candidates = sorted(
        (w for w in words if w["left"] >= min_x and w["cy"] <= max_y),
        key=lambda w: (w["cy"], w["left"]),
    )
    for w in candidates:
        match = DATE_RE.search(w["text"])
        if match:
            return match.group(0)

    crop = img.crop((int(min_x), 0, img.width, int(max_y)))
    match = DATE_RE.search(pytesseract.image_to_string(crop, config="--psm 6"))
    return match.group(0) if match else ""


def find_admission_form(pdf_path: Path) -> tuple[Image.Image, list[dict]]:
    """Find the ADMISSION FORM page in the PDF and return its image and OCR words."""
    with pymupdf.open(pdf_path) as doc:
        if len(doc) == 0:
            raise ValueError(f"PDF has no pages: {pdf_path}")

        pages: list[Image.Image] = []
        for page in doc:
            img = render_page(page)
            header = img.crop((0, 0, img.width, int(img.height * 0.35)))
            if is_admission_form_text(pytesseract.image_to_string(header, config="--psm 6")):
                return img, ocr_words(img)
            pages.append(img)

    # Fallback when the header wasn't matched in the top 35% (e.g. shifted or cropped scan).
    best_page: tuple[int, Image.Image, list[dict]] | None = None
    for img in pages:
        words = ocr_words(img)
        if is_admission_form_text(" ".join(w["text"] for w in words)):
            return img, words
        score = sum(1 for _, tokens, _, _ in FIELDS if find_label_match(words, tokens))
        if best_page is None or score >= best_page[0]:
            best_page = (score, img, words)

    assert best_page is not None
    return best_page[1], best_page[2]


def extract_fields(pdf_path: Path) -> list[tuple[str, str]]:
    img, words = find_admission_form(pdf_path)
    page_w = img.width

    results = []
    for output_label, tokens, max_x_frac, stop_pattern in FIELDS:
        match = find_label_match(words, tokens)
        if not match:
            results.append((output_label, ""))
            continue

        row_tol = max(18.0, match["height"] * 0.75)
        row_words = [
            w
            for w in words
            if w["left"] > match["right"] + 2
            and w["left"] < page_w * max_x_frac
            and abs(w["cy"] - match["cy"]) <= row_tol
        ]
        row_words.sort(key=lambda w: w["left"])

        value_parts = []
        for w in row_words:
            if stop_pattern and stop_pattern.match(w["text"]):
                break
            value_parts.append(w["text"])

        value = " ".join(value_parts)
        if output_label == "Email":
            value = re.sub(r"\s*@\s*", "@", value)
        results.append((output_label, value))
    results.append(("Admission Date", extract_admission_date(img, words)))
    return results


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: extract.py <pdf_path>", file=sys.stderr)
        return 2
    pdf_path = Path(sys.argv[1])
    if not pdf_path.is_file():
        print(f"File not found: {pdf_path}", file=sys.stderr)
        return 1

    for label, value in extract_fields(pdf_path):
        print(label)
        print(value)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
