"""PDF 文本提取。

优先级：PyMuPDF 文字层 -> pypdf -> pdftotext 命令 -> 内置轻量解析 -> 可选本地 OCR。
候选文本会过滤常见乱码和控制字符。内置解析只处理未加密、可解压文本流。
"""

import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
import zlib


class ExtractError(Exception):
    pass


def hash_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _has_unreadable_characters(text: str) -> bool:
    for char in text:
        category = unicodedata.category(char)
        if char == "\ufffd" or category in {"Co", "Cn", "Cs"}:
            return True
        if category == "Cc" and char not in "\n\r\t\f":
            return True
    return False


def _is_usable_text(text: str) -> bool:
    return len(text.strip()) >= 20 and not _has_unreadable_characters(text)


def _unescape(raw: bytes) -> str:
    out = bytearray()
    i = 0
    escapes = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12}
    while i < len(raw):
        c = raw[i]
        if c == 0x5C and i + 1 < len(raw):  # backslash
            n = raw[i + 1]
            if n in escapes:
                out.append(escapes[n])
                i += 2
            elif n in b"()\\":
                out.append(n)
                i += 2
            elif 0x30 <= n <= 0x37:  # octal
                j = 1
                while j < 3 and i + 1 + j < len(raw) and 0x30 <= raw[i + 1 + j] <= 0x37:
                    j += 1
                out.append(int(raw[i + 1 : i + 1 + j], 8) & 0xFF)
                i += 1 + j
            else:
                out.append(n)
                i += 2
        else:
            out.append(c)
            i += 1
    return out.decode("latin-1", errors="replace")


def _simple_extract(raw: bytes) -> str:
    parts = []
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", raw, re.S):
        data = match.group(1).rstrip(b"\r\n")
        try:
            data = zlib.decompress(data)
        except zlib.error:
            pass
        if b"BT" not in data:
            continue
        for block in re.findall(rb"BT(.*?)ET", data, re.S):
            for tm in re.finditer(rb"\((?:[^()\\]|\\.)*\)\s*Tj", block):
                inner = tm.group(0)
                parts.append(_unescape(inner[inner.index(b"(") + 1 : inner.rindex(b")")]))
            for tm in re.finditer(rb"\[(.*?)\]\s*TJ", block, re.S):
                for sm in re.finditer(rb"\((?:[^()\\]|\\.)*\)", tm.group(1)):
                    parts.append(_unescape(sm.group(0)[1:-1]))
    return " ".join(p for p in parts if p.strip())


def _pymupdf_extract(path: str) -> str:
    """直接读取文字层，无需渲染或运行 OCR。"""
    try:
        import pymupdf
    except ImportError:
        return ""
    with pymupdf.open(path) as document:
        return "\n".join(page.get_text() for page in document)


def _pypdf_extract(path: str) -> str:
    try:
        from pypdf import PdfReader  # type: ignore
    except ImportError:
        return ""
    reader = PdfReader(path)
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _pdftotext_extract(path: str) -> str:
    if not shutil.which("pdftotext"):
        return ""
    try:
        proc = subprocess.run(
            ["pdftotext", "-layout", path, "-"],
            capture_output=True,
            timeout=30,
            text=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def _find_tesseract():
    """优先使用 PATH，Windows 额外检查安装器常用目录。"""
    executable = shutil.which("tesseract")
    if executable or os.name != "nt":
        return executable
    for key in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "LOCALAPPDATA"):
        root = os.environ.get(key)
        if root:
            if key == "LOCALAPPDATA":
                root = os.path.join(root, "Programs")
            candidate = os.path.join(root, "Tesseract-OCR", "tesseract.exe")
            if os.path.isfile(candidate):
                return candidate
    return None


def _ocr_extract(path: str) -> str:
    """可选本地 OCR 后备，需要 PyMuPDF、Tesseract 和 chi_sim 语言数据。"""
    tesseract = _find_tesseract()
    if not tesseract:
        raise RuntimeError(
            "在 PATH 和常用安装目录中未找到 Tesseract。若已安装到其他位置，请将其目录加入 PATH 并重启 AgentOS。"
        )
    try:
        import pymupdf
    except ImportError as exc:
        raise RuntimeError(
            "当前运行 AgentOS 的 Python 环境未安装 PyMuPDF。"
            "请使用该环境执行：python -m pip install pymupdf"
        ) from exc

    pages_text = []
    try:
        with pymupdf.open(path) as document, tempfile.TemporaryDirectory(
            prefix="agentos_ocr_"
        ) as temp_dir:
            for index, page in enumerate(document):
                image_path = os.path.join(temp_dir, f"page-{index + 1:04d}.png")
                page.get_pixmap(
                    matrix=pymupdf.Matrix(2, 2), alpha=False
                ).save(image_path)
                result = subprocess.run(
                    [tesseract, image_path, "stdout", "-l", "chi_sim+eng", "--psm", "3"],
                    capture_output=True,
                    timeout=90,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
                if result.returncode != 0:
                    detail = result.stderr.strip().splitlines()[-2:]
                    raise RuntimeError(
                        "Tesseract OCR 执行失败，常见原因是缺少 chi_sim 或 eng 语言数据。"
                        + (" 输出：" + " ".join(detail) if detail else "")
                    )
                if result.returncode == 0 and result.stdout.strip():
                    pages_text.append(f"[第 {index + 1} 页]\n{result.stdout.strip()}")
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Tesseract OCR 单页处理超过 90 秒，已停止。") from exc
    except Exception as exc:
        if isinstance(exc, RuntimeError):
            raise
        raise RuntimeError(f"本地 OCR 无法处理此 PDF：{exc}") from exc
    text = "\n\n".join(pages_text)
    if not text.strip():
        raise RuntimeError(
            "Tesseract 已运行，但没有识别到文字。请检查页面清晰度和中文语言数据。"
        )
    return text


def extract_text(path: str) -> str:
    if not os.path.isfile(path):
        raise ExtractError(f"文件不存在: {path}")
    ext = os.path.splitext(path)[1].lower()
    if ext in {".txt", ".md"}:
        with open(path, "r", encoding="utf-8", errors="replace") as file:
            text = file.read()
        if _has_unreadable_characters(text):
            raise ExtractError("文本文件包含无法解码或不可读字符")
        return text

    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as exc:
        raise ExtractError(f"无法读取文件: {exc}") from exc

    if not raw.startswith(b"%PDF"):
        raise ExtractError("不是有效的 PDF 文件（缺少 %PDF 文件头）")

    candidates = (
        lambda: _pymupdf_extract(path),
        lambda: _pypdf_extract(path),
        lambda: _pdftotext_extract(path),
        lambda: _simple_extract(raw),
    )
    found_unreadable_text = False
    for extract in candidates:
        try:
            text = extract()
        except Exception:
            text = ""
        if _is_usable_text(text):
            return text.strip()
        if text.strip():
            found_unreadable_text = True

    # OCR is an optional local fallback for scans and broken font mappings.
    ocr_error = ""
    try:
        ocr_text = _ocr_extract(path)
    except Exception as exc:
        ocr_text = ""
        ocr_error = str(exc)
    if _is_usable_text(ocr_text):
        return ocr_text.strip()

    if found_unreadable_text:
        raise ExtractError(
            "PDF 的文字层包含乱码或不可读字符，且没有可用 OCR 结果。"
            "可安装 PyMuPDF、Tesseract 和 chi_sim 中文语言数据，或先用 OCR 软件生成可搜索 PDF。"
            + (f" OCR 诊断：{ocr_error}" if ocr_error else "")
        )
    raise ExtractError(
        "PDF 中没有可提取的文本（可能是扫描件或文件已损坏）。"
        "可安装 PyMuPDF、Tesseract 和 chi_sim 中文语言数据启用本地 OCR。"
        + (f" OCR 诊断：{ocr_error}" if ocr_error else "")
    )
