"""deploy 스크립트 테스트 공용: 가짜 실행 파일을 PATH 앞에 둔다. 값은 모두 합성이다."""

import shutil
import stat
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "deploy" / "scripts"
BASH = shutil.which("bash")


def write_exe(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def run_script(name: str, env: dict[str, str], fakebin: Path) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    full = {"PATH": f"{fakebin}:/usr/bin:/bin", **env}
    return subprocess.run(  # noqa: S603 (고정 스크립트, 합성 입력)
        [BASH, str(SCRIPTS / name)], env=full, capture_output=True, text=True, check=False
    )
