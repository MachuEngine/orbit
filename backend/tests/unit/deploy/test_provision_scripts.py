"""deploy 자동화 스크립트(gcp-provision, make-secrets, vm-go-live, vm-bootstrap). 값은 합성이다."""

import os
import subprocess
from pathlib import Path

import pytest

from deploy_shell_support import BASH, SCRIPTS, run_script, write_exe

SH: str = BASH or "bash"
pytestmark = pytest.mark.skipif(BASH is None, reason="bash가 필요하다")

# 호출을 로그에 남기고, FAKE_EXISTING=1이면 describe가 성공한다(자원이 이미 있는 상태).
FAKE_GCLOUD_LOG = """
echo "$*" >> "$FAKE_LOG"
case "$*" in *describe*) [[ "${FAKE_EXISTING:-}" == 1 ]] && exit 0 || exit 1;; esac
exit 0
"""


def _fakebin(tmp_path: Path, gcloud: str = FAKE_GCLOUD_LOG) -> tuple[Path, Path]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    log = tmp_path / "calls.log"
    write_exe(fakebin / "gcloud", gcloud)
    return fakebin, log


def _calls(log: Path) -> str:
    return log.read_text() if log.exists() else ""


def test_provision_creates_missing_resources(tmp_path: Path) -> None:
    fakebin, log = _fakebin(tmp_path)
    env = {"PROJECT": "p", "FAKE_LOG": str(log), "HOME": str(tmp_path)}
    r = subprocess.run(  # noqa: S603
        [SH, str(SCRIPTS / "gcp-provision.sh"), "--yes"],
        env={"PATH": f"{fakebin}:/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    calls = _calls(log)
    for expected in (
        "instances create orbit-vm",
        "networks create orbit-net",
        "keys create orbit-secrets",
        "buckets create gs://p-orbit-backup",
        "service-accounts create orbit-vm",
        "--source-ranges=35.235.240.0/20",
    ):
        assert expected in calls
    assert "--shielded-secure-boot" in calls


def test_provision_is_idempotent_when_everything_exists(tmp_path: Path) -> None:
    fakebin, log = _fakebin(tmp_path)
    env = {"PROJECT": "p", "FAKE_LOG": str(log), "FAKE_EXISTING": "1"}
    r = subprocess.run(  # noqa: S603
        [SH, str(SCRIPTS / "gcp-provision.sh"), "--yes"],
        env={"PATH": f"{fakebin}:/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    calls = _calls(log)
    assert " create " not in calls  # 이미 있으면 생성 호출이 없다


def test_provision_aborts_without_yes(tmp_path: Path) -> None:
    fakebin, log = _fakebin(tmp_path)
    r = subprocess.run(  # noqa: S603
        [SH, str(SCRIPTS / "gcp-provision.sh")],
        env={"PATH": f"{fakebin}:/usr/bin:/bin", "PROJECT": "p", "FAKE_LOG": str(log)},
        input="n\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode != 0
    assert _calls(log) == ""  # gcloud를 부르지 않았다


FAKE_KMS = """
echo "$*" >> "$FAKE_LOG"
for a in "$@"; do
  case $a in --ciphertext-file=*) c=${a#*=};; --plaintext-file=*) p=${a#*=};; esac
done
[[ -n "${c:-}" ]] && { echo ENC > "$c"; }
exit 0
"""
FAKE_UV = """
# keygen 호출만 흉내 낸다: 마지막 인자 경로에 키 파일을 쓴다.
for a in "$@"; do p=$a; done
echo "FAKEKEKFAKEKEKFAKEKEKFAKEKEKFAKEKEKFAKEKEK=" > "$p"
"""
SECRETS = [
    "cid-SECRET-1.apps",
    "csecret-SECRET-2",
    "or-key-SECRET-3",
    "me@example.test",
    "gw-SECRET-4",
]


def _make_secrets(
    tmp_path: Path, inputs: list[str], out: Path, args: tuple[str, ...] = ("--yes",)
) -> tuple[subprocess.CompletedProcess[str], Path]:
    fakebin, log = _fakebin(tmp_path, FAKE_KMS)
    write_exe(fakebin / "uv", FAKE_UV)
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir()
    r = subprocess.run(  # noqa: S603
        [SH, str(SCRIPTS / "make-secrets.sh"), *args],
        env={
            "PATH": f"{fakebin}:/usr/bin:/bin",
            "PROJECT": "p",
            "TS_HOST": "orbit-vm.tail1.ts.net",
            "OUT": str(out),
            "FAKE_LOG": str(log),
            "TMPDIR": str(tmpdir),
        },
        input="\n".join(inputs) + "\n",
        capture_output=True,
        text=True,
        check=False,
    )
    return r, tmpdir


def test_make_secrets_creates_five_enc_and_leaks_nothing(tmp_path: Path) -> None:
    out = tmp_path / "enc-out"
    r, tmpdir = _make_secrets(tmp_path, SECRETS, out)
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in out.iterdir()) == sorted(
        f"{n}.enc"
        for n in ("postgres.env", "migrate.env", "app.env", "data_key", "session_signing_key")
    )
    assert list(tmpdir.iterdir()) == []  # 평문 임시 디렉터리를 지웠다
    for s in SECRETS[:3] + SECRETS[4:]:
        assert s not in r.stdout + r.stderr
    assert os.environ.get("FAKE_LOG") is None


def test_make_secrets_aborts_without_confirmation(tmp_path: Path) -> None:
    out = tmp_path / "enc-out"
    r, _ = _make_secrets(tmp_path, ["no", *SECRETS], out, args=())
    assert r.returncode != 0
    assert "재실행하면" in r.stderr
    assert not out.exists()


def test_make_secrets_refuses_existing_out(tmp_path: Path) -> None:
    out = tmp_path / "enc-out"
    out.mkdir()
    r, _ = _make_secrets(tmp_path, SECRETS, out)
    assert r.returncode != 0
    assert "거부" in r.stderr


def test_make_secrets_rejects_value_with_space(tmp_path: Path) -> None:
    out = tmp_path / "enc-out"
    r, _ = _make_secrets(tmp_path, ["a b", *SECRETS[1:]], out)
    assert r.returncode != 0
    assert not out.exists()


def _go_live_env(tmp_path: Path, enc: Path) -> dict[str, str]:
    envf = tmp_path / "orbit.env"
    envf.write_text("ORBIT_KMS_PROJECT=p\n")
    return {"ORBIT_ENV_FILE": str(envf), "ORBIT_ENC_DIR": str(enc)}


def test_go_live_fails_when_enc_missing(tmp_path: Path) -> None:
    enc = tmp_path / "enc"
    enc.mkdir()
    (enc / "app.env.enc").write_text("x")
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    r = run_script("vm-go-live.sh", _go_live_env(tmp_path, enc), fakebin)
    assert r.returncode == 1
    assert "postgres.env.enc" in r.stderr


def test_go_live_runs_deploy_then_enables_units(tmp_path: Path) -> None:
    enc = tmp_path / "enc"
    enc.mkdir()
    for n in ("postgres.env", "migrate.env", "app.env", "data_key", "session_signing_key"):
        (enc / f"{n}.enc").write_text("x")
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    log = tmp_path / "calls.log"
    for cmd in ("systemctl", "curl", "docker"):
        write_exe(fakebin / cmd, f'echo "{cmd} $*" >> "$FAKE_LOG"\n')
    write_exe(tmp_path / "deploy.sh", 'echo deploy >> "$FAKE_LOG"\n')
    env = {
        **_go_live_env(tmp_path, enc),
        "ORBIT_DEPLOY_SH": str(tmp_path / "deploy.sh"),
        "FAKE_LOG": str(log),
    }
    r = run_script("vm-go-live.sh", env, fakebin)
    assert r.returncode == 0, r.stderr
    lines = log.read_text().splitlines()
    assert lines[0] == "deploy"
    assert (
        "systemctl enable --now orbit-secrets.service orbit-backup.timer orbit-healthping.timer"
        in lines
    )


def test_bootstrap_syntax_and_guards(tmp_path: Path) -> None:
    # apt·systemd·root에 묶여 있어 실행 검증은 하지 않고 문법과 입력 검사만 본다.
    syntax = subprocess.run(  # noqa: S603
        [SH, "-n", str(SCRIPTS / "vm-bootstrap.sh")], check=False
    )
    assert syntax.returncode == 0
    r = run_script("vm-bootstrap.sh", {}, tmp_path)
    assert r.returncode != 0
    assert "PROJECT" in r.stderr
