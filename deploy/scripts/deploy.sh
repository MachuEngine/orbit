#!/usr/bin/env bash
# 복호화 → 이미지 빌드 → Compose 시작. migrate가 성공으로 끝난 뒤 app이 뜬다(depends_on).
# 선택: ORBIT_SECRETS_DIR(기본 /run/orbit), ORBIT_SKIP_DECRYPT=1(이미 풀어 둔 경우·로컬 검증)
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export ORBIT_SECRETS_DIR="${ORBIT_SECRETS_DIR:-/run/orbit}"

if [[ "${ORBIT_SKIP_DECRYPT:-}" != "1" ]]; then
  "$here/decrypt-secrets.sh"
fi

"$here/validate-secrets.sh"  # 이미 푼 파일(ORBIT_SKIP_DECRYPT)도 점검한다

docker compose -f "$here/../compose.yml" up -d --build

echo "app 헬스 대기(최대 120초)"
for _ in $(seq 1 60); do
  status="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' orbit-app-1 2>/dev/null || true)"
  [[ "$status" == "healthy" ]] && { echo "app: healthy"; exit 0; }
  sleep 2
done
echo "app이 healthy가 되지 않았다. docker compose -f deploy/compose.yml logs app migrate 로 확인한다." >&2
exit 1
