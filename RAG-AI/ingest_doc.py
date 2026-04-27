import csv
import glob
import json
import os
import re
import shutil
import uuid


def env_int(name, default, minimum):
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(int(raw), minimum)
    except ValueError:
        return default


def env_float(name, default, minimum):
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(float(raw), minimum)
    except ValueError:
        return default


def env_bool(name, default=False):
    raw = (os.getenv(name) or "").strip().lower()
    if raw in ("1", "true", "yes", "y", "on"):
        return True
    if raw in ("0", "false", "no", "n", "off"):
        return False
    return default


CHUNK_SIZE = env_int("INGEST_DOC_CHUNK_SIZE", 260, 80)
OVERLAP = env_int("INGEST_DOC_CHUNK_OVERLAP", 70, 0)
MIN_CHUNK_WORDS = env_int("INGEST_DOC_MIN_CHUNK_WORDS", 45, 1)
SCANNED_PDF_OCR_MIN_WORDS = env_int("SCANNED_PDF_OCR_MIN_WORDS", 20, 1)
TWO_COLUMN_MIN_WORDS = env_int("PDF_TWO_COLUMN_MIN_WORDS", 40, 10)
TWO_COLUMN_MIN_PER_COL = env_int("PDF_TWO_COLUMN_MIN_WORDS_PER_COL", 12, 5)
TWO_COLUMN_RATIO_MAX = env_float("PDF_TWO_COLUMN_MAX_COL_RATIO", 4.0, 1.2)
TWO_COLUMN_GUTTER_PCT = env_float("PDF_TWO_COLUMN_GUTTER_PCT", 0.02, 0.0)
PDF_OCR_ALWAYS = env_bool("PDF_OCR_ALWAYS", False)
PDF_OCR_DEBUG = env_bool("PDF_OCR_DEBUG", False)
PDF_OCR_FAST = env_bool("PDF_OCR_FAST", False)
PDF_OCR_DPI = env_int("PDF_OCR_DPI", 300, 72)
PDF_OCR_DPI_FAST = env_int("PDF_OCR_DPI_FAST", 150, 72)
PDF_TEXT_FAST = env_bool("PDF_TEXT_FAST", False)
PDF_OCR_BATCH_SIZE = env_int("PDF_OCR_BATCH_SIZE", 1, 1)
PDF_OCR_BATCH_SIZE_FAST = env_int("PDF_OCR_BATCH_SIZE_FAST", 8, 1)
PDF_OCR_RENDER_THREADS = env_int("PDF_OCR_RENDER_THREADS", 1, 1)
PDF_OCR_RENDER_THREADS_FAST = env_int("PDF_OCR_RENDER_THREADS_FAST", 2, 1)
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff"}


def clean_line(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def normalize_block(text):
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [clean_line(line) for line in raw.split("\n")]
    return "\n".join(line for line in lines if line)


def count_words(text):
    return len(re.findall(r"\S+", str(text or "")))


def is_low_quality_text(text):
    raw = str(text or "").strip()
    if not raw:
        return True

    lower = raw.lower()
    if "www." in lower or "http://" in lower or "https://" in lower:
        return True
    if ".net" in lower or ".com" in lower or ".org" in lower:
        return True

    words = re.findall(r"[a-z0-9]+", lower)
    if not words:
        return True

    unique_ratio = len(set(words)) / max(1, len(words))
    short_ratio = sum(1 for w in words if len(w) <= 3) / max(1, len(words))

    if len(words) < SCANNED_PDF_OCR_MIN_WORDS:
        return True
    if len(words) < 80 and unique_ratio < 0.35:
        return True
    if len(words) >= 20 and short_ratio > 0.6:
        return True

    return False


def detect_two_column_page(page):
    try:
        words = page.extract_words() or []
    except Exception:
        return False

    if len(words) < TWO_COLUMN_MIN_WORDS:
        return False

    mid = (page.width or 0) / 2
    if mid <= 0:
        return False

    left = sum(1 for w in words if (w.get("x0") or 0) < mid)
    right = max(0, len(words) - left)
    if left < TWO_COLUMN_MIN_PER_COL or right < TWO_COLUMN_MIN_PER_COL:
        return False

    ratio = max(left, right) / max(1, min(left, right))
    if ratio > TWO_COLUMN_RATIO_MAX:
        return False

    return True


def extract_two_column_text(page):
    mid = (page.width or 0) / 2
    if mid <= 0:
        return ""

    gutter = max(10, (page.width or 0) * TWO_COLUMN_GUTTER_PCT)
    left_bbox = (0, 0, max(0, mid - gutter), page.height)
    right_bbox = (min(page.width, mid + gutter), 0, page.width, page.height)

    try:
        left_text = normalize_block(page.crop(left_bbox).extract_text() or "")
    except Exception:
        left_text = ""

    try:
        right_text = normalize_block(page.crop(right_bbox).extract_text() or "")
    except Exception:
        right_text = ""

    if left_text and right_text:
        return normalize_block(f"{left_text}\n\n{right_text}")
    return normalize_block(left_text or right_text or "")


def chunk_text(text, meta):
    text = normalize_block(text)
    if not text:
        return []

    words = text.split()
    if not words:
        return []

    chunk_size = max(CHUNK_SIZE, 80)
    overlap = min(max(OVERLAP, 0), max(0, chunk_size - 20))
    step = max(1, chunk_size - overlap)

    chunks = []
    for i in range(0, len(words), step):
        snippet_words = words[i:i + chunk_size]
        if not snippet_words:
            continue
        if len(snippet_words) < MIN_CHUNK_WORDS and i > 0:
            break
        chunks.append({
            "number": "DOC",
            "title": meta["document"],
            "page": meta["page"],
            "chunk_id": len(chunks),
            "text": " ".join(snippet_words).strip(),
        })

    return chunks


def resolve_tesseract_cmd():
    candidates = [
        os.getenv("TESSERACT_CMD", "").strip(),
        shutil.which("tesseract"),
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    for candidate in candidates:
        if candidate and os.path.exists(candidate):
            return candidate
    return None


def resolve_poppler_path():
    env_path = os.getenv("POPPLER_PATH", "").strip()
    if env_path:
        if os.path.isfile(env_path):
            return os.path.dirname(env_path)
        if os.path.isdir(env_path):
            return env_path

    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm:
        return os.path.dirname(pdftoppm)

    candidates = [
        r"C:\Program Files\poppler\Library\bin",
        r"C:\Program Files\poppler\bin",
        r"C:\Program Files (x86)\poppler\Library\bin",
        r"C:\Program Files (x86)\poppler\bin",
    ]

    for base in (r"C:\Program Files", r"C:\Program Files (x86)"):
        for pattern in ("poppler-*", "poppler*"):
            for root in glob.glob(os.path.join(base, pattern)):
                candidates.append(os.path.join(root, "Library", "bin"))
                candidates.append(os.path.join(root, "bin"))

    for candidate in candidates:
        if candidate and os.path.exists(os.path.join(candidate, "pdftoppm.exe")):
            return candidate

    return None


def preprocess_for_ocr(image):
    from PIL import ImageFilter, ImageOps

    try:
        prepared = ImageOps.exif_transpose(image)
    except Exception:
        prepared = image

    try:
        prepared = prepared.convert("L")
    except Exception:
        pass

    try:
        prepared = ImageOps.autocontrast(prepared)
    except Exception:
        pass

    try:
        prepared = prepared.filter(ImageFilter.MedianFilter(size=3))
    except Exception:
        pass

    try:
        prepared = prepared.point(lambda px: 255 if px > 170 else 0)
    except Exception:
        pass

    return prepared


def ocr_image(image):
    import pytesseract
    from pytesseract import TesseractNotFoundError

    cmd = resolve_tesseract_cmd()
    if cmd:
        pytesseract.pytesseract.tesseract_cmd = cmd

    prepared = preprocess_for_ocr(image)
    configs = (
        "--oem 3 --psm 6",
        "--oem 3 --psm 11",
        "--oem 3 --psm 4",
    )
    best = ""
    for config in configs:
        try:
            candidate = normalize_block(pytesseract.image_to_string(prepared, config=config))
        except TesseractNotFoundError as exc:
            raise ValueError(
                "Image OCR requires Tesseract. Install it and set TESSERACT_CMD or add it to PATH."
            ) from exc
        if len(candidate) > len(best):
            best = candidate
    return best


def remove_old_doc_jsons(document_name, json_folder="jsons"):
    """Keep only one JSON snapshot per document title."""
    os.makedirs(json_folder, exist_ok=True)
    target = str(document_name).strip().lower()
    for fname in os.listdir(json_folder):
        if not (fname.startswith("doc_") and fname.endswith(".json")):
            continue
        path = os.path.join(json_folder, fname)
        try:
            with open(path, "r", encoding="utf-8") as f:
                arr = json.load(f)
            if not arr:
                continue
            title = str(arr[0].get("title", "")).strip().lower()
            if title == target:
                os.remove(path)
        except Exception:
            continue


def read_text_file(path):
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            with open(path, "r", encoding=encoding) as f:
                return normalize_block(f.read())
        except UnicodeDecodeError:
            continue
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return normalize_block(f.read())


def read_csv_file(path):
    rows = []
    with open(path, "r", encoding="utf-8-sig", errors="ignore", newline="") as f:
        reader = csv.reader(f)
        for row_idx, row in enumerate(reader, start=1):
            cells = []
            for cell in row:
                value = clean_line(cell)
                if value:
                    cells.append(value)
            if cells:
                rows.append(f"Row {row_idx}: " + " | ".join(cells))
    return normalize_block("\n".join(rows))


def read_xlsx_file(path):
    try:
        from openpyxl import load_workbook
    except Exception as exc:
        raise ValueError("XLSX support requires 'openpyxl'. Install it with: pip install openpyxl") from exc

    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        lines = []
        for sheet in workbook.worksheets:
            lines.append(f"Sheet: {clean_line(sheet.title)}")
            for row_idx, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                cells = []
                for cell in row:
                    if cell is None:
                        continue
                    value = clean_line(cell)
                    if value:
                        cells.append(value)
                if cells:
                    lines.append(f"Row {row_idx}: " + " | ".join(cells))
        return normalize_block("\n".join(lines))
    finally:
        workbook.close()


def extract_shape_text(shape):
    lines = []
    text = clean_line(getattr(shape, "text", ""))
    if text:
        lines.append(text)

    try:
        table = getattr(shape, "table", None)
    except Exception:
        table = None
    if table is not None:
        for row in table.rows:
            cells = []
            for cell in row.cells:
                cell_text = clean_line(getattr(cell, "text", ""))
                if cell_text:
                    cells.append(cell_text)
            if cells:
                lines.append(" | ".join(cells))
    return lines


def read_pptx_file(path):
    try:
        from pptx import Presentation
    except Exception as exc:
        raise ValueError("PPTX support requires 'python-pptx'. Install it with: pip install python-pptx") from exc

    presentation = Presentation(path)
    lines = []
    for slide_idx, slide in enumerate(presentation.slides, start=1):
        texts = []
        for shape in slide.shapes:
            texts.extend(extract_shape_text(shape))
        if texts:
            lines.append(f"Slide {slide_idx}: " + " ".join(texts))
    return normalize_block("\n".join(lines))


def read_docx_file(path):
    try:
        import docx
    except Exception as exc:
        raise ValueError("DOCX support requires 'python-docx'. Install it with: pip install python-docx") from exc

    doc = docx.Document(path)
    lines = []

    for paragraph in doc.paragraphs:
        text = clean_line(paragraph.text)
        if text:
            lines.append(text)

    for table_idx, table in enumerate(doc.tables, start=1):
        lines.append(f"Table {table_idx}:")
        for row_idx, row in enumerate(table.rows, start=1):
            cells = []
            for cell in row.cells:
                value = clean_line(cell.text)
                if value:
                    cells.append(value)
            if cells:
                lines.append(f"Row {row_idx}: " + " | ".join(cells))

    return normalize_block("\n".join(lines))


def extract_pdf_page_text(page):
    parts = []
    if detect_two_column_page(page):
        extracted = extract_two_column_text(page)
    else:
        extracted = normalize_block(page.extract_text() or "")
    if extracted:
        parts.append(extracted)

    try:
        tables = page.extract_tables() or []
    except Exception:
        tables = []

    for table_idx, table in enumerate(tables, start=1):
        table_lines = []
        for row_idx, row in enumerate(table or [], start=1):
            cells = []
            for cell in row or []:
                value = clean_line(cell)
                if value:
                    cells.append(value)
            if cells:
                table_lines.append(f"Row {row_idx}: " + " | ".join(cells))
        if table_lines:
            parts.append(f"Table {table_idx}:\n" + "\n".join(table_lines))

    return normalize_block("\n\n".join(parts))


def quick_extract_pdf_text(page):
    try:
        return normalize_block(page.extract_text() or "")
    except Exception:
        return ""


def iter_contiguous_ranges(indices):
    if not indices:
        return []
    ranges = []
    start = prev = indices[0]
    for value in indices[1:]:
        if value == prev + 1:
            prev = value
            continue
        ranges.append((start, prev))
        start = prev = value
    ranges.append((start, prev))
    return ranges


def ingest_document(path, json_folder="jsons"):
    if not os.path.exists(path):
        raise FileNotFoundError(f"File not found: {os.path.abspath(path)}")

    ext = os.path.splitext(path)[1].lower()
    all_chunks = []
    document_name = os.path.basename(path)

    if ext == ".pdf":
        import pdfplumber
        try:
            from pdf2image import convert_from_path
        except Exception:
            convert_from_path = None

        ocr_unavailable = False
        ocr_error = ""
        poppler_path = resolve_poppler_path()
        ocr_dpi = PDF_OCR_DPI_FAST if PDF_OCR_FAST else PDF_OCR_DPI
        ocr_batch_size = PDF_OCR_BATCH_SIZE_FAST if PDF_OCR_FAST else PDF_OCR_BATCH_SIZE
        ocr_render_threads = (
            PDF_OCR_RENDER_THREADS_FAST if PDF_OCR_FAST else PDF_OCR_RENDER_THREADS
        )

        def render_pdf_pages(first_page, last_page):
            kwargs = {
                "first_page": first_page,
                "last_page": last_page,
                "dpi": ocr_dpi,
            }
            if poppler_path:
                kwargs["poppler_path"] = poppler_path
            if ocr_render_threads and ocr_render_threads > 1:
                kwargs["thread_count"] = ocr_render_threads
            try:
                return convert_from_path(path, **kwargs)
            except TypeError:
                # Older pdf2image versions may not support thread_count.
                kwargs.pop("thread_count", None)
                return convert_from_path(path, **kwargs)

        with pdfplumber.open(path) as pdf:
            page_count = len(pdf.pages)
            page_texts = [""] * page_count
            ocr_pages = []

            for i, page in enumerate(pdf.pages):
                if PDF_OCR_FAST or PDF_TEXT_FAST:
                    quick_text = quick_extract_pdf_text(page)
                    needs_ocr = (
                        PDF_OCR_ALWAYS
                        or count_words(quick_text) < SCANNED_PDF_OCR_MIN_WORDS
                        or is_low_quality_text(quick_text)
                    )
                    if needs_ocr:
                        page_texts[i] = quick_text
                        ocr_pages.append(i)
                        continue

                    if PDF_TEXT_FAST:
                        page_texts[i] = quick_text
                    else:
                        page_texts[i] = extract_pdf_page_text(page)
                else:
                    page_texts[i] = extract_pdf_page_text(page)
                    needs_ocr = (
                        PDF_OCR_ALWAYS
                        or count_words(page_texts[i]) < SCANNED_PDF_OCR_MIN_WORDS
                        or is_low_quality_text(page_texts[i])
                    )
                    if needs_ocr:
                        ocr_pages.append(i)

                if PDF_OCR_DEBUG:
                    print(
                        f"[ocr] page={i+1} needs_ocr={needs_ocr} "
                        f"extract_words={count_words(page_texts[i])} ocr_used=no",
                        flush=True,
                    )

            if ocr_pages:
                if convert_from_path is None:
                    ocr_unavailable = True
                    if not ocr_error:
                        ocr_error = "Poppler not found or failed to render PDF pages."
                else:
                    for start, end in iter_contiguous_ranges(ocr_pages):
                        batch_start = start
                        while batch_start <= end:
                            batch_end = min(batch_start + ocr_batch_size - 1, end)
                            images = []
                            try:
                                images = render_pdf_pages(batch_start + 1, batch_end + 1)
                            except Exception:
                                # Poppler is commonly missing in server environments.
                                ocr_unavailable = True
                                if not ocr_error:
                                    ocr_error = "Poppler not found or failed to render PDF pages."
                                images = []

                            if images:
                                for offset, image in enumerate(images):
                                    page_index = batch_start + offset
                                    try:
                                        ocr_text = ocr_image(image)
                                    except Exception:
                                        # Tesseract or OCR runtime may be unavailable.
                                        ocr_unavailable = True
                                        if not ocr_error:
                                            ocr_error = "Tesseract OCR failed to run or was not found."
                                        ocr_text = ""

                                    base_text = page_texts[page_index]
                                    if count_words(ocr_text) > count_words(base_text):
                                        merged = ocr_text
                                    elif ocr_text:
                                        merged = normalize_block(f"{base_text}\n{ocr_text}") if base_text else ocr_text
                                    else:
                                        merged = base_text
                                    page_texts[page_index] = merged

                                    if PDF_OCR_DEBUG:
                                        print(
                                            f"[ocr] page={page_index+1} needs_ocr=True "
                                            f"extract_words={count_words(page_texts[page_index])} "
                                            f"ocr_used={'yes' if ocr_text else 'no'}",
                                            flush=True,
                                        )
                            batch_start = batch_end + 1

            for i, page_text in enumerate(page_texts):
                if not page_text:
                    continue
                meta = {"document": document_name, "page": i + 1}
                all_chunks.extend(chunk_text(page_text, meta))

    elif ext == ".doc":
        raise ValueError("Legacy .doc files are not supported. Save as .docx and upload again.")

    elif ext == ".docx":
        text = read_docx_file(path)
        all_chunks = chunk_text(text, {"document": document_name, "page": 1})

    elif ext in [".txt", ".md"]:
        text = read_text_file(path)
        all_chunks = chunk_text(text, {"document": document_name, "page": 1})

    elif ext == ".csv":
        text = read_csv_file(path)
        all_chunks = chunk_text(text, {"document": document_name, "page": 1})

    elif ext == ".xlsx":
        text = read_xlsx_file(path)
        all_chunks = chunk_text(text, {"document": document_name, "page": 1})

    elif ext == ".pptx":
        text = read_pptx_file(path)
        all_chunks = chunk_text(text, {"document": document_name, "page": 1})

    elif ext in IMAGE_EXTENSIONS:
        from PIL import Image

        with Image.open(path) as image:
            if ext == ".gif":
                try:
                    image.seek(0)
                except Exception:
                    pass
            text = ocr_image(image)

        all_chunks = chunk_text(text, {"document": document_name, "page": 1})

    else:
        raise ValueError("Unsupported document format")

    if not all_chunks:
        if ext == ".pdf" and "ocr_unavailable" in locals() and ocr_unavailable:
            detail = f" ({ocr_error})" if ocr_error else ""
            raise ValueError(
                "No readable text found in PDF. This file appears scanned/image-based. "
                "Install Poppler and Tesseract for OCR, or upload a text-based PDF."
                + detail
            )
        raise ValueError("No readable content found in document.")

    for idx, chunk in enumerate(all_chunks):
        chunk["chunk_id"] = idx

    remove_old_doc_jsons(document_name, json_folder=json_folder)
    os.makedirs(json_folder, exist_ok=True)
    out_file = os.path.join(json_folder, f"doc_{uuid.uuid4().hex}.json")
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(all_chunks, f, indent=2, ensure_ascii=False)

    print(f"Document ingested: {path}")
    print(f"Total chunks: {len(all_chunks)}")
    print(f"Saved to: {out_file}")


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage:")
        print("python ingest_doc.py uploads/yourfile.pdf")
        sys.exit()

    ingest_document(sys.argv[1])
