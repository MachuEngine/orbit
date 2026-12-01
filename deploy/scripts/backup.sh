#!/usr/bin/env bash
# pg_dump -Fc → 암호화 → Cloud Storage 업로드 (ADR-0022 §5). 평문 덤프는 파이프로만 지나가고 디스크에 남지 않는다.
# KMS 직접 암호화는 64KiB 한도라 봉투 암호화를 쓴다: 무작위 키로 덤프를 AES-256 암호화하고,
# 그 키만 KMS로 감싼다. 객체는 두 개(<이름>.dump.enc, <이름>.key.enc)이고 복구에 둘 다 필요하다.
# 필수: BUCKET, ORBIT_KMS_PROJECT, ORBIT_KMS_LOCATION, ORBIT_KMS_KEYRING, ORBIT_KMS_KEY
# 로컬 검증 전용: ORBIT_BACKUP_NO_ENCRYPT=1 + ORBIT_BACKUP_LOCAL_PATH=<파일> (암호화·업로드 없이 평문 저장)
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
compose=(docker compose -f "$here/../compose.yml")
dump() { "${compose[@]}" exec -T postgres pg_dump -Fc -U postgres -d orbit; }

if [[ "${ORBIT_BACKUP_NO_ENCRYPT:-}" == "1" ]]; then
  : "${ORBIT_BACKUP_LOCAL_PATH:?ORBIT_BACKUP_NO_ENCRYPT=1이면 ORBIT_BACKUP_LOCAL_PATH가 필요하다}"
  echo "경고: 암호화하지 않은 평문 덤프를 $ORBIT_BACKUP_LOCAL_PATH 에 저장한다. 로컬 검증 전용이다." >&2
  umask 077
  dump >"$ORBIT_BACKUP_LOCAL_PATH"
  echo "저장: $ORBIT_BACKUP_LOCAL_PATH"
  exit 0
fi

: "${BUCKET:?}" "${ORBIT_KMS_PROJECT:?}" "${ORBIT_KMS_LOCATION:?}" "${ORBIT_KMS_KEYRING:?}" "${ORBIT_KMS_KEY:?}"
name="orbit-$(date -u +%Y%m%dT%H%M%SZ)"
key="$(openssl rand -hex 32)"
stage="gs://$BUCKET/staging/$name"
final="gs://$BUCKET/$name"

# 두 객체를 staging/에 올리고 둘 다 성공하면 최종 이름으로 옮긴다(키 먼저, 덤프 나중).
# 실패하면 staging 객체를 지운다. 키만 최종 이름에 옮겨졌다면 최종 덤프가 "없음이 확실할 때만" 그 키도 지운다.
# 복구에는 둘 다 필요하므로 키만 남기지 않으려는 것이다.
# 없음 판정 근거: gcloud는 오류를 종료 코드 1 하나로만 알린다(종료 코드는 객체 없음과 네트워크·권한 오류를 구별하지 않는다).
# 그래서 `storage ls`의 오류 메시지 "One or more URLs matched no objects"로만 없음을 인정한다. 이 문구는 문서화된
# 인터페이스가 아니므로 달라지면 "확인 불가"로 떨어져 키를 남기는 쪽(보수적)으로 동작한다. 확인 불가면 경고만 한다.
done_ok=0
key_moved=0
cleanup() {
  if [[ "$done_ok" != "1" ]]; then
    echo "백업 실패: staging 객체를 지운다." >&2
    gcloud storage rm "$stage.dump.enc" "$stage.key.enc" >/dev/null 2>&1 || true
    if [[ "$key_moved" == "1" ]]; then
      local out
      if out="$(LC_ALL=C gcloud storage ls "$final.dump.enc" 2>&1)"; then
        :  # 최종 덤프가 있다. 키를 남긴다.
      elif grep -qi 'matched no objects' <<<"$out"; then
        gcloud storage rm "$final.key.enc" >/dev/null 2>&1 || true
      else
        echo "경고: 최종 덤프 존재를 확인하지 못해 최종 키를 남긴다. 수동 확인: gcloud storage ls $final.*" >&2
      fi
    fi
  fi
}
trap cleanup EXIT

# 키는 변수·fd 3으로만 넘긴다(파일·명령행 인자에 두지 않는다).
dump | openssl enc -aes-256-cbc -pbkdf2 -pass fd:3 3<<<"$key" \
  | gcloud storage cp - "$stage.dump.enc"
printf '%s' "$key" | gcloud kms encrypt \
  --project="$ORBIT_KMS_PROJECT" --location="$ORBIT_KMS_LOCATION" \
  --keyring="$ORBIT_KMS_KEYRING" --key="$ORBIT_KMS_KEY" \
  --plaintext-file=- --ciphertext-file=- \
  | gcloud storage cp - "$stage.key.enc"
# 키를 먼저 옮기고 덤프를 나중에 옮긴다. 덤프가 최종 이름에 있으면 항상 키도 있다.
gcloud storage mv "$stage.key.enc" "$final.key.enc"
key_moved=1
gcloud storage mv "$stage.dump.enc" "$final.dump.enc"
done_ok=1
echo "업로드: $final.{dump,key}.enc"
