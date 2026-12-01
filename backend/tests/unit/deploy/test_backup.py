"""deploy/scripts/backup.sh: staging 이동·실패 정리·최종 키 삭제 분기 (ADR-0022 §5)."""

import shutil
from pathlib import Path

import pytest

from deploy_shell_support import BASH, run_script, write_exe

pytestmark = [
    pytest.mark.skipif(BASH is None, reason="bash가 필요하다"),
    pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl이 필요하다"),
]

# GCS를 $GCS_DIR 폴더로 흉내 낸다. FAIL_DUMP_MV=1이면 덤프 이동만 실패시킨다.
# LS_MODE: 비어 있음=존재 여부대로(없으면 객체 없음 오류), missing=항상 없음, error=그 밖의 오류.
FAKE_GCLOUD = """
set -euo pipefail
obj() { echo "$GCS_DIR/${1#gs://*/}"; }
case "$1 $2" in
  "kms encrypt") (printf 'ENC:'; cat) ;;
  "storage cp") f=$(obj "$4"); mkdir -p "$(dirname "$f")"; cat > "$f" ;;
  "storage mv")
    if [[ "${FAIL_DUMP_MV:-}" == 1 && "$3" == *dump.enc ]]; then echo "mv failed" >&2; exit 1; fi
    f=$(obj "$4"); mkdir -p "$(dirname "$f")"; mv "$(obj "$3")" "$f" ;;
  "storage rm") shift 2; for o in "$@"; do rm -f "$(obj "$o")"; done ;;
  "storage ls")
    case "${LS_MODE:-}" in
      missing) echo "ERROR: (gcloud.storage.ls) One or more URLs matched no objects." >&2; exit 1 ;;
      error) echo "ERROR: (gcloud.storage.ls) Could not reach the network." >&2; exit 1 ;;
    esac
    if [[ ! -e "$(obj "$3")" ]]; then
      echo "ERROR: (gcloud.storage.ls) One or more URLs matched no objects." >&2; exit 1
    fi ;;
  *) echo "unexpected: $*" >&2; exit 2 ;;
esac
"""


def _setup(tmp_path: Path, **extra: str) -> tuple[Path, Path, dict[str, str]]:
    fakebin, gcs = tmp_path / "bin", tmp_path / "gcs"
    fakebin.mkdir()
    gcs.mkdir()
    write_exe(fakebin / "gcloud", FAKE_GCLOUD)
    write_exe(fakebin / "docker", 'echo "synthetic dump bytes"\n')  # compose exec ... pg_dump 대신
    env = {
        "GCS_DIR": str(gcs),
        "BUCKET": "b",
        "ORBIT_KMS_PROJECT": "p",
        "ORBIT_KMS_LOCATION": "l",
        "ORBIT_KMS_KEYRING": "k",
        "ORBIT_KMS_KEY": "k",
        **extra,
    }
    return fakebin, gcs, env


def _objects(gcs: Path) -> list[str]:
    return sorted(str(p.relative_to(gcs)) for p in gcs.rglob("*") if p.is_file())


def test_success_leaves_both_final_objects_and_no_staging(tmp_path: Path) -> None:
    fakebin, gcs, env = _setup(tmp_path)
    result = run_script("backup.sh", env, fakebin)
    assert result.returncode == 0, result.stderr
    names = _objects(gcs)
    assert len(names) == 2
    assert names[0].endswith(".dump.enc") and names[1].endswith(".key.enc")
    assert not any(n.startswith("staging/") for n in names)


def test_dump_failure_leaves_no_final_objects(tmp_path: Path) -> None:
    fakebin, gcs, env = _setup(tmp_path)
    write_exe(fakebin / "docker", "exit 1\n")
    result = run_script("backup.sh", env, fakebin)
    assert result.returncode != 0
    assert _objects(gcs) == []


def test_dump_move_failure_removes_key_when_dump_confirmed_missing(tmp_path: Path) -> None:
    fakebin, gcs, env = _setup(tmp_path, FAIL_DUMP_MV="1")
    result = run_script("backup.sh", env, fakebin)
    assert result.returncode != 0
    assert _objects(gcs) == []  # 최종 키도 staging도 남지 않는다


def test_dump_move_failure_keeps_key_when_dump_state_unknown(tmp_path: Path) -> None:
    fakebin, gcs, env = _setup(tmp_path, FAIL_DUMP_MV="1", LS_MODE="error")
    result = run_script("backup.sh", env, fakebin)
    assert result.returncode != 0
    assert [n for n in _objects(gcs) if n.endswith(".key.enc")] != []
    assert not any(n.startswith("staging/") for n in _objects(gcs))
    assert "경고" in result.stderr


def test_ls_missing_message_is_what_allows_key_removal(tmp_path: Path) -> None:
    # 객체 없음 메시지를 준 경우도 키를 지운다. 위의 error 경우와 구별되는지 확인한다.
    fakebin, gcs, env = _setup(tmp_path, FAIL_DUMP_MV="1", LS_MODE="missing")
    result = run_script("backup.sh", env, fakebin)
    assert result.returncode != 0
    assert _objects(gcs) == []
    assert "경고" not in result.stderr
