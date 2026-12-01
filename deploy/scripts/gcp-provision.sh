#!/usr/bin/env bash
# GCP 자원 생성(개발자 기기, `gcloud auth login`이 끝난 상태). 이미 있는 자원은 건너뛰므로 다시 실행해도 된다.
# 필수: PROJECT
# 선택: REGION(us-west1), ZONE(us-west1-b), BUCKET($PROJECT-orbit-backup), VM(orbit-vm)
# 사용법: PROJECT=my-proj deploy/scripts/gcp-provision.sh [--yes]
set -euo pipefail

: "${PROJECT:?PROJECT(GCP 프로젝트 ID)가 필요하다}"
REGION="${REGION:-us-west1}"
ZONE="${ZONE:-us-west1-b}"
BUCKET="${BUCKET:-$PROJECT-orbit-backup}"
VM="${VM:-orbit-vm}"
SA_NAME="orbit-vm"
SA="$SA_NAME@$PROJECT.iam.gserviceaccount.com"
NET="orbit-net"
KEYRING="orbit"
KEY="orbit-secrets"

yes=0
[[ "${1:-}" == "--yes" ]] && yes=1

cat <<MSG
프로젝트 $PROJECT 에 다음 자원을 만든다(이미 있으면 건너뛴다).
  - API: compute, cloudkms, storage, iap
  - 서비스 계정 $SA (프로젝트 수준 역할 없음)
  - KMS keyring $KEYRING / key $KEY ($REGION), 서비스 계정에 키 수준 암호화·복호화 권한
  - 버킷 gs://$BUCKET ($REGION, Standard, 7일 뒤 삭제, 공개 차단), 서비스 계정에 버킷 수준 objectAdmin
  - VPC $NET + 서브넷 + 방화벽(IAP 35.235.240.0/20 tcp:22만 허용)
  - VM $VM ($ZONE, e2-micro, 표준 디스크 30GB, debian-12, shielded VM)
MSG
if ((!yes)); then
  read -r -p "진행할까요? [y/N] " ans
  [[ "$ans" == "y" || "$ans" == "Y" ]] || { echo "중단했다."; exit 1; }
fi

g() { gcloud --project="$PROJECT" "$@"; }

echo "[1/6] API 활성화(이미 켜져 있으면 변화 없음)"
g services enable compute.googleapis.com cloudkms.googleapis.com storage.googleapis.com iap.googleapis.com

echo "[2/6] 서비스 계정"
# 프로젝트 수준 역할은 주지 않는다. 필요한 권한은 아래에서 키·버킷 단위로만 준다.
# 로그 쓰기(roles/logging.logWriter)는 Ops Agent를 설치하지 않으므로 필요 없다.
if g iam service-accounts describe "$SA" >/dev/null 2>&1; then
  echo "  있음: $SA"
else
  g iam service-accounts create "$SA_NAME" --display-name="Orbit VM"
fi

echo "[3/6] KMS"
g kms keyrings describe "$KEYRING" --location="$REGION" >/dev/null 2>&1 \
  || g kms keyrings create "$KEYRING" --location="$REGION"
g kms keys describe "$KEY" --keyring="$KEYRING" --location="$REGION" >/dev/null 2>&1 \
  || g kms keys create "$KEY" --keyring="$KEYRING" --location="$REGION" --purpose=encryption
# 바인딩 추가는 같은 값이면 변화가 없다. 백업 암호화에도 쓰므로 암호화+복호화 역할이다.
g kms keys add-iam-policy-binding "$KEY" --keyring="$KEYRING" --location="$REGION" \
  --member="serviceAccount:$SA" --role=roles/cloudkms.cryptoKeyEncrypterDecrypter >/dev/null

echo "[4/6] 백업 버킷"
if ! g storage buckets describe "gs://$BUCKET" >/dev/null 2>&1; then
  g storage buckets create "gs://$BUCKET" --location="$REGION" --default-storage-class=STANDARD \
    --uniform-bucket-level-access --public-access-prevention
fi
lifecycle="$(mktemp)"
trap 'rm -f "$lifecycle"' EXIT
echo '{"rule":[{"action":{"type":"Delete"},"condition":{"age":7}}]}' >"$lifecycle"
g storage buckets update "gs://$BUCKET" --lifecycle-file="$lifecycle" >/dev/null
g storage buckets add-iam-policy-binding "gs://$BUCKET" \
  --member="serviceAccount:$SA" --role=roles/storage.objectAdmin >/dev/null

echo "[5/6] 네트워크(기본 네트워크는 건드리지 않는다)"
g compute networks describe "$NET" >/dev/null 2>&1 \
  || g compute networks create "$NET" --subnet-mode=custom
g compute networks subnets describe "$NET-$REGION" --region="$REGION" >/dev/null 2>&1 \
  || g compute networks subnets create "$NET-$REGION" --network="$NET" --region="$REGION" --range=10.10.0.0/24
# 35.235.240.0/20은 IAP TCP 전달 범위다. 공개 22·80·443은 열지 않는다.
g compute firewall-rules describe "$NET-allow-iap-ssh" >/dev/null 2>&1 \
  || g compute firewall-rules create "$NET-allow-iap-ssh" --network="$NET" --direction=INGRESS \
    --allow=tcp:22 --source-ranges=35.235.240.0/20

echo "[6/6] VM"
# 외부 IPv4는 임시(ephemeral) 주소다. Tailscale·apt 아웃바운드에 필요하고 Cloud NAT는 유료다(ADR-0022 §7).
# 인바운드는 방화벽이 막는다.
if g compute instances describe "$VM" --zone="$ZONE" >/dev/null 2>&1; then
  echo "  있음: $VM"
else
  g compute instances create "$VM" --zone="$ZONE" --machine-type=e2-micro \
    --boot-disk-size=30GB --boot-disk-type=pd-standard \
    --image-family=debian-12 --image-project=debian-cloud \
    --network="$NET" --subnet="$NET-$REGION" \
    --service-account="$SA" --scopes=cloud-platform \
    --shielded-secure-boot --shielded-vtpm --shielded-integrity-monitoring
fi

cat <<MSG

완료. 다음 단계(개발자 기기):
  gcloud compute scp --project=$PROJECT --zone=$ZONE --tunnel-through-iap deploy/scripts/vm-bootstrap.sh $VM:~/
  gcloud compute ssh $VM --project=$PROJECT --zone=$ZONE --tunnel-through-iap
VM 안에서: sudo PROJECT=$PROJECT BUCKET=$BUCKET REGION=$REGION bash ~/vm-bootstrap.sh
MSG
