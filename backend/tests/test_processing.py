import pymupdf
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.documents.processing import Chunk, chunk_text, extract_pdf


def test_character_boundaries_and_overlap():
    assert list(chunk_text("abcdefghi", 7, 4, 2)) == [
        Chunk(7, 0, 0, 4, "abcd"),
        Chunk(7, 1, 2, 6, "cdef"),
        Chunk(7, 2, 4, 8, "efgh"),
        Chunk(7, 3, 6, 9, "ghi"),
    ]
    assert list(chunk_text("abcd", 1, 4, 2)) == [Chunk(1, 0, 0, 4, "abcd")]
    assert list(chunk_text("a💡é", 1, 2, 0)) == [
        Chunk(1, 0, 0, 2, "a💡"),
        Chunk(1, 1, 2, 3, "é"),
    ]
    assert list(chunk_text(" \n", 1, 4, 0)) == []


def test_two_column_application_reading_order_preserves_coordinates(tmp_path):
    path = tmp_path / "columns.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        for x, y, text in [(55, 100, "LEFT ONE"), (360, 100, "RIGHT ONE"),
                           (55, 155, "LEFT TWO"), (360, 155, "RIGHT TWO")]:
            page.insert_text((x, y), text)
        pdf.save(path)
    extraction = extract_pdf(path, 24, 4, layout=True)
    expected = "LEFT ONE\n\nLEFT TWO\n\nRIGHT ONE\n\nRIGHT TWO"
    assert all(chunk.page_number == 1 and chunk.text == expected[chunk.char_start:chunk.char_end]
               for chunk in extraction.chunks)
    assert extraction.chunks[-1].char_end == len(expected)
    original = extract_pdf(path, 200, 0).chunks[0].text
    assert original.index("RIGHT ONE") < original.index("LEFT TWO")


def test_settings_reject_non_advancing_chunks():
    with pytest.raises(ValidationError, match="smaller"):
        Settings(_env_file=None, chunk_size=5, chunk_overlap=5)


def test_long_pdf_preserves_original_page_numbers(tmp_path):
    path = tmp_path / "long.pdf"
    with pymupdf.open() as pdf:
        for page_number in range(1, 206):
            page = pdf.new_page()
            if page_number in {1, 203, 205}:
                page.insert_text((72, 72), f"Page {page_number}")
        pdf.save(path)

    result = extract_pdf(path, size=100, overlap=10)

    assert result.page_count == 205
    assert result.pages_without_text == [*range(2, 203), 204]
    assert [(chunk.page_number, chunk.text) for chunk in result.chunks] == [
        (1, "Page 1"), (203, "Page 203"), (205, "Page 205")
    ]
