"""CLI integration tests; all notes and patch files live under pytest's tmp_path.

Known data-preservation defects are strict xfails with the desired behavior as
the assertion. Run with --runxfail to reproduce them as ordinary failures.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
FIXED_TIME = "2026-12-29T12:00:00+09:00"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def write_jsonl(path, rows):
    return write(path, "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    return root


@pytest.fixture
def cli(vault, tmp_path):
    def run(command, *options, code=0, fixed_time=False):
        if fixed_time:
            # Exercise the real parser/dispatch in a fresh process, freezing only
            # the clock so MOC byte comparisons do not depend on wall-clock time.
            bootstrap = (
                "import sys; sys.path.insert(0, sys.argv.pop(1)); "
                "import sb_engine, sb_organize; "
                f"sb_engine.now_iso = sb_organize.now_iso = lambda: {FIXED_TIME!r}; "
                "raise SystemExit(sb_engine.main() or 0)"
            )
            args = [sys.executable, "-B", "-c", bootstrap, str(SCRIPTS)]
        else:
            args = [sys.executable, "-B", str(SCRIPTS / "sb_engine.py")]
        result = subprocess.run(
            [*args, command, "--vault", str(vault), *map(str, options)],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        assert result.returncode == code, result.stdout + result.stderr
        return result

    return run


def patch_file(tmp_path, *rows):
    return write_jsonl(tmp_path / "patches.jsonl", rows)


@pytest.mark.parametrize(
    ("lists", "merged"),
    [
        (
            'tags: ["keep", "ingest/batch"]\naliases: ["원래 이름"]\n',
            'tags: ["keep", "ingest/batch", "topic/새것"]\n'
            'aliases: ["원래 이름", "새 이름"]\n',
        ),
        (
            'tags:\n  - "keep"\n  - "ingest/batch"\naliases:\n  - "원래 이름"\n',
            'tags:\n  - "keep"\n  - "ingest/batch"\n  - "topic/새것"\n'
            'aliases:\n  - "원래 이름"\n  - "새 이름"\n',
        ),
        (
            "",
            'tags:\n  - "keep"\n  - "topic/새것"\n'
            'aliases:\n  - "원래 이름"\n  - "새 이름"\n',
        ),
    ],
    ids=["flow", "block", "absent"],
)
def test_enrichment_changes_only_requested_fields_and_status(vault, tmp_path, cli, lists, merged):
    prefix = (
        "---\n# 사용자 주석  \n"
        "title: '따옴표와  공백' # 그대로\n"
        "custom:\n  nested: [1, '둘']\n"
        "description: |\n  첫 줄  \n  둘째 줄\n\n"
    )
    body = '\n# 원문  \n\n자료구조는 `코드`와 [[기존 링크]]를 쓴다.\n끝  '
    original = prefix + lists + 'summary: "이전"\nstatus: raw\n---\n' + body
    note = write(vault / "00_Inbox/batch/노트.md", original)
    untouched = write(vault / "다른 노트.md", "다른 글\n").read_bytes()
    patches = patch_file(tmp_path, {
        "note": "00_Inbox/batch/노트.md", "summary": '새 요약: "인용"\n다음 줄',
        "tags_add": ["keep", "topic/새것"], "aliases_add": ["원래 이름", "새 이름"],
    })
    cli("apply-enrichment", "--patches", patches)
    scalars = 'summary: "새 요약: \\"인용\\"\\n다음 줄"\nstatus: "enriched"\n'
    expected = prefix + (merged + scalars if lists else scalars + merged) + "---\n" + body
    assert note.read_bytes() == expected.encode("utf-8")
    assert (vault / "다른 노트.md").read_bytes() == untouched
    once = snapshot(vault)
    cli("apply-enrichment", "--patches", patches)
    assert snapshot(vault) == once


@pytest.mark.parametrize(
    ("bad_patch", "message"),
    [
        ({}, "note 누락"),
        ({"note": "없는.md"}, "노트 없음"),
        ({"note": "../outside.md"}, "볼트 밖 경로"),
        ({"summary": 3}, "summary는"),
        ({"summary": "가" * 501}, "summary는"),
        ({"tags_add": "tag"}, "tags_add는"),
        ({"tags_add": [3]}, "tags_add는"),
        ({"tags_add": ["bad tag"]}, "허용되지 않는 문자"),
        ({"aliases_add": [None]}, "aliases_add는"),
        ({"para": "unknown"}, "para는"),
        ({"note": "auto.md"}, "sb_auto"),
        ({"note": "plain.md"}, "frontmatter 없음"),
    ],
    ids=["missing-note-key", "missing-file", "traversal", "summary-type", "summary-length",
         "tags-not-list", "tag-not-string", "invalid-tag", "alias-not-string", "para",
         "auto-note", "no-frontmatter"],
)
def test_invalid_patches_are_rejected_without_writes(vault, tmp_path, cli, bad_patch, message):
    write(vault / "note.md", "---\ntitle: 원본\n---\n본문\n")
    write(vault / "auto.md", "---\nsb_auto: true\n---\n구조\n")
    write(vault / "plain.md", "머리말 없는 글\n")
    outside = write(tmp_path / "outside.md", "---\ntitle: 밖\n---\n보호\n")
    row = {"note": "note.md", "summary": "바뀌면 안 됨", **bad_patch} if bad_patch else {}
    patches = patch_file(tmp_path, row)
    before, outside_before = snapshot(vault), outside.read_bytes()
    result = cli("apply-enrichment", "--patches", patches, code=1)
    assert message in result.stderr
    assert "실패 1" in result.stderr
    assert "Traceback" not in result.stderr
    assert snapshot(vault) == before
    assert outside.read_bytes() == outside_before


@pytest.mark.parametrize("absolute", [False, True], ids=["symlink", "absolute"])
def test_paths_outside_vault_are_rejected(vault, tmp_path, cli, absolute):
    outside = write(tmp_path / "outside.md", "---\ntitle: 밖\n---\n본문\n")
    if absolute:
        name = str(outside)
    else:
        (vault / "escape.md").symlink_to(outside)
        name = "escape.md"
    before = outside.read_bytes()
    patches = patch_file(tmp_path, {"note": name, "summary": "금지"})
    result = cli("apply-enrichment", "--patches", patches, code=1)
    assert "볼트 밖 경로" in result.stderr
    assert outside.read_bytes() == before


def test_malformed_json_is_reported_and_later_valid_patch_still_applies(vault, tmp_path, cli):
    note = write(vault / "note.md", "---\ntitle: 원본\n---\n본문\n")
    patches = write(tmp_path / "patches.jsonl", '\n{broken json}\n' + json.dumps({
        "note": "note.md", "summary": "정상 요약",
    }, ensure_ascii=False) + "\n")
    result = cli("apply-enrichment", "--patches", patches, code=1)
    assert "2행: JSON 오류" in result.stderr
    assert "적용 1" in result.stderr and "실패 1" in result.stderr
    assert note.read_bytes() == (
        '---\ntitle: 원본\nsummary: "정상 요약"\nstatus: "enriched"\n---\n본문\n'
    ).encode("utf-8")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="JSON 객체가 아닌 줄에서 .get 예외로 중단")
@pytest.mark.parametrize("row", [None, [], "문자열", 7], ids=["null", "array", "string", "number"])
def test_non_object_json_is_reported_and_does_not_abort(vault, tmp_path, cli, row):
    note = write(vault / "note.md", "---\ntitle: 원본\n---\n본문\n")
    patches = patch_file(tmp_path, row, {"note": "note.md", "summary": "정상"})
    result = cli("apply-enrichment", "--patches", patches, code=1)
    assert "Traceback" not in result.stderr
    assert "1행:" in result.stderr and "실패 1" in result.stderr
    assert 'summary: "정상"' in note.read_text(encoding="utf-8")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="read_text/write_text가 CRLF를 LF로 바꿈")
def test_enrichment_preserves_crlf_outside_edited_fields(vault, tmp_path, cli):
    note = write(vault / "note.md", "---\r\ntitle: '원문'  \r\n---\r\n본문  \r\n끝")
    patches = patch_file(tmp_path, {"note": "note.md", "summary": "요약"})
    cli("apply-enrichment", "--patches", patches)
    assert note.read_bytes() == (
        '---\r\ntitle: \'원문\'  \r\nsummary: "요약"\r\n'
        'status: "enriched"\r\n---\r\n본문  \r\n끝'
    ).encode("utf-8")


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="summary 키만 교체하고 이전 블록 스칼라 줄을 남김")
def test_replacing_multiline_summary_removes_only_old_value(vault, tmp_path, cli):
    note = write(vault / "note.md", "---\ntitle: 원문\nsummary: |\n  옛 요약\n  둘째 줄\n"
                 "custom: '유지' # 주석\n---\n본문\n")
    patches = patch_file(tmp_path, {"note": "note.md", "summary": "새 요약"})
    cli("apply-enrichment", "--patches", patches)
    assert note.read_bytes() == (
        '---\ntitle: 원문\nsummary: "새 요약"\ncustom: \'유지\' # 주석\n'
        'status: "enriched"\n---\n본문\n'
    ).encode("utf-8")


def test_moves_update_only_ledger_path_and_keep_body(vault, tmp_path, cli):
    relative = "00_Inbox/batch/sub/노트.md"
    source = write(vault / relative, "---\ntitle: 원문\n---\n본문  \n")
    entry = {"hash": "digest", "note": relative, "batch": "batch", "custom": "보존"}
    ledger = write_jsonl(vault / "_meta/ingest-ledger.jsonl", [entry])
    patches = patch_file(tmp_path, {"note": relative, "para": "resources"})
    result = cli("apply-enrichment", "--patches", patches, "--with-moves")
    target = "30_Resources/batch/sub/노트.md"
    assert "이동 1" in result.stderr
    assert not source.exists()
    assert (vault / target).read_bytes() == (
        '---\ntitle: 원문\npara: "resources"\nstatus: "enriched"\n---\n본문  \n'
    ).encode("utf-8")
    assert [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()] == [
        {**entry, "note": target}
    ]
    assert not ledger.with_suffix(".jsonl.tmp").exists()


def test_move_collision_does_not_overwrite_destination(vault, tmp_path, cli):
    relative = "00_Inbox/batch/sub/같은 이름.md"
    source = write(vault / relative, "---\ntitle: 원본\n---\n이동할 본문\n")
    target = write(vault / "30_Resources/batch/sub/같은 이름.md", "기존 사용자 글  \n")
    target_before = target.read_bytes()
    entry = {"hash": "digest", "note": relative, "batch": "batch"}
    ledger = write_jsonl(vault / "_meta/ingest-ledger.jsonl", [entry])
    ledger_before = ledger.read_bytes()
    patches = patch_file(tmp_path, {"note": relative, "para": "resources"})
    result = cli("apply-enrichment", "--patches", patches, "--with-moves")
    assert "대상 존재" in result.stderr and "이동 0" in result.stderr
    assert source.read_bytes() == (
        '---\ntitle: 원본\npara: "resources"\nstatus: "enriched"\n---\n이동할 본문\n'
    ).encode("utf-8")
    assert target.read_bytes() == target_before
    assert ledger.read_bytes() == ledger_before
    once = snapshot(vault)
    cli("apply-enrichment", "--patches", patches, "--with-moves")
    assert snapshot(vault) == once


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="이동 뒤 원래 note 경로가 없어 같은 패치 재실행은 실패")
def test_successful_move_can_be_replayed(vault, tmp_path, cli):
    relative = "00_Inbox/batch/노트.md"
    write(vault / relative, "---\ntitle: 원본\n---\n본문\n")
    write_jsonl(vault / "_meta/ingest-ledger.jsonl", [{"hash": "digest", "note": relative}])
    patches = patch_file(tmp_path, {"note": relative, "para": "resources"})
    cli("apply-enrichment", "--patches", patches, "--with-moves")
    once = snapshot(vault)
    cli("apply-enrichment", "--patches", patches, "--with-moves")
    assert snapshot(vault) == once


def test_queue_filters_notes_limits_excerpts_and_never_edits_notes(vault, tmp_path, cli):
    body = " 첫 줄\n\n둘째\t줄 " + "긴글 " * 300
    write(vault / "00_Inbox/batch/a.md", '---\ntitle: "한글 제목"\ntags: [ingest/batch, type/md]\n---\n' + body)
    write(vault / "00_Inbox/batch/b.md", "---\ntags:\n  - ingest/batch\n---\n짧은 본문\n")
    write(vault / "00_Inbox/batch/done.md", "---\ntags: [ingest/batch]\nsummary: 완료\n---\n본문\n")
    write(vault / "00_Inbox/batch/auto.md", "---\ntags: [ingest/batch]\nsb_auto: true\n---\n본문\n")
    write(vault / "other.md", "---\ntags: [ingest/other]\n---\n다른 배치\n")
    write(vault / "plain.md", "머리말 없는 본문\n")
    for folder in ("_meta", "_attachments"):
        write(vault / folder / "hidden.md", "---\ntags: [ingest/batch]\n---\n제외\n")
    write(vault / ".hidden.md", "---\ntags: [ingest/batch]\n---\n제외\n")
    (vault / "invalid.md").write_bytes(b"\xff\xfe")
    before = snapshot(vault)
    out = tmp_path / "out/queue.jsonl"
    cli("enrich-queue", "--batch", "batch", "--out", out)
    rows = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert rows == [
        {"note": "00_Inbox/batch/a.md", "title": "한글 제목", "type": "md",
         "excerpt": " ".join(body.split())[:600]},
        {"note": "00_Inbox/batch/b.md", "title": "b", "type": "", "excerpt": "짧은 본문"},
    ]
    once = out.read_bytes()
    cli("enrich-queue", "--batch", "batch", "--out", out)
    assert out.read_bytes() == once
    cli("enrich-queue", "--batch", "batch", "--limit", 1, "--out", out)
    assert [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()] == rows[:1]
    assert snapshot(vault) == before
    cli("enrich-queue")
    default_out = vault / "_meta/enrich-queue.jsonl"
    all_rows = [json.loads(line) for line in default_out.read_text(encoding="utf-8").splitlines()]
    assert {row["note"] for row in all_rows} == {
        "00_Inbox/batch/a.md", "00_Inbox/batch/b.md", "other.md", "plain.md",
    }
    assert snapshot(vault) == {**before, "_meta/enrich-queue.jsonl": default_out.read_bytes()}


def test_moc_preserves_user_text_and_lists_only_live_notes(vault, cli):
    pre = "---\ntitle: '내 Home' # 주석  \ncustom: [가, 나]\n---\n\n# 내 글  \n\n"
    post = "\n\n## 손으로 쓴 꼬리\n끝  \n"
    home = write(vault / "Home.md", pre + "<!-- sb:auto:start -->\n낡은 내용\n<!-- sb:auto:end -->" + post)
    paths = ["00_Inbox/batch/z/나.md", "00_Inbox/batch/a/가.md", "00_Inbox/batch/루트.md"]
    for path in paths:
        write(vault / path, "---\nsummary: 한 줄 요약\n---\n원문  \n")
    write_jsonl(vault / "_meta/ingest-ledger.jsonl", [
        {"hash": str(i), "note": path} for i, path in enumerate([*paths, "00_Inbox/batch/없는.md"])
    ])
    before = snapshot(vault)
    cli("moc", fixed_time=True)
    content = home.read_text(encoding="utf-8")
    assert content.startswith(pre + "<!-- sb:auto:start -->\n")
    assert content.endswith("<!-- sb:auto:end -->" + post)
    assert "낡은 내용" not in content
    assert "- [[batch MOC]] — 노트 3개" in content
    assert "- [[00_Inbox]] — 노트 3개" in content
    moc = (vault / "00_Inbox/batch/batch MOC.md").read_text(encoding="utf-8")
    assert 'title: "batch MOC"' in moc and 'sb_auto: "true"' in moc
    assert "## (루트)" in moc and "## a" in moc and "## z" in moc
    assert moc.index("## (루트)") < moc.index("## a") < moc.index("## z")
    for path in paths:
        rel = Path(path)
        assert f"- [[{rel.with_suffix('')}|{rel.stem}]] — 한 줄 요약" in moc
        assert (vault / path).read_bytes() == before[path]
    assert "없는" not in moc
    assert (vault / "_meta/ingest-ledger.jsonl").read_bytes() == before["_meta/ingest-ledger.jsonl"]
    once = snapshot(vault)
    cli("moc", fixed_time=True)
    assert snapshot(vault) == once


def test_moc_creates_home_and_honors_batch_filter(vault, cli):
    paths = ["00_Inbox/first/가.md", "00_Inbox/second/나.md"]
    for path in paths:
        write(vault / path, "본문\n")
    write_jsonl(vault / "_meta/ingest-ledger.jsonl", [
        {"hash": str(i), "note": path} for i, path in enumerate(paths)
    ])
    cli("moc", "--batch", "first", fixed_time=True)
    assert (vault / "00_Inbox/first/first MOC.md").exists()
    assert not (vault / "00_Inbox/second/second MOC.md").exists()
    home = (vault / "Home.md").read_text(encoding="utf-8")
    assert 'title: "Home"' in home and 'sb_auto: "true"' in home
    assert "[[first MOC]]" in home and "second" not in home
    once = snapshot(vault)
    cli("moc", "--batch", "first", fixed_time=True)
    assert snapshot(vault) == once


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="자동 블록 없는 Home에 rstrip()을 적용해 사용자 공백 삭제")
def test_moc_appending_first_block_keeps_existing_trailing_whitespace(vault, cli):
    original = "---\ntitle: 내 글\n---\n마지막 줄  \n\n"
    home = write(vault / "Home.md", original)
    cli("moc", fixed_time=True)
    assert home.read_bytes().startswith(original.encode("utf-8"))


def link_target(vault, title="자료구조"):
    return write(vault / f"targets/{title}.md", f"---\ntitle: {title}\n---\n대상 본문\n")


@pytest.mark.parametrize("protected", [
    "```python\n자료구조\n```", "`자료구조`", "[[자료구조]]", "[[자료구조|표시]]",
    "![[자료구조]]", "[자료구조](https://example.test/자료구조)",
    "![자료구조](image.png)", "https://example.test/자료구조", "http://example.test/자료구조?q=1",
], ids=["fenced-code", "inline-code", "wikilink", "alias-link", "embed", "markdown-link",
        "image", "https-url", "http-url"])
def test_autolink_preserves_protected_text_and_frontmatter(vault, cli, protected):
    target = link_target(vault)
    target_before = target.read_bytes()
    header = "---\ntitle: '자료구조' # 유지  \ntags: [ingest/batch]\ncustom: 자료구조\n---\n"
    original = header + protected + "\n\n일반 문장: 자료구조.\n끝  \n"
    note = write(vault / "00_Inbox/batch/source.md", original)
    before = snapshot(vault)
    cli("autolink", "--batch", "batch")
    assert snapshot(vault) == before  # default is a dry run
    cli("autolink", "--batch", "batch", "--apply")
    expected = header + protected + "\n\n일반 문장: [[자료구조]].\n끝  \n"
    assert note.read_bytes() == expected.encode("utf-8")
    assert target.read_bytes() == target_before
    once = snapshot(vault)
    cli("autolink", "--batch", "batch", "--apply")
    assert snapshot(vault) == once


@pytest.mark.parametrize("token", [
    "자료구조는", "자료구조를", "자료구조와", "자료구조의", "자료구조에서",
    "자료구조로", "자료구조가", "앞자료구조", "자료구조론", "A자료구조", "자료구조2",
], ids=["neun", "reul", "wa", "ui", "eseo", "ro", "ga", "prefix", "suffix", "latin", "digit"])
def test_autolink_does_not_split_korean_particles_or_larger_words(vault, cli, token):
    link_target(vault)
    original = f"---\ntags: [ingest/batch]\n---\n{token}\n(자료구조)\n"
    note = write(vault / "source.md", original)
    cli("autolink", "--apply")
    assert note.read_bytes() == original.replace("(자료구조)", "([[자료구조]])").encode("utf-8")


def test_autolink_scope_duplicates_self_links_and_longest_title(vault, cli):
    link_target(vault)
    link_target(vault, "자료구조 설계")
    for folder in ("one", "two"):
        write(vault / folder / "중복제목.md", "---\ntags: [ingest/batch]\n---\n중복제목\n")
    for title in ("1234", "readme", "짧음"):
        link_target(vault, title)
    body = "자료구조 설계, 자료구조, 중복제목, 1234, readme, 짧음\n"
    source = write(vault / "source.md", "---\ntags: [ingest/batch]\n---\n" + body)
    hand = write(vault / "hand.md", body)
    other = write(vault / "other.md", "---\ntags: [ingest/other]\n---\n" + body)
    auto = write(vault / "auto.md", "---\nsb_auto: true\n---\n" + body)
    home = write(vault / "Home.md", body)
    moc = write(vault / "batch MOC.md", body)
    before = snapshot(vault)
    cli("autolink", "--batch", "batch", "--max-links", 1, "--apply")
    assert source.read_bytes() == before["source.md"].replace(
        "자료구조 설계,".encode(), "[[자료구조 설계]],".encode(), 1,
    )
    for path, content in before.items():
        if path != "source.md":
            assert (vault / path).read_bytes() == content
    cli("autolink", "--all-notes", "--apply")
    for note in (hand, other):
        assert "[[자료구조 설계]], [[자료구조]], 중복제목, 1234, readme, 짧음" in note.read_text(encoding="utf-8")
    for note in (auto, home, moc):
        assert note.read_bytes() == before[str(note.relative_to(vault))]


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="used가 실행마다 초기화되어 반복 언급을 재실행 때 추가 링크")
def test_autolink_repeated_mentions_are_idempotent(vault, cli):
    link_target(vault)
    note = write(vault / "source.md", "---\ntags: [ingest/batch]\n---\n자료구조, 자료구조.\n")
    cli("autolink", "--apply")
    assert note.read_text(encoding="utf-8").endswith("[[자료구조]], 자료구조.\n")
    once = snapshot(vault)
    cli("autolink", "--apply")
    assert snapshot(vault) == once


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="물결표 울타리/들여쓴 코드 블록을 보호하지 않음")
@pytest.mark.parametrize("block", ["~~~text\n자료구조\n~~~", "    자료구조"], ids=["tilde-fence", "indented-code"])
def test_autolink_preserves_other_markdown_code_blocks(vault, cli, block):
    link_target(vault)
    original = "---\ntags: [ingest/batch]\n---\n\n" + block + "\n"
    note = write(vault / "source.md", original)
    cli("autolink", "--apply")
    assert note.read_bytes() == original.encode("utf-8")
