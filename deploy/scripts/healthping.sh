#!/usr/bin/env bash
# 생존 신호(dead man's switch, ADR-0044 §4). 외부 수신 서비스(healthchecks.io 형식)로 GET을 보낸다.
#   healthping.sh        앱 /api/healthz가 200이면 ORBIT_HEALTHPING_URL, 아니면 <URL>/fail로 보낸다.
#   healthping.sh fail   점검 없이 <URL>/fail로 보낸다(백업 실패 유닛이 쓴다).
# ORBIT_HEALTHPING_URL이 없으면 아무 일도 하지 않고 0으로 끝난다. URL에는 토큰이 들어 있을 수 있으므로
# 로그에 출력하지 않고, curl 인자(ps에 보인다) 대신 표준 입력 설정으로 넘기며 curl 오류 출력도 버린다.
# 신호에는 본문이나 사용자 데이터가 없다. ORBIT_HEALTHPING_HEALTH_URL은 테스트용 재정의다.
set -uo pipefail

base="${ORBIT_HEALTHPING_URL:-}"
[[ -z "$base" ]] && exit 0
health="${ORBIT_HEALTHPING_HEALTH_URL:-http://127.0.0.1:8000/api/healthz}"

send() { # $1=보낼 URL
  printf 'url = "%s"\n' "$1" | curl -fs -o /dev/null -m 10 --retry 3 --retry-delay 2 -K - 2>/dev/null
}

if [[ "${1:-}" == "fail" ]]; then
  send "${base%/}/fail" || { echo "healthping: 실패 신호 전송 실패" >&2; exit 1; }
  exit 0
fi

if curl -fs -o /dev/null -m 5 "$health" 2>/dev/null; then
  send "$base" || { echo "healthping: 생존 신호 전송 실패" >&2; exit 1; }
else
  echo "healthping: 앱 헬스체크 실패, 실패 신호를 보낸다" >&2
  send "${base%/}/fail" || echo "healthping: 실패 신호 전송 실패" >&2
  exit 1
fi
