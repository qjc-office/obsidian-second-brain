#!/usr/bin/env python3
"""second-brain 조직화 레이어 — MOC 생성 · LLM 보강 적용 · 위키링크 자동화.

sb_engine.py의 서브커맨드(moc / enrich-queue / apply-enrichment / autolink) 구현.
LLM은 노트를 직접 수정하지 않는다 — patches.jsonl을 만들면 apply-enrichment가
검증 후 결정론적으로 적용한다 (2-Layer 계약: LLM 산출 → 엔진 검증·적용).
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sb_engine import (FM_RE, Ledger, build_frontmatter, log, now_iso, yaml_val)  # noqa: E402

PARA_MAP = {"projects": "10_Projects", "areas": "20_Areas",
            "resources": "30_Resources", "archive": "40_Archive"}
AUTO_START, AUTO_END = "<!-- sb:auto:start -->", "<!-- sb:auto:end -->"
STOP_TITLES = {"readme", "index", "home", "untitled", "이미지", "사진", "문서", "노트", "메모"}
TAG_OK = re.compile(r"^[0-9A-Za-z가-힣_/\-]+$")


def vault_notes(vault: Path):
    return sorted(p for p in vault.rglob("*.md")
                  if "_meta" not in p.parts and "_attachments" not in p.parts
                  and not p.name.startswith("."))


def read_text(p: Path):
    try:
        return p.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def fm_scalar(fm_text: str, key: str):
    for ln in fm_text.splitlines():
        if ln.startswith(f"{key}:"):
            val = ln.split(":", 1)[1].strip()
            if val.startswith('"') and val.endswith('"'):
                try:
                    return json.loads(val)
                except json.JSONDecodeError:
                    return val.strip('"')
            return val or None
    return None


def fm_tags(fm_text: str):
    lines = fm_text.splitlines()
    tags = []
    for i, ln in enumerate(lines):
        if not ln.startswith("tags:"):
            continue
        flow = ln.split(":", 1)[1].strip()
        if flow.startswith("["):
            tags = [t.strip().strip('"\'') for t in flow.strip("[]").split(",") if t.strip()]
            break
        for nxt in lines[i + 1:]:
            if not nxt.lstrip().startswith("- "):
                break
            tags.append(nxt.lstrip()[2:].strip().strip('"\''))
        break
    return tags


def note_meta(p: Path):
    """노트의 (frontmatter텍스트, 본문, tags, title, summary). 실패 시 None."""
    text = read_text(p)
    if text is None:
        return None
    m = FM_RE.match(text)
    fm = m.group(1) if m else ""
    body = text[m.end():] if m else text
    return {"text": text, "fm": fm, "body": body, "tags": fm_tags(fm),
            "title": fm_scalar(fm, "title") or p.stem,
            "summary": fm_scalar(fm, "summary"),
            "auto": fm_scalar(fm, "sb_auto") in ("true", True)}


# ---------------------------------------------------------------- moc

def cmd_moc(args):
    vault = Path(args.vault).expanduser().resolve()
    ledger = Ledger(vault)
    batches: dict = {}
    for row in ledger.by_hash.values():
        parts = Path(row["note"]).parts
        if len(parts) >= 2:
            batches.setdefault(parts[1], []).append(row)
    if getattr(args, "batch", None):
        batches = {k: v for k, v in batches.items() if k == args.batch}
    for batch, rows in sorted(batches.items()):
        _write_batch_moc(vault, batch, rows)
    _write_home(vault, batches, ledger)
    log(f"[moc] 배치 MOC {len(batches)}개 + Home.md 갱신")
    return 0


def _write_batch_moc(vault: Path, batch: str, rows: list):
    groups: dict = {}
    for row in rows:
        rel = Path(row["note"])
        if not (vault / rel).exists():
            continue  # 이동·삭제된 노트는 MOC에서 제외 (verify가 별도 보고)
        section = "/".join(rel.parts[2:-1]) or "(루트)"
        groups.setdefault(section, []).append(rel)
    dest_root = vault / rows[0]["note"].split("/", 1)[0] / batch
    if not dest_root.is_dir():
        candidates = [d for d in vault.glob(f"*/{batch}") if d.is_dir()]
        if not candidates:
            return
        dest_root = candidates[0]
    fm = build_frontmatter({"title": f"{batch} MOC", "tags": ["moc"],
                            "sb_auto": "true", "updated": now_iso()})
    lines = [fm, "", f"# {batch} MOC", ""]
    for section in sorted(groups):
        lines += [f"## {section}", ""]
        for rel in sorted(groups[section]):
            link = str(rel.with_suffix(""))
            meta = note_meta(vault / rel)
            tail = f" — {meta['summary']}" if meta and meta.get("summary") else ""
            lines.append(f"- [[{link}|{rel.stem}]]{tail}")
        lines.append("")
    (dest_root / f"{batch} MOC.md").write_text("\n".join(lines), encoding="utf-8")


def _write_home(vault: Path, batches: dict, ledger: Ledger):
    counts = []
    for folder in ("00_Inbox", "10_Projects", "20_Areas", "30_Resources", "40_Archive"):
        d = vault / folder
        # 자동 생성 MOC(.../<배치> MOC.md)는 콘텐츠 노트 카운트에서 제외
        n = sum(1 for f in d.rglob("*.md") if not f.stem.endswith(" MOC")) if d.is_dir() else 0
        counts.append(f"- [[{folder}]] — 노트 {n}개" if n else f"- {folder} — 비어 있음")
    block = ["## 볼트 현황", ""] + counts + ["", "## 인제스트 배치", ""]
    for batch, rows in sorted(batches.items(), reverse=True):
        live = sum(1 for r in rows if (vault / r["note"]).exists())
        moc_candidates = list(vault.glob(f"*/{batch}/{batch} MOC.md"))
        link = f"[[{batch} MOC]]" if moc_candidates else batch
        block.append(f"- {link} — 노트 {live}개")
    block += ["", f"- 원장 항목: {len(ledger.by_hash)} · 갱신: {now_iso()}",
              "- 보고서: `_meta/reports/`"]
    auto = "\n".join([AUTO_START] + block + [AUTO_END])
    home = vault / "Home.md"
    if home.exists():
        text = home.read_text(encoding="utf-8")
        if AUTO_START in text and AUTO_END in text:
            pre, rest = text.split(AUTO_START, 1)
            _, post = rest.split(AUTO_END, 1)
            home.write_text(pre + auto + post, encoding="utf-8")
            return
        home.write_text(text.rstrip() + "\n\n" + auto + "\n", encoding="utf-8")
        return
    fm = build_frontmatter({"title": "Home", "tags": ["moc"], "sb_auto": "true"})
    home.write_text(f"{fm}\n\n# Home\n\n{auto}\n", encoding="utf-8")


# ---------------------------------------------------------------- enrich-queue

def cmd_enrich_queue(args):
    vault = Path(args.vault).expanduser().resolve()
    out = Path(args.out) if getattr(args, "out", None) else vault / "_meta" / "enrich-queue.jsonl"
    batch_tag = f"ingest/{args.batch}" if getattr(args, "batch", None) else None
    items = []
    for p in vault_notes(vault):
        meta = note_meta(p)
        if meta is None or meta["auto"] or meta["summary"]:
            continue
        if batch_tag and batch_tag not in meta["tags"]:
            continue
        kind = next((t.split("/", 1)[1] for t in meta["tags"] if t.startswith("type/")), "")
        excerpt = re.sub(r"\s+", " ", meta["body"]).strip()[:600]
        items.append({"note": str(p.relative_to(vault)), "title": meta["title"],
                      "type": kind, "excerpt": excerpt})
        if getattr(args, "limit", 0) and len(items) >= args.limit:
            break
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
    print(f"보강 대기 노트 {len(items)}개 → {out}")
    print("다음: LLM이 patches.jsonl(스키마: note/summary/tags_add/aliases_add/para)을 만들면"
          " apply-enrichment로 적용")
    return 0


# ---------------------------------------------------------------- apply-enrichment

def _validate_patch(row: dict, vault: Path):
    errors = []
    note = row.get("note")
    if not isinstance(note, str) or not note:
        return None, ["note 누락"]
    p = (vault / note)
    try:
        p.resolve().relative_to(vault)
    except ValueError:
        return None, [f"볼트 밖 경로: {note}"]
    if not p.exists():
        return None, [f"노트 없음: {note}"]
    meta = note_meta(p)
    if meta and meta.get("auto"):
        return None, [f"자동 생성 구조 파일(sb_auto)이라 보강 불가: {note}"]
    if "summary" in row and (not isinstance(row["summary"], str) or len(row["summary"]) > 500):
        errors.append("summary는 500자 이하 문자열")
    for key in ("tags_add", "aliases_add"):
        vals = row.get(key, [])
        if not isinstance(vals, list) or any(not isinstance(t, str) for t in vals):
            errors.append(f"{key}는 문자열 배열")
        elif key == "tags_add" and any(not TAG_OK.match(t) for t in vals):
            errors.append("tags_add에 허용되지 않는 문자")
    if row.get("para") and row["para"] not in PARA_MAP:
        errors.append(f"para는 {sorted(PARA_MAP)} 중 하나")
    return p, errors


def _set_scalar(fm_lines: list, key: str, value: str):
    new = f"{key}: {yaml_val(value)}"
    for i, ln in enumerate(fm_lines):
        if ln.startswith(f"{key}:"):
            fm_lines[i] = new
            return
    fm_lines.append(new)


def _merge_list(fm_lines: list, key: str, items: list, warnings: list, note: str):
    """리스트 키에 항목 병합. 블록형(- x)·flow형([a, b]) 모두 지원, 중복 제외."""
    idx = next((i for i, ln in enumerate(fm_lines) if ln.startswith(f"{key}:")), None)
    if idx is None:
        fm_lines.append(f"{key}:")
        fm_lines.extend(f"  - {yaml_val(x)}" for x in items)
        return
    inline = fm_lines[idx].split(":", 1)[1].strip()
    if inline.startswith("[") and inline.endswith("]"):  # flow형 → 파싱 후 재작성
        existing = [t.strip().strip('"\'') for t in inline[1:-1].split(",") if t.strip()]
        merged = existing + [x for x in items if x not in existing]
        fm_lines[idx] = f"{key}: [{', '.join(yaml_val(x) for x in merged)}]"
        return
    if inline:  # 스칼라 등 진짜 비표준 형식만 생략
        warnings.append(f"{note}: {key}가 비표준 형식이라 병합 생략")
        return
    end = idx + 1
    existing = []
    while end < len(fm_lines) and fm_lines[end].lstrip().startswith("- "):
        existing.append(fm_lines[end].lstrip()[2:].strip().strip('"\''))
        end += 1
    add = [x for x in items if x not in existing]
    fm_lines[end:end] = [f"  - {yaml_val(x)}" for x in add]


def cmd_apply_enrichment(args):
    vault = Path(args.vault).expanduser().resolve()
    patches_path = Path(args.patches).expanduser()
    if not patches_path.exists():
        raise SystemExit(f"패치 파일 없음: {patches_path}")
    applied, failed, moved, warnings = 0, [], 0, []
    ledger = Ledger(vault) if args.with_moves else None
    by_note = {row["note"]: row for row in ledger.by_hash.values()} if ledger else {}

    for lineno, line in enumerate(patches_path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as e:
            failed.append(f"{lineno}행: JSON 오류 {e}")
            continue
        p, errors = _validate_patch(row, vault)
        if errors or p is None:
            failed.append(f"{lineno}행: " + "; ".join(errors))
            continue
        text = read_text(p)
        m = FM_RE.match(text or "")
        if not m:
            failed.append(f"{lineno}행: frontmatter 없음 — {row['note']}")
            continue
        fm_lines = m.group(1).splitlines()
        if row.get("summary"):
            _set_scalar(fm_lines, "summary", row["summary"])
        if row.get("para"):
            _set_scalar(fm_lines, "para", row["para"])
        if row.get("tags_add"):
            _merge_list(fm_lines, "tags", row["tags_add"], warnings, row["note"])
        if row.get("aliases_add"):
            _merge_list(fm_lines, "aliases", row["aliases_add"], warnings, row["note"])
        _set_scalar(fm_lines, "status", "enriched")
        p.write_text("---\n" + "\n".join(fm_lines) + "\n---\n" + text[m.end():],
                     encoding="utf-8")
        applied += 1
        if args.with_moves and row.get("para"):
            moved += _move_note(vault, p, row, by_note, warnings)

    if ledger and moved:
        ledger.rewrite()
        log("[apply] 이동 반영 — moc 재실행을 권장")
    log(f"[apply] 적용 {applied} / 이동 {moved} / 실패 {len(failed)} / 경고 {len(warnings)}")
    for msg in failed[:50]:
        log(f"  실패: {msg}")
    for msg in warnings[:50]:
        log(f"  경고: {msg}")
    return 1 if failed else 0


def _move_note(vault: Path, p: Path, row: dict, by_note: dict, warnings: list) -> int:
    rel = p.relative_to(vault)
    if len(rel.parts) < 3:
        warnings.append(f"{rel}: 배치 구조 밖이라 이동 생략")
        return 0
    dest_dir = vault / PARA_MAP[row["para"]] / Path(*rel.parts[1:-1])
    dest = dest_dir / p.name
    if dest.exists():
        warnings.append(f"{rel}: 대상 존재 — 이동 생략")
        return 0
    dest_dir.mkdir(parents=True, exist_ok=True)
    p.rename(dest)
    entry = by_note.get(str(rel))
    if entry:
        entry["note"] = str(dest.relative_to(vault))
    return 1


# ---------------------------------------------------------------- autolink

def _protected_spans(text: str):
    spans = []
    for pat in (r"\A---.*?\n---\n", r"```.*?```", r"`[^`\n]*`",
                r"!?\[\[[^\]]*\]\]", r"\[[^\]]*\]\([^)]*\)", r"https?://\S+"):
        spans += [(m.start(), m.end()) for m in re.finditer(pat, text, re.DOTALL)]
    return spans


def _in_spans(spans, start, end):
    return any(s <= start < e or s < end <= e for s, e in spans)


def _boundary_ok(text: str, start: int, end: int) -> bool:
    before = text[start - 1] if start > 0 else " "
    after = text[end] if end < len(text) else " "
    word = re.compile(r"[0-9A-Za-z가-힣]")
    return not word.match(before) and not word.match(after)


def cmd_autolink(args):
    vault = Path(args.vault).expanduser().resolve()
    notes = [p for p in vault_notes(vault)
             if not p.stem.endswith(" MOC") and p.stem != "Home"]
    stems: dict = {}
    dup = set()
    for p in notes:
        s = p.stem
        if len(s) < 4 or s.lower() in STOP_TITLES or s.isdigit():
            continue
        if s in stems:
            dup.add(s)
        stems[s] = p
    for s in dup:
        stems.pop(s, None)
    if not stems:
        print("링크 후보 제목 없음")
        return 0
    pattern = re.compile("|".join(re.escape(s) for s in
                                  sorted(stems, key=len, reverse=True)))
    batch_tag = f"ingest/{args.batch}" if getattr(args, "batch", None) else None
    all_notes = getattr(args, "all_notes", False)
    planned, changed_files, handwritten = [], 0, 0
    for p in notes:
        meta = note_meta(p)
        if meta is None or meta["auto"]:
            continue
        if batch_tag and batch_tag not in meta["tags"]:
            continue
        is_ingested = any(t.startswith("ingest/") for t in meta["tags"])
        if not is_ingested:
            handwritten += 1
            if not all_notes:
                continue  # 기본: 인제스트 노트만 대상 (사용자 수기 노트 보호)
        text = meta["text"]
        spans = _protected_spans(text)
        used, edits = set(), []
        for m in pattern.finditer(text):
            title = m.group(0)
            if len(edits) >= args.max_links:
                break
            if title in used or stems[title] == p:
                continue
            if _in_spans(spans, m.start(), m.end()) or not _boundary_ok(text, m.start(), m.end()):
                continue
            used.add(title)
            edits.append((m.start(), m.end(), title))
        if not edits:
            continue
        changed_files += 1
        for start, end, title in edits:
            ctx = text[max(0, start - 15):min(len(text), end + 15)].replace("\n", " ")
            planned.append(f"{p.relative_to(vault)}: '{title}' … {ctx}")
        if args.apply:
            for start, end, title in sorted(edits, reverse=True):
                text = text[:start] + f"[[{title}]]" + text[end:]
            p.write_text(text, encoding="utf-8")
    mode = "적용" if args.apply else "예정(dry-run — --apply로 실행)"
    scope = "볼트 전역(--all-notes)" if all_notes else "인제스트 노트만"
    print(f"autolink {mode} [{scope}]: 파일 {changed_files}개 / 링크 {len(planned)}건"
          + (f" / 중복 제목 제외 {len(dup)}건" if dup else ""))
    if not planned:
        reason = ("대상 노트가 다른 노트 제목을 본문에 언급하지 않음(정상 — 링크할 게 없음)"
                  if stems else "링크 후보 제목 없음")
        print(f"  ※ 링크 0건: {reason}. 제목이 조사 없이 그대로 등장할 때만 링크됩니다.")
    if handwritten and not all_notes:
        print(f"  ※ 수기 노트 {handwritten}개는 보호 위해 제외됨 (--all-notes로 포함 가능)")
    for line in planned[:40]:
        print(f"  - {line}")
    return 0


def dispatch(args):
    if args.cmd == "moc":
        return cmd_moc(args)
    if args.cmd == "enrich-queue":
        return cmd_enrich_queue(args)
    if args.cmd == "apply-enrichment":
        return cmd_apply_enrichment(args)
    if args.cmd == "autolink":
        return cmd_autolink(args)
    raise SystemExit(f"알 수 없는 명령: {args.cmd}")
