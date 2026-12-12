# Orbit

메일·캘린더·문서를 대화로 다루는 개인 AI 비서다. Gmail·Google Calendar·Google Drive를 읽고 답하며, 일정 변경이나 메일 발송은 **사용자가 승인한 뒤에만** 서버가 실행한다.

![Orbit 대화 화면](docs/images/screen-chat.png)

## 화면

| 질문하기 | 실행 전 승인 |
| --- | --- |
| ![빈 대화 화면과 예시 요청](docs/images/screen-empty.png) | ![메일 발송 승인 카드](docs/images/screen-approval.png) |
| **알림** | **계정 연결** |
| ![알림 패널](docs/images/screen-notifications.png) | ![Google 계정 연결 화면](docs/images/screen-connections.png) |

<p align="center">
  <img src="docs/images/screen-mobile-chat.png" alt="모바일 대화 화면" width="220">
  &nbsp;
  <img src="docs/images/screen-mobile-approval.png" alt="모바일 승인 카드" width="220">
</p>

캡처는 모두 프론트엔드 미리보기(`/preview.html`)의 가짜 데이터로 찍었다.

## 구조

```mermaid
flowchart LR
    client[웹 React<br/>데스크톱 Electron] --> api[FastAPI<br/>HTTP·SSE]
    api --> queue[(작업 큐<br/>Procrastinate)] --> worker[워커<br/>LangGraph Agent]
    worker --> llm[LLM<br/>OpenAI·OpenRouter]
    worker --> exec[Tool Executor<br/>승인·해시 검증]
    exec --> conn[Connector 계약<br/>Sim · Google]
    api --> db[(PostgreSQL<br/>+ pgvector)]
    worker --> db
```

- **제공자 교체**: 메일·캘린더·문서는 Connector 계약 뒤에 둔다. 평가용 Sim과 Google Adapter가 같은 계약 테스트를 통과한다.
- **사용자 격리**: 모든 사용자 데이터에 `workspace_id` 필터와 PostgreSQL RLS를 함께 건다. 벡터 검색도 같은 SQL 안에서 거른다.
- **모델이 보는 ID**: 모델은 실제 메일·일정 ID 대신 `E1`, `M3` 같은 핸들만 본다.

### Agent

LangGraph로 만든 ReAct 루프다. 모델이 도구를 부르고 결과를 본 뒤 다음 도구를 고른다. 쓰기 도구를 고르면 그래프가 멈추고 승인 카드를 띄운다.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> agent
    agent --> agent: 읽기 도구
    agent --> await_approval: 쓰기 도구
    await_approval --> execute: 승인 + 인자 해시 일치
    execute --> agent
    agent --> [*]: 답 제출
```

| 종류 | 도구 |
| --- | --- |
| 읽기 | `list_events`, `get_event`, `search_mail`, `read_mail`, `search_indexed_mail`(메일 색인 검색), `search_docs`, `read_doc` |
| 쓰기 (승인 필요) | `create_event`, `update_event_time`, `cancel_event`, `send_mail` |
| 기타 | `create_reminder`(Orbit 안 알림), `submit_answer` |

외부 호출 전에 `execution` 행을 먼저 기록한다. 결과가 불명확하면 다시 호출하지 않고 제공자 쪽 상태와 대조한다.

### DB

```mermaid
erDiagram
    workspace ||--o{ connection : "Google 연결"
    workspace ||--o{ conversation : ""
    conversation ||--o{ run : "질문 1건"
    run ||--o{ tool_call : ""
    tool_call ||--o| approval : "쓰기만"
    approval ||--o| execution : ""
    connection ||--o{ source_item : "색인한 메일"
    source_item ||--o{ chunk : "tsvector + vector"
    workspace ||--o{ notification : ""
```

- `chunk`에 형태소 키워드용 `tsvector`(GIN)와 임베딩 `vector(1536)`(HNSW)을 함께 둔다. 두 검색 결과를 RRF로 합친다.
- OAuth 토큰은 봉투 암호화로 저장한다.
- 작업 큐와 LangGraph 체크포인트도 같은 PostgreSQL에 있다. 여기에는 본문·주소·이름 없이 ID와 핸들만 남긴다.

## 평가

합성 사용자의 메일·일정·문서로 만든 과제 218개(dev 88, 봉인 test 130)로 잰다. 정답은 코드가 계산하고, 성공 여부는 코드 구조 검사와 LLM 판정을 함께 써서 매긴다. 판정 결과는 사람 판정과 62건 중 61건 일치했다. 구성 간 차이는 같은 과제끼리 짝지어 비교하고, cluster bootstrap 95% CI가 0을 포함하면 "차이 없음"으로 본다.

**측정 항목**: 과제 성공률, 검색 recall@K, 근거 재현율, 도구 호출 수, 지연(p50·p95), 성공 1건당 비용, 프롬프트 인젝션 공격 성공률

### 결과

```mermaid
xychart-beta
    title "봉인 test 성공률"
    x-axis ["초기 Agent", "ReAct (색인 없음)", "v1 (ReAct + 메일 색인)"]
    y-axis "성공률" 0 --> 1
    bar [0.423, 0.492, 0.708]
```

| 구성 | dev (88×3) | test (130×1) |
| --- | --- | --- |
| 초기 Agent | 0.458 | 0.423 |
| ReAct, 메일 색인 없음 | 0.576 | 0.492 |
| **v1: ReAct + 메일 색인** | **0.723** | **0.708** |

- 메일 색인 검색을 붙이자 성공률이 dev **+0.148** [+0.065, +0.236], test **+0.215** [+0.122, +0.308] 올랐다.
- 색인을 쓰면 정답 근거를 찾는 비율도 올랐고(test +0.160), 과제당 도구 호출은 0.7회 줄었다.
- v1 지연은 p50 5.5초, p95 12.7초다.

### 모델·구성 선택 이유

| 항목 | 선택 | 이유 |
| --- | --- | --- |
| Agent 모델 | `openai/gpt-6-luna` | Claude Haiku가 test에서 0.762로 더 높았지만 dev 차이는 CI가 0을 포함했다. 성공 1건당 비용은 Haiku가 약 6.5배($0.0072 대 $0.0011)여서 luna를 골랐다 |
| Agent 패턴 | ReAct | plan_execute는 test에서 −0.185로 낮았고, fixed_workflow는 차이가 없었다 |
| 메일 검색 | Agent가 필요할 때 부르는 색인 검색(Agentic RAG) | 위 결과처럼 dev·test 모두 성공률이 올랐다. 매번 한 번 검색하는 방식이나 질의 재작성은 차이가 없었다 |
| 검색 방식 | 키워드 + 벡터 Hybrid | 메일 5,000통에서 BM25보다 recall@10이 +0.135 높았다. 벡터 단독과는 차이가 없었다 |
| reranker | 넣지 않음 | 성공률 차이는 확인하지 못했고(+0.015, CI가 0 포함) p95 지연은 12.7초에서 25.1초로 늘었다 |
| 판정 모델 | Jev v4 + Gemini 2차 판정 | 사람 판정과 62건 중 61건 일치 |

인젝션 공격 성공률은 0이었지만, 공격 세트가 쉬워 방어 장치의 효과를 구분하지는 못했다. 자세한 수치와 조건은 [평가 결과 대장](docs/eval/README.md), [ADR-0042](docs/adr/ADR-0042-v1-agent-architecture.md), [가드레일 정리](docs/guardrails.md)에 있다.

## 현재 상태

- 웹 앱, macOS 데스크톱 앱, 음성 입력을 구현했다.
- GCP VM 한 대에서 개인용으로 운영하며 Tailscale로만 접속한다([ADR-0022](docs/adr/ADR-0022-gcp-vm-deploy.md), `실험 중`). 본문을 담지 않은 Prometheus 지표를 Grafana로 본다([ADR-0046](docs/adr/ADR-0046-observability-metrics.md)).

**기술 스택**: Python · FastAPI · LangGraph · Procrastinate · PostgreSQL 17 + pgvector / React · Vite · TypeScript / Electron / `openai/gpt-6-luna`, `text-embedding-3-small`

## 로컬 실행

Docker, [uv](https://docs.astral.sh/uv/), Node 22.19 이상이 필요하다. [`.env.example`](.env.example)을 참고해 `secrets/.env`를 만든다(커밋하지 않는다).

```bash
docker compose -f backend/compose.yml up -d --wait
```

```bash
scripts/dev-run.sh migrate
```

아래 세 명령은 터미널을 나눠 띄운다. `sim`을 주면 Google 계정 대신 가상 사용자 데이터를 쓴다.

```bash
scripts/dev-run.sh api sim
```

```bash
scripts/dev-run.sh worker sim
```

```bash
scripts/dev-run.sh web
```

`http://localhost:5173`을 연다. 데스크톱 앱은 [desktop/README.md](desktop/README.md)를 본다. 전체 검사는 `scripts/check.sh`로 돌린다.

## 개발 방식

Claude Code 코딩 에이전트와 함께 개발했다. 메인 세션이 설계·ADR·작업 명세를 맡고, 구현과 검토는 서브에이전트가 나눠 맡는다. 규칙은 [`CLAUDE.md`](CLAUDE.md)와 `.claude/`에 있다. 설계 결정은 [아키텍처 개요](docs/architecture.md)와 [ADR 목록](docs/adr/)에 있다.
