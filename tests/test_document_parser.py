import unittest

import docx

from backend.parsers.document_parser import DocumentParser


class DocumentParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = DocumentParser()

    def test_parses_utf16_text_files(self) -> None:
        content = "Quarterly launch plan\nPricing starts at $49."

        parsed = self.parser.parse(content.encode("utf-16"), "launch-plan.txt")

        self.assertEqual(parsed.text, content)
        self.assertEqual(parsed.word_count, 7)

    def test_parses_docx_text_stored_in_tables(self) -> None:
        document = docx.Document()
        table = document.add_table(rows=2, cols=1)
        table.cell(0, 0).text = "Feature"
        table.cell(1, 0).text = "Offline sync"

        buffer = self._save_docx(document)

        parsed = self.parser.parse(buffer, "spec.docx")

        self.assertIn("Feature", parsed.text)
        self.assertIn("Offline sync", parsed.text)

    def test_parses_docx_header_text(self) -> None:
        document = docx.Document()
        document.sections[0].header.paragraphs[0].text = "Confidential roadmap"

        buffer = self._save_docx(document)

        parsed = self.parser.parse(buffer, "roadmap.docx")

        self.assertIn("Confidential roadmap", parsed.text)

    def _save_docx(self, document: docx.Document) -> bytes:
        from io import BytesIO

        buffer = BytesIO()
        document.save(buffer)
        return buffer.getvalue()


if __name__ == "__main__":
    unittest.main()
