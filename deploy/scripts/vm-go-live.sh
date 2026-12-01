#!/usr/bin/env bash
# 비밀값 업로드 뒤 운영 시작(VM, root). 배포 → 유닛 enable → 헬스 확인 → 프록시 신뢰 판정.
# 선택 플래그: --backup-now (끝에 수동 백업 1회)
# 선택 환경 변수: ORBIT_ENV_FILE(/etc/orbit/orbit.env), ORBIT_ENC_DIR(/etc/orbit/secrets), ORBIT_DEPLOY_SH(테스트용)
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
env_file="${ORBIT_ENV_FILE:-/etc/orbit/orbit.env}"
enc_dir="${ORBIT_ENC_DIR:-/etc/orbit/secrets}"
backup_now=0
[[ "${1:-}" == "--backup-now" ]] && backup_now=1

missing=0
for f in postgres.env migrate.env app.env data_key session_signing_key; do
  [[ -f "$enc_dir/$f.enc" ]] || { echo "없음: $enc_dir/$f.enc" >&2; missing=1; }
done
((!missing)) || { echo "make-secrets.sh 결과를 먼저 올린다." >&2; exit 1; }
[[ -f "$env_file" ]] || { echo "없음: $env_file (vm-bootstrap.sh를 먼저 실행한다)" >&2; exit 1; }

set -a
# shellcheck disable=SC1090
. "$env_file"
set +a

"${ORBIT_DEPLOY_SH:-$here/deploy.sh}"

systemctl enable --now orbit-secrets.service orbit-backup.timer orbit-healthping.timer

echo "healthz 확인(최대 30초)"
ok=0
for _ in $(seq 1 15); do
  if curl -fsS -o /dev/null http://127.0.0.1:8000/api/healthz; then ok=1; break; fi
  sleep 2
done
((ok)) || { echo "healthz 실패" >&2; exit 1; }
echo "healthz: ok"

# README §4: X-Forwarded-For가 접속 로그에 그대로 찍히면 프록시 주소를 신뢰하는 것이다.
curl -s -o /dev/null -H 'X-Forwarded-For: 203.0.113.9' http://127.0.0.1:8000/api/healthz || true
logs="$(docker logs orbit-app-1 2>&1 | tail -3 || true)"
echo "$logs"
if grep -q '203.0.113.9' <<<"$logs"; then
  echo "FORWARDED_ALLOW_IPS: 맞다(프록시 주소를 신뢰한다)"
else
  echo "FORWARDED_ALLOW_IPS: 값이 맞지 않을 수 있다. 로그에 찍힌 주소로 FORWARDED_ALLOW_IPS를 바꿔 다시 배포한다(README §4)." >&2
fi

if ((backup_now)); then
  echo "수동 백업 1회"
  "$here/backup.sh"
fi
echo "완료. 복구 연습은 README §7을 따른다."
