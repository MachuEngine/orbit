#!/usr/bin/env bash
# 비밀값 파일을 만들어 KMS로 암호화한다(개발자 기기). 평문은 임시 디렉터리에만 두고 끝나면 지운다.
# 필수: PROJECT, TS_HOST(예: orbit-vm.tailXXXX.ts.net)
# 선택: REGION(us-west1), OUT(./orbit-secrets-enc, 이미 있으면 거부), VM, ZONE(업로드 안내용)
# 사용법: make-secrets.sh [--yes]  (--yes 없으면 재실행 경고 확인을 묻는다)
# 비밀값은 프롬프트로 받는다(화면에 표시하지 않고 명령행 인자로 넘기지 않는다).
set -euo pipefail

: "${PROJECT:?PROJECT가 필요하다}" "${TS_HOST:?TS_HOST(예: orbit-vm.tailXXXX.ts.net)가 필요하다}"
REGION="${REGION:-us-west1}"
OUT="${OUT:-./orbit-secrets-enc}"
VM="${VM:-orbit-vm}"
ZONE="${ZONE:-us-west1-b}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
dep="$here/.."
repo="$dep/.."

[[ ! -e "$OUT" ]] || { echo "거부: $OUT 이(가) 이미 있다. 다른 OUT을 주거나 지우고 다시 실행한다." >&2; exit 1; }
[[ "$TS_HOST" =~ ^[A-Za-z0-9.-]+$ ]] || { echo "TS_HOST 형식이 이상하다: $TS_HOST" >&2; exit 1; }

WARN="최초 배포 1회만 실행. 재실행하면 DB 비밀번호·data_key가 바뀌어 기존 DB 접속과 저장된 Google 연결 토큰 복호화가 실패한다"
echo "경고: $WARN" >&2
if [[ "${1:-}" != "--yes" ]]; then
  read -r -p "계속하려면 yes 입력: " ans || ans=""
  [[ "$ans" == "yes" ]] || { echo "취소했다." >&2; exit 1; }
fi

umask 077
tmp="$(mktemp -d)"
wipe() {
  local f
  for f in "$tmp"/*; do
    [[ -f "$f" ]] || continue
    if command -v shred >/dev/null 2>&1; then shred -u "$f" 2>/dev/null || rm -f "$f"
    else rm -P "$f" 2>/dev/null || rm -f "$f"; fi
  done
  rm -rf "$tmp"
}
trap wipe EXIT
trap 'exit 130' INT TERM HUP # 신호로 끝나도 EXIT 트랩이 돌아 평문을 지운다

# 입력 값은 env 파일 한 줄에 그대로 들어가므로 공백·따옴표·#·$ 를 거부한다.
ask() { # ask <변수> <프롬프트> [optional]
  local v
  printf '%s: ' "$2" >&2
  IFS= read -rs v || true
  echo >&2
  if [[ -z "$v" && "${3:-}" != optional ]]; then echo "값이 비어 있다: $2" >&2; exit 1; fi
  case "$v" in *[[:space:]\"\'\#\$\\]*) echo "공백·따옴표·#·\$·\\ 는 쓸 수 없다: $2" >&2; exit 1;; esac
  printf -v "$1" '%s' "$v"
}
ask CLIENT_ID "Google client id"
ask CLIENT_SECRET "Google client secret"
ask OPENROUTER_KEY "OpenRouter API key"
ask ALLOWED_EMAILS "로그인 허용 이메일(쉼표로 구분)"
# AI_GATEWAY_API_KEY는 G3 인젝션 경고(Jev)에만 쓴다. 비우면 ORBIT_INJECTION_GUARD=off로 둔다.
ask GATEWAY_KEY "AI_GATEWAY_API_KEY(Jev 경고용, 비우면 경고 끔)" optional

PG_SUPER="$(openssl rand -hex 24)"
PG_OWNER="$(openssl rand -hex 24)"
PG_APP="$(openssl rand -hex 24)"
openssl rand -base64 48 | tr -d '\n' >"$tmp/session_signing_key"
uv run --directory "$repo/backend" python -m orbit.crypto.keygen "$tmp/data_key" >/dev/null

# 예시 파일에서 주석·빈 줄을 빼고 자리표시자와 키별 값을 채운다(값은 bash 내장 치환으로만 다룬다).
render() { # render <예시> <출력>
  local line key
  while IFS= read -r line || [[ -n "$line" ]]; do
    [[ -z "$line" || "$line" == \#* ]] && continue
    key="${line%%=*}"
    line="${line//CHANGE_ME_SUPERUSER_PASSWORD/$PG_SUPER}"
    line="${line//CHANGE_ME_OWNER_PASSWORD/$PG_OWNER}"
    line="${line//CHANGE_ME_APP_PASSWORD/$PG_APP}"
    line="${line//orbit-vm.example.ts.net/$TS_HOST}"
    case "$key" in
      ORBIT_GOOGLE_CLIENT_ID) line="$key=$CLIENT_ID";;
      ORBIT_GOOGLE_CLIENT_SECRET) line="$key=$CLIENT_SECRET";;
      ORBIT_OPENROUTER_API_KEY) line="$key=$OPENROUTER_KEY";;
      ORBIT_LOGIN_ALLOWED_EMAILS) line="$key=$ALLOWED_EMAILS";;
      ORBIT_INJECTION_GUARD) [[ -n "$GATEWAY_KEY" ]] || line="$key=off";;
      AI_GATEWAY_API_KEY) [[ -n "$GATEWAY_KEY" ]] || continue; line="$key=$GATEWAY_KEY";;
    esac
    printf '%s\n' "$line"
  done <"$1" >"$2"
}
render "$dep/postgres.env.example" "$tmp/postgres.env"
render "$dep/migrate.env.example" "$tmp/migrate.env"
render "$dep/app.env.example" "$tmp/app.env"

ORBIT_SECRETS_DIR="$tmp" "$here/validate-secrets.sh"

mkdir "$tmp/enc"
for f in postgres.env migrate.env app.env data_key session_signing_key; do
  gcloud kms encrypt --project="$PROJECT" --location="$REGION" --keyring=orbit --key=orbit-secrets \
    --plaintext-file="$tmp/$f" --ciphertext-file="$tmp/enc/$f.enc"
done
mkdir -p "$(dirname "$OUT")"
cp -R "$tmp/enc" "$OUT"
chmod 0700 "$OUT"

echo "경고: $WARN" >&2
cat <<MSG
암호화 완료: $OUT (*.enc 5개). 평문 임시 디렉터리는 삭제했다.
업로드(개발자 기기):
  gcloud compute scp --project=$PROJECT --zone=$ZONE --tunnel-through-iap --recurse $OUT $VM:~/orbit-secrets-enc
VM에서(gcloud compute ssh ... --tunnel-through-iap 로 접속 후):
  sudo install -m 0600 -o root -g root ~/orbit-secrets-enc/*.enc /etc/orbit/secrets/ && rm -rf ~/orbit-secrets-enc
그 뒤 VM에서: sudo /opt/orbit/deploy/scripts/vm-go-live.sh --backup-now
MSG
