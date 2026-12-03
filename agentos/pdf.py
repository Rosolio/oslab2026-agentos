"""PDF 文本提取。

优先级：内置轻量解析 -> pypdf -> pdftotext 命令。
内置解析只处理未加密、可解压文本流，足以应对课程演示用例。
"""

import os
import re
import shutil
import subprocess
import zlib


class ExtractError(Exception):
    pass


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


def extract_text(path: str) -> str:
    if not os.path.isfile(path):
        raise ExtractError(f"文件不存在: {path}")
    ext = os.path.splitext(path)[1].lower()
    if ext in {".txt", ".md"}:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()

    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as exc:
        raise ExtractError(f"无法读取文件: {exc}") from exc

    if not raw.startswith(b"%PDF"):
        raise ExtractError("不是有效的 PDF 文件（缺少 %PDF 文件头）")

    candidates = (
        lambda: _simple_extract(raw),
        lambda: _pypdf_extract(path),
        lambda: _pdftotext_extract(path),
    )
    for extract in candidates:
        try:
            text = extract()
        except Exception:
            text = ""
        if text and len(text.strip()) >= 20:
            return text.strip()

    raise ExtractError("PDF 中没有可提取的文本（可能是扫描件或文件已损坏）")
