#!/usr/bin/env bash
# 백업을 복구한다. 기존 orbit DB 내용을 덮어쓰므로 --yes가 필요하다.
# 사용: restore.sh --yes gs://버킷/orbit-20260101T000000Z      (.dump.enc·.key.enc 접두사, 암호화 백업)
#       ORBIT_BACKUP_NO_ENCRYPT=1 restore.sh --yes /경로/파일   (로컬 검증용 평문 덤프)
# 암호화 백업은 backup.sh와 같은 ORBIT_KMS_* 변수가 필요하다.
set -euo pipefail

if [[ "${1:-}" != "--yes" || -z "${2:-}" ]]; then
  echo "사용법: restore.sh --yes <gs://버킷/이름 | 로컬 경로>  (기존 DB를 덮어쓴다)" >&2
  exit 2
fi
src="$2"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
compose=(docker compose -f "$here/../compose.yml")

if [[ "${ORBIT_BACKUP_NO_ENCRYPT:-}" == "1" ]]; then
  echo "경고: 평문 덤프를 읽는다(로컬 검증 전용)." >&2
  source_stream() { cat "$src"; }
else
  : "${ORBIT_KMS_PROJECT:?}" "${ORBIT_KMS_LOCATION:?}" "${ORBIT_KMS_KEYRING:?}" "${ORBIT_KMS_KEY:?}"
  key="$(gcloud storage cat "$src.key.enc" | gcloud kms decrypt \
    --project="$ORBIT_KMS_PROJECT" --location="$ORBIT_KMS_LOCATION" \
    --keyring="$ORBIT_KMS_KEYRING" --key="$ORBIT_KMS_KEY" \
    --ciphertext-file=- --plaintext-file=-)"
  source_stream() { gcloud storage cat "$src.dump.enc" | openssl enc -d -aes-256-cbc -pbkdf2 -pass fd:3 3<<<"$key"; }
fi

# 앱이 DB에 붙어 있으면 객체를 지우지 못하므로 먼저 멈춘다. 복구가 실패해도 앱은 다시 시작한다
# (--single-transaction이라 실패하면 DB는 복구 전 상태다).
trap '"${compose[@]}" start app' EXIT
"${compose[@]}" stop app
source_stream | "${compose[@]}" exec -T postgres \
  pg_restore -U postgres -d orbit --clean --if-exists --single-transaction --exit-on-error
echo "복구 완료. 앱을 다시 시작한다."
