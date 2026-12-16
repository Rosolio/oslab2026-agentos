import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agentos import pdf


class PDFTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "lab.pdf"
        self.path.write_bytes(b"%PDF-1.4")

    def test_windows_default_without_path(self):
        exe = self.root / "Tesseract-OCR" / "tesseract.exe"
        exe.parent.mkdir()
        exe.touch()
        with patch.object(pdf.shutil, "which", return_value=None), \
                patch.dict(os.environ, ProgramFiles=str(self.root)), patch.object(os, "name", "nt"):
            self.assertEqual(pdf._find_tesseract(), str(exe))

    def test_explicit_path_takes_precedence(self):
        with patch.object(pdf.shutil, "which", return_value="/custom/tesseract"):
            self.assertEqual(pdf._find_tesseract(), "/custom/tesseract")

    def test_text_layer_skips_ocr(self):
        text = "嵌入式交叉编译，开发方式与在线仿真，课程实验说明。"
        with patch.object(pdf, "_pymupdf_extract", return_value=text), \
                patch.object(pdf, "_ocr_extract") as ocr:
            self.assertEqual(pdf.extract_text(str(self.path)), text)
            ocr.assert_not_called()

    def test_unreadable_text_still_uses_ocr(self):
        text = "OCR result with readable text."
        with patch.object(pdf, "_pymupdf_extract", return_value="\ufffd" * 40), \
                patch.object(pdf, "_pypdf_extract", return_value=""), \
                patch.object(pdf, "_pdftotext_extract", return_value=""), \
                patch.object(pdf, "_ocr_extract", return_value=text) as ocr:
            self.assertEqual(pdf.extract_text(str(self.path)), text)
            ocr.assert_called_once_with(str(self.path))
