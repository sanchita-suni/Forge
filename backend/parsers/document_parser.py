from __future__ import annotations

import base64
import io
from pathlib import Path
from typing import Iterable

from openai import OpenAI
from pydantic import BaseModel

from backend.config import settings


PDF_OCR_MAX_PAGES = 6
PDF_OCR_MAX_TOKENS = 1600


class ParsedDocument(BaseModel):
    text: str
    filename: str
    page_count: int
    word_count: int


class DocumentParser:
    SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}

    def parse(self, file_bytes: bytes, filename: str) -> ParsedDocument:
        ext = Path(filename).suffix.lower()
        if ext not in self.SUPPORTED_EXTENSIONS:
            raise ValueError(
                f"Unsupported file type '{ext}'. "
                f"Please upload one of: {', '.join(sorted(self.SUPPORTED_EXTENSIONS))}"
            )

        if not file_bytes:
            raise ValueError("Uploaded file is empty. Please upload a file with content.")

        try:
            if ext == ".pdf":
                text, page_count = self._parse_pdf(file_bytes)
            elif ext == ".docx":
                text, page_count = self._parse_docx(file_bytes)
            else:
                text, page_count = self._parse_text(file_bytes)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(
                f"Failed to parse '{filename}': {exc}. "
                f"The file may be corrupted or password-protected."
            ) from exc

        if not text.strip():
            raise ValueError(
                f"No text content found in '{filename}'. "
                f"The file may be image-only (scanned PDF) or empty."
            )

        word_count = len(text.split())
        return ParsedDocument(
            text=text,
            filename=filename,
            page_count=page_count,
            word_count=word_count,
        )

    def _parse_pdf(self, file_bytes: bytes) -> tuple[str, int]:
        import pymupdf

        doc = pymupdf.open(stream=file_bytes, filetype="pdf")
        pages = []
        for page in doc:
            pages.append(page.get_text("text", sort=True))
        if not any(page.strip() for page in pages):
            ocr_text = self._ocr_pdf(doc)
            if ocr_text.strip():
                doc.close()
                return ocr_text, len(pages)
        doc.close()
        return "\n\n".join(pages), len(pages)

    def _parse_docx(self, file_bytes: bytes) -> tuple[str, int]:
        import docx

        doc = docx.Document(io.BytesIO(file_bytes))
        chunks: list[str] = []
        chunks.extend(self._collect_paragraph_text(doc.paragraphs))

        for table in doc.tables:
            chunks.extend(self._collect_table_text(table))

        for section in doc.sections:
            chunks.extend(self._collect_paragraph_text(section.header.paragraphs))
            chunks.extend(self._collect_paragraph_text(section.footer.paragraphs))

            for table in section.header.tables:
                chunks.extend(self._collect_table_text(table))

            for table in section.footer.tables:
                chunks.extend(self._collect_table_text(table))

        return "\n\n".join(chunks), 1

    def _parse_text(self, file_bytes: bytes) -> tuple[str, int]:
        text = self._decode_text_bytes(file_bytes)
        return text, 1

    def _collect_paragraph_text(self, paragraphs: Iterable) -> list[str]:
        return [paragraph.text.strip() for paragraph in paragraphs if paragraph.text.strip()]

    def _collect_table_text(self, table) -> list[str]:
        chunks: list[str] = []
        for row in table.rows:
            for cell in row.cells:
                chunks.extend(self._collect_paragraph_text(cell.paragraphs))
                for nested_table in cell.tables:
                    chunks.extend(self._collect_table_text(nested_table))
        return chunks

    def _decode_text_bytes(self, file_bytes: bytes) -> str:
        encodings = (
            "utf-8",
            "utf-8-sig",
            "utf-16",
            "utf-16-le",
            "utf-16-be",
            "cp1252",
        )
        for encoding in encodings:
            try:
                return file_bytes.decode(encoding)
            except UnicodeDecodeError:
                continue

        raise ValueError(
            "Unable to decode the uploaded text file. "
            "Please save it as UTF-8, UTF-16, or Windows-1252 and try again."
        )

    def _ocr_pdf(self, doc) -> str:
        if not settings.GEMINI_API_KEY:
            return ""

        client = OpenAI(
            api_key=settings.GEMINI_API_KEY,
            base_url=settings.GEMINI_API_BASE,
        )

        page_text: list[str] = []
        for page_index, page in enumerate(doc):
            if page_index >= PDF_OCR_MAX_PAGES:
                break

            pixmap = page.get_pixmap(dpi=150, alpha=False)
            image_base64 = base64.b64encode(pixmap.tobytes("png")).decode("ascii")
            try:
                response = client.chat.completions.create(
                    model=settings.GEMINI_MODEL,
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": (
                                        "Extract all readable text from this PDF page. "
                                        "Return only the page text, preserving headings, paragraphs, "
                                        "bullets, and table content as best you can. "
                                        "If the page has no readable text, return an empty string."
                                    ),
                                },
                                {
                                    "type": "image_url",
                                    "image_url": {
                                        "url": f"data:image/png;base64,{image_base64}",
                                    },
                                },
                            ],
                        }
                    ],
                    max_tokens=PDF_OCR_MAX_TOKENS,
                )
            except Exception:
                return ""

            content = response.choices[0].message.content or ""
            if isinstance(content, str) and content.strip():
                page_text.append(content.strip())

        return "\n\n".join(page_text)
