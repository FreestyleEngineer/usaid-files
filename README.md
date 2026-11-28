# USAID Files

A plain-text catalog of the 248 records the U.S. Agency for International Development published on [usaid.gov](https://www.usaid.gov/) in November 2026 under the heading "USAID Files."

The page lists 242 PDFs, 3 spreadsheets, and 3 videos. Record ids are the page's `data-record-id` values. They run from `publication-001` through `publication-257` and skip 84, 89, 91, 124, 139, 145, 146, 224, and 231.

This repository copies the PDFs and spreadsheets, checks each file, and saves the extracted text. The three videos are listed and not downloaded.

## Counts

Reconciled against the Internet Archive capture of the usaid.gov page from 2026-11-25 (`20261125100414`):

| | |
| --- | --- |
| Records on the page | 248 |
| Originals downloaded | 245 (242 PDFs, 3 spreadsheets) |
| Text files written | 245 |
| Documents that needed OCR on at least one page | 147 |
| Documents with no text after extraction | 0 |
| Videos listed and not downloaded | 3 |

Every downloaded file's SHA-256 begins with the 12 hex digits at the end of its USAID filename.

## Files

| Path | What it is |
| --- | --- |
| `catalog.csv` | One row per record. |
| `catalog.jsonl` | The same rows as JSON, one object per line. |
| `docs/<id>.md` | Title, date, source URL, filename, and the extracted text. |
| `originals/` | The PDF and spreadsheet bytes, under the USAID filename. |
| `fetch.py` | Rate-limited rebuild script. |

`catalog.jsonl` stores `organizations`, `people`, and `dollar_amounts` as arrays. In `catalog.csv` those three fields are joined with ` | `. A blank field means the document does not state that fact. Nothing in the catalog is inferred to fill a blank.

## Columns

- `id` — `data-record-id` from the usaid.gov page.
- `title` — the title on that page.
- `date` — the earliest explicit date in the opening of the document, as `YYYY-MM-DD` when the day is stated and `YYYY-MM` when only a month and year are stated.
- `source_url` — `https://www.usaid.gov/files/<filename>`.
- `filename` — the filename USAID published. The last 12 hex digits are the start of the file's SHA-256.
- `sha256` — SHA-256 of the bytes in `originals/`. Blank for videos, which were not downloaded.
- `type` — `pdf`, `spreadsheet`, or `video`.
- `from`, `to` — email From and To lines, or the sender and recipient printed on a vault export. Blank when the document has neither.
- `organizations` — organization names from a fixed list that appear in the text.
- `people` — personal names printed next to an email address or on a From, To, or Cc line.
- `dollar_amounts` — currency amounts printed in the document.
- `summary` — one neutral sentence about what the document says. For a video, the sentence says the file was not downloaded.

Dates, names, organizations, amounts, and summaries are taken from the document text (or, for the title and the video note, from the usaid.gov listing). A missing `t` in a PDF font, or a scanned page, is handled by OCR; those docs say so in the header.

## Rebuild

`fetch.py` reads the listing from the Internet Archive capture of `https://www.usaid.gov/` (`2026-11-25`), then downloads each PDF and spreadsheet from the Wayback capture of its file URL. If that capture is missing, or the bytes do not match the 12 hex digits in the filename, it downloads the same filename from `https://www.usaid.online/files/`.

```bash
python3 fetch.py
```

Useful flags:

- `--source archive` (default), `online`, or `auto` (mirror, then the archive).
- `--delay 0.75` seconds between HTTP requests.
- `--listing path.html` to reuse a saved copy of the usaid.gov page.
- `--check` to re-hash the files on disk and confirm the row counts.

The script needs Python 3.11+, `pdftotext` and `pdfinfo` (poppler), `tesseract`, and `openpyxl` (`pip install openpyxl`) for spreadsheets. A re-run skips originals whose SHA-256 already matches the filename and keeps an existing summary when the hash is unchanged. `--refresh-summaries` clears summaries.

usaid.gov answers scripted clients with a Cloudflare 403. The bytes are checked against the filename rather than taken from that blocked host.

## License

The code, this README, `llms.txt`, and the catalog summary sentences are under the MIT license in `LICENSE`.

The files in `originals/` and the text extracted into `docs/` are U.S. government works published by USAID. They are not subject to copyright in the United States (17 U.S.C. § 105) and are in the public domain there.
