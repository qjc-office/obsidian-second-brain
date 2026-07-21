#!/usr/bin/env python3
"""second-brain 인제스트 엔진 — 대량 이기종 데이터를 Obsidian 볼트로 변환한다.

설계 원칙:
  1. 원본 불변 — 소스 디렉토리는 읽기만 한다. 삭제·이동·수정 절대 금지.
  2. 볼트 additive — 기존 노트를 덮어쓰지 않는다(동명이면 해시 접미사로 회피).
  3. 멱등 — content_hash 원장(_meta/ingest-ledger.jsonl)으로 재실행 시 중복 0.
  4. 부분 실패 허용 — 파일 하나의 실패가 배치를 죽이지 않는다. 전부 보고서에 남긴다.

사용법: python3 sb_engine.py <scan|ingest|verify|moc|enrich-queue|apply-enrichment|autolink> --help
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sb_convert  # noqa: E402

PARA_FOLDERS = ["00_Inbox", "10_Projects", "20_Areas", "30_Resources", "40_Archive",
                "_attachments", "_meta"]
SKIP_DIR_NAMES = {".git", ".obsidian", ".trash", ".Trash", "node_modules", "__pycache__",
                  ".venv", "venv", ".idea", ".vscode", "$RECYCLE.BIN"}
SKIP_FILE_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini", ".localized", ".gitignore"}
# 시크릿 파일명 패턴 (비-dot 포함) — 인제스트 시 볼트/첨부로 평문 유출 방지
SECRET_RE = re.compile(
    r"(^id_(rsa|dsa|ecdsa|ed25519)$)|(\.(pem|key|keystore|p12|pfx|ppk|asc|gpg)$)"
    r"|(^\.?env($|\.))|((^|[_.-])secret)|(credential)|(service[_-]?account.*\.json$)"
    r"|(^\.?npmrc$)|(^\.?pypirc$)|(^\.?netrc$)|(^\.htpasswd$)",
    re.IGNORECASE)
FORBIDDEN_CHARS = set('[]#^|\\:/?"<>*')
NOTE_TEXT_CAP = 1_500_000  # 노트 본문 바이트 캡 (초과분은 잘라내고 원본 첨부)


def log(msg: str):
    print(msg, file=sys.stderr, flush=True)


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{n}B"
        n /= 1024
    return f"{n}GB"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sanitize_name(stem: str, fallback: str) -> str:
    """Obsidian 안전 파일명: NFC 정규화 + 금지문자 치환 + 길이 캡."""
    s = unicodedata.normalize("NFC", stem)
    s = "".join("-" if (c in FORBIDDEN_CHARS or ord(c) < 32) else c for c in s)
    s = re.sub(r"\s+", " ", s).strip(" .-")
    b = s.encode("utf-8")
    if len(b) > 180:
        s = b[:180].decode("utf-8", errors="ignore").rstrip()
    return s or fallback


def yaml_val(v) -> str:
    return json.dumps(v, ensure_ascii=False)  # JSON 문자열은 유효한 YAML 스칼라


def build_frontmatter(fields: dict) -> str:
    lines = ["---"]
    for k, v in fields.items():
        if isinstance(v, list):
            lines.append(f"{k}:")
            lines.extend(f"  - {yaml_val(x)}" for x in v)
        else:
            lines.append(f"{k}: {yaml_val(v)}")
    lines.append("---")
    return "\n".join(lines)


FM_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)


def merge_frontmatter(text: str, our: dict) -> str:
    """기존 frontmatter 보존 + 없는 키만 추가. frontmatter 없으면 새로 생성."""
    m = FM_RE.match(text)
    if not m:
        return build_frontmatter(our) + "\n\n" + text
    existing = m.group(1)
    existing_keys = {ln.split(":", 1)[0].strip() for ln in existing.splitlines()
                     if ":" in ln and not ln.startswith((" ", "\t", "-"))}
    add = {k: v for k, v in our.items() if k not in existing_keys}
    if not add:
        return text
    extra = build_frontmatter(add).splitlines()[1:-1]  # --- 제거
    return "---\n" + existing + "\n" + "\n".join(extra) + "\n---\n" + text[m.end():]


class Ledger:
    """content_hash 멱등 원장. jsonl append-only."""

    def __init__(self, vault: Path):
        self.path = vault / "_meta" / "ingest-ledger.jsonl"
        self.by_hash: dict = {}
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                    self.by_hash[row["hash"]] = row
                except (json.JSONDecodeError, KeyError):
                    continue

    def has(self, digest: str) -> bool:
        return digest in self.by_hash

    def append(self, row: dict):
        self.by_hash[row["hash"]] = row
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def rewrite(self):
        """이동 반영 등 전체 재기록 (apply-enrichment --with-moves 전용)."""
        tmp = self.path.with_suffix(".jsonl.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            for row in self.by_hash.values():
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        tmp.replace(self.path)


def iter_source_files(source: Path, max_file_mb: int):
    """스킵 규칙을 적용해 소스 파일을 순회한다. (심링크 미추적 — 루프 방지)"""
    skipped_big, skipped_secret, skipped_symlink = [], [], []
    stack = [source]
    while stack:
        d = stack.pop()
        try:
            entries = sorted(d.iterdir())
        except (PermissionError, OSError):
            continue
        for p in entries:
            name = p.name
            if p.is_symlink():
                skipped_symlink.append(p)  # 루프 방지 위해 미추종 — 보고서에 가시화
                continue
            if p.is_dir():
                if name in SKIP_DIR_NAMES or name.startswith(".") and name != ".":
                    continue
                stack.append(p)
                continue
            if name in SKIP_FILE_NAMES or name.startswith(".") or name.startswith("~$"):
                continue  # 숨김 파일(.env 등 시크릿 포함 가능) 기본 제외
            if SECRET_RE.search(name):
                skipped_secret.append(p)  # 비-dot 시크릿(id_rsa·*.pem·credentials 등) 제외
                continue
            try:
                size = p.stat().st_size
            except OSError:
                continue
            if size == 0:
                continue
            if size > max_file_mb * 1024 * 1024:
                skipped_big.append((p, size))
                continue
            yield p, size
    iter_source_files.skipped_big = skipped_big  # type: ignore[attr-defined]
    iter_source_files.skipped_secret = skipped_secret  # type: ignore[attr-defined]
    iter_source_files.skipped_symlink = skipped_symlink  # type: ignore[attr-defined]


def scaffold_vault(vault: Path):
    for folder in PARA_FOLDERS:
        (vault / folder).mkdir(parents=True, exist_ok=True)
    (vault / "_meta" / "reports").mkdir(parents=True, exist_ok=True)


def guard_paths(source: Path, vault: Path, allow_protected: bool = False):
    s, v = source.resolve(), vault.resolve()
    if s == v or v in s.parents or s in v.parents:
        raise SystemExit(f"중단: 소스와 볼트가 중첩됨 (자기 잠식 방지)\n  source={s}\n  vault={v}")
    if allow_protected:
        return
    # 보호 마커가 있는 볼트는 인제스트 차단 (전용 파이프라인이 관리하는 볼트 보호).
    # 기본 마커: .sb-protected 파일 또는 schema/CLAUDE.md(거버넌스 볼트 규약).
    # SB_PROTECT_MARKERS 환경변수(콜론 구분)로 추가 마커 지정 가능.
    markers = [".sb-protected", "schema/CLAUDE.md"]
    markers += [m for m in os.environ.get("SB_PROTECT_MARKERS", "").split(":") if m]
    hit = next((m for m in markers if (v / m).exists()), None)
    if hit:
        raise SystemExit(
            f"중단: 이 볼트는 보호 마커('{hit}')를 가진 전용 볼트입니다 — 대량 인제스트가 차단됐습니다.\n"
            "  다른 볼트를 지정하거나, 의도한 것이면 --allow-protected 플래그로 강행하세요.")


def unique_note_path(note_dir: Path, name: str, hash8: str) -> Path:
    """기존 파일을 절대 덮어쓰지 않는 노트 경로 (볼트 additive 불변식)."""
    cand = note_dir / f"{name}.md"
    if not cand.exists():
        return cand
    cand = note_dir / f"{name} ({hash8}).md"
    if not cand.exists():
        return cand
    for i in range(2, 10000):  # 해시 접미사도 충돌하면 카운터로 유니크 보장
        cand = note_dir / f"{name} ({hash8}-{i}).md"
        if not cand.exists():
            return cand
    raise RuntimeError(f"유니크 노트 경로 확보 실패: {note_dir / name}")


def attach_file(vault: Path, src: Path, digest: str, max_attach_mb: int):
    """원본을 _attachments로 복사. 같은 해시가 이미 있으면 재사용."""
    safe = sanitize_name(src.stem, digest[:8]) + src.suffix.lower()
    dest = vault / "_attachments" / f"{digest[:8]}_{safe}"
    if dest.exists():
        return dest.name, None
    if src.stat().st_size > max_attach_mb * 1024 * 1024:
        return None, f"첨부 캡({max_attach_mb}MB) 초과 — 원본 경로 참조로 대체"
    shutil.copy2(src, dest)
    return dest.name, None


def make_note(title: str, src: Path, source_root: Path, digest: str, batch: str,
              kind: str, result, attach_name):
    """frontmatter + 본문 조립. markdown 원본(copy)은 본문 무손상 + fm 병합만."""
    mtime = dt.datetime.fromtimestamp(src.stat().st_mtime).astimezone()
    fm = {
        "title": title,
        "tags": [f"ingest/{batch}", f"type/{kind}"],
        "created": mtime.isoformat(timespec="seconds"),
        "ingested": now_iso(),
        "source": str(src),
        "source_hash": f"sha256:{digest}",
        "status": "inbox",
    }
    if result.method == "copy":
        return merge_frontmatter(result.text + "\n", fm), False
    warn = ("\n> - 경고: " + "; ".join(result.warnings)) if result.warnings else ""
    rel = src.relative_to(source_root)
    info = (f"> [!info]- 원본 정보\n"
            f"> - 원본: `{rel}` ({human_size(src.stat().st_size)})\n"
            f"> - 변환: {result.method}{warn}")
    body = result.text
    truncated = len(body.encode("utf-8")) > NOTE_TEXT_CAP
    if truncated:
        body = body.encode("utf-8")[:NOTE_TEXT_CAP].decode("utf-8", errors="ignore")
        body += "\n\n> [!warning] 본문이 길어 잘렸습니다 — 전체 내용은 첨부 원본 참조"
    parts = [build_frontmatter(fm), "", f"# {title}", "", info, ""]
    if attach_name:
        embed = "!" if kind in ("image", "pdf") else ""
        parts.append(f"{embed}[[{attach_name}]]")
        parts.append("")
    if body:
        parts.append(body)
    return "\n".join(parts) + "\n", truncated


def process_one(src: Path, ledger: "Ledger", tools: dict, dry_run: bool):
    """스레드 워커: 해시 + 변환 수행 (파일 쓰기·원장 기록은 메인 스레드 전담).

    워커 시점의 dup 판정은 낭비 회피용 프리체크일 뿐 — 최종 dedup은
    메인 스레드 finalize에서 재확인한다 (원장은 append-only라 안전).
    """
    digest = sha256_file(src)
    kind = sb_convert.classify(src)
    result = None
    if not dry_run and not ledger.has(digest):
        result = sb_convert.convert(src, kind, tools)
    return src, digest, kind, result


# ---------------------------------------------------------------- commands

def cmd_scan(args):
    source = Path(args.source).expanduser().resolve()
    if not source.is_dir():
        raise SystemExit(f"소스 디렉토리 없음: {source}")
    kinds, total, count = {}, 0, 0
    for p, size in iter_source_files(source, args.max_file_mb):
        k = sb_convert.classify(p)
        kinds[k] = kinds.get(k, [0, 0])
        kinds[k][0] += 1
        kinds[k][1] += size
        total += size
        count += 1
    big = getattr(iter_source_files, "skipped_big", [])
    secret = getattr(iter_source_files, "skipped_secret", [])
    symlink = getattr(iter_source_files, "skipped_symlink", [])
    print(f"# 스캔 결과: {source}\n")
    print(f"- 대상 파일: {count}개 / {human_size(total)}")
    print(f"- 크기 초과 스킵(>{args.max_file_mb}MB): {len(big)}개")
    print(f"- 시크릿 추정 제외(id_rsa·*.pem·credentials 등): {len(secret)}개")
    print(f"- 심링크 미추종(누락 가능): {len(symlink)}개\n")
    print("| 종류 | 개수 | 크기 |\n|---|---|---|")
    for k, (n, s) in sorted(kinds.items(), key=lambda x: -x[1][0]):
        print(f"| {k} | {n} | {human_size(s)} |")
    for title, items in (("크기 초과 스킵", [f"{p} ({human_size(s)})" for p, s in big]),
                         ("시크릿 추정 제외", [str(p) for p in secret]),
                         ("심링크 미추종", [str(p) for p in symlink])):
        if items:
            print(f"\n## {title}")
            for it in items[:30]:
                print(f"- `{it}`")


def cmd_ingest(args):
    source = Path(args.source).expanduser().resolve()
    vault = Path(args.vault).expanduser().resolve()
    if not source.is_dir():
        raise SystemExit(f"소스 디렉토리 없음: {source}")
    guard_paths(source, vault, allow_protected=getattr(args, "allow_protected", False))
    batch = args.batch or dt.datetime.now().strftime("%y%m%d-%H%M")
    scaffold_vault(vault)
    ledger = Ledger(vault)
    tools = sb_convert.probe_tools()
    dest_root = vault / args.dest / batch

    files = list(iter_source_files(source, args.max_file_mb))
    big = getattr(iter_source_files, "skipped_big", [])
    log(f"[ingest] 대상 {len(files)}개 파일, 배치={batch}, workers={args.workers}"
        + (" (dry-run)" if args.dry_run else ""))

    stats = {"ok": 0, "dup": 0, "fail": 0, "stub": 0, "truncated": 0}
    rows, failures, warnings = [], [], []
    done = 0

    def finalize(src, digest, kind, result):
        nonlocal done
        done += 1
        if done % 100 == 0:
            log(f"[ingest] {done}/{len(files)}")
        if ledger.has(digest):
            stats["dup"] += 1
            rows.append((src, kind, "dup-skip", ""))
            return
        if args.dry_run:
            stats["ok"] += 1
            rows.append((src, kind, "would-ingest", ""))
            return
        if result is None:  # 배치 내 동일 해시 경쟁 등 방어적 재변환
            result = sb_convert.convert(src, kind, tools)
        if not result.ok:
            stats["fail"] += 1
            failures.append((src, "; ".join(result.warnings)))
            return
        rel_parent = src.parent.relative_to(source)
        note_dir = dest_root
        for part in rel_parent.parts:
            note_dir = note_dir / sanitize_name(part, "폴더")
        note_dir.mkdir(parents=True, exist_ok=True)
        title = sanitize_name(src.stem, digest[:8])
        # 본문이 캡을 넘겨 잘릴 파일은 원본 첨부를 강제 — 잘린 내용의 볼트 소실 방지
        if not result.attach and len(result.text.encode("utf-8")) > NOTE_TEXT_CAP:
            result.attach = True
        attach_name = None
        if result.attach:
            attach_name, attach_warn = attach_file(vault, src, digest, args.max_attach_mb)
            if attach_warn:
                result.warnings.append(attach_warn)
        note_text, truncated = make_note(title, src, source, digest, batch, kind,
                                         result, attach_name)
        if truncated:
            stats["truncated"] += 1
        note_path = unique_note_path(note_dir, title, digest[:8])
        note_path.write_text(note_text, encoding="utf-8")
        ledger.append({"hash": digest, "source": str(src),
                       "note": str(note_path.relative_to(vault)),
                       "batch": batch, "ts": now_iso(), "method": result.method})
        stats["ok"] += 1
        if result.stub:
            stats["stub"] += 1
        if result.warnings:
            warnings.append((src, "; ".join(result.warnings)))
        rows.append((src, kind, result.method, note_path.name))

    if args.workers > 1 and not args.dry_run:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
            futures = [ex.submit(process_one, p, ledger, tools, args.dry_run)
                       for p, _ in files]
            for fut in concurrent.futures.as_completed(futures):
                try:
                    finalize(*fut.result())
                except Exception as e:  # noqa: BLE001
                    stats["fail"] += 1
                    failures.append(("(worker)", str(e)))
    else:
        for p, _ in files:
            try:
                finalize(*process_one(p, ledger, tools, args.dry_run))
            except Exception as e:  # noqa: BLE001
                stats["fail"] += 1
                failures.append((p, str(e)))

    skips = {"big": big,
             "secret": getattr(iter_source_files, "skipped_secret", []),
             "symlink": getattr(iter_source_files, "skipped_symlink", [])}
    report = write_ingest_report(vault, source, batch, stats, failures, warnings, skips,
                                 len(files), args.dry_run)
    log(f"[ingest] 완료 — 신규 {stats['ok']} / 중복스킵 {stats['dup']} / 실패 {stats['fail']}"
        f" / 스텁 {stats['stub']} / 잘림 {stats['truncated']}")
    log(f"[ingest] 보고서: {report}")
    if not args.dry_run:
        log("[ingest] 다음 단계: moc 재생성 → verify 실행을 권장")
    return 0 if stats["fail"] == 0 else 1


def _rel(p, source):
    """보고서·경고용 상대경로 (절대경로 노출 최소화 — 클라우드 볼트 커밋 대비)."""
    try:
        return str(Path(p).relative_to(source))
    except (ValueError, TypeError):
        return str(p)


def write_ingest_report(vault, source, batch, stats, failures, warnings, skips, total, dry):
    ts = dt.datetime.now().strftime("%y%m%d-%H%M%S")
    path = vault / "_meta" / "reports" / f"ingest-{batch}-{ts}{'-dryrun' if dry else ''}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    big, secret, symlink = skips["big"], skips["secret"], skips["symlink"]
    lines = [f"# 인제스트 보고서 — 배치 {batch}{' (dry-run)' if dry else ''}", "",
             f"- 실행: {now_iso()}", f"- 소스: `{source}`", f"- 대상 파일: {total}개",
             f"- 신규 인제스트: {stats['ok']} / 중복 스킵: {stats['dup']} / 실패: {stats['fail']}",
             f"- 스텁(본문 없음, 첨부만): {stats['stub']} / 본문 잘림: {stats['truncated']}",
             f"- 크기 초과 제외: {len(big)} / 시크릿 추정 제외: {len(secret)} / 심링크 미추종: {len(symlink)}",
             ""]
    if failures:
        lines += ["## 실패 목록", ""] + [f"- `{_rel(p, source)}` — {msg}" for p, msg in failures] + [""]
    if warnings:
        lines += ["## 경고 목록", ""] + [f"- `{_rel(p, source)}` — {msg}" for p, msg in warnings[:200]] + [""]
    for title, items in (("크기 초과 제외", [f"{_rel(p, source)} ({human_size(s)})" for p, s in big]),
                         ("시크릿 추정 제외 (인제스트 안 됨)", [_rel(p, source) for p in secret]),
                         ("심링크 미추종 (누락 가능)", [_rel(p, source) for p in symlink])):
        if items:
            lines += [f"## {title}", ""] + [f"- `{it}`" for it in items] + [""]
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def cmd_verify(args):
    vault = Path(args.vault).expanduser().resolve()
    if not vault.is_dir():
        raise SystemExit(f"볼트 없음: {vault}")
    ledger = Ledger(vault)
    notes = [p for p in vault.rglob("*.md")
             if "_meta" not in p.parts and not p.name.startswith(".")]
    names = {p.stem for p in notes}
    attach_names = {p.name for p in (vault / "_attachments").glob("*")} \
        if (vault / "_attachments").is_dir() else set()

    missing_notes = [row for row in ledger.by_hash.values()
                     if not (vault / row["note"]).exists()]
    empty_notes, broken_refs = [], []
    stem_seen, dup_stems = {}, []
    link_re = re.compile(r"!?\[\[([^\]|#]+)")
    for p in notes:
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        body = FM_RE.sub("", text).strip()
        if not body:
            empty_notes.append(p)
        if p.stem in stem_seen:
            dup_stems.append(p.stem)
        stem_seen[p.stem] = p
        for target in link_re.findall(text):
            t = target.strip()
            if "." not in t:
                continue  # 확장자 없는 위키링크(노트 링크)는 첨부 검사 대상 아님
            if t in attach_names or t in names or (vault / t).exists():
                continue
            broken_refs.append((p, t))

    ts = dt.datetime.now().strftime("%y%m%d-%H%M%S")
    report = vault / "_meta" / "reports" / f"verify-{ts}.md"
    report.parent.mkdir(parents=True, exist_ok=True)
    problems = len(missing_notes) + len(broken_refs)
    lines = [f"# 볼트 검증 보고서 — {now_iso()}", "",
             f"- 노트 수: {len(notes)} / 원장 항목: {len(ledger.by_hash)} / 첨부: {len(attach_names)}",
             f"- 원장에 있으나 노트 없음: {len(missing_notes)}",
             f"- 빈 노트(첨부 스텁 포함): {len(empty_notes)}",
             f"- 깨진 첨부 참조: {len(broken_refs)}",
             f"- 중복 파일명(stem): {len(set(dup_stems))}", ""]
    for title, items in (("원장-노트 불일치", [r["note"] for r in missing_notes]),
                         ("깨진 첨부 참조", [f"{p.relative_to(vault)} → {t}" for p, t in broken_refs]),
                         ("중복 파일명", sorted(set(dup_stems)))):
        if items:
            lines += [f"## {title}", ""] + [f"- {i}" for i in items[:100]] + [""]
    report.write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:9]))
    print(f"\n보고서: {report}")
    return 1 if problems else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("scan", help="소스 인벤토리 미리보기 (쓰기 없음)")
    p.add_argument("--source", required=True)
    p.add_argument("--max-file-mb", type=int, default=500)

    p = sub.add_parser("ingest", help="소스 → 볼트 인제스트 (멱등)")
    p.add_argument("--source", required=True)
    p.add_argument("--vault", required=True)
    p.add_argument("--batch", help="배치 이름 (기본: yymmdd-HHMM)")
    p.add_argument("--dest", default="00_Inbox", help="볼트 내 대상 루트 폴더")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--max-file-mb", type=int, default=500)
    p.add_argument("--max-attach-mb", type=int, default=200)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--allow-protected", action="store_true",
                   help="보호 마커(.sb-protected 등)가 있는 볼트에도 강행")

    p = sub.add_parser("verify", help="볼트 무결성 검증 (원장·참조·중복)")
    p.add_argument("--vault", required=True)

    for name in ("moc", "enrich-queue", "apply-enrichment", "autolink"):
        p = sub.add_parser(name, help=f"{name} (sb_organize 위임)")
        p.add_argument("--vault", required=True)
        if name == "moc":
            p.add_argument("--batch")
        if name == "enrich-queue":
            p.add_argument("--batch")
            p.add_argument("--limit", type=int, default=0)
            p.add_argument("--out")
        if name == "apply-enrichment":
            p.add_argument("--patches", required=True)
            p.add_argument("--with-moves", action="store_true")
        if name == "autolink":
            p.add_argument("--batch")
            p.add_argument("--apply", action="store_true")
            p.add_argument("--all-notes", action="store_true",
                           help="수기 노트 포함 볼트 전역 링크 (기본: 인제스트 노트만)")
            p.add_argument("--max-links", type=int, default=10)

    args = ap.parse_args()
    if args.cmd == "scan":
        return cmd_scan(args)
    if args.cmd == "ingest":
        return cmd_ingest(args)
    if args.cmd == "verify":
        return cmd_verify(args)
    import sb_organize
    return sb_organize.dispatch(args)


if __name__ == "__main__":
    sys.exit(main() or 0)
