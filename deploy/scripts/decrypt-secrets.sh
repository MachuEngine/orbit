#!/usr/bin/env bash
# /etc/orbit/secrets/*.enc를 KMS로 복호화해 tmpfs 디렉터리에 푼다 (ADR-0022 §2).
# 필수 환경 변수: ORBIT_KMS_PROJECT, ORBIT_KMS_LOCATION, ORBIT_KMS_KEYRING, ORBIT_KMS_KEY
# 선택: ORBIT_ENC_DIR(기본 /etc/orbit/secrets), ORBIT_SECRETS_DIR(기본 /run/orbit),
#       ORBIT_APP_UID(기본 10001, 컨테이너 사용자), ORBIT_ALLOW_NON_TMPFS=1(로컬 검증 전용)
set -euo pipefail

: "${ORBIT_KMS_PROJECT:?}" "${ORBIT_KMS_LOCATION:?}" "${ORBIT_KMS_KEYRING:?}" "${ORBIT_KMS_KEY:?}"
enc_dir="${ORBIT_ENC_DIR:-/etc/orbit/secrets}"
out_dir="${ORBIT_SECRETS_DIR-/run/orbit}"
# 실패 정리가 이 디렉터리 내용을 지우므로 비었거나 `/`이거나 상대 경로이면 시작 전에 거부한다.
if [[ -z "$out_dir" || "$out_dir" =~ ^/+$ || "$out_dir" != /* ]]; then
  echo "거부: ORBIT_SECRETS_DIR은 루트(/)가 아닌 절대 경로여야 한다(값: '${out_dir}')." >&2
  exit 1
fi
app_uid="${ORBIT_APP_UID:-10001}"

mkdir -p "$out_dir"
chmod 0700 "$out_dir"
fstype="$(findmnt -n -o FSTYPE -T "$out_dir" 2>/dev/null || true)"
if [[ "$fstype" != "tmpfs" && "$fstype" != "ramfs" && "${ORBIT_ALLOW_NON_TMPFS:-}" != "1" ]]; then
  echo "거부: $out_dir 이(가) tmpfs가 아니다(파일시스템: ${fstype:-알 수 없음}). 평문 비밀값이 디스크에 남을 수 있다." >&2
  exit 1
fi

# 여기부터는 비정상 종료(복호화·검증 실패 포함) 때 풀어 둔 파일을 모두 지운다.
cleanup_on_failure() {
  local rc=$?
  if [[ $rc -ne 0 ]]; then
    find "$out_dir" -mindepth 1 -delete 2>/dev/null || true
    echo "실패(종료 코드 $rc): $out_dir 의 내용을 지웠다." >&2
  fi
}
trap cleanup_on_failure EXIT

shopt -s nullglob
files=("$enc_dir"/*.enc)
if ((${#files[@]} == 0)); then
  echo "암호화 파일이 없다: $enc_dir/*.enc" >&2
  exit 1
fi

umask 077
for f in "${files[@]}"; do
  name="$(basename "$f" .enc)"
  gcloud kms decrypt \
    --project="$ORBIT_KMS_PROJECT" --location="$ORBIT_KMS_LOCATION" \
    --keyring="$ORBIT_KMS_KEYRING" --key="$ORBIT_KMS_KEY" \
    --ciphertext-file="$f" --plaintext-file="$out_dir/$name"
  chmod 0600 "$out_dir/$name"
  echo "복호화: $name"
done

# 키 파일은 컨테이너 사용자(uid $app_uid)가 읽는다. 소유자만 읽기(0400): 앱이 그룹·기타 권한이 있는 키 파일을 거부한다.
for name in data_key session_signing_key; do
  [[ -f "$out_dir/$name" ]] || { echo "필수 파일이 없다: $name.enc" >&2; exit 1; }
  if [[ "$(id -u)" == "0" ]]; then
    chown "$app_uid:$app_uid" "$out_dir/$name"
  elif [[ "$(id -u)" != "$app_uid" ]]; then
    sudo chown "$app_uid:$app_uid" "$out_dir/$name"
  fi
  chmod 0400 "$out_dir/$name"
done
for name in app.env migrate.env postgres.env; do
  [[ -f "$out_dir/$name" ]] || { echo "필수 파일이 없다: $name.enc" >&2; exit 1; }
done

"$(dirname "${BASH_SOURCE[0]}")/validate-secrets.sh"
