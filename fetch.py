#!/usr/bin/env python3
"""Rebuild the USAID Files catalog.

The usaid.gov page lists two releases. Batch 1 (November 2026) has 248
records. Batch 2 has 211 records. This script reads that listing from the
Internet Archive, downloads each PDF and spreadsheet, and writes catalog.csv,
catalog.jsonl, docs/<id>.md, and originals/. Videos are catalogued and not
downloaded.

Each original is fetched from the Wayback capture of its usaid.gov URL. If
that capture is missing, the same filename is fetched from
https://www.usaid.online/files/. Batch 2 files that are in neither place are
taken from the Internet Archive capture of the batch 2 ZIP on the same page.
A file whose name ends in 12 hex digits is kept only when its SHA-256 begins
with those digits. Batch 2 names do not carry that prefix; those files are
kept when the body is a PDF or spreadsheet, and the computed SHA-256 is stored.

Existing originals that already pass the check are not downloaded again.
Summaries already stored in catalog.jsonl are kept when the file hash is
unchanged, unless --refresh-summaries is set. Other columns are recomputed
from the extracted text.

Usage:
    python3 fetch.py
    python3 fetch.py --source online
    python3 fetch.py --check
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ORIGINALS = ROOT / "originals"
DOCS = ROOT / "docs"
CATALOG_CSV = ROOT / "catalog.csv"
CATALOG_JSONL = ROOT / "catalog.jsonl"
CACHE = ROOT / ".cache"

LISTING_URL = "https://web.archive.org/web/20261204022826id_/https://www.usaid.gov/"
BATCH2_ZIP_URL = (
    "https://web.archive.org/web/20261204031314id_/"
    "https://www.usaid.gov/downloads/usaid-files-batch-2.zip"
)
USER_AGENT = (
    "usaid-files-catalog/1.0 "
    "(+https://github.com/FreestyleEngineer/usaid-files; public-domain catalog)"
)

COLUMNS = [
    "id",
    "batch",
    "title",
    "date",
    "source_url",
    "filename",
    "sha256",
    "type",
    "has_tables",
    "from",
    "to",
    "organizations",
    "people",
    "dollar_amounts",
    "summary",
]

# Longest alias first. A name is recorded only when that string occurs.
ORGANIZATIONS = [
    "U.S. Agency for International Development",
    "United States Agency for International Development",
    "Cybersecurity and Infrastructure Security Agency",
    "U.S. Department of Homeland Security",
    "U.S. Department of State",
    "Department of Homeland Security",
    "Department of Defense",
    "Department of State",
    "National Security Council",
    "Global Engagement Center",
    "Global Disinformation Index",
    "National Endowment for Democracy",
    "National Democratic Institute",
    "International Republican Institute",
    "International Foundation for Electoral Systems",
    "International Fact-Checking Network",
    "Reporters Without Borders",
    "Stanford Internet Observatory",
    "Open Information Partnership",
    "Foreign, Commonwealth and Development Office",
    "Search for Common Ground",
    "Counterpart International",
    "Creative Associates",
    "Atlantic Council",
    "Freedom House",
    "Paradigm Initiative",
    "CrowdTangle",
    "Internews",
    "YouTube",
    "Facebook",
    "Instagram",
    "WhatsApp",
    "Alphabet",
    "Google",
    "Microsoft",
    "TikTok",
    "Twitter",
    "Meta",
    "USAID",
    "CISA",
    "DHS",
    "GEC",
    "NSC",
    "FBI",
    "CIA",
    "IFES",
    "IREX",
    "NORC",
    "NATO",
    "UNESCO",
    "FCDO",
    "NED",
    "NDI",
    "GDI",
    "DAI",
]

HEADER_LABELS = {
    "from",
    "to",
    "cc",
    "bcc",
    "date",
    "sent",
    "subject",
    "subject line",
}

NOT_A_PERSON = {
    "Google",
    "Vault",
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
    "Eastern",
    "Pacific",
    "Central",
    "Mountain",
    "Standard",
    "Daylight",
    "Time",
    "Subject",
    "Fwd",
    "Forwarded",
    "Original",
    "Message",
    "USAID",
    "Email",
    "Page",
    "Administrator",
    "Scheduling",
    "Request",
    "Office",
    "Bureau",
    "Center",
    "Director",
    "Senior",
    "Advisor",
    "Deputy",
    "Assistant",
    "Acting",
    "Chief",
    "Officer",
    "Sent",
    "Information",
    "Memo",
    "Action",
    "Sensitive",
    "Unclassified",
    "Official",
    "Internal",
    "From",
    "To",
    "Cc",
    "Bcc",
    "Date",
    "Re",
    "Fw",
    "List",
    "Associates",
    "Tasker",
    "Group",
    "Mail",
    "Team",
    "Staff",
    "Correspondence",
    "Only",
    "All",
}

MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

DOLLAR_RE = re.compile(
    r"(?i)(?P<full>"
    r"(?:US\$|\$)\s?\d{1,3}(?:,\d{3})+(?:\.\d+)?(?:\s?(?:million|billion|thousand))?"
    r"|(?:US\$|\$)\s?\d+(?:\.\d+)?\s?(?:million|billion|thousand)"
    r"|(?:US\$|\$)\s?\d+(?:\.\d+)?\s?[mMkK]\b"
    r"|(?:US\$|\$)\s?\d{3,}(?:\.\d+)?"
    r"|(?:USD)\s?\$?\s?\d{1,3}(?:,\d{3})+(?:\.\d+)?"
    r"|(?:USD)\s?\$?\s?\d+(?:\.\d+)?\s?(?:million|billion|thousand)"
    r"|\b\d+(?:\.\d+)?\s?(?:million|billion)\s+dollars?\b"
    r")"
)

DATE_LINE_RE = re.compile(
    r"(?i)\b("
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|"
    r"dec(?:ember)?)"
    r"\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}\s+"
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|"
    r"dec(?:ember)?)"
    r"\s+\d{4}"
    r"|(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
    r"jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|"
    r"dec(?:ember)?)"
    r"\s+\d{4}"
    r"|\d{4}-\d{2}-\d{2}"
    r"|\d{1,2}/\d{1,2}/\d{4}"
    r")"
)

# A name word may contain an internal capital, as in McKenzie.
NAME_WORD = r"[A-Z][A-Za-z'’\-]*[a-z]"
EMAIL_ADDR = r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"
EMAIL_THEN_NAME = re.compile(
    rf"({EMAIL_ADDR})[ \t]+({NAME_WORD}(?:[ \t]+{NAME_WORD}){{0,2}})"
)
NAME_THEN_EMAIL = re.compile(
    rf"({NAME_WORD}(?:[ \t]+{NAME_WORD}){{1,2}})\s*[<(]\s*({EMAIL_ADDR})"
)


class RateLimiter:
    def __init__(self, delay: float) -> None:
        self.delay = delay
        self._lock = threading.Lock()
        self._next = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                time.sleep(self._next - now)
            self._next = time.monotonic() + self.delay


LIMITER = RateLimiter(0.75)


def log(message: str) -> None:
    print(message, flush=True)


def http_get(url: str, timeout: int = 90, attempts: int = 4) -> bytes:
    last_error: Exception | None = None
    for attempt in range(attempts):
        LIMITER.wait()
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code in {404, 410}:
                raise
            last_error = exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last_error = exc
        else:
            if data[:2] == b"\x1f\x8b":
                data = gzip.decompress(data)
            return data
        time.sleep(1.5 * (attempt + 1))
    assert last_error is not None
    raise last_error


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def filename_prefix(filename: str) -> str | None:
    match = re.search(r"-([0-9a-f]{12})\.[A-Za-z0-9]+$", filename)
    return match.group(1) if match else None


def hash_matches(filename: str, digest: str) -> bool:
    prefix = filename_prefix(filename)
    if prefix is None:
        return True
    return digest.startswith(prefix)


def file_type(filename: str) -> str:
    ext = filename.rsplit(".", 1)[-1].lower()
    if ext == "pdf":
        return "pdf"
    if ext in {"xlsx", "xls", "csv", "ods"}:
        return "spreadsheet"
    if ext in {"mp4", "mov", "webm"}:
        return "video"
    return ext


def source_url(filename: str) -> str:
    return "https://www.usaid.gov/files/" + urllib.parse.quote(filename)


def parse_section(section: str, batch: int) -> list[dict]:
    records = []
    parts = re.split(r'<li class="record"', section)
    for part in parts[1:]:
        record_id = re.search(r'data-record-id="([^"]+)"', part)
        title = re.search(r"<h3[^>]*>(.*?)</h3>", part, re.S)
        if not title:
            title = re.search(r"<button[^>]*>(.*?)<span class=\"toggle\"", part, re.S)
        kind = re.search(r'<p class="muted">(.*?)</p>', part, re.S)
        href = re.search(r'<a class="download" href="([^"]+)"', part)
        if not (record_id and title and href):
            continue
        filename = urllib.parse.unquote(href.group(1).split("/")[-1].split("?")[0])
        records.append(
            {
                "id": record_id.group(1),
                "batch": batch,
                "title": clean_text(html.unescape(re.sub(r"<[^>]+>", "", title.group(1)))),
                "kind": clean_text(re.sub(r"<[^>]+>", "", kind.group(1))) if kind else "",
                "filename": filename,
                "type": file_type(filename),
                "source_url": source_url(filename),
            }
        )
    return records


def parse_listing(page: str) -> list[dict]:
    if 'id="batch-1"' in page and 'id="batch-2"' in page:
        batch2 = page.split('id="batch-2"', 1)[1].split('id="batch-1"', 1)[0]
        batch1 = page.split('id="batch-1"', 1)[1]
        # Batch 1 stays in its original order, ahead of batch 2.
        records = parse_section(batch1, 1) + parse_section(batch2, 2)
        if len(records) != 459 or sum(record["batch"] == 1 for record in records) != 248:
            raise RuntimeError(f"expected 248 + 211 records, found {len(records)}")
        return records
    records = parse_section(page, 1)
    if len(records) != 248:
        raise RuntimeError(f"expected 248 records in the listing, found {len(records)}")
    return records


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def load_listing(path: Path | None) -> list[dict]:
    if path is not None:
        page = path.read_text(encoding="utf-8", errors="replace")
    else:
        log(f"listing {LISTING_URL}")
        page = http_get(LISTING_URL, timeout=90).decode("utf-8", errors="replace")
        CACHE.mkdir(parents=True, exist_ok=True)
        (CACHE / "listing.html").write_text(page, encoding="utf-8")
    return parse_listing(page)


def file_url(filename: str) -> str:
    return "https://www.usaid.gov/files/" + urllib.parse.quote(filename, safe="")


def wayback_bytes(filename: str) -> bytes:
    original = file_url(filename)
    query = urllib.parse.urlencode(
        {
            "url": original,
            "output": "json",
            "fl": "timestamp,statuscode",
            "filter": "statuscode:200",
        }
    )
    payload = http_get("https://web.archive.org/cdx/search/cdx?" + query, timeout=45)
    rows = json.loads(payload.decode("utf-8", errors="replace"))
    if len(rows) < 2:
        raise FileNotFoundError(f"no Wayback capture for {filename}")
    timestamp = rows[1][0]
    captured = f"https://web.archive.org/web/{timestamp}id_/{original}"
    data = http_get(captured, timeout=180)
    if not data.startswith(b"%PDF") and not data.startswith(b"PK"):
        raise RuntimeError(f"Wayback returned a non-file body for {filename}")
    return data


def online_bytes(filename: str) -> bytes:
    url = "https://www.usaid.online/files/" + urllib.parse.quote(filename)
    data = http_get(url, timeout=180)
    if data[:1] == b"<" or data.startswith(b"<!DOCTYPE") or data.startswith(b"<!doctype"):
        raise FileNotFoundError(filename)
    return data


_BATCH2_ZIP: dict[str, bytes] | None = None


def batch2_zip_bytes(filename: str) -> bytes:
    global _BATCH2_ZIP
    if _BATCH2_ZIP is None:
        log(f"batch 2 zip {BATCH2_ZIP_URL}")
        payload = http_get(BATCH2_ZIP_URL, timeout=300)
        if not payload.startswith(b"PK"):
            raise RuntimeError("batch 2 ZIP capture was not a zip file")
        import zipfile
        from io import BytesIO

        archive = zipfile.ZipFile(BytesIO(payload))
        _BATCH2_ZIP = {}
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = info.filename.split("/")[-1]
            _BATCH2_ZIP[name] = archive.read(info)
        log(f"batch 2 zip files {len(_BATCH2_ZIP)}")
    if filename not in _BATCH2_ZIP:
        raise FileNotFoundError(filename)
    return _BATCH2_ZIP[filename]


def fetch_original(filename: str, source: str) -> tuple[bytes, str]:
    order = {
        "archive": [("archive", wayback_bytes), ("online", online_bytes)],
        "online": [("online", online_bytes), ("archive", wayback_bytes)],
        "auto": [("online", online_bytes), ("archive", wayback_bytes)],
    }[source]
    # Batch 2 filenames have no hash suffix. The page also publishes one ZIP.
    if filename_prefix(filename) is None:
        order = list(order) + [("batch2-zip", batch2_zip_bytes)]
    errors = []
    for name, getter in order:
        try:
            data = getter(filename)
        except Exception as exc:  # network, 404, or a non-file body
            errors.append(f"{name}: {exc}")
            continue
        if not data.startswith(b"%PDF") and not data.startswith(b"PK"):
            errors.append(f"{name}: not a pdf or spreadsheet")
            continue
        digest = sha256_bytes(data)
        if hash_matches(filename, digest):
            return data, name
        errors.append(f"{name}: sha256 {digest[:12]} != {filename_prefix(filename)}")
    raise RuntimeError("; ".join(errors))


def download_records(records: list[dict], source: str, workers: int) -> dict[str, str]:
    ORIGINALS.mkdir(parents=True, exist_ok=True)
    wanted = [record for record in records if record["type"] != "video"]
    digests: dict[str, str] = {}
    pending = []
    for record in wanted:
        destination = ORIGINALS / record["filename"]
        if destination.exists():
            digest = sha256_bytes(destination.read_bytes())
            if hash_matches(record["filename"], digest):
                digests[record["id"]] = digest
                continue
            log(f"re-fetch {record['id']} (hash mismatch on disk)")
        pending.append(record)

    log(f"originals on disk {len(digests)} / {len(wanted)}; downloading {len(pending)}")

    def one(record: dict) -> tuple[str, str, str]:
        data, origin = fetch_original(record["filename"], source)
        destination = ORIGINALS / record["filename"]
        temporary = destination.with_suffix(destination.suffix + ".part")
        temporary.write_bytes(data)
        temporary.replace(destination)
        return record["id"], sha256_bytes(data), origin

    if pending:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(one, record): record for record in pending}
            done = 0
            for future in as_completed(futures):
                record = futures[future]
                done += 1
                try:
                    record_id, digest, origin = future.result()
                except Exception as exc:
                    raise RuntimeError(f"download failed for {record['id']} {record['filename']}: {exc}") from exc
                digests[record_id] = digest
                log(f"saved {done}/{len(pending)} {record_id} via {origin} {digest[:12]}")
    return digests


def pdf_page_count(path: Path) -> int:
    result = subprocess.run(
        ["pdfinfo", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    match = re.search(r"^Pages:\s+(\d+)", result.stdout, re.M)
    if not match:
        raise RuntimeError(f"pdfinfo did not report a page count for {path.name}")
    return int(match.group(1))


def pdftotext_page(path: Path, page: int) -> str:
    result = subprocess.run(
        ["pdftotext", "-q", "-layout", "-f", str(page), "-l", str(page), str(path), "-"],
        check=True,
        capture_output=True,
    )
    return result.stdout.decode("utf-8", errors="replace")


def page_has_image(path: Path, page: int) -> bool:
    result = subprocess.run(
        ["pdfimages", "-list", "-f", str(page), "-l", str(page), str(path)],
        capture_output=True,
        text=True,
    )
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    return len(lines) > 2


def needs_ocr(text: str) -> bool:
    letters = [character for character in text if character.isalpha()]
    if len(letters) < 40:
        return True
    if len(letters) >= 150:
        ratio = sum(character.lower() == "t" for character in letters) / len(letters)
        if ratio < 0.065:
            return True
    return False


def ocr_page(path: Path, page: int, directory: Path) -> str:
    page_dir = directory / f"{page:04d}"
    page_dir.mkdir(parents=True, exist_ok=True)
    prefix = page_dir / "page"
    try:
        subprocess.run(
            ["pdftoppm", "-png", "-r", "150", "-f", str(page), "-l", str(page), str(path), str(prefix)],
            check=True,
            capture_output=True,
        )
        images = sorted(page_dir.glob("page*.png"))
        if not images:
            return ""
        result = subprocess.run(
            ["tesseract", str(images[0]), "stdout", "-l", "eng", "--psm", "6"],
            check=True,
            capture_output=True,
            timeout=45,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
        return result.stdout.decode("utf-8", errors="replace")
    finally:
        shutil.rmtree(page_dir, ignore_errors=True)


def extract_pdf(path: Path, doc_id: str | None = None) -> tuple[str, str, bool]:
    from extract_tables import pdf_page_replacements

    pages = pdf_page_count(path)
    table_pages = pdf_page_replacements(path, doc_id) if doc_id else {}
    extracted = [pdftotext_page(path, page) for page in range(1, pages + 1)]
    ocr_targets = []
    for page, text in enumerate(extracted, start=1):
        if page in table_pages:
            continue
        if not needs_ocr(text):
            continue
        if len([c for c in text if c.isalpha()]) < 40 and not page_has_image(path, page):
            continue
        ocr_targets.append(page)
    work = CACHE / "ocr" / path.stem
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    ocr_text: dict[int, str] = {}
    if ocr_targets:
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = {pool.submit(ocr_page, path, page, work): page for page in ocr_targets}
            for future in as_completed(futures):
                page = futures[future]
                try:
                    ocr_text[page] = future.result()
                except Exception as exc:
                    log(f"ocr failed {path.name} page {page}: {exc}")
                    ocr_text[page] = extracted[page - 1]
    shutil.rmtree(work, ignore_errors=True)
    chunks = []
    for page, text in enumerate(extracted, start=1):
        if page in table_pages:
            text = table_pages[page]
        elif page in ocr_text:
            text = ocr_text[page]
        chunks.append(text.strip())
    mode = "extracted"
    if ocr_text and len(ocr_text) == pages:
        mode = "ocr"
    elif ocr_text:
        mode = "mixed"
    body = "\n\n".join(
        f"[page {index}]\n{chunk}".rstrip() for index, chunk in enumerate(chunks, start=1) if chunk.strip()
    )
    return normalize_text(body), mode, bool(table_pages)


def extract_xlsx(path: Path, doc_id: str | None = None) -> tuple[str, bool]:
    if doc_id:
        from extract_tables import xlsx_body

        body, has_tables = xlsx_body(path, doc_id)
        if has_tables:
            return body, True
    import openpyxl

    workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
    sections = []
    try:
        for sheet in workbook.worksheets:
            rows = []
            for row in sheet.iter_rows(values_only=True):
                cells = []
                blank = True
                for value in row:
                    if value is None:
                        cells.append("")
                        continue
                    blank = False
                    if isinstance(value, datetime):
                        cells.append(value.date().isoformat() if value.hour == value.minute == value.second == 0 else value.isoformat(sep=" "))
                    else:
                        cells.append(str(value).replace("\t", " ").replace("\n", " ").strip())
                if not blank:
                    rows.append("\t".join(cells).rstrip())
            sections.append(f"# Sheet: {sheet.title}\n" + "\n".join(rows))
    finally:
        workbook.close()
    return normalize_text("\n\n".join(sections)), False


def normalize_text(text: str) -> str:
    text = text.replace("\x0c", "\n").replace("\u00a0", " ")
    text = "\n".join(line.rstrip() for line in text.splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + ("\n" if text.strip() else "")


def parse_one_date(token: str) -> str:
    token = token.strip().rstrip(",")
    iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", token)
    if iso:
        year, month, day = (int(part) for part in iso.groups())
        return iso_date(year, month, day)
    named = re.fullmatch(
        r"(?i)([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})",
        token,
    )
    if named:
        month = MONTHS.get(named.group(1).lower())
        if month:
            return iso_date(int(named.group(3)), month, int(named.group(2)))
    dmy = re.fullmatch(r"(?i)(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})", token)
    if dmy:
        month = MONTHS.get(dmy.group(2).lower())
        if month:
            return iso_date(int(dmy.group(3)), month, int(dmy.group(1)))
    month_year = re.fullmatch(r"(?i)([A-Za-z]+)\s+(\d{4})", token)
    if month_year:
        month = MONTHS.get(month_year.group(1).lower())
        year = int(month_year.group(2))
        if month and 1990 <= year <= 2026:
            return f"{year:04d}-{month:02d}"
    numeric = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", token)
    if numeric:
        first, second, year = (int(part) for part in numeric.groups())
        if first > 12 and second <= 12:
            return iso_date(year, second, first)
        if second > 12 and first <= 12:
            return iso_date(year, first, second)
        return ""
    return ""


def iso_date(year: int, month: int, day: int) -> str:
    if not (1990 <= year <= 2026 and 1 <= month <= 12 and 1 <= day <= 31):
        return ""
    try:
        return datetime(year, month, day).date().isoformat()
    except ValueError:
        return ""


def date_line_is_usable(line: str, token: str, numeric: bool) -> bool:
    if not numeric:
        return True
    stripped = line.strip()
    if re.search(r"(?i)\b(date|sent|dated)\b", stripped):
        return True
    rest = stripped.replace(token, "")
    symbols = sum(not character.isalnum() and not character.isspace() for character in rest)
    return len(rest.strip(" -:;,.")) < 16 and symbols < 3


def document_date(text: str) -> str:
    lines = text.splitlines()
    found = []
    for index, line in enumerate(lines[:220]):
        stripped = line.strip()
        labeled = bool(re.match(r"(?i)^(date|sent)\s*:", stripped))
        if not labeled and index >= 40:
            continue
        for token in DATE_LINE_RE.findall(stripped):
            numeric = bool(re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", token))
            if not labeled and not date_line_is_usable(stripped, token, numeric):
                continue
            parsed = parse_one_date(token)
            if parsed:
                found.append(parsed)
                if labeled or index < 40:
                    return parsed
    return found[0] if found else ""


def labeled_values(text: str, label: str) -> list[str]:
    values = []
    lines = text.splitlines()
    pattern = re.compile(rf"(?i)^{label}\s*:\s*(.*)$")
    index = 0
    while index < min(len(lines), 250):
        match = pattern.match(lines[index].strip())
        if not match:
            index += 1
            continue
        parts = [match.group(1).strip()]
        index += 1
        while index < min(len(lines), 250):
            nxt = lines[index].strip()
            if not nxt:
                break
            head = nxt.split(":", 1)[0].strip().lower()
            if head in HEADER_LABELS:
                break
            if parts[0]:
                break
            parts[0] = nxt
            index += 1
            break
        joined = clean_text(" ".join(part for part in parts if part))
        if joined:
            values.append(joined)
        else:
            index += 1
    return values


def looks_like_person(name: str) -> bool:
    words = name.replace("’", "'").split()
    if not 2 <= len(words) <= 3:
        return False
    if any(word in NOT_A_PERSON or len(word) < 3 for word in words):
        return False
    return all(re.fullmatch(NAME_WORD, word) and len(word) >= 3 for word in words)


def names_in_fragment(fragment: str) -> list[str]:
    """Names printed in one header value. Does not pair words from two people."""
    fragment = re.sub(r"(?i)\s*/s/.*", " ", fragment)
    leading = re.match(
        r"\s*([A-Z][a-z'’\-]+),\s+([A-Z][a-z'’\-]+)(?:\s+[A-Z]\.?)?(?:\s*$|\s*<)",
        fragment,
    )
    if leading and fragment.count(",") == 1:
        candidate = f"{leading.group(2)} {leading.group(1)}".replace("’", "'")
        if looks_like_person(candidate):
            return [candidate]
    names = []
    for part in re.split(r"[,;]|(?=<)|(?=\b[A-Za-z0-9._%+\-]+@)", fragment):
        part = re.sub(r"\S*@\S+", " ", part)
        words = [word.replace("’", "'") for word in re.findall(NAME_WORD, part)]
        if len(words) >= 3 and looks_like_person(" ".join(words[:3])):
            names.append(" ".join(words[:3]))
        elif len(words) >= 2 and looks_like_person(" ".join(words[:2])):
            names.append(" ".join(words[:2]))
    return unique(names)


def person_from_fragment(fragment: str) -> str:
    found = names_in_fragment(fragment)
    return found[0] if found else ""


def party_labels(value: str) -> list[str]:
    names = names_in_fragment(value)
    if names:
        return names
    return re.findall(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", value)[:1]


def unique(items: list[str]) -> list[str]:
    seen = set()
    ordered = []
    for item in items:
        key = item.casefold()
        if not item or key in seen:
            continue
        seen.add(key)
        ordered.append(item)
    return ordered


def accept_name(name: str) -> str:
    words = clean_text(name).replace("’", "'").split()
    if len(words) > 3:
        words = words[:3]
    candidate = " ".join(words)
    if looks_like_person(candidate):
        return candidate
    if len(words) == 3 and looks_like_person(" ".join(words[:2])):
        return " ".join(words[:2])
    return ""


def people_in_text(text: str) -> list[str]:
    found = []
    for value in labeled_values(text, "from") + labeled_values(text, "to") + labeled_values(text, "cc"):
        found.extend(names_in_fragment(value))
    for match in EMAIL_THEN_NAME.finditer(text):
        name = accept_name(match.group(2))
        if name:
            found.append(name)
    for match in NAME_THEN_EMAIL.finditer(text):
        name = accept_name(match.group(1))
        if name:
            found.append(name)
    return unique(found)


VAULT_SENDER = re.compile(
    rf"(?m)^({EMAIL_ADDR})[ \t]+({NAME_WORD}(?:[ \t]+{NAME_WORD}){{0,2}})"
    r"[ \t]+(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b"
)


def parties(text: str) -> tuple[str, str]:
    senders = []
    recipients = []
    for match in VAULT_SENDER.finditer("\n".join(text.splitlines()[:40])):
        name = accept_name(match.group(2))
        if name:
            senders.append(name)
    for value in labeled_values(text, "from"):
        senders.extend(party_labels(value))
    for value in labeled_values(text, "to"):
        recipients.extend(party_labels(value))
    return "; ".join(unique(senders)), "; ".join(unique(recipients))


def organizations_in_text(text: str) -> list[str]:
    hits: list[tuple[int, int, str]] = []
    for name in ORGANIZATIONS:
        pattern = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.I)
        for match in pattern.finditer(text):
            hits.append((match.start(), match.end(), name))
    hits.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    kept: list[tuple[int, int, str]] = []
    for start, end, name in hits:
        if any(start >= previous[0] and end <= previous[1] for previous in kept):
            continue
        kept.append((start, end, name))
    return unique([name for _, _, name in kept])


def dollars_in_text(text: str) -> list[str]:
    found = []
    for match in DOLLAR_RE.finditer(text):
        amount = clean_text(match.group("full"))
        amount = amount.replace("US$", "US$")
        found.append(amount)
    return unique(found)


def join_field(values: list[str]) -> str:
    return " | ".join(values)


def load_previous_summaries() -> dict[tuple[str, str], str]:
    if not CATALOG_JSONL.exists():
        return {}
    saved = {}
    for line in CATALOG_JSONL.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("summary"):
            saved[(row["id"], row.get("sha256", ""))] = row["summary"]
    return saved


def document_body(path: Path) -> str:
    lines = path.read_text(encoding="utf-8").splitlines()
    index = 1 if lines and lines[0].startswith("#") else 0
    while index < len(lines) and lines[index] == "":
        index += 1
    while index < len(lines) and lines[index].startswith("- "):
        index += 1
    while index < len(lines) and lines[index] == "":
        index += 1
    return "\n".join(lines[index:]).strip() + "\n"


def refresh_fields(listing: Path, refresh_summaries: bool) -> list[dict]:
    previous = {} if refresh_summaries else load_previous_summaries()
    rows = []
    for record in parse_listing(listing.read_text(encoding="utf-8")):
        row = {column: "" for column in COLUMNS}
        row["id"] = record["id"]
        row["batch"] = str(record["batch"])
        row["title"] = record["title"]
        row["source_url"] = record["source_url"]
        row["filename"] = record["filename"]
        row["type"] = record["type"]
        if record["type"] == "video":
            row["summary"] = previous.get((record["id"], ""), "") or (
                "Video listed on the USAID Files page; the file was not downloaded."
            )
            rows.append(row)
            continue
        path = ORIGINALS / record["filename"]
        digest = sha256_bytes(path.read_bytes())
        row["sha256"] = digest
        text = document_body(DOCS / f"{record['id']}.md")
        sender, recipient = parties(text)
        row["date"] = document_date(text)
        row["from"] = sender
        row["to"] = recipient
        row["organizations"] = join_field(organizations_in_text(text))
        row["people"] = join_field(people_in_text(text))
        row["dollar_amounts"] = join_field(dollars_in_text(text))
        row["summary"] = previous.get((record["id"], digest), "")
        doc_path = DOCS / f"{record['id']}.md"
        doc = doc_path.read_text(encoding="utf-8")
        doc = re.sub(r"(?m)^- Date:.*$", f"- Date: {row['date']}", doc, count=1)
        doc_path.write_text(doc, encoding="utf-8")
        rows.append(row)
    return rows


def write_doc(record: dict, text: str, mode: str) -> None:
    DOCS.mkdir(parents=True, exist_ok=True)
    note = ""
    if mode == "ocr":
        note = "- Note: Text recognized by OCR from page images.\n"
    elif mode == "mixed":
        note = "- Note: Pages without a usable text layer were recognized by OCR.\n"
    body = text if text.strip() else "\n"
    document = (
        f"# {record['title']}\n\n"
        f"- Date: {record['date']}\n"
        f"- Source: {record['source_url']}\n"
        f"- Filename: {record['filename']}\n"
        f"{note}\n"
        f"{body}"
    )
    (DOCS / f"{record['id']}.md").write_text(document, encoding="utf-8")


def load_catalog_rows() -> dict[str, dict]:
    if not CATALOG_JSONL.exists():
        return {}
    saved = {}
    for line in CATALOG_JSONL.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        for key in ("organizations", "people", "dollar_amounts"):
            if isinstance(row.get(key), list):
                row[key] = " | ".join(row[key])
        row["batch"] = str(row.get("batch") or "")
        row["has_tables"] = "true" if row.get("has_tables") in (True, "true", "True") else "false"
        saved[row["id"]] = {column: row.get(column, "") for column in COLUMNS}
    return saved


def extract_and_catalog(records: list[dict], digests: dict[str, str], refresh_summaries: bool) -> list[dict]:
    previous = {} if refresh_summaries else load_previous_summaries()
    saved_rows = {} if refresh_summaries else load_catalog_rows()
    rows = []
    ocr_docs = 0
    empty_docs = 0
    for record in records:
        row = {column: "" for column in COLUMNS}
        row["id"] = record["id"]
        row["batch"] = str(record["batch"])
        row["title"] = record["title"]
        row["source_url"] = record["source_url"]
        row["filename"] = record["filename"]
        row["type"] = record["type"]
        saved = saved_rows.get(record["id"])
        if record["type"] == "video":
            if saved and saved.get("summary"):
                row = saved
                row["batch"] = str(record["batch"])
            else:
                row["summary"] = previous.get((record["id"], ""), "") or (
                    "Video listed on the USAID Files page; the file was not downloaded."
                )
            row["has_tables"] = "false"
            rows.append(row)
            continue
        digest = digests[record["id"]]
        doc_path = DOCS / f"{record['id']}.md"
        if (
            saved
            and saved.get("sha256") == digest
            and saved.get("filename") == record["filename"]
            and doc_path.exists()
        ):
            row = saved
            row["batch"] = str(record["batch"])
            if not row.get("has_tables"):
                row["has_tables"] = "false"
            rows.append(row)
            log(f"keep {record['id']}")
            continue
        row["sha256"] = digest
        path = ORIGINALS / record["filename"]
        if record["type"] == "pdf":
            text, mode, has_tables = extract_pdf(path, record["id"])
            if mode != "extracted":
                ocr_docs += 1
        else:
            text, has_tables = extract_xlsx(path, record["id"])
            mode = "extracted"
        row["has_tables"] = "true" if has_tables else "false"
        if not text.strip():
            empty_docs += 1
        sender, recipient = parties(text)
        orgs = organizations_in_text(text)
        people = people_in_text(text)
        amounts = dollars_in_text(text)
        row["date"] = document_date(text)
        row["from"] = sender
        row["to"] = recipient
        row["organizations"] = join_field(orgs)
        row["people"] = join_field(people)
        row["dollar_amounts"] = join_field(amounts)
        row["summary"] = previous.get((record["id"], digest), "")
        record["date"] = row["date"]
        write_doc(record, text, mode)
        rows.append(row)
        letters = sum(character.isalpha() for character in text)
        log(f"text {record['id']} {mode} letters={letters} date={row['date'] or '-'}")
    log(f"extracted docs {sum(1 for row in rows if row['type'] != 'video')} ocr_or_mixed={ocr_docs} empty={empty_docs}")
    return rows


def write_catalogs(rows: list[dict]) -> None:
    with CATALOG_CSV.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    with CATALOG_JSONL.open("w", encoding="utf-8") as handle:
        for row in rows:
            payload = dict(row)
            payload["batch"] = int(row["batch"])
            payload["has_tables"] = str(row.get("has_tables")).lower() == "true"
            for key in ("organizations", "people", "dollar_amounts"):
                payload[key] = [part for part in row[key].split(" | ") if part] if row[key] else []
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def check(records: list[dict] | None = None) -> int:
    if not CATALOG_JSONL.exists():
        log("catalog.jsonl is missing")
        return 1
    rows = [json.loads(line) for line in CATALOG_JSONL.read_text(encoding="utf-8").splitlines() if line.strip()]
    problems = []
    if len(rows) != 459:
        problems.append(f"catalog rows {len(rows)} != 459")
    counts = {"pdf": 0, "spreadsheet": 0, "video": 0}
    batches = {1: 0, 2: 0}
    for row in rows:
        counts[row["type"]] = counts.get(row["type"], 0) + 1
        if set(row) != set(COLUMNS):
            problems.append(f"{row['id']} columns {sorted(row)}")
        try:
            batches[int(row.get("batch"))] += 1
        except (TypeError, ValueError, KeyError):
            problems.append(f"{row['id']} batch {row.get('batch')}")
        if row["type"] == "video":
            if (ORIGINALS / row["filename"]).exists():
                problems.append(f"{row['id']} video was downloaded")
            if (DOCS / f"{row['id']}.md").exists():
                problems.append(f"{row['id']} video has a doc")
            if "not downloaded" not in row["summary"].lower():
                problems.append(f"{row['id']} video summary does not say it was skipped")
            continue
        path = ORIGINALS / row["filename"]
        if not path.exists():
            problems.append(f"{row['id']} missing file")
            continue
        digest = sha256_bytes(path.read_bytes())
        if digest != row["sha256"]:
            problems.append(f"{row['id']} catalog hash != file")
        prefix = filename_prefix(row["filename"])
        if prefix and not digest.startswith(prefix):
            problems.append(f"{row['id']} hash prefix mismatch {digest[:12]}")
        doc = DOCS / f"{row['id']}.md"
        if not doc.exists():
            problems.append(f"{row['id']} missing doc")
        else:
            head = doc.read_text(encoding="utf-8")[:800]
            for label in (row["title"], row["source_url"], row["filename"]):
                if label not in head:
                    problems.append(f"{row['id']} doc header missing {label[:40]}")
    if counts.get("pdf") != 453 or counts.get("spreadsheet") != 3 or counts.get("video") != 3:
        problems.append(f"type counts {counts}")
    if batches != {1: 248, 2: 211}:
        problems.append(f"batch counts {batches}")
    publication_ids = sorted(
        int(row["id"].split("-")[1]) for row in rows if row["id"].startswith("publication-")
    )
    missing = [number for number in range(publication_ids[0], publication_ids[-1] + 1) if number not in set(publication_ids)]
    batch2_ids = sorted(int(row["id"].rsplit("-", 1)[1]) for row in rows if str(row["id"]).startswith("batch-2-"))
    batch2_missing = [number for number in range(1, 212) if number not in set(batch2_ids)]
    log(
        f"rows={len(rows)} batch1={batches.get(1)} batch2={batches.get(2)} "
        f"pdf={counts.get('pdf')} spreadsheet={counts.get('spreadsheet')} "
        f"video={counts.get('video')} batch1_id_gaps={missing} batch2_id_gaps={batch2_missing}"
    )
    summarized = sum(1 for row in rows if row["summary"])
    log(f"rows with a summary {summarized}")
    if problems:
        for problem in problems:
            log("PROBLEM " + problem)
        return 1
    log("check ok")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Rebuild the USAID Files catalog")
    parser.add_argument("--source", choices=["archive", "online", "auto"], default="archive")
    parser.add_argument("--delay", type=float, default=0.75, help="seconds between HTTP requests")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--listing", type=Path, help="saved usaid.gov HTML instead of Wayback")
    parser.add_argument("--skip-download", action="store_true")
    parser.add_argument("--skip-extract", action="store_true")
    parser.add_argument(
        "--fields-only",
        action="store_true",
        help="recompute catalog fields from docs/ without downloading or OCR",
    )
    parser.add_argument("--refresh-summaries", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--limit", type=int, default=0, help="process only the first N records (debug)")
    args = parser.parse_args()
    LIMITER.delay = args.delay
    if args.fields_only:
        listing = args.listing or (CACHE / "listing.html")
        rows = refresh_fields(listing, args.refresh_summaries)
        write_catalogs(rows)
        log(f"refreshed fields for {len(rows)} rows")
        return check()
    if args.check and args.skip_download and args.skip_extract:
        return check()
    records = load_listing(args.listing)
    if args.limit:
        records = records[: args.limit]
    if args.check and not args.skip_download and not CATALOG_JSONL.exists():
        return check()
    if args.skip_download:
        digests = {}
        for record in records:
            if record["type"] == "video":
                continue
            path = ORIGINALS / record["filename"]
            digests[record["id"]] = sha256_bytes(path.read_bytes())
    else:
        digests = download_records(records, args.source, args.workers)
    if args.skip_extract:
        return 0
    rows = extract_and_catalog(records, digests, args.refresh_summaries)
    write_catalogs(rows)
    log(f"wrote {CATALOG_CSV.name} and {CATALOG_JSONL.name} ({len(rows)} rows)")
    if args.limit:
        return 0
    return check(records)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
