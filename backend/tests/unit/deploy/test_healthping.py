"""deploy/scripts/healthping.sh: 생존 신호 전송 분기 (ADR-0044 §4). 값은 모두 합성이다."""

import subprocess
from pathlib import Path

import pytest

from deploy_shell_support import BASH, SCRIPTS, write_exe

pytestmark = pytest.mark.skipif(BASH is None, reason="bash가 필요하다")

URL = "https://ping.example.test/synthetic-token-1234"
# curl 대역. 설정을 표준 입력(-K -)으로 받는 호출은 핑이고, 나머지는 앱 헬스체크다.
FAKE_CURL = """
if [[ "$*" == *"-K -"* ]]; then
  url=$(sed -n 's/^url = "\\(.*\\)"$/\\1/p')
  echo "ping $url" >>"$LOG"
  exit "${PING_RC:-0}"
fi
echo "health $*" >>"$LOG"
exit "${HEALTH_RC:-0}"
"""


def _run(
    tmp_path: Path, args: list[str] | None = None, **extra: str
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    assert BASH is not None
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    write_exe(fakebin / "curl", FAKE_CURL)
    log = tmp_path / "calls.log"
    result = subprocess.run(  # noqa: S603 (고정 스크립트, 합성 입력)
        [BASH, str(SCRIPTS / "healthping.sh"), *(args or [])],
        env={"PATH": f"{fakebin}:/usr/bin:/bin", "LOG": str(log), **extra},
        capture_output=True,
        text=True,
        check=False,
    )
    return result, log.read_text().splitlines() if log.exists() else []


def test_healthy_app_pings_url(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, ORBIT_HEALTHPING_URL=URL)
    assert result.returncode == 0, result.stderr
    assert calls[-1] == f"ping {URL}"
    assert calls[0].startswith("health ") and "/api/healthz" in calls[0]
    assert URL not in result.stdout + result.stderr


def test_unhealthy_app_sends_fail_signal(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, ORBIT_HEALTHPING_URL=URL + "/", HEALTH_RC="22")
    assert result.returncode != 0
    assert calls[-1] == f"ping {URL}/fail"
    assert f"ping {URL}" not in calls[:-1]  # 성공 신호는 보내지 않는다
    assert "synthetic-token" not in result.stdout + result.stderr


def test_ping_failure_is_reported_without_leaking_url(tmp_path: Path) -> None:
    result, _ = _run(tmp_path, ORBIT_HEALTHPING_URL=URL, PING_RC="7")
    assert result.returncode != 0
    assert "synthetic-token" not in result.stdout + result.stderr


def test_unset_url_is_noop(tmp_path: Path) -> None:
    result, calls = _run(tmp_path)
    assert result.returncode == 0
    assert calls == []


def test_fail_argument_sends_fail_without_health_check(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, ["fail"], ORBIT_HEALTHPING_URL=URL)
    assert result.returncode == 0, result.stderr
    assert calls == [f"ping {URL}/fail"]


def test_fail_argument_without_url_is_noop(tmp_path: Path) -> None:
    result, calls = _run(tmp_path, ["fail"])
    assert result.returncode == 0
    assert calls == []
