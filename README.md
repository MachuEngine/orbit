# Orbit

메일·캘린더·문서를 다루는 대화형 개인 AI 비서다. 자연어로 물으면 Agent가 Gmail·Google Calendar·Google Drive를 읽고 답한다. 일정 변경이나 메일 발송처럼 바깥에 흔적을 남기는 일은 **사용자가 승인 카드에서 확인한 뒤에만** 서버가 실행한다.

![Orbit 대화 화면: 일정 변경 요청에 답하고 실행 결과를 보여 준다](docs/images/screen-chat.png)

이 저장소는 기능 수보다 **평가 방법론**에 무게를 둔다. 모델·Agent 패턴·RAG 구성은 합성 평가셋, 봉인 test 분할, cluster bootstrap 신뢰구간으로 골랐고, 측정하지 않은 효과는 개선이라고 쓰지 않는다.

## 한눈에 보기

| 질문하고 답 받기 | 실행 전 승인 |
| --- | --- |
| ![빈 대화 화면과 예시 요청](docs/images/screen-empty.png) | ![메일 발송 승인 카드: 외부 출처 주소 경고와 실행 버튼](docs/images/screen-approval.png) |
| 예시 요청을 누르거나 직접 입력한다. 답에는 근거가 된 일정·메일·문서가 붙는다. | 쓰기 작업은 승인 카드로 멈춘다. 메일 본문에서 가져온 주소처럼 출처가 바깥인 값은 따로 경고한다. |
| **알림** | **계정 연결** |
| ![알림 패널: 도착한 알림, 예정된 알림, 일정 알림 설정](docs/images/screen-notifications.png) | ![Google 계정 연결 화면: 허용한 권한 목록](docs/images/screen-connections.png) |
| 일정 시작 전 알림과 대화로 요청한 리마인더가 여기에 모인다. 데스크톱 앱에서는 시스템 알림과 독 배지로도 보인다. | 허용한 Google 권한을 확인하고, 메일 검색 색인을 켤 라벨과 기간을 고른다. |

<p align="center">
  <img src="docs/images/screen-mobile-chat.png" alt="모바일 대화 화면" width="260">
  &nbsp;&nbsp;
  <img src="docs/images/screen-mobile-approval.png" alt="모바일 승인 카드" width="260">
</p>
<p align="center"><sub>좁은 화면에서도 같은 흐름을 쓴다. 승인 버튼은 카드가 길어도 화면 아래에 붙어 있다.</sub></p>

## 승인 흐름

Agent는 쓰기 도구를 직접 실행하지 못한다. 서버가 실행을 멈추고 승인 카드를 띄운 뒤, 사용자가 승인한 인자와 실제 실행 인자의 해시가 같을 때만 외부 API를 부른다.

```mermaid
sequenceDiagram
    actor U as 사용자
    participant W as 웹·데스크톱
    participant A as Agent (워커)
    participant T as Tool Executor
    participant G as Google

    U->>W: "회의 자료 답장 보내 줘"
    W->>A: 작업 등록
    A->>T: send_mail(받는 사람, 제목, 본문)
    T-->>W: 승인 카드 (인자 해시 저장)
    W-->>U: 받는 사람·본문·외부 출처 경고 표시
    U->>W: 메일 보내기
    W->>T: 승인 (해시 포함)
    T->>T: 해시 일치 확인, execution 행 먼저 기록
    T->>G: 메일 발송
    G-->>T: 결과
    T-->>W: 완료 표시
```

- 결과가 불명확하면 다시 호출하지 않고 제공자 쪽 상태와 대조한다.
- 메일·문서 본문은 신뢰하지 않는 데이터로 다룬다. 권한은 프롬프트가 아니라 서버 코드에서 강제한다.

## 구조

```mermaid
flowchart LR
    subgraph client[클라이언트]
        web[웹 React]
        desk[데스크톱 Electron]
    end
    api[FastAPI<br/>HTTP·SSE]
    queue[(작업 큐<br/>Procrastinate)]
    worker[워커<br/>Agent: LangGraph ReAct]
    exec[Tool Executor<br/>핸들 변환·승인·해시 검증]
    subgraph conn[Connector 계약]
        sim[Sim Provider<br/>평가·테스트]
        google[Google Adapter]
    end
    llm[LLM 인터페이스<br/>OpenAI·OpenRouter]
    db[(PostgreSQL + pgvector<br/>workspace별 RLS)]

    web --> api
    desk --> api
    api --> queue --> worker --> exec
    worker --> llm
    exec --> sim
    exec --> google
    api --> db
    worker --> db
```

| 경계 | 지키는 방법 |
| --- | --- |
| 제공자 교체 | 메일·캘린더·문서는 Connector 계약 뒤에 둔다. Sim Provider와 Google Adapter가 같은 계약 테스트를 통과한다 |
| 사용자 격리 | 모든 데이터를 `workspace_id`로 나누고 앱 필터와 PostgreSQL RLS를 함께 건다. 벡터 검색도 같은 SQL 안에서 필터한다 |
| 모델이 보는 ID | 모델은 제공자 ID를 직접 다루지 않고 작업 단위 핸들로 대상을 가리킨다 |
| 큐·그래프 상태 | RLS 밖에 있는 저장소에는 본문·주소·이름 없이 ID와 핸들만 남긴다 |

자세한 경계와 결정은 [아키텍처 개요](docs/architecture.md)와 [ADR 목록](docs/adr/)에 있다.

## 주요 기능

| 기능 | 내용 |
| --- | --- |
| 대화형 조회 | 일정·메일·문서에 대한 질문에 답하고 근거가 된 항목을 함께 보여 준다 |
| 메일 검색(RAG) | 메일을 색인해 형태소 키워드 검색과 벡터 검색을 RRF로 합친다. Agent가 필요할 때 검색 도구를 직접 부른다 |
| 승인 후 쓰기 | 일정 생성·변경·취소, 메일 발송은 승인 카드를 거친다 |
| 알림 | 일정 시작 전 알림과, 대화로 요청한 시각의 리마인더를 보낸다 |
| 음성 입력 | 마이크 입력을 전사해 질문으로 보낸다. 데스크톱은 전역 단축키로 켠다. 답을 소리로 읽어 줄 수도 있다 |

## 평가

평가셋은 모두 합성 데이터다. 가상 사용자의 메일·일정·문서를 코드로 만들고, LLM은 본문 문장과 검수 보조에만 썼다. 정답은 코드가 구조에서 계산한다.

```mermaid
flowchart LR
    world[가상 사용자 세계<br/>메일·일정·문서 생성] --> tasks[종단 과제 218개<br/>dev 88 · 봉인 test 130]
    world --> queries[검색 질의 133개]
    tasks --> run[Agent 실행<br/>과제당 반복]
    run --> code[코드 구조 검사<br/>최종 상태·승인·도구 호출]
    run --> judge[LLM 판정<br/>답 본문]
    code --> score[성공 여부]
    judge --> score
    score --> ci[짝지은 차이 +<br/>cluster bootstrap 95% CI]
```

| 측정 | 값 |
| --- | --- |
| 확정한 v1 구성 | luna, ReAct, 메일 색인 켬, Hybrid 검색 ([ADR-0042](docs/adr/ADR-0042-v1-agent-architecture.md)) |
| dev 성공률 | 0.723 (88과제 × 3회) |
| 봉인 test 성공률 | 0.708 (130과제 × 1회) |
| 메일 색인을 켰을 때 dev 차이 | +0.155, 95% CI [+0.072, +0.244] |
| LLM 판정기와 사람 판정 일치 | 62건 중 61건 |

CI가 0을 포함하면 차이를 확인하지 못한 것으로 적는다. 다른 Agent 패턴, 모델, reranker, 추론 강도 비교는 대부분 기준과 차이를 확인하지 못했다. 수치와 조건은 [평가 결과 대장](docs/eval/README.md)과 [평가 결과 v1](docs/eval/results-v1.md)이 정본이다. 가드레일 측정은 [ADR-0033](docs/adr/ADR-0033-safety-guardrail-ablation.md)과 [가드레일 정리](docs/guardrails.md)에 있다.

## 현재 상태

| 영역 | 상태 |
| --- | --- |
| 웹 앱 · macOS 데스크톱 셸 · 음성 입력 | 구현 |
| 평가 v1 | 완료, v1 Agent 구성 확정 |
| 운영 | GCP VM 한 대에 Docker Compose로 띄우고 Tailscale로만 접근하는 개인용 운영 ([ADR-0022](docs/adr/ADR-0022-gcp-vm-deploy.md), `실험 중`). 공개 배포 계획은 없다 |
| 관측 | 본문 없는 Prometheus 지표를 Mac의 Grafana에서 본다 ([ADR-0046](docs/adr/ADR-0046-observability-metrics.md)) |
| 디자인 | 밝은 화면에 솔잎색 주 색, 승인 실행에만 도장색을 쓰는 결재 테마 ([브랜드 가이드](docs/brand/brand-guide.md)) |

## 기술 스택

| 영역 | 사용 기술 |
| --- | --- |
| 백엔드 | Python, uv, FastAPI, SQLAlchemy 2, psycopg 3, Alembic, LangGraph, Procrastinate |
| DB | PostgreSQL 17 + pgvector |
| 프론트엔드 | React, Vite, TypeScript, zod |
| 데스크톱 | Electron (macOS) |
| 모델 | `openai/gpt-6-luna` (Agent), `text-embedding-3-small` (메일 임베딩) |

## 로컬 실행

필요한 것: Docker, [uv](https://docs.astral.sh/uv/), Node 22.19 이상.

```bash
docker compose -f backend/compose.yml up -d --wait
```

```bash
scripts/dev-run.sh migrate
```

아래 세 명령은 각각 다른 터미널에서 띄운다. 두 번째 인자 `sim`을 주면 Google 계정 대신 평가용 가상 사용자 데이터로 동작한다. 어느 모드든 `secrets/.env`가 있어야 한다.

```bash
scripts/dev-run.sh api sim
```

```bash
scripts/dev-run.sh worker sim
```

```bash
scripts/dev-run.sh web
```

브라우저에서 `http://localhost:5173`을 연다. 환경 변수는 [`.env.example`](.env.example)을 참고해 `secrets/.env`에 채운다. 이 파일은 커밋하지 않는다. 데스크톱 셸 실행은 [desktop/README.md](desktop/README.md)에 있다.

백엔드 없이 화면만 보려면 `cd frontend && npm run dev` 후 `/preview.html`을 연다. 위 캡처는 모두 이 미리보기의 가짜 데이터로 찍었다.

## 검사

```bash
scripts/check.sh
```

백엔드 린트·타입·테스트, 프론트엔드·데스크톱 검사, 하네스 검사를 함께 돌린다. 비밀정보 탐지에 [gitleaks](https://github.com/gitleaks/gitleaks)를 쓴다. 로컬에 없으면 경고만 하고 건너뛰며, CI에서는 실패로 처리한다.

## 개발 방식

이 저장소는 Claude Code 코딩 에이전트와 함께 개발했다. 메인 세션이 설계·ADR·작업 명세를 맡고, 구현과 검토는 별도 서브에이전트가 나눠 맡는다. 규칙은 [`CLAUDE.md`](CLAUDE.md)와 `.claude/`에 있다. 이 코딩 하네스는 Orbit 런타임의 Agent·가드레일과 별개다.

세부 설계 원본은 비공개로 관리하며 이 저장소에 포함하지 않는다.
