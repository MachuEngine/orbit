# ADR-0044 — 운영 보호 장치: 실행 한도, 비용 기록, 생존 신호, 보안 헤더 (12c)

- 상태: 채택 (2026-12-01, 구현 범위). 한도 숫자는 개발자 확인 대기
- 작성일: 2026-12-01
- 근거: ADR-0022(GCP VM 배포), ADR-0025(음성 입력 상한), ADR-0043(OpenRouter 단일 경로)

## 문제

12c 범위는 "사용자별 실행 한도, 오류·비용 로그, 헬스체크 알림, 보안 헤더"다. 2026-12-01 기준 코드 상태는 다음과 같다.

- Agent run에는 workspace별 횟수·비용 한도가 없다. 음성만 `voice_usage`로 시간당 횟수와 일일 초를 막는다.
- LLM 응답마다 비용(`cost_usd`)은 계산하지만, 운영 run은 비용과 토큰을 DB에도 로그에도 남기지 않는다. `UsageRecorder`는 평가 러너만 쓴다.
- `/api/healthz`는 DB 연결만 본다. VM이나 앱이 죽어도 아무도 알려 주지 않는다.
- 전역 보안 헤더가 없다. 데스크톱 핸드오프 페이지와 연결 콜백에만 경로별 헤더가 있다.

## 결정

### 1. run 한도 (서버 강제)

- `POST /api/runs`가 run을 만들기 전에 같은 트랜잭션에서 workspace의 최근 run을 센다. 새 테이블 없이 기존 `run` 테이블을 쓴다.
  - 최근 1시간 run 수 ≥ `ORBIT_RUN_MAX_PER_HOUR`(기본 30)이면 429 `usage_limit_exceeded`.
  - 최근 24시간에 만든 run의 비용 합 ≥ `ORBIT_RUN_MAX_COST_USD_PER_DAY`(기본 1.0)이면 429 `usage_limit_exceeded`. 창은 run 생성 시각 기준이다.
  - 끝나지 않은 run 수 ≥ `ORBIT_RUN_MAX_ACTIVE`(기본 2)이면 429 `usage_limit_exceeded`. 진행 중인 run의 비용은 아직 기록되지 않아 비용 합에 잡히지 않으므로, 동시에 도는 run 수로 미기록 비용의 크기를 제한한다(run 하나의 비용은 단계 수 상한으로 묶인다). 세는 상태는 `queued`·`running`이다. `waiting_approval`은 사용자가 방치하면 끝나지 않아 새 run을 영구히 막으므로 세지 않는다. 승인 뒤 재개한 run은 막지 않으므로 상한을 잠시 넘길 수 있다. 프로세스가 죽어 남은 run이 workspace를 영구히 막지 않도록 최근 1시간에 만든 run만 센다.
- 동시 요청이 한도를 함께 넘지 않도록 음성과 같은 방식(`pg_advisory_xact_lock`, workspace 단위 키)으로 검사와 삽입을 직렬화한다.
- 같은 `Idempotency-Key` 재전송은 새 run을 만들지 않으므로 한도 검사 전에 기존 응답을 돌려준다.
- 기본값은 개인 사용 한 명 기준의 보수적 추정이다. 측정값이 아니다. 실제 사용량을 1주 관찰(12d)한 뒤 조정한다.

### 2. run 비용 기록

- `run` 테이블에 `cost_usd numeric`, `input_tokens integer`, `output_tokens integer`를 추가한다(nullable, 마이그레이션 0015). 본문·프롬프트는 저장하지 않는다.
- 운영 runflow가 run 안의 모든 LLM 호출(Agent, Jev 판정 포함)의 비용·토큰을 합산해 실행 구간(`advance_run` 한 번)이 끝날 때마다 run 행에 더한다. 승인 대기 뒤 재개한 구간도 더한다. 실패·취소로 끝나도 그때까지 쓴 값을 기록한다.
- 구간 도중 프로세스가 죽거나 기록 쓰기가 실패하면 그 구간 비용은 빠진다. 이 경우 일일 비용 상한은 실제보다 적게 계산된다. 개인 운영에서는 이 손실을 받아들이고, 최종 상한은 OpenRouter 계정 한도에 맡긴다. 기록 실패는 경고 로그로 남긴다.
- Jev 판정은 비용만 더하고 토큰은 세지 않는다.
- 비용을 모르는 응답(`cost_usd`가 None)이 하나라도 있으면 아는 만큼 합산하고 로그에 `cost_incomplete=true`를 남긴다. 한도 계산은 기록된 값만 쓴다(모르는 비용은 0으로 계산된다). 전체 금액의 최종 상한은 OpenRouter 계정의 월 한도(개발자 설정)다.

### 3. 오류·비용 로그

- run이 끝날 때 한 줄을 남긴다: `run_id`, `workspace_id`, 최종 상태, 단계 수, 토큰, `cost_usd`, `cost_incomplete`, 소요 시간. 메일·문서 본문, 주소, 이름, 프롬프트 원문은 넣지 않는다.
- API 가장 바깥에 처리되지 않은 예외를 잡는 ASGI 미들웨어를 둔다. 로그에는 예외 종류 이름과 요청 경로(쿼리 제외)만 남기고, 응답은 500 `{"detail":"internal_error"}`로 돌려준다. 예외를 다시 던지지 않아 서버가 traceback(예외 메시지에 사용자 입력이 섞일 수 있다)을 기록하지 않게 한다.

### 4. 생존 신호 (dead man's switch)

- 사내 경로(Tailscale)라 GCP 외부 업타임 검사는 앱에 닿지 않는다. 그래서 VM이 바깥으로 신호를 보내고, 신호가 끊기면 외부 서비스가 알린다.
- `deploy/scripts/healthping.sh`: `127.0.0.1:8000/api/healthz`가 200이면 `ORBIT_HEALTHPING_URL`로 GET을 보낸다. 실패하면 `<URL>/fail`로 보낸다(healthchecks.io 형식). URL이 없으면 아무 일도 하지 않는다.
- systemd 타이머가 5분마다 실행한다. 백업 서비스에는 `OnFailure=`로 실패 신호 유닛을 단다.
- 신호에는 본문이나 사용자 데이터가 없다. 수신 서비스 가입과 URL 등록은 개발자가 한다.

### 5. 보안 헤더

전역 미들웨어가 모든 응답에 붙인다. 경로가 이미 정한 헤더는 덮어쓰지 않는다.

- `X-Content-Type-Options: nosniff`
- `X-Frame-Options: DENY`
- `Referrer-Policy: no-referrer`
- `Strict-Transport-Security: max-age=31536000` (Tailscale HTTPS 뒤에서만 접속한다)
- `Content-Security-Policy`: `default-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'`. 프론트 빌드가 실제로 필요로 하는 출처(인라인 스타일, `data:` 이미지 등)만 더한다.

## 대안

- **별도 사용량 테이블(`run_usage`)**: 음성과 같은 구조다. run 테이블에 이미 workspace·시각이 있어 중복이라 기각했다.
- **월 비용 한도를 앱에 둔다**: 월 경계와 시간대 처리가 필요하다. 개인 운영에서는 OpenRouter 계정 한도가 같은 일을 더 확실히 하므로 앱은 일 단위 상한만 둔다.
- **Cloud Monitoring 업타임 검사**: 앱이 공개 주소를 갖지 않아 쓸 수 없다.
- **헤더를 프록시에서 붙인다**: `tailscale serve`는 응답 헤더를 설정할 수 없다.

## 영향

- 한도를 넘으면 사용자는 429를 받는다. 프론트는 음성 한도와 같은 문구로 안내한다.
- 비용 기록은 OpenRouter가 보고한 값 기준이다. 실제 청구액과 같은지는 12d에서 대조한다.
- 미검증: 1GB VM에서의 동작, 생존 신호 수신 서비스 연동.
