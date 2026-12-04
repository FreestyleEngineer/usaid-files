"""Turn ruled tables and spreadsheets into Markdown tables and CSV files.

Cell text is copied from the PDF or the spreadsheet. Empty cells stay empty.
Nothing is filled in. Scanned pages are used only when a drawn grid is present;
those tables are marked low-confidence because OCR can miss a character.
"""

from __future__ import annotations

import csv
import re
import subprocess
from datetime import datetime
from pathlib import Path

TABLES = Path(__file__).resolve().parent / "tables"

# pdfplumber's default line finder. Custom tolerances merged rows of the
# batch-2 spreadsheet, so the defaults stay.


def clean_cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        if value.hour == value.minute == value.second == 0:
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    text = str(value).replace("\x0c", " ").replace("\u00a0", " ")
    return re.sub(r"\s+", " ", text).strip()


def normalize_rows(data: list[list]) -> list[list[str]] | None:
    if not data:
        return None
    width = max(len(row) for row in data)
    rows = []
    for row in data:
        cells = [clean_cell(cell) for cell in row]
        if len(cells) < width:
            cells.extend([""] * (width - len(cells)))
        rows.append(cells)
    keep = [index for index in range(width) if any(row[index] for row in rows)]
    if len(keep) < 2:
        return None
    rows = [[row[index] for index in keep] for row in rows]
    rows = [row for row in rows if any(row)]
    if len(rows) < 2:
        return None
    return rows


def markdown_table(rows: list[list[str]]) -> str:
    def line(cells: list[str]) -> str:
        escaped = [cell.replace("|", "\\|") for cell in cells]
        return "| " + " | ".join(escaped) + " |"

    header = rows[0]
    separator = "| " + " | ".join("---" for _ in header) + " |"
    body = [line(row) for row in rows[1:]]
    return "\n".join([line(header), separator, *body])


def _mostly_one_cell(rows: list[list[str]]) -> bool:
    """A slide with a page number in a box is not a table."""
    lengths = [len(cell) for row in rows for cell in row if cell]
    if not lengths:
        return True
    if len(lengths) <= 3 and max(lengths) >= 80 and max(lengths) / sum(lengths) >= 0.75:
        return True
    return False


def is_wide_or_messy(rows: list[list[str]]) -> bool:
    columns = len(rows[0])
    if columns > 8:
        return True
    for row in rows:
        if any(len(cell) > 120 for cell in row):
            return True
    filled = sum(1 for row in rows for cell in row if cell)
    if filled / (len(rows) * columns) < 0.35:
        return True
    return False


def write_csv(doc_id: str, number: int, rows: list[list[str]]) -> str:
    TABLES.mkdir(parents=True, exist_ok=True)
    name = f"{doc_id}-{number}.csv"
    path = TABLES / name
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerows(rows)
    return f"../tables/{name}"


def _words_outside(page, boxes: list[tuple]) -> list[tuple[float, str]]:
    words = page.extract_words(keep_blank_chars=False) or []
    kept = []
    for word in words:
        center_x = (word["x0"] + word["x1"]) / 2
        center_y = (word["top"] + word["bottom"]) / 2
        inside = False
        for box in boxes:
            if box[0] - 1 <= center_x <= box[2] + 1 and box[1] - 1 <= center_y <= box[3] + 1:
                inside = True
                break
        if not inside:
            kept.append(word)
    if not kept:
        return []
    kept.sort(key=lambda word: (word["top"], word["x0"]))
    lines: list[list] = []
    for word in kept:
        if lines and abs(word["top"] - lines[-1][0]["top"]) <= 3:
            lines[-1].append(word)
        else:
            lines.append([word])
    output = []
    for line in lines:
        line.sort(key=lambda word: word["x0"])
        text = " ".join(word["text"] for word in line).strip()
        if text:
            output.append((line[0]["top"], text))
    return output


def _blocks_to_text(blocks: list[tuple[float, str]]) -> str:
    if not blocks:
        return ""
    blocks = sorted(blocks, key=lambda item: item[0])
    parts: list[str] = []
    previous_top = None
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            parts.append("\n".join(paragraph))
            paragraph.clear()

    for top, text in blocks:
        if previous_top is not None and top - previous_top > 14:
            flush()
            parts.append("")
        if text.startswith("| ") or text.startswith("<!--"):
            flush()
            parts.append(text)
        else:
            paragraph.append(text)
        previous_top = top
    flush()
    return "\n".join(parts).strip()


def _line_tables(page) -> list[tuple[tuple, list[list[str]], str]]:
    found = []
    try:
        tables = page.find_tables()
    except Exception:
        return []
    for table in tables:
        try:
            raw = table.extract()
        except Exception:
            continue
        rows = normalize_rows(raw or [])
        if rows is None or _mostly_one_cell(rows):
            continue
        box = tuple(table.bbox)
        if box[2] - box[0] < 80 or box[3] - box[1] < 24:
            continue
        found.append((box, rows, "lines"))
    return found


def _cluster(values: list[int], gap: int = 6) -> list[int]:
    if not values:
        return []
    values = sorted(values)
    groups = [[values[0]]]
    for value in values[1:]:
        if value - groups[-1][-1] <= gap:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [int(sum(group) / len(group)) for group in groups]


def _scan_grid(png: Path) -> tuple[list[list[str]], list[tuple[float, str]], float] | None:
    """OCR a drawn grid. Returns rows, prose lines outside the grid, and the grid top."""
    import cv2

    image = cv2.imread(str(png), cv2.IMREAD_GRAYSCALE)
    if image is None:
        return None
    height, width = image.shape
    binary = cv2.adaptiveThreshold(
        image, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 15, 8
    )
    horizontal_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (max(24, width // 25), 1))
    vertical_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(24, height // 35)))
    horizontal = cv2.morphologyEx(binary, cv2.MORPH_OPEN, horizontal_kernel)
    vertical = cv2.morphologyEx(binary, cv2.MORPH_OPEN, vertical_kernel)
    def solid_horizontal(y: int, x0: int, x1: int) -> float:
        band = binary[max(0, y - 1) : y + 2, x0:x1]
        return float((band > 0).mean()) if band.size else 0.0

    def solid_vertical(x: int, y0: int, y1: int) -> float:
        band = binary[y0:y1, max(0, x - 1) : x + 2]
        return float((band > 0).mean()) if band.size else 0.0

    ys: list[int] = []
    xs: list[int] = []
    for contour in cv2.findContours(horizontal, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, box_w, box_h = cv2.boundingRect(contour)
        mid = y + box_h // 2
        if (
            box_w > width * 0.2
            and box_h <= 6
            and height * 0.04 < mid < height * 0.96
            and solid_horizontal(mid, x, x + box_w) >= 0.25
        ):
            ys.append(mid)
    for contour in cv2.findContours(vertical, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, box_w, box_h = cv2.boundingRect(contour)
        mid = x + box_w // 2
        if (
            box_h > height * 0.08
            and box_w <= 6
            and width * 0.03 < mid < width * 0.97
            and solid_vertical(mid, y, y + box_h) >= 0.25
        ):
            xs.append(mid)
    xs = _cluster(xs, gap=8)
    ys = _cluster(ys, gap=8)
    # A handful of underlines is not a table. A grid has several rules each way.
    if len(xs) < 4 or len(ys) < 4:
        return None
    pad = 8
    x0 = max(0, xs[0] - pad)
    y0 = max(0, ys[0] - pad)
    x1 = min(width, xs[-1] + pad)
    y1 = min(height, ys[-1] + pad)
    crop = image[y0:y1, x0:x1]
    if crop.size == 0:
        return None
    import cv2

    crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    crop_path = png.with_name(png.stem + "-crop.png")
    cv2.imwrite(str(crop_path), crop)
    result = subprocess.run(
        ["tesseract", str(crop_path), "stdout", "-l", "eng", "--psm", "6", "tsv"],
        capture_output=True,
        timeout=90,
        env={**__import__("os").environ, "OMP_THREAD_LIMIT": "1"},
    )
    crop_path.unlink(missing_ok=True)
    if result.returncode != 0:
        return None
    words = []
    for line in result.stdout.decode("utf-8", errors="replace").splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) < 12:
            continue
        try:
            conf = float(parts[10])
            left, top, box_w, box_h = (int(parts[i]) for i in (6, 7, 8, 9))
        except ValueError:
            continue
        text = parts[11].strip()
        if not text or conf < 45:
            continue
        # Tesseract ran on a 2x crop of the grid, so map back to the page.
        words.append((x0 + (left + box_w / 2) / 2, y0 + (top + box_h / 2) / 2, text))
    grid = [["" for _ in range(len(xs) - 1)] for _ in range(len(ys) - 1)]
    outside: list[tuple[float, float, str]] = []
    for center_x, center_y, text in words:
        col = row = None
        for index in range(len(xs) - 1):
            if xs[index] <= center_x < xs[index + 1]:
                col = index
                break
        for index in range(len(ys) - 1):
            if ys[index] <= center_y < ys[index + 1]:
                row = index
                break
        if row is None or col is None:
            outside.append((center_x, center_y, text))
            continue
        grid[row][col] = (grid[row][col] + " " + text).strip()
    rows = normalize_rows(grid)
    if rows is None:
        return None
    readable = sum(1 for row in rows for cell in row if len(cell) >= 3)
    # A grid with almost no readable text is a false table, not a blank sheet.
    if readable < 8:
        return None
    outside.sort(key=lambda item: (item[1], item[0]))
    prose: list[tuple[float, str]] = []
    current: list[tuple[float, float, str]] = []

    def flush_outside() -> None:
        if not current:
            return
        current.sort(key=lambda item: item[0])
        prose.append((current[0][1], " ".join(item[2] for item in current)))
        current.clear()

    for item in outside:
        if current and abs(item[1] - current[-1][1]) > 8:
            flush_outside()
        current.append(item)
    flush_outside()
    return rows, prose, float(ys[0])


def render_page(path: Path, page_number: int, directory: Path) -> Path | None:
    directory.mkdir(parents=True, exist_ok=True)
    prefix = directory / f"p{page_number}"
    subprocess.run(
        ["pdftoppm", "-png", "-r", "150", "-f", str(page_number), "-l", str(page_number), str(path), str(prefix)],
        check=True,
        capture_output=True,
    )
    images = sorted(directory.glob(f"p{page_number}*.png"))
    return images[0] if images else None


def page_markdown(page, doc_id: str, counter: list[int], pdf_path: Path | None = None, page_number: int = 1) -> str | None:
    tables = _line_tables(page)
    if not tables and pdf_path is not None and len(page.chars or []) < 40 and page.images:
        work = Path("/tmp/usaid-table-ocr") / doc_id
        image = None
        try:
            image = render_page(pdf_path, page_number, work)
            scanned = _scan_grid(image) if image is not None else None
        except Exception:
            scanned = None
        finally:
            if image is not None:
                image.unlink(missing_ok=True)
        if scanned is not None:
            rows, prose, top = scanned
            counter[0] += 1
            number = counter[0]
            piece = (
                "<!-- low-confidence table: read from a scanned grid; "
                "unreadable cells were left blank -->\n"
                + markdown_table(rows)
            )
            if is_wide_or_messy(rows):
                link = write_csv(doc_id, number, rows)
                piece += f"\n\n[Table {number} as CSV]({link})"
            blocks = list(prose)
            blocks.append((top, piece))
            return _blocks_to_text(blocks)
        return None
    if not tables:
        return None
    blocks = _words_outside(page, [box for box, _, _ in tables])
    for box, rows, kind in tables:
        counter[0] += 1
        number = counter[0]
        piece = markdown_table(rows)
        if is_wide_or_messy(rows):
            link = write_csv(doc_id, number, rows)
            piece += f"\n\n[Table {number} as CSV]({link})"
        nonempty = [cell for row in rows for cell in row if cell]
        fragmented = bool(nonempty) and sum(1 for cell in nonempty if len(cell) <= 1) / len(nonempty) > 0.5
        if fragmented:
            piece = (
                "<!-- low-confidence table: the grid was incomplete; blank cells were not guessed -->\n"
                + piece
            )
        blocks.append((box[1], piece))
    return _blocks_to_text(blocks)


def pdf_page_replacements(path: Path, doc_id: str) -> dict[int, str]:
    import pdfplumber

    replacements = {}
    counter = [0]
    with pdfplumber.open(path) as pdf:
        for index, page in enumerate(pdf.pages, start=1):
            text = page_markdown(page, doc_id, counter, path, index)
            if text:
                replacements[index] = text + "\n"
    return replacements


def splice_pdf_doc(doc_text: str, replacements: dict[int, str]) -> str:
    if not replacements:
        return doc_text
    match = re.search(r"^\[page \d+\]", doc_text, re.M)
    if not match:
        return doc_text
    header = doc_text[: match.start()]
    rest = doc_text[match.start() :]
    parts = re.split(r"(?=^\[page \d+\]\n)", rest, flags=re.M)
    pages: dict[int, str] = {}
    for part in parts:
        page_match = re.match(r"\[page (\d+)\]\n", part)
        if page_match:
            pages[int(page_match.group(1))] = part[page_match.end() :]
    chunks = [header.rstrip() + "\n\n"]
    for number in sorted(set(pages) | set(replacements)):
        body = replacements.get(number, pages.get(number, "")).strip()
        if not body:
            continue
        chunks.append(f"[page {number}]\n{body}\n\n")
    return "".join(chunks).rstrip() + "\n"


def xlsx_body(path: Path, doc_id: str) -> tuple[str, bool]:
    import openpyxl

    workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
    sections = []
    number = 0
    try:
        for sheet in workbook.worksheets:
            raw_rows = []
            for row in sheet.iter_rows(values_only=True):
                cells = [clean_cell(value) for value in row]
                if any(cells):
                    raw_rows.append(cells)
            rows = normalize_rows(raw_rows)
            if rows is None:
                continue
            number += 1
            piece = f"## Sheet: {sheet.title}\n\n" + markdown_table(rows)
            if is_wide_or_messy(rows):
                link = write_csv(doc_id, number, rows)
                piece += f"\n\n[Table {number} as CSV]({link})"
            sections.append(piece)
    finally:
        workbook.close()
    if not sections:
        return "", False
    return "\n\n".join(sections).rstrip() + "\n", True


def splice_header_body(doc_text: str, body: str) -> str:
    match = re.search(r"^\[page \d+\]|^# Sheet:", doc_text, re.M)
    if match:
        header = doc_text[: match.start()].rstrip()
    else:
        # Metadata is the leading heading and the "- " lines.
        lines = doc_text.splitlines()
        index = 0
        if lines and lines[0].startswith("# "):
            index = 1
        while index < len(lines) and lines[index] == "":
            index += 1
        while index < len(lines) and lines[index].startswith("- "):
            index += 1
        header = "\n".join(lines[:index]).rstrip()
    return header + "\n\n" + body.lstrip()
