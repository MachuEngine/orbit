"""deploy/scripts/decrypt-secrets.sh: 복호화 실패 정리·출력 경로 거부 (ADR-0022 §2)."""

import os
from pathlib import Path

import pytest

from deploy_shell_support import BASH, run_script, write_exe

pytestmark = pytest.mark.skipif(BASH is None, reason="bash가 필요하다")

FAKE_GCLOUD = """
# kms decrypt만 흉내 낸다: 암호문 파일 내용을 그대로 평문 파일에 쓴다.
for a in "$@"; do
  case $a in --ciphertext-file=*) c=${a#*=};; --plaintext-file=*) p=${a#*=};; esac
done
cp "$c" "$p"
"""
GOOD = {
    "postgres.env": "POSTGRES_PASSWORD=s0\nORBIT_OWNER_PASSWORD=o0\nORBIT_APP_PASSWORD=a0\n",
    "app.env": "ORBIT_DATABASE_URL=postgresql+psycopg://orbit_app:x@postgres:5432/orbit\n",
    "migrate.env": "ORBIT_DATABASE_URL=x\n",
    "data_key": "k" * 44 + "\n",
    "session_signing_key": "s" * 48 + "\n",
}


def _setup(tmp_path: Path, files: dict[str, str]) -> tuple[Path, Path, dict[str, str]]:
    fakebin, enc, out = tmp_path / "bin", tmp_path / "enc", tmp_path / "out"
    fakebin.mkdir()
    enc.mkdir()
    write_exe(fakebin / "gcloud", FAKE_GCLOUD)
    for name, text in files.items():
        (enc / f"{name}.enc").write_text(text)
    env = {
        "ORBIT_KMS_PROJECT": "p",
        "ORBIT_KMS_LOCATION": "l",
        "ORBIT_KMS_KEYRING": "k",
        "ORBIT_KMS_KEY": "k",
        "ORBIT_ENC_DIR": str(enc),
        "ORBIT_SECRETS_DIR": str(out),
        "ORBIT_APP_UID": str(os.getuid()),
        "ORBIT_ALLOW_NON_TMPFS": "1",  # 로컬 검증 전용 우회
    }
    return fakebin, out, env


def test_success_leaves_files_with_owner_only_modes(tmp_path: Path) -> None:
    fakebin, out, env = _setup(tmp_path, GOOD)
    result = run_script("decrypt-secrets.sh", env, fakebin)
    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in out.iterdir()) == sorted(GOOD)
    assert (out / "data_key").stat().st_mode & 0o777 == 0o400


def test_validation_failure_removes_decrypted_files(tmp_path: Path) -> None:
    bad = {**GOOD, "postgres.env": GOOD["postgres.env"].replace("a0", "orbit_dev_app_only")}
    fakebin, out, env = _setup(tmp_path, bad)
    result = run_script("decrypt-secrets.sh", env, fakebin)
    assert result.returncode != 0
    assert list(out.iterdir()) == []  # 풀어 둔 평문이 남지 않는다


def test_missing_required_file_removes_decrypted_files(tmp_path: Path) -> None:
    files = {k: v for k, v in GOOD.items() if k != "data_key"}
    fakebin, out, env = _setup(tmp_path, files)
    result = run_script("decrypt-secrets.sh", env, fakebin)
    assert result.returncode != 0
    assert list(out.iterdir()) == []


@pytest.mark.parametrize("bad_dir", ["", "/", "//", "relative/dir"])
def test_unsafe_output_dir_is_rejected_before_start(tmp_path: Path, bad_dir: str) -> None:
    fakebin, _, env = _setup(tmp_path, GOOD)
    env["ORBIT_SECRETS_DIR"] = bad_dir
    result = run_script("decrypt-secrets.sh", env, fakebin)
    assert result.returncode == 1
    assert "거부" in result.stderr
