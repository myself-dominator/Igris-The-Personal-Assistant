"""Tests for the pdf_extract tool and PDF upload extraction."""

from __future__ import annotations

import builtins
import sys

import pytest

from igris.tools.pdf_tool import PDFExtractTool, _parse_pages


def _escape_pdf_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_test_pdf(pages: list[str]) -> bytes:
    """Create minimal valid PDF 1.4 bytes containing Helvetica text per page."""
    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add_obj(b"")  # placeholder
    pages_id = add_obj(b"")  # placeholder
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    page_ids: list[int] = []
    for text in pages:
        stream_data = f"BT /F1 12 Tf 72 720 Td ({_escape_pdf_text(text)}) Tj ET".encode(
            "latin-1"
        )
        content_id = add_obj(
            f"<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
            + stream_data
            + b"\nendstream"
        )
        page_id = add_obj(
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
            f"/Contents {content_id} 0 R >>".encode("ascii")
        )
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode(
        "ascii"
    )
    objects[pages_id - 1] = (
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    )

    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root {catalog_id} 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


class TestPDFExtractTool:
    def test_spec(self):
        tool = PDFExtractTool()
        assert tool.spec.name == "pdf_extract"
        assert tool.spec.category == "media"
        assert "file_path" in tool.spec.parameters["properties"]
        assert "file_path" in tool.spec.parameters["required"]
        assert tool.spec.required_capabilities == ["file:read"]

    def test_tool_id(self):
        tool = PDFExtractTool()
        assert tool.tool_id == "pdf_extract"

    def test_no_file_path(self):
        tool = PDFExtractTool()
        result = tool.execute(file_path="")
        assert result.success is False
        assert "No file_path" in result.content

    def test_no_file_path_param(self):
        tool = PDFExtractTool()
        result = tool.execute()
        assert result.success is False
        assert "No file_path" in result.content

    def test_file_not_found(self):
        tool = PDFExtractTool()
        result = tool.execute(file_path="/nonexistent/doc.pdf")
        assert result.success is False
        assert "File not found" in result.content

    def test_not_a_pdf(self, tmp_path):
        f = tmp_path / "document.txt"
        f.write_text("not a pdf", encoding="utf-8")
        tool = PDFExtractTool()
        result = tool.execute(file_path=str(f))
        assert result.success is False
        assert "Not a PDF" in result.content

    def test_pypdf_not_installed(self, tmp_path, monkeypatch):
        f = tmp_path / "doc.pdf"
        f.write_bytes(build_test_pdf(["Hello"]))

        monkeypatch.delitem(sys.modules, "pypdf", raising=False)
        original_import = builtins.__import__

        def _mock_import(name, *args, **kwargs):
            if name == "pypdf":
                raise ImportError("No module named 'pypdf'")
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _mock_import)

        tool = PDFExtractTool()
        result = tool.execute(file_path=str(f))
        assert result.success is False
        assert "pypdf package not installed" in result.content

    def test_successful_extraction(self, tmp_path):
        f = tmp_path / "doc.pdf"
        f.write_bytes(build_test_pdf(["Page one text.", "Page two text."]))

        tool = PDFExtractTool()
        result = tool.execute(file_path=str(f))
        assert result.success is True
        assert "Page one text." in result.content
        assert "Page two text." in result.content
        assert result.metadata["total_pages"] == 2
        assert result.metadata["pages_extracted"] == 2

    def test_extraction_with_page_range(self, tmp_path):
        f = tmp_path / "doc.pdf"
        f.write_bytes(build_test_pdf(["First page.", "Second page.", "Third page."]))

        tool = PDFExtractTool()
        result = tool.execute(file_path=str(f), pages="1,3")
        assert result.success is True
        assert "First page." in result.content
        assert "Third page." in result.content
        assert "Second page." not in result.content
        assert result.metadata["total_pages"] == 3
        assert result.metadata["pages_extracted"] == 2

    def test_max_chars_truncation(self, tmp_path):
        f = tmp_path / "doc.pdf"
        f.write_bytes(build_test_pdf(["A" * 1000]))

        tool = PDFExtractTool()
        result = tool.execute(file_path=str(f), max_chars=100)
        assert result.success is True
        assert "[Content truncated]" in result.content
        truncated_idx = result.content.index("\n\n[Content truncated]")
        assert truncated_idx == 100

    def test_pdf_extraction_error(self, tmp_path):
        f = tmp_path / "bad.pdf"
        f.write_bytes(b"%PDF-1.4 corrupt not a valid pdf")

        tool = PDFExtractTool()
        result = tool.execute(file_path=str(f))
        assert result.success is False
        assert "PDF extraction error" in result.content

    def test_upload_router_extracts_real_pdf(self):
        fastapi = pytest.importorskip("fastapi")
        from igris.server.upload_router import _extract_text_from_pdf

        pdf_bytes = build_test_pdf(["Upload alpha.", "Upload beta."])
        text = _extract_text_from_pdf(pdf_bytes)
        assert "Upload alpha." in text
        assert "Upload beta." in text
        assert fastapi is not None

    def test_upload_router_missing_pypdf_raises_500(self, monkeypatch):
        fastapi = pytest.importorskip("fastapi")
        from igris.server.upload_router import _extract_text_from_pdf

        monkeypatch.setitem(sys.modules, "pypdf", None)
        with pytest.raises(fastapi.HTTPException) as exc_info:
            _extract_text_from_pdf(build_test_pdf(["Nope"]))
        assert exc_info.value.status_code == 500
        assert "pypdf" in str(exc_info.value.detail)

    def test_to_openai_function(self):
        tool = PDFExtractTool()
        fn = tool.to_openai_function()
        assert fn["type"] == "function"
        assert fn["function"]["name"] == "pdf_extract"


class TestParsePages:
    def test_single_page(self):
        assert _parse_pages("3", 10) == [2]

    def test_range(self):
        assert _parse_pages("1-5", 10) == [0, 1, 2, 3, 4]

    def test_comma_separated(self):
        assert _parse_pages("1,3,5", 10) == [0, 2, 4]

    def test_mixed(self):
        result = _parse_pages("1-3,5", 10)
        assert result == [0, 1, 2, 4]

    def test_out_of_range_clamped(self):
        # Page 20 is out of range for a 5-page doc
        assert _parse_pages("20", 5) == []

    def test_range_clamped_to_total(self):
        # "1-100" on a 3-page doc should only return 3 pages
        assert _parse_pages("1-100", 3) == [0, 1, 2]

    def test_duplicates_removed(self):
        result = _parse_pages("1,1,2,2", 5)
        assert result == [0, 1]

    def test_empty_string(self):
        assert _parse_pages("", 5) == []
