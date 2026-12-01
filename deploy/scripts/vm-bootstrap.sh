#!/usr/bin/env bash
# VM 기본 환경 준비(Debian 12, root로 실행). 다시 실행해도 된다.
# 필수: PROJECT. 선택: BUCKET($PROJECT-orbit-backup), REGION(us-west1), REPO_URL, REF(main)
# 사용법: sudo PROJECT=my-proj bash vm-bootstrap.sh
set -euo pipefail

: "${PROJECT:?PROJECT(GCP 프로젝트 ID)가 필요하다}"
BUCKET="${BUCKET:-$PROJECT-orbit-backup}"
REGION="${REGION:-us-west1}"
REPO_URL="${REPO_URL:-https://github.com/MachuEngine/orbit.git}"
REF="${REF:-main}"
DEST="${ORBIT_DIR:-/opt/orbit}"
CONF="${ORBIT_CONF_DIR:-/etc/orbit}"

[[ "$(id -u)" == "0" ]] || { echo "root로 실행해야 한다(sudo)." >&2; exit 1; }
# 복호화·백업에 gcloud가 필요하다(Debian GCE 이미지엔 기본 포함).
command -v gcloud >/dev/null 2>&1 || { echo "gcloud가 없다. 설치 후 다시 실행한다." >&2; exit 1; }
# orbit.env에 sed로 넣는 값이므로 안전한 문자만 허용한다.
for v in "$PROJECT" "$BUCKET" "$REGION"; do
  [[ "$v" =~ ^[a-z0-9._-]+$ ]] || { echo "허용하지 않는 문자가 있다: $v" >&2; exit 1; }
done

echo "[1/6] 스왑 2GB"
# 메모리 1GB에 앱 상한 800m + Postgres 300m이 걸린다(README §1).
if ! swapon --show=NAME --noheadings | grep -qx /swapfile; then
  [[ -f /swapfile ]] || { fallocate -l 2G /swapfile; chmod 600 /swapfile; mkswap /swapfile; }
  swapon /swapfile
fi
grep -qE '^/swapfile[[:space:]]' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
# 기본 60은 디스크 스왑을 일찍 쓴다. 10이면 메모리가 거의 찰 때만 쓰되 OOM 전에는 스왑을 쓴다.
echo 'vm.swappiness=10' >/etc/sysctl.d/99-orbit.conf
sysctl -q -p /etc/sysctl.d/99-orbit.conf

echo "[2/6] 패키지: git, openssl, Docker Engine, Tailscale"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg git openssl
# shellcheck source=/dev/null
codename="$(. /etc/os-release && echo "$VERSION_CODENAME")"
install -m 0755 -d /etc/apt/keyrings
if [[ ! -f /etc/apt/sources.list.d/docker.list ]]; then
  curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $codename stable" \
    >/etc/apt/sources.list.d/docker.list
fi
if [[ ! -f /etc/apt/sources.list.d/tailscale.list ]]; then
  curl -fsSL "https://pkgs.tailscale.com/stable/debian/$codename.noarmor.gpg" -o /usr/share/keyrings/tailscale-archive-keyring.gpg
  curl -fsSL "https://pkgs.tailscale.com/stable/debian/$codename.tailscale-keyring.list" -o /etc/apt/sources.list.d/tailscale.list
fi
apt-get update -qq
apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin tailscale

echo "[3/6] 저장소 $DEST ($REF)"
if [[ -d "$DEST/.git" ]]; then
  git -C "$DEST" fetch --tags origin
else
  git clone "$REPO_URL" "$DEST"
fi
git -C "$DEST" checkout "$REF"
# 브랜치면 최신으로 맞춘다(태그·SHA는 분리 HEAD라 건너뛴다).
git -C "$DEST" merge --ff-only "origin/$REF" 2>/dev/null || true

echo "[4/6] $CONF"
install -d -m 0755 "$CONF"
install -d -m 0700 "$CONF/secrets"
if [[ ! -f "$CONF/orbit.env" ]]; then
  install -m 0600 "$DEST/deploy/systemd/orbit.env.example" "$CONF/orbit.env"
  sed -i -e "s|^ORBIT_KMS_PROJECT=.*|ORBIT_KMS_PROJECT=$PROJECT|" \
    -e "s|^ORBIT_KMS_LOCATION=.*|ORBIT_KMS_LOCATION=$REGION|" \
    -e "s|^BUCKET=.*|BUCKET=$BUCKET|" "$CONF/orbit.env"
else
  echo "  $CONF/orbit.env가 이미 있어 그대로 둔다."
fi

echo "[5/6] systemd 유닛(enable은 비밀값이 올라온 뒤 vm-go-live.sh가 한다)"
cp "$DEST"/deploy/systemd/*.service "$DEST"/deploy/systemd/*.timer /etc/systemd/system/
mkdir -p /etc/systemd/system/docker.service.d
cp "$DEST/deploy/systemd/docker.service.d/orbit-secrets.conf" /etc/systemd/system/docker.service.d/
systemctl daemon-reload

echo "[6/6] 완료"
cat <<'MSG'

다음 단계(VM, 직접 로그인 필요):
  sudo tailscale up                  # 출력된 URL로 브라우저에서 로그인
  sudo tailscale serve --bg 8000     # funnel은 켜지 않는다(공개 노출)
  tailscale status --json | grep -m1 '"DNSName"'    # Self.DNSName이 ts.net 주소다(끝의 점 제외)
그 주소를 Google OAuth 콘솔 리디렉션 URI에 등록하고, 개발자 기기에서 make-secrets.sh를 실행한다.
MSG
