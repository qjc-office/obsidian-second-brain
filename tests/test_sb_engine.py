"""CLI integration tests; all input, output and missing-tool fixtures are local.

Run with ``python3 -m pytest -q``. Strict xfails document unfixed engine bugs;
``--runxfail`` exposes their reproductions as ordinary failing tests.
"""

import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest


ENGINE = Path(__file__).resolve().parents[1] / "scripts" / "sb_engine.py"
MIB = 1024 * 1024
KNOWN_BUG = {"strict": True, "raises": AssertionError}


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
    return path


def snapshot(root):
    """Include bytes, names, links, permissions, mtime and ctime, even for dirs.

    Reading can update atime, so access times are left out.
    Never follow symlinks when inspecting a source tree.
    """
    if not root.exists():
        return {}
    result = {}
    for path in [root, *sorted(root.rglob("*"))]:
        info = path.lstat()
        content = (os.readlink(path) if path.is_symlink()
                   else path.read_bytes() if path.is_file() else None)
        result[str(path.relative_to(root))] = (
            stat.S_IMODE(info.st_mode), info.st_size,
            info.st_mtime_ns, info.st_ctime_ns, content,
        )
    return result


@pytest.fixture
def isolated_python(tmp_path):
    # Empty PATH disables CLI converters; -I -S excludes installed optional
    # Python converters (including markitdown) and user Python configuration.
    # -B also keeps imports from writing __pycache__ into the repository.
    empty_path = tmp_path / "no-tools"
    empty_path.mkdir()
    environment = dict(os.environ, PATH=str(empty_path), SB_PROTECT_MARKERS="")

    def run(*args, code=0, env=None):
        completed = subprocess.run(
            [sys.executable, "-I", "-S", "-B", *map(str, args)],
            cwd=tmp_path, env={**environment, **(env or {})},
            capture_output=True, encoding="utf-8", timeout=30,
        )
        if code is not None:
            assert completed.returncode == code, (
                f"command: {completed.args}\nexit: {completed.returncode}\n"
                f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
            )
        return completed

    return run


@pytest.fixture
def cli(isolated_python):
    def run(*args, **kwargs):
        return isolated_python(ENGINE, *args, **kwargs)

    return run


def ingest(cli, source, vault, *extra, batch="first", **kwargs):
    return cli("ingest", "--source", source, "--vault", vault,
               "--batch", batch, "--workers", 1, *extra, **kwargs)


def ledger_rows(vault):
    return [json.loads(line) for line in
            (vault / "_meta/ingest-ledger.jsonl").read_text().splitlines()]


def note_paths(vault):
    return sorted((vault / "00_Inbox").rglob("*.md"))


@pytest.fixture
def corpus(tmp_path):
    source = tmp_path / "source"
    accepted = {
        "story.md": '---\ntitle: "원래 제목"\ntags:\n  - original\n---\n\n# 글\n본문 [[plain]]\n',
        "plain.txt": "작은 글입니다.\n둘째 줄\n",
        "table.csv": "이름,수량\n사과,2\n배,3\n",
        "data.json": '{"언어":"한국어","count":2}',
        "same.txt": "같은 이름의 글\n",
        "same.csv": "항목,값\n다름,7\n",
        "한글 메모.txt": "옛 인코딩 한글 내용\n".encode("cp949"),
        "duplicate-a.txt": "중복 내용\n",
        "nested/duplicate-b.txt": "중복 내용\n",
    }
    for name, data in accepted.items():
        path = put(source / name, data)
        # Fixed, old timestamps make unintended rewrites observable.
        os.utime(path, ns=(1_600_000_000_000_000_000, 1_600_000_001_123_456_789))
    excluded = {
        "empty.txt": b"", "large.txt": b"L" * (MIB + 1),
        ".hidden.txt": "hidden", ".hidden-dir/visible.txt": "hidden directory",
        ".git/config": "git", ".obsidian/config.json": "obsidian",
        "node_modules/module.txt": "dependency", "Thumbs.db": "thumbnail",
        "~$temporary.txt": "temporary", "id_rsa": "private key fixture",
        "certificate.pem": "certificate fixture", "credentials.json": "credentials fixture",
        "service_account.json": "account fixture",
    }
    for name, data in excluded.items():
        put(source / name, data)
    return source, {source / name for name in accepted}


def test_scan_is_read_only_and_reports_filtering(cli, corpus, tmp_path):
    source, accepted = corpus
    before = snapshot(tmp_path)
    result = cli("scan", "--source", source, "--max-file-mb", 1)
    assert "대상 파일: 9개" in result.stdout
    for expected in ("| markdown | 1 |", "| text | 5 |", "| csv | 2 |", "| json | 1 |",
                     "크기 초과 스킵(>1MB): 1개", "credentials.json", "large.txt",
                     "시크릿 추정 제외(id_rsa·*.pem·credentials 등): 4개"):
        assert expected in result.stdout
    assert len(accepted) == 9
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("workers", [1, 4])
def test_ingest_preserves_sources_and_is_idempotent(cli, corpus, tmp_path, workers):
    source, accepted = corpus
    vault = tmp_path / "vault"
    before = snapshot(source)
    expected_hashes = {hashlib.sha256(p.read_bytes()).hexdigest() for p in accepted}
    first = ingest(cli, source, vault, "--max-file-mb", 1, "--workers", workers)
    assert "신규 8 / 중복스킵 1 / 실패 0" in first.stderr
    rows = ledger_rows(vault)
    assert {row["hash"] for row in rows} == expected_hashes
    assert len(rows) == len(note_paths(vault)) == 8
    assert not list((vault / "_attachments").iterdir())
    for row in rows:
        assert Path(row["source"]) in accepted
        text = (vault / row["note"]).read_text()
        assert f'source_hash: "sha256:{row["hash"]}"' in text
        assert f'source: "{row["source"]}"' in text
        original = Path(row["source"])
        if original.suffix == ".txt":
            encoding = "cp949" if original.name == "한글 메모.txt" else "utf-8"
            assert original.read_text(encoding=encoding).strip() in text
    by_source = {Path(row["source"]).name: (vault / row["note"]).read_text() for row in rows}
    assert 'title: "원래 제목"' in by_source["story.md"]
    assert "  - original" in by_source["story.md"]
    assert "# 글\n본문 [[plain]]" in by_source["story.md"]
    assert "| 이름 | 수량 |\n|---|---|\n| 사과 | 2 |\n| 배 | 3 |" in by_source["table.csv"]
    assert '```json\n{\n  "언어": "한국어",\n  "count": 2\n}\n```' in by_source["data.json"]
    same_notes = [row["note"] for row in rows if Path(row["source"]).stem == "same"]
    assert len(set(same_notes)) == 2

    notes_before = snapshot(vault / "00_Inbox")
    ledger_before = (vault / "_meta/ingest-ledger.jsonl").read_bytes()
    second = ingest(cli, source, vault, "--max-file-mb", 1, "--workers", workers, batch="second")
    assert "신규 0 / 중복스킵 9 / 실패 0" in second.stderr
    assert snapshot(vault / "00_Inbox") == notes_before
    assert (vault / "_meta/ingest-ledger.jsonl").read_bytes() == ledger_before
    assert not (vault / "00_Inbox/second").exists()
    verified = cli("verify", "--vault", vault)
    assert "노트 수: 8 / 원장 항목: 8 / 첨부: 0" in verified.stdout
    assert "원장에 있으나 노트 없음: 0" in verified.stdout
    assert "깨진 첨부 참조: 0" in verified.stdout
    assert snapshot(source) == before


def test_symlinks_are_not_followed_or_modified(cli, corpus, tmp_path):
    source, accepted = corpus
    external = tmp_path / "external"
    put(external / "outside.txt", "링크를 따라가면 안 되는 외부 내용")
    links = {"file-link.txt": external / "outside.txt", "dir-link": external,
             "loop": source, "broken-link": external / "missing", ".hidden-link": external}
    try:
        for name, target in links.items():
            (source / name).symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"filesystem cannot create symlinks: {error}")
    before, outside_before = snapshot(source), snapshot(external)
    scanned = cli("scan", "--source", source, "--max-file-mb", 1)
    assert "대상 파일: 9개" in scanned.stdout
    assert "심링크 미추종(누락 가능): 5개" in scanned.stdout
    vault = tmp_path / "vault"
    ingest(cli, source, vault, "--max-file-mb", 1)
    assert all(Path(row["source"]) in accepted for row in ledger_rows(vault))
    report, = (vault / "_meta/reports").glob("ingest-*.md")
    report_text = report.read_text()
    assert "심링크 미추종: 5" in report_text
    for name in links:
        assert name in report_text
    assert snapshot(source) == before
    assert snapshot(external) == outside_before


def test_missing_converters_produce_fallbacks_and_copied_attachments(
    cli, isolated_python, tmp_path,
):
    probe = isolated_python("-c", (
        "import importlib.util, shutil; "
        "assert importlib.util.find_spec('markitdown') is None; "
        "assert all(shutil.which(n) is None for n in "
        "('pandoc', 'markitdown', 'pdftotext', 'hwp5txt', 'textutil'))"
    ))
    assert probe.returncode == 0
    source, vault = tmp_path / "source", tmp_path / "vault"
    # Signature fixtures exercise the no-converter branch, not document parsing.
    samples = {"document.docx": b"PK\x03\x04office-fixture", "paper.pdf": b"%PDF-1.4\nfixture\n%%EOF",
               "legacy.hwp": b"HWP fixture", "unknown.bin": b"\x00\xff\x01fixture",
               "page.html": "<html><body><h1>제목</h1><p>HTML 본문</p></body></html>"}
    for name, data in samples.items():
        put(source / name, data)
    before = snapshot(source)
    result = ingest(cli, source, vault)
    assert "신규 5 / 중복스킵 0 / 실패 0 / 스텁 4" in result.stderr
    rows = {Path(row["source"]).name: row for row in ledger_rows(vault)}
    methods = {"document.docx": "docx-stub", "paper.pdf": "scanned-pdf-stub",
               "legacy.hwp": "hwp-stub", "unknown.bin": "binary-attach", "page.html": "html-strip"}
    assert {name: row["method"] for name, row in rows.items()} == methods
    for name, row in rows.items():
        text = (vault / row["note"]).read_text()
        if name == "page.html":
            assert "제목" in text and "HTML 본문" in text and "<html>" not in text
            continue
        attachment, = (vault / "_attachments").glob(f'{row["hash"][:8]}_*')
        assert attachment.read_bytes() == (source / name).read_bytes()
        assert f"[[{attachment.name}]]" in text
    report, = (vault / "_meta/reports").glob("ingest-*.md")
    assert "hwp5txt 미설치" in report.read_text()
    assert "markitdown-py 없음" in report.read_text()
    assert "태그 제거 폴백" in report.read_text()
    assert "깨진 첨부 참조: 0" in cli("verify", "--vault", vault).stdout
    assert snapshot(source) == before


def test_large_text_is_truncated_but_original_is_attached(cli, tmp_path):
    source, vault = tmp_path / "source", tmp_path / "vault"
    path = put(source / "long.txt", "한" * 500_001)
    before = snapshot(source)
    result = ingest(cli, source, vault, "--max-file-mb", 2, "--max-attach-mb", 2)
    assert "잘림 1" in result.stderr
    row, = ledger_rows(vault)
    text = (vault / row["note"]).read_text()
    assert "한" * 500_000 in text
    assert "한" * 500_001 not in text
    assert "본문이 길어 잘렸습니다" in text
    attached, = (vault / "_attachments").iterdir()
    assert attached.read_bytes() == path.read_bytes()
    assert f"[[{attached.name}]]" in text
    cli("verify", "--vault", vault)
    assert snapshot(source) == before


def test_collisions_preserve_existing_notes_including_hash_suffixes(cli, tmp_path):
    source, vault = tmp_path / "source", tmp_path / "vault"
    path = put(source / "same.txt", "새 노트의 내용")
    hash8 = hashlib.sha256(path.read_bytes()).hexdigest()[:8]
    note_dir = vault / "00_Inbox/first"
    existing = [put(note_dir / name, f"사용자 기존 노트 {index}") for index, name in enumerate(
        ["same.md", f"same ({hash8}).md", f"same ({hash8}-2).md"])]
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_ctime_ns) for p in existing}
    ingest(cli, source, vault)
    row, = ledger_rows(vault)
    assert Path(row["note"]).name == f"same ({hash8}-3).md"
    assert "새 노트의 내용" in (vault / row["note"]).read_text()
    assert len(note_paths(vault)) == 4
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_ctime_ns) for p in existing} == before


@pytest.mark.parametrize("relationship", ["same", "vault-in-source", "source-in-vault", "alias"])
@pytest.mark.parametrize("override", [False, True])
def test_overlapping_paths_are_rejected_before_writing(cli, tmp_path, relationship, override):
    root = tmp_path / "tree"
    source = root / "source" if relationship == "source-in-vault" else root
    vault = root / "vault" if relationship == "vault-in-source" else root
    put(source / "input.txt", "보존할 원본")
    if relationship == "alias":
        vault = tmp_path / "alias"
        vault.symlink_to(source, target_is_directory=True)
    before = snapshot(tmp_path)
    result = ingest(cli, source, vault, *(["--allow-protected"] if override else []), code=1)
    assert "소스와 볼트가 중첩됨" in result.stderr
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("marker", [".sb-protected", "schema/CLAUDE.md", "policy/LOCK"])
def test_protected_vaults_are_rejected_before_writing(cli, tmp_path, marker):
    source, vault = tmp_path / "source", tmp_path / "vault"
    put(source / "input.txt", "원본")
    put(vault / marker, "marker")
    before = snapshot(tmp_path)
    environment = {"SB_PROTECT_MARKERS": marker} if marker == "policy/LOCK" else {}
    result = ingest(cli, source, vault, env=environment, code=1)
    assert "보호 마커" in result.stderr and marker in result.stderr
    assert snapshot(tmp_path) == before


def test_explicit_protected_vault_override(cli, tmp_path):
    source, vault = tmp_path / "source", tmp_path / "vault"
    put(source / "input.txt", "원본")
    marker = put(vault / ".sb-protected", "marker")
    ingest(cli, source, vault, "--allow-protected")
    assert len(ledger_rows(vault)) == 1
    assert marker.read_text() == "marker"


@pytest.mark.parametrize("existing", [False, True], ids=["new-vault", "existing-vault"])
@pytest.mark.xfail(reason="dry-run scaffolds the vault and writes a report", **KNOWN_BUG)
def test_dry_run_writes_nothing(cli, tmp_path, existing):
    source, vault = tmp_path / "source", tmp_path / "vault"
    put(source / "input.txt", "원본")
    if existing:
        ingest(cli, source, vault)
        put(source / "new.txt", "아직 옮기지 않은 글")
    before = snapshot(tmp_path)
    result = ingest(cli, source, vault, "--dry-run", batch="preview")
    assert "(dry-run)" in result.stderr
    assert snapshot(tmp_path) == before


@pytest.mark.parametrize("terminated", [
    True,
    pytest.param(False, marks=pytest.mark.xfail(
        reason="unterminated corrupt ledger tail swallows the next appended row", **KNOWN_BUG)),
], ids=["bad-line-with-newline", "torn-final-line"])
def test_corrupt_ledger_tail_keeps_valid_rows_and_allows_idempotent_append(
    cli, tmp_path, terminated,
):
    source, vault = tmp_path / "source", tmp_path / "vault"
    put(source / "first.txt", "첫 번째 내용")
    ingest(cli, source, vault)
    first_row, = ledger_rows(vault)
    original_note = vault / first_row["note"]
    original_bytes = original_note.read_bytes()
    ledger = vault / "_meta/ingest-ledger.jsonl"
    with ledger.open("ab") as stream:
        stream.write(b'{"hash":' + (b"\n" if terminated else b""))
    put(source / "second.txt", "두 번째 내용")
    result = ingest(cli, source, vault, batch="after-tail")
    assert "신규 1 / 중복스킵 1 / 실패 0" in result.stderr
    assert original_note.read_bytes() == original_bytes
    assert len(note_paths(vault)) == 2
    before = snapshot(vault / "00_Inbox")
    ingest(cli, source, vault, batch="retry")
    assert snapshot(vault / "00_Inbox") == before
    assert "노트 수: 2 / 원장 항목: 2" in cli("verify", "--vault", vault).stdout


@pytest.mark.parametrize("damage", ["missing-note", "missing-attachment"])
def test_verify_fails_for_missing_notes_or_attachment_targets(cli, tmp_path, damage):
    source, vault = tmp_path / "source", tmp_path / "vault"
    put(source / "payload.bin", b"\x00\xffbinary")
    ingest(cli, source, vault)
    cli("verify", "--vault", vault)
    row, = ledger_rows(vault)
    if damage == "missing-note":
        (vault / row["note"]).unlink()
        expected = "원장에 있으나 노트 없음: 1"
    else:
        attachment, = (vault / "_attachments").iterdir()
        attachment.unlink()
        expected = "깨진 첨부 참조: 1"
    checked = cli("verify", "--vault", vault, code=1)
    assert expected in checked.stdout
    assert any(expected in p.read_text() for p in (vault / "_meta/reports").glob("verify-*.md"))


@pytest.mark.parametrize("argument", ["--dest", "--batch"])
@pytest.mark.xfail(reason="dest/batch traversal can write notes inside the source", **KNOWN_BUG)
def test_output_path_must_not_escape_vault_into_source(cli, tmp_path, argument):
    source, vault = tmp_path / "source", tmp_path / "vault"
    put(source / "input.txt", "원본 폴더에 쓰면 안 됨")
    before = snapshot(source)
    value = "../source" if argument == "--dest" else "../../source"
    result = ingest(cli, source, vault, argument, value, code=None)
    assert snapshot(source) == before
    assert result.returncode != 0
