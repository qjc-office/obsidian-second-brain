---
name: second-brain
description: 대량 이기종 데이터(문서·PDF·오피스·HWP·이미지·폴더 통째)를 Markdown으로 변환해 Obsidian 세컨드 브레인 볼트로 일괄 인제스트할 때 사용한다. 트리거 — "세컨드브레인 만들어", "볼트화", "옵시디언으로 정리/변환", "대량 마크다운화", "자료 전부 옵시디언에", "PARA로 정리", "지식베이스로 변환". 제외 — 단건 노트 검색·편집(Obsidian REST API MCP), 전용 지식베이스·미팅 파이프라인이 관리하는 볼트(그 볼트는 마커로 자동 차단됨).
metadata:
  version: 1.0.0
---

# second-brain — 대량 데이터 → Obsidian 볼트 인제스트

> 비유: 이삿짐 정리 서비스다. 창고(소스 폴더)에 쌓인 온갖 짐(PDF·한글파일·오피스·이미지)을 하나하나 열어 내용을 문서화(Markdown)하고, 라벨(frontmatter)을 붙여 서재(볼트)의 입고 선반(00_Inbox)에 꽂은 뒤, 서재 지도(MOC)를 갱신한다. 원래 창고의 짐은 절대 건드리지 않는다.

## 0. 아키텍처 (역할 분리)

- **저장·멱등·이동은 결정론 엔진 전담** — LLM은 볼트 노트를 직접 Write/Edit 하지 않는다. 분류·요약은 patches.jsonl로만 산출하고 `apply-enrichment`가 검증 후 적용한다 ("LLM은 분류만, 저장은 엔진만").
- **파일시스템 직접 쓰기가 정공법** — 볼트=일반 폴더. Obsidian 앱·플러그인·MCP 불필요 (basic-memory·Reor가 검증한 패턴). 앱이 없어도, 실행 중이 아니어도 동작한다.
- 엔진: `scripts/sb_engine.py` (+ `sb_convert.py`, `sb_organize.py`). **Python 3.8+ 표준 라이브러리만 — pip 설치 불필요.** 변환기(markitdown·pandoc·pdftotext·hwp5txt·textutil·textutil)는 **있으면 쓰고 없으면 포맷별 폴백** — 하나도 없어도 텍스트·CSV·JSON·HTML·코드는 변환되고, 오피스/PDF/HWP는 원본 첨부 스텁으로 보존된다.

## 1. 대상 볼트 규칙

| 상황 | 처리 |
|------|------|
| 사용자가 볼트 경로 지정 | 그 경로 사용 (없으면 폴더 생성 + PARA 스캐폴드) |
| 새 세컨드 브레인 요청 | 사용자에게 볼트 위치 1회 확인 (기본 제안: `~/Documents/SecondBrain`) |
| 보호된 볼트 (`.sb-protected` 또는 `schema/CLAUDE.md` 마커 보유) | **엔진이 자동 차단** — 전용 파이프라인이 관리하는 볼트 보호. 의도 시 `--allow-protected` |
| 클라우드 동기화 폴더(iCloud/Dropbox/OneDrive) 내 볼트 | 가능하되 경고: 수천 파일 일괄 생성 시 동기화 폭주·중복 파일 위험 (로컬 볼트 권장) |

- 민감 데이터(개인정보·계약금액 등) 소스는 GitHub/클라우드 연동 볼트로 인제스트 금지 — 로컬 전용 볼트에만. 볼트에 `.sb-protected` 빈 파일을 두면 그 볼트로의 인제스트가 결정론적으로 차단된다.
- Obsidian 앱이 해당 볼트를 열고 있는 상태의 대량 인제스트는 인덱싱이 밀릴 수 있다 — 앱을 닫고 실행하거나, 완료 후 재시작 권장.

## 2. 표준 파이프라인

```bash
# 엔진 경로 — 스킬 배선 환경이면 심링크, 아니면 스킬 폴더의 scripts/sb_engine.py 직접 지정
ENGINE=~/.claude/skills/second-brain/scripts/sb_engine.py

# ① 인벤토리 미리보기 (쓰기 없음) — 결과를 사용자에게 요약 보고
python3 $ENGINE scan --source <소스폴더>

# ② 인제스트 (멱등 — 재실행 시 중복 0)
python3 $ENGINE ingest --source <소스폴더> --vault <볼트> [--batch 이름] [--dry-run]

# ③ MOC(배치 목차 + Home 대시보드) 생성 → ④ 무결성 검증 (의무)
python3 $ENGINE moc --vault <볼트>
python3 $ENGINE verify --vault <볼트>
```

- **verify는 스킵 불가** — ingest 후 반드시 실행하고 결과(실패·깨진 참조 수)를 보고에 포함한다. 증거 없는 "완료" 주장 금지.
- ingest 보고서(`_meta/reports/ingest-*.md`)의 실패·경고 목록을 확인하고, 실패 파일은 원인과 함께 사용자에게 보고.
- 산출 구조: `00_Inbox/<배치>/` 아래 소스 폴더 구조 미러 + `_meta/`(원장·보고서). 첨부가 필요한 파일(이미지·PDF·잘린 대용량)이 있을 때만 `_attachments/`가 생긴다. PARA 승격은 §4 보강에서.

## 3. 대량 배치 규율

- **파일 2,000개 이상 또는 총 1GB 이상**이면 오래 걸리므로 백그라운드 실행(`run_in_background`) + 진행 로그(stderr 100건마다) 모니터. 부하 관리 큐(예: qgate)가 있는 환경이면 그 heavy 슬롯 경유 — §7 참조.
- `--workers`(기본 4)는 변환 병렬도. 쓰기·원장은 단일 스레드 직렬(파일 락 불필요 설계)이라 안전.
- 스캔 PDF(텍스트 추출 실패)는 스텁+원본 첨부로 남는다. OCR이 필요하면 별도 작업(ocrmypdf)으로 안내만 하고 임의 실행하지 않는다.
- 대량 작업 전 `scan`으로 규모·시크릿 제외·심링크 누락을 먼저 확인하고 사용자에게 보고한다.

## 4. LLM 보강 (선택 — 2-Layer 계약)

사용자가 요약·태깅·PARA 분류를 원할 때만:

```bash
# ① 보강 대기 큐 추출 (summary 없는 노트)
python3 $ENGINE enrich-queue --vault <볼트> [--batch 이름] [--limit N]
```

② 큐(`_meta/enrich-queue.jsonl`)를 **20건 단위로 나눠 서브에이전트에 병렬 위임**(동시 ≤4). 각 에이전트는 슬라이스의 excerpt를 읽고 patches를 작성한다. 500건 이상이면 위임 전 규모·예상 비용을 사용자에게 보고.

patches.jsonl 행 스키마 (아래 5키만 유효, note 필수·나머지 선택 — 그 외 키는 무시). 파일 위치는 자유(예: 볼트 밖 작업 폴더 `patches.jsonl`), `--patches`로 경로 지정:
```json
{"note": "00_Inbox/<배치>/경로.md", "summary": "한 줄 요약(500자↓)", "tags_add": ["topic/주제"], "aliases_add": ["별칭"], "para": "projects|areas|resources|archive"}
```

```bash
# ③ 결정론 적용 (검증: 노트 존재·경로 탈출·타입·태그 문자) — --with-moves면 PARA 폴더로 이동+원장 갱신
python3 $ENGINE apply-enrichment --vault <볼트> --patches <파일> [--with-moves]
# ④ 이동했으면 moc 재생성 + verify 재실행 (의무)
```

- summary는 검색용 기능 메타데이터다(마케팅 카피 아님 — copywriting 위임 대상 아님).
- para 분류 기준: 진행 중 작업=projects, 지속 책임 영역=areas, 참고 자료=resources, 완료·비활성=archive. 애매하면 resources.

## 5. 위키링크 자동화 (기본 dry-run)

```bash
python3 $ENGINE autolink --vault <볼트> [--batch 이름]        # 계획만 출력
python3 $ENGINE autolink --vault <볼트> --apply               # 실제 치환
```

- 노트 제목(4자 이상, 중복 제목 제외)이 다른 노트 본문에 등장하면 `[[제목]]`으로 치환. 코드블록·기존 링크·URL·frontmatter는 보호. 노트당 최대 10링크(같은 제목은 첫 등장만).
- 기본 대상은 **인제스트 노트만** — 사용자 수기 노트는 보호된다. `--all-notes`로 볼트 전역 포함(수기 노트도 링크 주입).
- false positive 방지를 위해 **dry-run 결과를 사용자에게 보여주고 승인 후 --apply**가 기본. 한글 조사가 붙은 형태("옛날문서를")는 잡지 않는다(보수적 경계 — 오탐 0 우선).

## 6. 완료 보고 형식

결론 먼저: 신규 N / 중복 스킵 N / 실패 N / 스텁 N + verify 결과(깨진 참조·원장 불일치). 이어서 볼트 경로, 배치명, 보고서 경로, Obsidian에서 여는 법(볼트 폴더를 Open folder as vault), 다음 단계 제안(보강·autolink) 순.

## 7. 경계 (라우팅)

이 스킬의 소관은 **임의 폴더의 대량 이기종 데이터 → 새/지정 Obsidian 볼트**다. 아래는 겹치는 인접 작업 — 해당 도구가 있는 환경에서만 분기(없으면 무시).

| 요청 | 라우팅 |
|------|--------|
| **임의 폴더 대량 데이터 → 새/지정 볼트** | **본 스킬** |
| 단건 노트 검색·읽기·편집 | Obsidian Local REST API MCP(cyanheads 등) — 있으면 |
| 전용 지식베이스·미팅 노트 파이프라인 | 그 전용 스킬 (예: 사내 위키·미팅 노트 자동화) — 그 볼트에 `.sb-protected`/`schema/CLAUDE.md` 마커를 두면 본 스킬이 자동 차단해 충돌 방지 |
| 특정 녹음·소스 앱 임포트 | 해당 전용 도구 (Plaud, obsidian-importer 등) |

## 8. CLI 레퍼런스

| 커맨드 | 역할 | 주요 옵션 |
|--------|------|----------|
| `scan` | 인벤토리 미리보기 (쓰기 0) | `--source`, `--max-file-mb` |
| `ingest` | 변환+볼트 쓰기 (멱등) | `--source --vault --batch --dest --workers --dry-run --max-attach-mb --allow-protected` |
| `moc` | 배치 MOC + Home.md 갱신 | `--vault [--batch]` |
| `verify` | 원장·참조·중복 검증 | `--vault` (문제 시 exit 1) |
| `enrich-queue` | 보강 대기 노트 큐 추출 | `--vault [--batch --limit --out]` |
| `apply-enrichment` | patches 검증·적용 | `--vault --patches [--with-moves]` |
| `autolink` | 위키링크 치환 | `--vault [--batch --apply --max-links]` |

안전 불변식: 소스 원본 절대 불변 · 볼트 additive(기존 노트 덮어쓰기 없음, 동명은 해시+카운터 접미사) · 원장(`_meta/ingest-ledger.jsonl`) 멱등 · 파일명 NFC 정규화+금지문자 치환 · 숨김 파일 + 시크릿 추정 파일(id_rsa·*.pem·credentials·*.env 등) 자동 제외 · cp949/euc-kr 자동 감지 · 심링크 미추종(보고서에 가시화). 본문이 캡(1.5MB)을 넘는 파일은 잘린 노트 + 원본 첨부 병행(내용 소실 없음).

⚠ 시크릿·프라이버시 한계: 파일명 패턴 제외는 방어선일 뿐 완전하지 않다 — 본문 안에 든 시크릿·PII는 그대로 노트에 들어간다. 민감 소스는 클라우드/GitHub 동기 볼트가 아닌 로컬 전용 볼트로만. frontmatter `source`에 소스 절대경로가 기록되므로 볼트를 원격 커밋하면 로컬 경로가 노출된다.

## 9. 참고 자료

- `references/research-digest.md` — 세컨드 브레인 방법론(PARA/Zettelkasten/LYT)·생태계·로컬 인프라 조사 요약 (2026-07-21). 설계 근거가 필요할 때만 Read.
