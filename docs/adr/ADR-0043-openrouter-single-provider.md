# ADR-0043 — 운영 환경의 모델 호출을 OpenRouter로 모은다

- 상태: 실험 중 (2026-11-30 개발자 결정. 실호출 확인 전)
- 작성일: 2026-11-30
- 근거: ADR-0009(LLM 인터페이스), ADR-0022(GCP VM 배포), ADR-0025(음성 입력), ADR-0042(v1 Agent 구성)

## 문제

개인용 운영(12단계)에서는 Agent 모델(luna)을 OpenRouter로 호출하기로 했다. 그런데 현재 코드에는 두 가지 문제가 있다.

1. `OpenRouterLLM`은 `ORBIT_LLM_REASONING_EFFORT`를 요청에 넣지 않는다. 실사용 설정을 `low`로 해도 OpenRouter 쪽 기본값(luna는 `medium`)으로 동작한다.
2. 메일 임베딩(`text-embedding-3-small`)과 STT는 OpenAI API로만 호출할 수 있다. 운영하려면 OpenAI 키와 OpenRouter 키를 둘 다 두고 비용 한도도 두 곳에 걸어야 한다.

## 확인한 사실 (2026-11-30, OpenRouter 공개 문서와 `GET /api/v1/models`)

- `openai/gpt-6-luna`는 `reasoning`·`reasoning_effort` 파라미터를 지원한다. 지원 강도는 `none`, `low`, `medium`, `high`, `xhigh`, `max`이고 기본값은 `medium`이다. `minimal`은 목록에 없다.
- `POST /api/v1/embeddings`가 있다. `openai/text-embedding-3-small`은 1536차원이고 단가는 입력 100만 토큰당 $0.02다.
- `POST /api/v1/audio/transcriptions`가 있고 multipart 업로드를 받는다. 문서에는 Whisper와 GPT-4o Transcribe가 STT 모델로 나온다. 정확한 모델 ID는 확인하지 못했다.

## 결정

- **채팅**: `OpenRouterLLM`이 `ORBIT_LLM_REASONING_EFFORT`가 설정되어 있으면 `"reasoning": {"effort": <값>}`을 보낸다. 설정이 없으면 보내지 않는다(지금과 같다). 추론 항목을 다음 턴에 되돌려 보내는 처리(OpenAI Responses의 encrypted reasoning)는 하지 않는다.
- **임베딩**: `ORBIT_EMBEDDING_PROVIDER`에 `openrouter`를 추가한다. 요청 형식이 OpenAI `/embeddings`와 같으므로 기존 `OpenAIEmbedder`를 OpenRouter 주소와 키로 재사용한다. 모델 ID는 `openai/text-embedding-3-small`을 쓴다.
- **STT**: `ORBIT_STT_PROVIDER`에 `openrouter`를 추가한다. 요청 형식이 OpenAI `/audio/transcriptions`와 같으므로 기존 `OpenAISpeechToText`를 OpenRouter 주소와 키로 재사용한다. 모델 ID는 환경 변수로 받고, 실호출로 확인한 뒤 `.env.example`에 적는다.
- **데이터 수집 차단**: 채팅과 임베딩 요청에는 `provider.data_collection: "deny"`를 넣는다. STT는 multipart 요청이라 이 옵션을 넣지 않는다. 대신 운영 전에 OpenRouter 계정의 개인정보 설정에서 데이터를 저장·학습에 쓰는 제공자를 막는다. 이 설정을 확인하기 전에는 실제 메일·음성을 보내지 않는다.
- **시작 검증**: provider가 openrouter인데 임베딩·STT 모델 ID에 `/`가 없으면(예: `text-embedding-3-small`) 시작을 막는다. 추론 강도 `minimal`도 OpenRouter luna가 지원하지 않으므로 막는다.
- OpenAI 직접 호출 경로는 지우지 않는다. 평가 v1 결과는 OpenAI 직접 호출로 측정했고, 재현하려면 그 경로가 필요하다.

## 대안

- **채팅만 OpenRouter로 옮긴다**: 코드 변경이 가장 적다. 키와 비용 한도를 두 곳에서 관리해야 해서 기각했다.
- **임베딩·STT용 어댑터를 새로 만든다**: 요청 형식이 같아서 필요 없다.

## 영향

- 운영 환경에는 `ORBIT_OPENROUTER_API_KEY` 하나만 있으면 된다.
- 평가 v1의 수치(dev 0.723, test 0.708)는 OpenAI 직접 호출과 추론 강도 `none`으로 측정했다. OpenRouter + `low` 조합에서 같은 성공률이 나오는지는 측정하지 않았다.
- 같은 임베딩 모델이라도 경로가 바뀌면 벡터가 완전히 같다는 보장은 없다. 운영 색인은 아직 없으므로 처음부터 OpenRouter 경로로 만든다.

## 미검증

- `provider.require_parameters=true`와 `reasoning`을 함께 보냈을 때 라우팅이 실패하지 않는지
- 임베딩·STT 요청에서 `provider.data_collection: "deny"` 같은 라우팅 옵션을 받는지
- STT 모델 ID

구현 뒤 실제 키로 채팅·임베딩·STT를 한 번씩 호출해 확인한다. 예상 비용은 $0.01 미만이고, 실행 전에 승인을 받는다. 확인하면 상태를 `채택`으로 바꾼다.
