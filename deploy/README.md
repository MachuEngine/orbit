# 운영 배포 (ADR-0022)

GCP e2-micro VM 한 대에 Docker Compose로 Postgres와 앱(API + 내장 워커)을 올린다. HTTPS 접속은 호스트의 Tailscale이 맡는다.
이 절차의 KMS·GCS·Tailscale 부분은 실제 GCP에서 아직 검증하지 않았다.

## 1. VM 준비
- us-west1 e2-micro, 표준 디스크 30GB. 방화벽에서 공개 22·80·443을 열지 않고 SSH는 IAP 터널로 한다.
- 스왑 2GB(메모리 1GB에 앱 상한 800m + Postgres 300m이 걸리므로 필수):
  ```bash
  sudo fallocate -l 2G /swapfile && sudo chmod 600 /swapfile && sudo mkswap /swapfile && sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab
  ```
- Docker Engine과 Compose 플러그인, `gcloud`(VM 이미지에 기본 포함)를 설치하고 이 저장소를 VM에 받는다.
- 비밀값 디렉터리는 `/run/orbit`(tmpfs)이다. 재부팅하면 사라지므로 부팅 때 systemd 유닛이 다시 푼다(§6). 유닛을 설치하기 전 첫 배포에서는 `deploy.sh`가 직접 푼다.
- Tailscale 설치·로그인 후 HTTPS를 앱으로 넘긴다. **`tailscale funnel`은 켜지 않는다**(공개 노출).
  ```bash
  sudo tailscale serve --bg 8000
  ```
  나온 `https://<VM>.<tailnet>.ts.net` 주소로 Google OAuth 리디렉션 URI(`/api/auth/google/callback`, `/api/connections/google/callback`)를 등록한다.

## 2. KMS와 서비스 계정
```bash
gcloud kms keyrings create orbit --location=us-west1
gcloud kms keys create orbit-secrets --keyring=orbit --location=us-west1 --purpose=encryption
```
VM 서비스 계정(`SA`)에는 이 키의 **복호화·암호화 권한만** 준다(관리 권한 없음). 백업 버킷은 이 계정만 쓴다.
```bash
KEY=projects/$PROJECT/locations/us-west1/keyRings/orbit/cryptoKeys/orbit-secrets
gcloud kms keys add-iam-policy-binding orbit-secrets --keyring=orbit --location=us-west1 \
  --member=serviceAccount:$SA --role=roles/cloudkms.cryptoKeyEncrypterDecrypter
```
(`cryptoKeyEncrypterDecrypter`는 암호화와 복호화만 허용한다. 백업 암호화에도 필요하다.)

## 3. 비밀값 파일 만들기
`deploy/*.env.example`을 복사해 실제 값을 채운 파일을 **개발자 기기에서** 암호화해 VM의 `/etc/orbit/secrets/`에 올린다. 평문은 저장소에 두지 않는다.

| 파일 | 내용 |
| --- | --- |
| `postgres.env` | 슈퍼유저·`orbit_owner`·`orbit_app` 비밀번호(영숫자만, `openssl rand -hex 24`) |
| `migrate.env` | 앱·소유자 접속 URL(마이그레이션 일회성 컨테이너만 받는다) |
| `app.env` | 앱 접속 URL(`orbit_app`), Google·OpenRouter·STT·임베딩 설정과 키 |
| `data_key` | 데이터 암호화 키(KEK). `uv run --directory backend python -m orbit.crypto.keygen <경로>`로 만든다 |
| `session_signing_key` | 32바이트 이상 무작위 문자열(`openssl rand -base64 48`) |

```bash
for f in postgres.env migrate.env app.env data_key session_signing_key; do
  gcloud kms encrypt --project=$PROJECT --location=us-west1 --keyring=orbit --key=orbit-secrets \
    --plaintext-file=$f --ciphertext-file=$f.enc
done
scp *.enc <VM>:/etc/orbit/secrets/    # 대상 디렉터리는 root 소유 0700으로 만든다
shred -u postgres.env migrate.env app.env data_key session_signing_key   # macOS는 rm -P
```
**평문 파일은 KMS로 암호화한 뒤 반드시 지운다.** `.gitignore`가 `deploy/*.env`(예시 제외)·`deploy/data_key`·`deploy/session_signing_key`를 막지만, 평문은 저장소 밖에서 만들고 암호화 직후 지우는 것이 원칙이다.
`orbit_owner` 비밀번호는 `postgres.env`와 `migrate.env`에만 둔다. `app.env`에는 넣지 않는다.
비밀번호는 새 DB 볼륨을 처음 만들 때만 역할에 반영된다. 바꾸려면 `ALTER ROLE`을 직접 실행한다.

## 4. 배포
```bash
export ORBIT_KMS_PROJECT=$PROJECT ORBIT_KMS_LOCATION=us-west1 ORBIT_KMS_KEYRING=orbit ORBIT_KMS_KEY=orbit-secrets
deploy/scripts/deploy.sh
```
`decrypt-secrets.sh`가 `/etc/orbit/secrets/*.enc`를 `/run/orbit`에 0600으로 풀고(tmpfs가 아니면 거부), 키 파일 두 개는 컨테이너 사용자(uid 10001) 소유 0400으로 바꾼다.
`validate-secrets.sh`가 `postgres.env` 비밀번호 세 개가 있고 개발용 기본값(`orbit_dev_*`)이 아닌지, `app.env`에 `orbit_owner` 접속 정보가 없는지 확인하고 아니면 실패한다.
그 뒤 `docker compose up -d --build`가 Postgres → `migrate`(`alembic upgrade head`, `orbit_owner`) → `app` 순으로 올린다. `app`은 `127.0.0.1:8000`에만 열린다.

systemd 유닛(§6)이 이미 비밀값을 풀었다면 `ORBIT_SKIP_DECRYPT=1 deploy/scripts/deploy.sh`로 배포한다(점검은 그대로 한다).

`FORWARDED_ALLOW_IPS` 기본값은 Compose 네트워크 게이트웨이 `172.28.0.1`이다. 호스트의 `tailscale serve`가 `127.0.0.1:8000`으로 연결하면 컨테이너에는 이 주소로 보인다(로컬 Docker Desktop에서 확인). Linux VM에서는 다음으로 판정한다.
```bash
curl -s -H 'X-Forwarded-For: 203.0.113.9' http://127.0.0.1:8000/api/healthz
docker logs orbit-app-1 2>&1 | tail -3
```
접속 로그에 `203.0.113.9`가 찍히면 프록시 주소를 신뢰하는 것이다. `172.28.0.1`이 찍히면 값이 맞지 않는 것이므로 그 주소로 `FORWARDED_ALLOW_IPS`를 바꿔 다시 배포한다.

## 5. 백업
```bash
gcloud storage buckets create gs://$BUCKET --location=us-west1 --uniform-bucket-level-access --public-access-prevention
echo '{"rule":[{"action":{"type":"Delete"},"condition":{"age":7}}]}' > lifecycle.json
gcloud storage buckets update gs://$BUCKET --lifecycle-file=lifecycle.json   # 7일 뒤 삭제
gcloud storage buckets add-iam-policy-binding gs://$BUCKET --member=serviceAccount:$SA --role=roles/storage.objectAdmin
```
`backup.sh`는 `pg_dump -Fc`를 무작위 키로 AES-256 암호화하고, 그 키를 KMS로 감싼다(KMS 직접 암호화는 64KiB 한도라 덤프에 쓸 수 없다). 두 객체를 `staging/`에 올리고 둘 다 성공해야 최종 이름으로 옮긴다. 객체는 `orbit-<시각>.dump.enc`와 `orbit-<시각>.key.enc` 두 개다. 평문은 디스크에 남지 않는다.

## 6. 부팅 때 자동 시작과 백업 타이머 (systemd)
`deploy/systemd/`에 예시 유닛이 있다. 재부팅하면 `/run/orbit`이 사라지므로, 부팅 때 복호화가 먼저 끝나야 컨테이너가 시작한다.
- `orbit-secrets.service`: 부팅 때 `decrypt-secrets.sh` 실행(oneshot, 10초 간격 최대 5번 재시도, `Restart=on-failure`는 systemd 244 이상). 실패하면 풀어 둔 파일을 지운다(`ExecStopPost`). `docker.service.d/orbit-secrets.conf`가 Docker를 이 유닛에 `Requires`·`After`로 묶어, 복호화·검증이 끝내 실패하면 Docker와 앱이 시작하지 않는다.
- `orbit-backup.service` + `.timer`: 매일 03:00 UTC에 `backup.sh`. `network-online.target`, 비밀값 유닛, Docker에 의존한다. 실패하면 `OnFailure=`로 `orbit-backup-fail.service`가 `healthping.sh fail`을 실행해 실패 신호를 보낸다(아래 생존 신호 참고).
- `orbit-healthping.service` + `.timer`: 5분마다 `healthping.sh`가 `127.0.0.1:8000/api/healthz`를 확인한다. 200이면 `ORBIT_HEALTHPING_URL`로, 아니면 `<URL>/fail`로 GET을 보낸다(healthchecks.io 형식, ADR-0044 §4). URL이 없으면 아무 일도 하지 않는다.

설치(root):
```bash
sudo install -m 0600 deploy/systemd/orbit.env.example /etc/orbit/orbit.env   # 값을 실제 위치로 고친다
sudo cp deploy/systemd/orbit-secrets.service deploy/systemd/orbit-backup.service deploy/systemd/orbit-backup.timer \
  deploy/systemd/orbit-backup-fail.service deploy/systemd/orbit-healthping.service deploy/systemd/orbit-healthping.timer /etc/systemd/system/
sudo mkdir -p /etc/systemd/system/docker.service.d
sudo cp deploy/systemd/docker.service.d/orbit-secrets.conf /etc/systemd/system/docker.service.d/
sudo systemctl daemon-reload
sudo systemctl enable --now orbit-secrets.service orbit-backup.timer orbit-healthping.timer
```

생존 신호: 수신 서비스(예: healthchecks.io)에서 체크를 만들고(주기 5분, 유예 10분 안팎) ping URL을 `/etc/orbit/orbit.env`의 `ORBIT_HEALTHPING_URL`에 넣는다. URL에 토큰이 있으므로 비밀로 다루고, 스크립트는 URL을 로그에 남기지 않는다. 신호가 끊기면 수신 서비스가 알린다. 백업 실패 신호는 같은 URL로 가므로 다음 5분 주기 신호가 상태를 되돌리지만, 알림은 `/fail`을 받은 시점에 이미 나간다.
저장소 경로는 `/opt/orbit`을 가정한다(다르면 유닛의 경로를 고친다). 첫 배포(`deploy.sh`)로 컨테이너를 만든 뒤에는 `restart: unless-stopped`가 재부팅 후 앱을 다시 올린다.
cron을 쓰려면 `0 3 * * * cd /opt/orbit && set -a && . /etc/orbit/orbit.env && deploy/scripts/backup.sh` 형태로 같은 환경 변수를 준다.

### 확인
```bash
systemctl status orbit-secrets orbit-backup.timer orbit-backup.service
journalctl -u orbit-secrets -u orbit-backup -b      # 이번 부팅의 로그
```
복호화는 root(systemd)가 실행하므로 root의 gcloud 자격이 VM 서비스 계정이어야 한다.
```bash
sudo gcloud auth list                                  # 활성 계정이 VM 서비스 계정인지
systemctl is-active network-online.target              # 네트워크가 올라온 뒤에 실행되는지
```

### 복호화가 실패했을 때
복호화·검증이 끝내 실패하면 `orbit-secrets`가 failed 상태이고 Docker와 앱은 뜨지 않는다. 순서대로 한다.
1. 원인을 확인한다: `journalctl -u orbit-secrets -b`(KMS 권한, 서비스 계정, 네트워크, `*.enc` 파일, 검증 메시지).
2. 고친 뒤 `sudo systemctl start orbit-secrets`.
3. 성공하면 `sudo systemctl start docker`(컨테이너는 `restart: unless-stopped`로 올라온다).

주의: `systemctl restart orbit-secrets`는 `Requires` 때문에 **Docker와 모든 컨테이너를 함께 재시작**한다. 비밀값을 바꿔 다시 풀 때만 쓴다.

## 7. 복구
```bash
gcloud storage ls gs://$BUCKET/
deploy/scripts/restore.sh --yes gs://$BUCKET/orbit-20260101T030000Z   # 접미사(.dump.enc/.key.enc) 없이
```
앱을 멈추고 `pg_restore --clean`으로 `orbit` DB를 덮어쓴 뒤 앱을 다시 시작한다. 덤프 시점의 마이그레이션 리비전이 코드와 다르면 앱이 시작을 거부한다. 이때는 `deploy.sh`로 `migrate`를 다시 실행한다.
첫 배포 뒤 한 번 실제로 복구해 본다(ADR-0022 §5).

## 로컬 검증
`ORBIT_SECRETS_DIR`을 더미 파일이 든 디렉터리로 두고 `ORBIT_APP_UID=$(id -u) ORBIT_SKIP_DECRYPT=1 deploy/scripts/deploy.sh`를 실행한다. 백업·복구는 `ORBIT_BACKUP_NO_ENCRYPT=1`(평문, 로컬 전용)로 왕복할 수 있다.
