from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import pymupdf

# Keep all production PyMuPDF calls on one dedicated thread per process.
_pdf_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pdf")


class PdfError(ValueError):
    pass


@dataclass(frozen=True)
class Chunk:
    page_number: int
    chunk_index: int
    char_start: int
    char_end: int
    text: str


@dataclass(frozen=True)
class Extraction:
    page_count: int
    pages_without_text: list[int]
    chunks: list[Chunk]


def chunk_text(text: str, page_number: int, size: int, overlap: int) -> Iterator[Chunk]:
    if not 0 <= overlap < size:
        raise ValueError("Expected 0 <= overlap < size")

    if not text.strip():
        return

    for index, start in enumerate(range(0, len(text), size - overlap)):
        end = min(start + size, len(text))
        yield Chunk(page_number, index, start, end, text[start:end])
        if end == len(text):
            break


def extract_pdf(path: Path, size: int, overlap: int, *, layout: bool = False, max_pages: int | None = None) -> Extraction:
    return _pdf_worker.submit(_extract_pdf, path, size, overlap, layout, max_pages).result()


def _page_text(page, layout):
    if layout:
        # MuPDF may group lines on opposite sides of a gutter into one block.
        # Classify the individual lines so that grouping cannot interleave columns.
        lines = []
        for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)["blocks"]:
            for line in block.get("lines", []):
                text = "".join(span["text"] for span in line["spans"]).strip()
                if text:
                    lines.append((*line["bbox"], text))
        middle = page.rect.width / 2
        left = [line for line in lines if line[2] <= middle - 5]
        right = [line for line in lines if line[0] >= middle + 5]
        if len(left) >= 2 and len(right) >= 2 and max(min(b[1] for b in left), min(b[1] for b in right)) < min(
            max(b[3] for b in left), max(b[3] for b in right),
        ):
            # Full-width headings divide the columns into separate reading bands.
            wide = sorted((b for b in lines if b not in left and b not in right), key=lambda b: b[1])
            paragraphs = []
            for boundary in [*wide, None]:
                cutoff = boundary[1] if boundary else float("inf")
                for column in (left, right):
                    band = sorted((line for line in column if line[1] < cutoff), key=lambda line: line[1])
                    previous = None
                    for line in band:
                        if previous is None or line[1] - previous[3] > (previous[3] - previous[1]) * 0.8:
                            paragraphs.append(line[4])
                        else:
                            paragraphs[-1] += "\n" + line[4]
                        previous = line
                    column[:] = [b for b in column if b[1] >= cutoff]
                if boundary:
                    paragraphs.append(boundary[4])
            return "\n\n".join(paragraphs)
    return page.get_text("text", sort=True).strip()


def _extract_pdf(path: Path, size: int, overlap: int, layout: bool = False, max_pages: int | None = None) -> Extraction:
    try:
        # A failed MuPDF open can retain a native file handle until its traceback
        # is released. Use a bounded byte buffer so Windows can clean up the stage.
        with pymupdf.open(stream=path.read_bytes(), filetype="pdf") as pdf:
            if pdf.needs_pass or (pdf.metadata or {}).get("encryption"):
                raise PdfError("Encrypted PDFs are unsupported.")
            if pdf.is_repaired:
                raise PdfError("The PDF is malformed or incomplete.")
            if pdf.page_count == 0:
                raise PdfError("The PDF contains no pages.")
            if max_pages is not None and pdf.page_count > max_pages:
                raise PdfError(f"This workspace supports PDFs of up to {max_pages} pages.")

            empty_pages = []
            chunks = []
            characters = 0
            for page_number, page in enumerate(pdf, start=1):
                text = _page_text(page, layout)
                characters += len(text)
                if max_pages is not None and characters > 200_000:
                    raise PdfError("This workspace supports up to 200,000 extracted characters per PDF.")
                if text:
                    chunks.extend(chunk_text(text, page_number, size, overlap))
                else:
                    empty_pages.append(page_number)

            return Extraction(pdf.page_count, empty_pages, chunks)
    except (RuntimeError, pymupdf.FileDataError) as exc:
        raise PdfError("The PDF is malformed or could not be read.") from exc
