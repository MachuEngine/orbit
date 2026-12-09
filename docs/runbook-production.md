# 운영 배포 런북 (개발자 직접 작업)

12c까지 코드와 스크립트는 준비되어 있다. 이 문서는 개발자 계정·결정이 필요한 단계만 순서대로 적는다. 명령의 세부 동작은 `deploy/README.md`, 결정 근거는 ADR-0022·ADR-0043·ADR-0044를 본다.

- 비용 원칙: GCP 무료 등급(e2-micro, us-west1)만 쓴다. 무료 등급 밖 항목은 KMS 수동 키(소액)와 외부 IPv4(무료 적용 여부 미확인)다. 첫 달 청구서에서 SKU를 확인한다(ADR-0022 §7).
- 예상 소요: 1~2시간(OAuth 콘솔과 Tailscale 승인 대기 포함).
- 준비물: gcloud CLI 로그인, Tailscale 계정, Google Cloud OAuth 클라이언트, OpenRouter API 키, Vercel AI Gateway 키(`AI_GATEWAY_API_KEY`, G3 인젝션 경고용. 없으면 워커가 시작하지 않는다), healthchecks.io 계정.

## 0. 먼저 정할 것 (권장값)

| 결정 | 권장 | 이유 |
| --- | --- | --- |
| OAuth 게시 상태 | **프로덕션 게시, 검증 신청 안 함** | 테스트 상태는 갱신 토큰이 7일 뒤 만료되어 매주 다시 연결해야 한다. 미검증 앱은 "확인되지 않은 앱" 경고를 한 번 넘기면 본인 계정으로 쓸 수 있다(사용자 100명 미만). |
| OpenRouter 월 한도 | **키 한도 월 $5** | 앱의 일일 상한($1, ADR-0044)이 기록 손실로 덜 셀 수 있어 최종 상한을 계정에 둔다. 총예산 5만원 안에 들어간다. |
| run 한도 | 기본값 유지(시간당 30, 일 $1, 동시 2) | 측정값이 아니다. 1주 관찰 뒤 조정한다. |
| GCP 예산 알림 | 월 $1, 50·90·100% 알림 | 무료 등급 밖 과금을 일찍 잡는다. |

## 1. GCP 프로젝트 (콘솔)
1. 새 프로젝트를 만들고 결제 계정을 연결한다. 프로젝트 ID를 적어 둔다.
2. 결제 → 예산 및 알림 → 월 $1 예산, 50·90·100% 이메일 알림.

## 2. 자원 만들기 (내 컴퓨터)
```bash
gcloud auth login
export PROJECT=<프로젝트 ID>
deploy/scripts/gcp-provision.sh            # 만들 자원 목록을 보여 주고 확인을 받는다
```
API, 서비스 계정, KMS 키, 백업 버킷(7일 삭제), 전용 VPC(IAP SSH만 허용), e2-micro VM을 만든다. 이미 있으면 건너뛴다.

## 3. VM 초기화 (VM)
```bash
# 내 컴퓨터
gcloud compute scp --project=$PROJECT --zone=us-west1-b --tunnel-through-iap deploy/scripts/vm-bootstrap.sh orbit-vm:~/
gcloud compute ssh orbit-vm --project=$PROJECT --zone=us-west1-b --tunnel-through-iap
# VM (버킷 기본값은 <프로젝트 ID>-orbit-backup)
sudo PROJECT=<프로젝트 ID> BUCKET=<버킷 이름> REGION=us-west1 bash ~/vm-bootstrap.sh
sudo tailscale up                          # 출력된 URL을 열어 tailnet에 승인
sudo tailscale serve --bg 8000
tailscale status --json | grep -m1 DNSName # 예: orbit-vm.tailXXXX.ts.net.  (끝 점 제외)
```
Tailscale 관리 콘솔에서 HTTPS 인증서(MagicDNS + HTTPS)가 켜져 있어야 `serve`가 동작한다. 이 주소를 아래에서 `TS_HOST`로 쓴다.

## 4. Google OAuth 콘솔
1. API 및 서비스 → OAuth 동의 화면: 외부, 앱 이름, 본인 이메일. 범위는 앱이 요청하는 Gmail·Calendar·Docs 범위.
2. 사용자 인증 정보 → OAuth 클라이언트(웹 애플리케이션). 승인된 리디렉션 URI 두 개:
   - `https://<TS_HOST>/api/auth/google/callback`
   - `https://<TS_HOST>/api/connections/google/callback`
3. Gmail API, Google Calendar API, Google Docs API, Google Drive API를 사용 설정한다(연결 오류의 흔한 원인).
4. 게시 상태: §0 결정대로 프로덕션 게시.

## 5. OpenRouter (웹)
1. Settings → Privacy: 학습에 데이터를 쓰는 제공자를 허용하지 않는다(메일·문서 내용이 지나간다).
2. 운영 전용 API 키를 새로 만들고 키 한도를 §0 값으로 둔다. 평가용 키와 나눈다.

## 6. 비밀값 만들기·업로드 (내 컴퓨터)
```bash
export PROJECT=<프로젝트 ID> TS_HOST=<orbit-vm.tailXXXX.ts.net>
deploy/scripts/make-secrets.sh             # 클라이언트 ID·시크릿, OpenRouter 키, AI Gateway 키, 허용 이메일을 묻는다(화면에 보이지 않음)
```
**최초 배포 때 한 번만 실행한다.** 다시 실행하면 DB 비밀번호와 `data_key`가 새로 만들어져 기존 DB에 접속하지 못하고 저장된 Google 연결 토큰도 풀지 못한다. DB 비밀번호와 암호화 키는 스크립트가 만든다. 평문 임시 파일은 종료·중단 때 지우지만 macOS APFS에서는 덮어쓰기 삭제가 보장되지 않는다. 평문은 임시 디렉터리에서 지우고 KMS로 암호화한 `*.enc`만 남긴다. AI Gateway 키를 비워 두면 `ORBIT_INJECTION_GUARD=off`로 만든다(G3 경고 꺼짐). 공백·따옴표·`#`·`$`·`\`가 든 값은 거부한다. 끝에 출력되는 명령을 그대로 실행한다.
```bash
gcloud compute scp --project=$PROJECT --zone=us-west1-b --tunnel-through-iap --recurse ./orbit-secrets-enc orbit-vm:~/orbit-secrets-enc
# VM
sudo install -m 0600 -o root -g root ~/orbit-secrets-enc/*.enc /etc/orbit/secrets/ && rm -r ~/orbit-secrets-enc
``` 업로드 뒤 내 컴퓨터의 `orbit-secrets-enc/`는 지워도 된다(복호화 권한은 VM 서비스 계정에만 있다).

## 7. 생존 신호 (healthchecks.io)
1. 체크를 만든다: 주기 5분, 유예 10분. 알림 채널(이메일)을 연결한다.
2. VM에서 ping URL을 넣는다. URL에 토큰이 있으니 다른 곳에 남기지 않는다.
```bash
sudoedit /etc/orbit/orbit.env              # ORBIT_HEALTHPING_URL=https://hc-ping.com/<uuid>
```

## 8. 배포 (VM)
```bash
sudo /opt/orbit/deploy/scripts/vm-go-live.sh --backup-now
```
비밀값 확인 → 배포 → systemd 유닛 활성화 → `healthz` 확인 → `FORWARDED_ALLOW_IPS` 판정 → 백업 1회를 한다. 판정이 "맞지 않을 수 있다"로 나오면 `docker logs orbit-app-1 2>&1 | tail -3`에 찍힌 주소로 `deploy/README.md` §4대로 값을 바꿔 다시 배포한다.

run이 끝나지 않은 채 남으면(프로세스 중단 등) 그 run은 생성 뒤 1시간 동안 동시 run 상한(2)에 잡힌다. 그동안 새 요청은 429다.

## 9. 확인
1. 브라우저(Tailscale 연결 기기)에서 `https://<TS_HOST>` 로그인 → Google 연결 → 일정 조회.
2. 브라우저 개발자 도구 콘솔에 CSP 위반이 없는지 본다(ADR-0044 §5 미검증 항목).
3. 복구 연습: `gcloud storage ls gs://<버킷>/` 로 백업을 확인하고 `deploy/README.md` §7대로 한 번 복구한다.
4. healthchecks.io 체크가 초록색인지, `sudo systemctl stop docker`로 끊었을 때 10~15분 안에 알림이 오는지 한 번 확인하고 `sudo systemctl start docker`로 되돌린다.
5. 재부팅 확인: `sudo reboot` 뒤 앱이 다시 뜨는지(`orbit-secrets` → Docker 순서).

## 10. 실계정 계약 테스트 (6E)
테스트 전용 Google 계정으로 계약 묶음을 실행한다. 실제 쓰기(일정 생성·메일 발송)가 있으므로 실행 전에 대상과 범위를 다시 정한다.

## 11. 1주 관찰 (12d)
- 매일: healthchecks 상태, `journalctl -u orbit-backup` 성공, run 종료 로그의 `cost_usd` 합.
- 1주 뒤: 메모리(`free -m`, 스왑 사용량), OpenRouter 청구액과 run 비용 기록 대조, GCP 청구 SKU(외부 IPv4·KMS) 확인 → ADR-0022 채택 여부와 run 한도 조정을 결정한다.

## 12. 지표 보기 (Mac, ADR-0046)

앱은 `GET /metrics`로 본문 없는 지표만 노출한다. 수집·저장·화면은 VM이 아니라 Mac의 Docker Compose가 맡는다. Mac이 꺼진 동안은 지표에 빈 구간이 생기고, 상시 경보는 계속 healthchecks.io가 맡는다.

1. Mac이 tailnet에 연결돼 있어야 한다(Tailscale 실행).
2. `cd deploy/observability`
3. `cp targets.example.json targets.json` 후 호스트를 실제 `orbit-vm.<tailnet>.ts.net`으로 고친다. `cp .env.example .env` 후 Grafana 관리자 비밀번호를 정한다. 두 파일은 git에서 제외돼 있다.
4. `test -f targets.json && docker compose up -d` 후(파일이 없으면 Docker가 같은 이름의 디렉터리를 만들어 수집 설정이 깨진다) `http://127.0.0.1:3000`에서 로그인하면 "Orbit 운영" 대시보드가 있다. Prometheus 대상 상태는 Grafana Explore에서 `up{job="orbit"}`로 본다.
5. 끄려면 `docker compose down`(데이터 유지) 또는 `down -v`(데이터 삭제).

지표 라벨에는 상태·도구 이름·경로 템플릿 같은 작은 고정 집합만 쓴다. 2026-12-09 VM 배포(`d16c954`) 직후 잰 값: app 컨테이너 133.8MiB(배포 전 137.3MiB), postgres 65.4MiB, 스왑 99MiB. 재시작 직후 유휴 상태 한 번의 값이라 run이 쌓인 뒤의 영향은 아직 모른다. §11 1주 관찰 때 `docker stats`로 다시 잰다. tailnet에서 `https://<TS_HOST>/metrics`가 200을 돌려주고 라벨에 method·route·status_class 같은 고정 값만 있는 것을 확인했다. Mac Prometheus가 이 대상을 `up`으로 수집하는 것(시계열 71개)도 확인했다.
