#!/usr/bin/env bash
# 풀어 둔 비밀값의 기본 점검. 하나라도 어긋나면 실패한다(배포를 시작하지 않는다).
#  - postgres.env: 세 비밀번호가 모두 있고 개발용 기본값(orbit_dev_*, backend/db/init/00_roles.sql)이 아니다.
#  - app.env: orbit_owner 접속 정보(ORBIT_MIGRATION_DATABASE_URL, orbit_owner)가 없다.
# 선택: ORBIT_SECRETS_DIR(기본 /run/orbit)
set -euo pipefail

dir="${ORBIT_SECRETS_DIR:-/run/orbit}"
bad=0
fail() { echo "검증 실패: $*" >&2; bad=1; }

# Compose env_file 해석에 맞춘 값 읽기. 순서:
#  1) 앞뒤 공백 제거
#  2) 따옴표('..' 또는 "..")로 시작하면 짝이 되는 따옴표까지가 값이다(뒤의 ` # 주석`은 무시). 닫는 따옴표가 없으면 그대로 둔다.
#  3) 따옴표가 없으면 맨 앞 `#` 또는 공백 뒤 `#`부터 주석으로 자르고 뒤 공백을 지운다.
value_of() {
  local v q rest
  v="$(grep -E "^[[:space:]]*$1[[:space:]]*=" "$2" | tail -n1 | cut -d= -f2- || true)"
  v="${v#"${v%%[![:space:]]*}"}"
  v="${v%"${v##*[![:space:]]}"}"
  q="${v:0:1}"
  if [[ "$q" == '"' || "$q" == "'" ]]; then
    rest="${v:1}"
    if [[ "$rest" == *"$q"* ]]; then
      v="${rest%%"$q"*}"
    fi
  elif [[ "$q" == "#" ]]; then
    v=""
  else
    v="$(sed -E 's/[[:space:]]+#.*$//' <<<"$v")"
    v="${v%"${v##*[![:space:]]}"}"
  fi
  printf '%s' "$v"
}

pg="$dir/postgres.env"
[[ -f "$pg" ]] || fail "postgres.env가 없다"
if [[ -f "$pg" ]]; then
  for k in POSTGRES_PASSWORD ORBIT_OWNER_PASSWORD ORBIT_APP_PASSWORD; do
    v="$(value_of "$k" "$pg")"
    if [[ -z "$v" ]]; then
      fail "postgres.env의 $k 가 없거나 비어 있다"
    elif [[ "$v" == orbit_dev_* ]]; then
      fail "postgres.env의 $k 가 개발용 기본값이다"
    fi
  done
fi

app="$dir/app.env"
[[ -f "$app" ]] || fail "app.env가 없다"
# 주석 줄도 포함해 단일 grep으로 본다(대소문자 무시). 키 이름이든 URL 안의 역할 이름이든 걸린다.
if [[ -f "$app" ]] && grep -qiE 'ORBIT_OWNER_PASSWORD|ORBIT_MIGRATION_DATABASE_URL|orbit_owner' "$app"; then
  fail "app.env에 orbit_owner 접속 정보(ORBIT_OWNER_PASSWORD, ORBIT_MIGRATION_DATABASE_URL, orbit_owner)가 있다"
fi

exit "$bad"
