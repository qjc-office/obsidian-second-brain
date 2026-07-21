#!/usr/bin/env python3
"""second-brain 변환 레이어 — 이기종 파일을 Markdown 텍스트로 변환한다.

원본 파일은 절대 수정하지 않는다(읽기 전용). 변환 실패는 예외가 아니라
ConvertResult(ok=False)로 반환해 배치 전체가 죽지 않게 한다.
도구 우선순위: 빠르고 결정론적인 로컬 CLI > markitdown 모듈 > 폴백.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

CONVERT_TIMEOUT = 180  # 파일 1개당 외부 변환기 최대 대기(초)
CSV_MAX_ROWS = 60      # 표로 인라인하는 최대 행 수 (초과분은 원본 첨부)
JSON_CAP_BYTES = 100_000

# 확장자 → 처리 종류
KIND_BY_EXT = {
    ".md": "markdown", ".markdown": "markdown",
    ".txt": "text", ".log": "text", ".org": "text", ".rst": "text",
    ".html": "html", ".htm": "html", ".xhtml": "html",
    ".docx": "docx", ".doc": "doc", ".rtf": "rtf", ".odt": "docx",
    ".pptx": "pptx", ".key": "binary",
    ".xlsx": "xlsx", ".xls": "xlsx", ".numbers": "binary",
    ".pdf": "pdf",
    ".hwp": "hwp", ".hwpx": "hwpx",
    ".csv": "csv", ".tsv": "csv",
    ".json": "json", ".jsonl": "json", ".yaml": "text", ".yml": "text", ".toml": "text", ".xml": "text",
    ".ipynb": "ipynb",
    ".epub": "epub",
    ".eml": "eml", ".emlx": "eml",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".gif": "image",
    ".webp": "image", ".svg": "image", ".heic": "image", ".bmp": "image", ".tiff": "image",
    ".mp3": "media", ".m4a": "media", ".wav": "media", ".aac": "media", ".flac": "media",
    ".mp4": "media", ".mov": "media", ".mkv": "media", ".avi": "media", ".webm": "media",
    ".zip": "archive", ".tar": "archive", ".gz": "archive", ".7z": "archive", ".rar": "archive",
}
CODE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".sh", ".zsh", ".rb", ".go", ".rs",
    ".java", ".c", ".cpp", ".h", ".swift", ".kt", ".sql", ".css", ".scss",
}


@dataclass
class ConvertResult:
    ok: bool
    text: str = ""
    method: str = ""
    warnings: list = field(default_factory=list)
    attach: bool = False   # 원본을 _attachments로 복사해야 하는가
    stub: bool = False     # 본문 없는 스텁 노트인가


def classify(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in KIND_BY_EXT:
        return KIND_BY_EXT[ext]
    if ext in CODE_EXTS:
        return "code"
    return "binary"


def probe_tools() -> dict:
    tools = {name: shutil.which(name) for name in
             ("markitdown", "pandoc", "pdftotext", "hwp5txt", "textutil")}
    tools["markitdown_py"] = _try_import_markitdown()
    return tools


_MD_INSTANCE = None


def _try_import_markitdown():
    global _MD_INSTANCE
    try:
        from markitdown import MarkItDown  # type: ignore
        _MD_INSTANCE = MarkItDown(enable_plugins=False)
        return True
    except Exception:
        return False


def _run(cmd: list, timeout: int = CONVERT_TIMEOUT):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, errors="replace")
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return -1, "", f"timeout {timeout}s"
    except Exception as e:  # noqa: BLE001
        return -1, "", str(e)


def read_text_smart(path: Path):
    """utf-8 → cp949 → euc-kr 순 디코딩. 한국 레거시 텍스트 대응."""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp949", "euc-kr"):
        try:
            return raw.decode(enc), enc, []
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8/replace", ["인코딩 판별 실패 — 대체문자 포함"]


def _markitdown_convert(path: Path, tools: dict):
    """markitdown 모듈 → CLI 순. 성공 시 (text, method), 실패 시 (None, 사유)."""
    if tools.get("markitdown_py") and _MD_INSTANCE is not None:
        try:
            r = _MD_INSTANCE.convert(str(path))
            text = (r.text_content or "").strip()
            if text:
                return text, "markitdown"
        except Exception as e:  # noqa: BLE001
            pass_reason = f"markitdown-py 실패: {e}"
        else:
            pass_reason = "markitdown-py 빈 결과"
    else:
        pass_reason = "markitdown-py 없음"
    if tools.get("markitdown"):
        rc, out, err = _run([tools["markitdown"], str(path)])
        if rc == 0 and out.strip():
            return out.strip(), "markitdown-cli"
        pass_reason = f"{pass_reason}; cli rc={rc}"
    return None, pass_reason


def _pandoc(path: Path, tools: dict, from_fmt: str | None = None):
    if not tools.get("pandoc"):
        return None
    cmd = [tools["pandoc"], str(path), "-t", "gfm", "--wrap=none"]
    if from_fmt:
        cmd += ["-f", from_fmt]
    rc, out, _ = _run(cmd)
    return out.strip() if rc == 0 and out.strip() else None


def _textutil(path: Path, tools: dict):
    if not tools.get("textutil"):
        return None
    rc, out, _ = _run([tools["textutil"], "-convert", "txt", "-stdout", str(path)])
    return out.strip() if rc == 0 and out.strip() else None


def _convert_pdf(path: Path, tools: dict) -> ConvertResult:
    if tools.get("pdftotext"):
        rc, out, _ = _run([tools["pdftotext"], "-layout", "-enc", "UTF-8", str(path), "-"])
        if rc == 0 and len(out.strip()) >= 40:
            return ConvertResult(True, out.strip(), "pdftotext", attach=True)
    text, why = _markitdown_convert(path, tools)
    if text and len(text) >= 40:
        return ConvertResult(True, text, "markitdown", attach=True)
    return ConvertResult(True, "", "scanned-pdf-stub", attach=True, stub=True,
                         warnings=[f"텍스트 추출 실패(스캔 PDF 추정) — 원본 첨부만 ({why})"])


def _convert_office(path: Path, kind: str, tools: dict) -> ConvertResult:
    text, why = _markitdown_convert(path, tools)
    if text:
        return ConvertResult(True, text, "markitdown")
    if kind == "docx":
        alt = _pandoc(path, tools)
        if alt:
            return ConvertResult(True, alt, "pandoc")
    if kind in ("docx", "doc", "rtf"):
        alt = _textutil(path, tools)
        if alt:
            return ConvertResult(True, alt, "textutil")
    return ConvertResult(True, "", f"{kind}-stub", attach=True, stub=True,
                         warnings=[f"{kind} 변환 실패 — 원본 첨부만 ({why})"])


def _convert_hwp(path: Path, tools: dict) -> ConvertResult:
    if tools.get("hwp5txt"):
        rc, out, err = _run([tools["hwp5txt"], str(path)])
        if rc == 0 and out.strip():
            return ConvertResult(True, out.strip(), "hwp5txt", attach=True)
        return ConvertResult(True, "", "hwp-stub", attach=True, stub=True,
                             warnings=[f"hwp5txt 실패(암호화/hwp3 추정): {err.strip()[:120]}"])
    return ConvertResult(True, "", "hwp-stub", attach=True, stub=True, warnings=["hwp5txt 미설치"])


def _convert_hwpx(path: Path) -> ConvertResult:
    """HWPX = zip + OWPML. section XML에서 <hp:t> 텍스트만 추출."""
    try:
        with zipfile.ZipFile(path) as z:
            sections = sorted(n for n in z.namelist()
                              if n.startswith("Contents/section") and n.endswith(".xml"))
            paras = []
            for name in sections:
                xml = z.read(name).decode("utf-8", errors="replace")
                for para in re.split(r"<hp:p[ >]", xml)[1:]:
                    runs = re.findall(r"<hp:t[^>]*>([^<]*)</hp:t>", para)
                    if runs:
                        paras.append("".join(runs))
            text = "\n\n".join(p.strip() for p in paras if p.strip())
            if text:
                return ConvertResult(True, text, "hwpx-xml", attach=True)
            return ConvertResult(True, "", "hwpx-stub", attach=True, stub=True,
                                 warnings=["HWPX 텍스트 없음(이미지 위주 추정)"])
    except Exception as e:  # noqa: BLE001
        return ConvertResult(True, "", "hwpx-stub", attach=True, stub=True,
                             warnings=[f"HWPX 파싱 실패: {e}"])


def _convert_csv(path: Path) -> ConvertResult:
    import csv as _csv
    text, enc, warns = read_text_smart(path)
    delim = "\t" if path.suffix.lower() == ".tsv" else ","
    rows = list(_csv.reader(text.splitlines(), delimiter=delim))
    if not rows:
        return ConvertResult(True, "", "csv-empty", stub=True, warnings=["빈 CSV"])
    shown = rows[:CSV_MAX_ROWS]
    width = max(len(r) for r in shown)
    norm = [r + [""] * (width - len(r)) for r in shown]
    esc = lambda c: c.replace("|", "\\|").replace("\n", " ")  # noqa: E731
    lines = ["| " + " | ".join(esc(c) for c in norm[0]) + " |",
             "|" + "---|" * width]
    lines += ["| " + " | ".join(esc(c) for c in r) + " |" for r in norm[1:]]
    body = "\n".join(lines)
    truncated = len(rows) > CSV_MAX_ROWS
    if truncated:
        body += f"\n\n> 전체 {len(rows)}행 중 {CSV_MAX_ROWS}행만 표시 — 원본 첨부 참조"
    if enc not in ("utf-8", "utf-8-sig"):
        warns.append(f"인코딩 {enc}에서 변환")
    return ConvertResult(True, body, "csv-table", warnings=warns, attach=truncated)


def _convert_json(path: Path) -> ConvertResult:
    text, enc, warns = read_text_smart(path)
    over = len(text.encode("utf-8")) > JSON_CAP_BYTES
    if over:
        text = text[:JSON_CAP_BYTES // 2]
        warns.append("JSON 용량 초과 — 앞부분만 표시, 원본 첨부")
    else:
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
        except Exception:  # noqa: BLE001
            pass  # jsonl 등은 원문 유지
    return ConvertResult(True, f"```json\n{text}\n```", "json-block", warnings=warns, attach=over)


def _convert_code(path: Path) -> ConvertResult:
    text, enc, warns = read_text_smart(path)
    lang = path.suffix.lstrip(".").lower()
    fence = "~~~~" if "```" in text else "```"
    return ConvertResult(True, f"{fence}{lang}\n{text}\n{fence}", "code-block", warnings=warns)


def convert(path: Path, kind: str, tools: dict) -> ConvertResult:
    """kind별 변환 디스패치. 어떤 경우에도 예외를 밖으로 던지지 않는다."""
    try:
        return _dispatch(path, kind, tools)
    except Exception as e:  # noqa: BLE001
        return ConvertResult(False, "", "error", warnings=[f"변환 예외: {e}"], attach=True, stub=True)


def _dispatch(path: Path, kind: str, tools: dict) -> ConvertResult:
    if kind in ("markdown", "text"):
        text, enc, warns = read_text_smart(path)
        if enc not in ("utf-8", "utf-8-sig"):
            warns.append(f"인코딩 {enc}에서 변환")
        return ConvertResult(True, text.strip(), "copy" if kind == "markdown" else "text", warnings=warns)
    if kind == "code":
        return _convert_code(path)
    if kind == "pdf":
        return _convert_pdf(path, tools)
    if kind in ("docx", "doc", "rtf", "pptx", "xlsx", "ipynb", "epub", "eml"):
        return _convert_office(path, kind, tools)
    if kind == "html":
        text, why = _markitdown_convert(path, tools)
        if text:
            return ConvertResult(True, text, "markitdown")
        alt = _pandoc(path, tools, "html")
        if alt:
            return ConvertResult(True, alt, "pandoc")
        raw, enc, warns = read_text_smart(path)
        stripped = re.sub(r"<[^>]+>", " ", raw)
        return ConvertResult(True, re.sub(r"\s{2,}", " ", stripped).strip(),
                             "html-strip", warnings=warns + ["태그 제거 폴백"])
    if kind == "hwp":
        return _convert_hwp(path, tools)
    if kind == "hwpx":
        return _convert_hwpx(path)
    if kind == "csv":
        return _convert_csv(path)
    if kind == "json":
        return _convert_json(path)
    if kind == "image":
        return ConvertResult(True, "", "image-attach", attach=True, stub=True)
    if kind == "media":
        return ConvertResult(True, "", "media-attach", attach=True, stub=True)
    if kind == "archive":
        return ConvertResult(True, "", "archive-skip", stub=True,
                             warnings=["아카이브는 변환하지 않음 — 필요 시 풀어서 재실행"])
    # binary/unknown
    return ConvertResult(True, "", "binary-attach", attach=True, stub=True)
