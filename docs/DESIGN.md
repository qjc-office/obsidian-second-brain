# 설계 근거 (Design Rationale)

> 2026-07 세컨드 브레인 방법론·Obsidian 자동화 생태계·변환 도구 조사를 바탕으로 한 설계 결정 기록. 출처 신뢰도는 [공식]/[커뮤니티]/(추정)으로 표기.

## 1. 왜 PARA + Inbox 스테이징인가

| 방법론 | 핵심 | 대량 자동 인제스트 적합성 |
|--------|------|--------------------------|
| **PARA** (Tiago Forte) | 주제가 아닌 **실행가능성** 기준 4폴더 — Projects/Areas/Resources/Archives | **높음** — 폴더 4개 고정이라 자동화 착지 골격으로 최적. "먼저 넣고 나중에 정리" 원칙과 결합 [공식: fortelabs.com/blog/basboverview] |
| **Zettelkasten** (Luhmann/Ahrens) | 원자 노트 + 링크 우선, Fleeting→Literature→Permanent 승격 | **낮음** — 영구 노트는 사람의 재작성·종합이 본질. 대량 자동 생성은 "반쯤 소화된 아이디어 더미"가 된다는 실전 경고 다수. 단 캡처 레이어는 자동화 친화적 |
| **LYT/MOC** (Nick Milo) | MOC = 성장하는 동적 목차 허브 | **사후 정리에 적합** — 대량 인제스트 후 고아 노트를 허브로 연결 [공식: linkingyourthinking.com] |
| **Johnny.Decimal** | 10×10 고정 주소 체계 | 보완적 — 자동화의 결정론적 목적지로 유용 |

**채택**: `00_Inbox/<배치>/` 무판단 착지 → frontmatter로 출처 보존 → LLM 보강(선택)으로 PARA 승격 → MOC/Home 사후 생성. Zettelkasten식 원자 노트 자동 생성은 의도적으로 **비채택**.

### 대량 임포트 안티패턴 (조사 확인)

1. 고아 노트 방치 — 해법: MOC 허브 (본 도구의 `moc` 커맨드)
2. 출처 메타데이터 생략 — 해법: `source`/`source_hash` 의무 기록
3. 스캔 PDF를 OCR 없이 투입 — 해법: 스텁+첨부로 격리 후 보고
4. 과도한 폴더 깊이 (3~4단계 초과)
5. "수천 개 노트" 자체는 문제 아님 — 문제는 무분별 투입 후 미정리 방치

## 2. 왜 파일시스템 직접 쓰기인가

- **볼트는 일반 폴더다.** basic-memory·Reor·Khoj 등 LLM 지식베이스 도구들이 모두 "폴더에 .md 직접 쓰기"를 채택 — 임포트/익스포트 절차 자체가 없다 [공식: docs.basicmemory.com/integrations/obsidian]
- 공식 obsidian-importer는 알려진 앱(Notion/Evernote 등) 전용 — 임의 포맷 대량 변환에는 구조적으로 부적합
- Local REST API는 앱 실행 필수 + 수천 건 순차 HTTP가 느려 대량 쓰기에 부적합 — 검색·단건 조작 용도
- 주의점 2가지: ① Obsidian이 열려 있으면 파일 감지가 밀릴 수 있음(앱 닫고 실행 권장) ② iCloud 볼트 대량 쓰기는 동기화 폭주·중복 파일 위험 [포럼: forum.obsidian.md]

## 3. 2-Layer 계약 (LLM은 제안만, 엔진이 적용)

LLM이 볼트를 직접 수정하면 형식 파괴·환각 경로가 열립니다. 본 도구는:

1. `enrich-queue`가 보강 대상을 JSONL로 추출
2. LLM은 **patches.jsonl(제안)만 작성**
3. `apply-enrichment`가 스키마·경로 탈출·태그 문자를 검증한 뒤 결정론적으로 적용

자동 위키링크도 같은 철학입니다 — "본문 전체 텍스트 매칭"은 오탐이 크다는 것이 자동링크 플러그인 생태계의 공통 교훈이라, 확정 제목만 보수적 경계 규칙으로 링크하고 기본은 dry-run입니다.

## 4. 변환 도구 우선순위

| 포맷 | 1순위 | 폴백 | 근거 |
|------|-------|------|------|
| docx/pptx/xlsx/ipynb/epub | markitdown(py 모듈) | pandoc → textutil | 표 추출 강점, 모듈 호출이 CLI spawn보다 빠름 |
| pdf | pdftotext -layout | markitdown → 스텁+첨부 | 속도. 40자 미만 추출 = 스캔본 추정 |
| hwp | hwp5txt (pyhwp) | 스텁+첨부 | HWP 5.0 전용, 암호화·3.x는 격리 |
| hwpx | zip+OWPML XML 직접 파싱 | 스텁+첨부 | pyhwp 미지원 포맷 |
| html | markitdown | pandoc → 태그 제거 | |
| txt/csv/json/code | 자체 처리 | — | UTF-8 → CP949 → EUC-KR 순 자동 감지 |

## 5. 한국어 특수 처리

- **NFC 정규화**: macOS 파일시스템은 한글 파일명을 NFD(자소분리)로 저장하는 관행이 있어 [공식: developer.apple.com/library/archive/qa/qa1173], Finder/iCloud발 파일을 그대로 볼트에 넣으면 링크·검색 불일치가 생깁니다. 파일명·제목에 `unicodedata.normalize('NFC')`를 첫 단에 강제합니다.
- **레거시 인코딩**: 오래된 한국 텍스트 파일은 CP949/EUC-KR이 흔해 UTF-8 실패 시 자동 폴백합니다.
- **HWP/HWPX**: 한국 기업·관공서 데이터의 상당수가 한글 문서라 1급 지원합니다.

## 6. 핵심 출처

- fortelabs.com/blog/basboverview · buildingasecondbrain.com [공식 — PARA/CODE]
- linkingyourthinking.com [공식 — LYT/MOC]
- johnnydecimal.com/documentation [공식]
- docs.basicmemory.com · github.com/reorproject/reor [파일 직접 쓰기 패턴]
- github.com/coddingtonbear/obsidian-local-rest-api
- forum.obsidian.md — 파일 워처 한계·iCloud 동기화 이슈
- developer.apple.com/library/archive/qa/qa1173 [macOS NFD]
- github.com/microsoft/markitdown · github.com/mete0r/pyhwp
