<div align="center">

# 🧠 Obsidian Second Brain

**폴더째 던지면, 세컨드 브레인이 됩니다.**

PDF · Word · Excel · PowerPoint · HWP(한글) · HTML · CSV · 이미지가 뒤섞인 폴더를
통째로 Markdown 변환해 [Obsidian](https://obsidian.md) 볼트로 만드는 대량 인제스트 엔진

[![Python](https://img.shields.io/badge/Python-3.8%2B-3776AB?logo=python&logoColor=white)](https://www.python.org)
[![Dependencies](https://img.shields.io/badge/dependencies-zero-brightgreen)](#설치)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Claude Code Skill](https://img.shields.io/badge/Claude%20Code-Skill-D97757)](#claude-code-스킬로-쓰기)

*Turn any folder of mixed files (PDF, Office, HWP, images…) into a clean Obsidian vault —
zero-dependency Python, idempotent, source-untouched. Korean-first, works anywhere.*

</div>

---

## 왜 만들었나

세컨드 브레인을 시작하는 가장 큰 벽은 "이미 쌓여 있는 수천 개의 파일"입니다. 하나씩 열어 옮기다 포기하는 게 보통이죠. 이 도구는 그 첫 이사를 자동화합니다 — 창고의 짐을 하나하나 열어 내용을 문서화하고, 라벨을 붙여 서재 입고 선반(`00_Inbox`)에 꽂고, 서재 지도(MOC)까지 그려 줍니다. **원래 창고의 짐은 절대 건드리지 않습니다.**

## 특징

- **제로 의존성** — Python 3.8+ 표준 라이브러리만. `pip install` 없이 바로 실행
- **멱등(idempotent)** — content-hash 원장으로 재실행해도 중복 0. 소스가 늘면 늘어난 만큼만 추가
- **원본 불변** — 소스는 읽기만. 볼트도 additive(기존 노트를 절대 덮어쓰지 않음)
- **한국어 친화** — CP949/EUC-KR 자동 감지, 한글 파일명 NFC 정규화(자소분리 방지), HWP/HWPX 지원
- **시크릿 방어선** — `id_rsa`·`*.pem`·`credentials*`·`*.env`·숨김 파일 자동 제외
- **우아한 성능 저하** — 변환기가 없으면 폴백으로, 그마저 없으면 원본 첨부 스텁으로. 배치는 절대 죽지 않고 전부 보고서에 남습니다
- **PARA 구조** — Inbox 스테이징 → (선택) LLM 분류로 Projects/Areas/Resources/Archive 승격

## 설치

```bash
git clone https://github.com/qjc-office/obsidian-second-brain.git
cd obsidian-second-brain
```

끝입니다. 변환 품질을 높이려면 (선택):

| 도구 | 담당 포맷 | 설치 (macOS 예시) |
|------|-----------|-------------------|
| [markitdown](https://github.com/microsoft/markitdown) | docx · pptx · xlsx · epub · ipynb | `pip install markitdown` |
| pdftotext (poppler) | PDF | `brew install poppler` |
| pandoc | docx · html 폴백 | `brew install pandoc` |
| [pyhwp](https://github.com/mete0r/pyhwp) | HWP(한글 5.0) | `pip install pyhwp` |
| textutil | doc · rtf | macOS 내장 |

없어도 됩니다 — 텍스트·CSV·JSON·HTML·코드는 자체 변환되고, 나머지는 원본 첨부로 보존됩니다.

## 빠른 시작

```bash
ENGINE=scripts/sb_engine.py

# ① 미리보기 — 뭐가 몇 개 있고 뭐가 제외되는지 (쓰기 0)
python3 $ENGINE scan --source ~/내자료폴더

# ② 인제스트 — 변환 + 볼트 생성 (재실행해도 중복 0)
python3 $ENGINE ingest --source ~/내자료폴더 --vault ~/Documents/SecondBrain

# ③ 목차 + 무결성 검증
python3 $ENGINE moc    --vault ~/Documents/SecondBrain
python3 $ENGINE verify --vault ~/Documents/SecondBrain
```

Obsidian에서 `~/Documents/SecondBrain`을 **Open folder as vault**로 열면 완성입니다.

## 파이프라인

```mermaid
flowchart LR
    A["📁 소스 폴더<br/>(불변)"] --> B[scan<br/>인벤토리]
    B --> C[ingest<br/>변환 + 멱등 원장]
    C --> D["00_Inbox/배치/<br/>frontmatter 노트"]
    D --> E[moc<br/>목차 + Home]
    E --> F[verify<br/>무결성 검증]
    D -.선택.-> G[enrich-queue → LLM<br/>요약·태그·PARA 분류]
    G -.-> H[apply-enrichment<br/>검증 후 적용 + 승격 이동]
    D -.선택.-> I[autolink<br/>위키링크 자동 연결]
```

LLM 보강은 2-Layer 계약입니다: **LLM은 patches.jsonl(제안)만 쓰고, 엔진이 검증 후 적용**합니다. LLM이 볼트를 직접 수정하는 일은 없습니다.

```json
{"note": "00_Inbox/b1/문서.md", "summary": "한 줄 요약", "tags_add": ["topic/계약"], "para": "resources"}
```

## 지원 포맷

| 분류 | 확장자 | 변환 방식 |
|------|--------|-----------|
| 마크다운·텍스트 | md, txt, log, org, rst, yaml, xml | 원문 보존 + frontmatter 병합 (인코딩 자동 감지) |
| 오피스 | docx, pptx, xlsx, odt, rtf, doc | markitdown → pandoc → textutil 폴백 체인 |
| PDF | pdf | pdftotext(-layout) → markitdown, 스캔본은 첨부 스텁 |
| 한글 | hwp, hwpx | hwp5txt / OWPML XML 직접 파싱 |
| 웹·전자책 | html, epub | markitdown → pandoc → 태그 제거 |
| 데이터 | csv, tsv, json, ipynb | Markdown 표 / 코드 펜스 (용량 캡) |
| 코드 | py, js, ts, sh, sql 등 | 언어 태그 코드 펜스 |
| 이미지·미디어 | png, jpg, heic, mp4, m4a 등 | `_attachments/` 복사 + 임베드 스텁 노트 |
| 아카이브 | zip, tar 등 | 변환 안 함 (보고서에 목록 — 풀어서 재실행) |

## 볼트 구조

```
SecondBrain/
├── 00_Inbox/260721-1430/        ← 배치별 착지 (소스 폴더 구조 미러)
│   ├── 회의록/기획안.md
│   └── 260721-1430 MOC.md       ← 배치 목차
├── 10_Projects/ 20_Areas/ 30_Resources/ 40_Archive/   ← PARA (enrich로 승격)
├── _attachments/                ← 원본 첨부 (해시 dedup)
├── _meta/
│   ├── ingest-ledger.jsonl      ← 멱등 원장
│   └── reports/                 ← 인제스트·검증 보고서
└── Home.md                      ← 자동 대시보드
```

노트마다 이런 frontmatter가 붙습니다 — Obsidian Properties·Dataview·Bases에서 바로 쿼리됩니다:

```yaml
---
title: "기획안"
tags: [ingest/260721-1430, type/docx]
created: "2026-07-21T10:35:39+09:00"
source: "…/회의록/기획안.docx"
source_hash: "sha256:9d97b04b…"
status: inbox
---
```

## 안전 설계

| 불변식 | 구현 |
|--------|------|
| 소스 원본 절대 불변 | 전 파이프라인에서 소스에 쓰기 경로 0 |
| 볼트 additive | 동명 충돌 시 해시+카운터 접미사 — 기존 노트 덮어쓰기 없음 |
| 멱등 재실행 | content-hash 원장 대조, 중복은 스킵 후 보고 |
| 시크릿 제외 | 파일명 패턴(id_rsa·pem·credentials·env 등) + 숨김 파일 차단 |
| 보호 볼트 | 볼트에 `.sb-protected` 파일을 두면 인제스트 차단 (`--allow-protected`로 강행) |
| 부분 실패 격리 | 파일 1개의 실패가 배치를 죽이지 않음 — 실패·경고·제외 전부 보고서에 |

> ⚠️ 파일명 기반 시크릿 제외는 방어선일 뿐입니다. 본문 안의 시크릿·개인정보까지 막지는 못하니, 민감 자료는 클라우드 동기화되지 않는 로컬 볼트로만 인제스트하세요.

## Claude Code 스킬로 쓰기

이 저장소는 그대로 [Claude Code](https://claude.com/claude-code) 스킬입니다:

```bash
ln -s "$(pwd)" ~/.claude/skills/second-brain
```

이후 Claude Code에서 *"이 폴더 세컨드브레인으로 볼트화해줘"* 라고 하면 스킬이 자동 발동해 scan → ingest → moc → verify → 보고까지 수행합니다. LLM 요약·PARA 분류(enrich)도 대화로 요청하면 됩니다.

## 설계 철학

- **Inbox 먼저, 분류는 나중** — 대량 인제스트에서 완벽한 사전 분류는 환상입니다. 무판단 착지 후 승격이 PARA의 실전 해석입니다.
- **원자 노트 자동 생성은 하지 않습니다** — Zettelkasten의 영구 노트는 사람의 재작성이 본질이라, 자동화하면 "반쯤 소화된 아이디어 더미"가 됩니다. 이 도구는 캡처·정리까지만 자동화합니다.
- **볼트는 그냥 폴더** — Obsidian 앱·플러그인·API 없이 파일시스템에 직접 씁니다. 앱이 꺼져 있어도, 다른 Markdown 도구로 갈아타도 데이터는 그대로입니다.

근거와 조사 요약은 [docs/DESIGN.md](docs/DESIGN.md)에 있습니다.

## 한계

- 스캔(이미지) PDF는 OCR하지 않습니다 — 첨부 스텁으로 보존되며, 필요하면 [ocrmypdf](https://github.com/ocrmypdf/OCRmyPDF)로 사전 처리하세요.
- 암호화 HWP·구형 HWP 3.x는 첨부 스텁으로 격리됩니다.
- 심링크는 따라가지 않습니다(루프 방지) — 스킵 목록이 보고서에 남습니다.
- iCloud 등 클라우드 동기화 폴더에 수천 파일을 한 번에 쓰면 동기화가 몰릴 수 있습니다. 로컬 볼트를 권장합니다.

## License

[MIT](LICENSE) © 2026 [QJC (Quantum Jump Club)](https://qjc.app)
