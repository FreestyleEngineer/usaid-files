# USAID Files

A plain-text catalog of the records the U.S. Agency for International Development published on [usaid.gov](https://www.usaid.gov/) under the heading "USAID Files." The page has two collections, Batch 1 and Batch 2.

Batch 1 has 248 records: 242 PDFs, 3 spreadsheets, and 3 videos. Its ids are the page's `data-record-id` values, `publication-001` through `publication-257`, skipping 84, 89, 91, 124, 139, 145, 146, 224, and 231. Batch 2 has 211 records, all PDFs, with ids `batch-2-001` through `batch-2-211` and no gaps. Those ids do not overlap batch 1, so they are stored as the page writes them. The page does not state a release date for batch 2. This copy of the listing is the Internet Archive capture from 2026-12-04 (`20261204022826`).

This repository copies the PDFs and spreadsheets, checks each file, and saves the extracted text. Videos are listed and not downloaded. Batch 2 has no videos. Four batch 2 records are labeled "Spreadsheet" on the page, and the files themselves are PDFs, so their catalog type is `pdf`.

## Counts

| | Batch 1 | Batch 2 | Total |
| --- | --- | --- | --- |
| Records on the page | 248 | 211 | 459 |
| Originals downloaded | 245 | 211 | 456 |
| Text files written | 245 | 211 | 456 |
| Documents that needed OCR on at least one page | 147 | 58 | 205 |
| Documents with no text after extraction | 0 | 0 | 0 |
| Videos listed and not downloaded | 3 | 0 | 3 |

Every batch 1 file's SHA-256 begins with the 12 hex digits at the end of its USAID filename. Batch 2 filenames do not carry that prefix. Their SHA-256 is still computed from the downloaded bytes and stored in the catalog.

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
- `batch` — `1` or `2`, from the collection on that page.
- `title` — the title on that page.
- `date` — the earliest explicit date in the opening of the document, as `YYYY-MM-DD` when the day is stated and `YYYY-MM` when only a month and year are stated.
- `source_url` — `https://www.usaid.gov/files/<filename>`.
- `filename` — the filename USAID published. On batch 1, the last 12 hex digits are the start of the file's SHA-256. Batch 2 names do not include that prefix.
- `sha256` — SHA-256 of the bytes in `originals/`. Blank for videos, which were not downloaded.
- `type` — `pdf`, `spreadsheet`, or `video`.
- `has_tables` — `true` when the doc contains a Markdown table taken from a ruled grid, a scanned grid, or a spreadsheet.
- `from`, `to` — email From and To lines, or the sender and recipient printed on a vault export. Blank when the document has neither.
- `organizations` — organization names from a fixed list that appear in the text.
- `people` — personal names printed next to an email address or on a From, To, or Cc line.
- `dollar_amounts` — currency amounts printed in the document.
- `summary` — one neutral sentence about what the document says. For a video, the sentence says the file was not downloaded.

Dates, names, organizations, amounts, and summaries are taken from the document text (or, for the title and the video note, from the usaid.gov listing). A missing `t` in a PDF font, or a scanned page, is handled by OCR; those docs say so in the header.

Ruled tables are written as Markdown tables in the doc, with the lines around them kept in order. A table that is wide or has very long cells also has a CSV at `tables/<id>-<n>.csv`, linked under the table. The three spreadsheets are Markdown tables plus those CSVs. A scanned page is turned into a table only when it has a drawn grid; that table is marked with a comment, and a cell the recognizer could not read is left blank. `has_tables` is `true` or `false`.

101 documents contain at least one table (499 tables). Seven of those tables were read from a scanned grid and are marked low-confidence in the doc; a few checkmarks and headers in those scans did not survive as text.

## Rebuild

`fetch.py` reads the listing from the Internet Archive capture of `https://www.usaid.gov/` (`2026-12-04`), which contains both batches, then downloads each PDF and spreadsheet from the Wayback capture of its file URL. If that capture is missing, or the bytes do not match a 12-hex prefix in the filename, it tries the same filename on `https://www.usaid.online/files/`. Batch 2 files that are in neither place are read from the Internet Archive capture of `downloads/usaid-files-batch-2.zip` on the same page. A re-run leaves an existing batch 1 file and its `docs/` text in place when the hash still matches.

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
