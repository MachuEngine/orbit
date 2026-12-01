"""deploy/scripts/validate-secrets.sh: 풀어 둔 비밀값 점검 (ADR-0022 §3). 값은 모두 합성이다."""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "deploy" / "scripts" / "validate-secrets.sh"
GOOD_PG = {
    "POSTGRES_PASSWORD": "pgsuper0synthetic",
    "ORBIT_OWNER_PASSWORD": "pgowner0synthetic",
    "ORBIT_APP_PASSWORD": "pgapp0synthetic",
}
GOOD_APP = "ORBIT_DATABASE_URL=postgresql+psycopg://orbit_app:x@postgres:5432/orbit\n"

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash가 필요하다")


def _run(
    tmp_path: Path, pg: dict[str, str], app: str = GOOD_APP
) -> subprocess.CompletedProcess[str]:
    (tmp_path / "postgres.env").write_text("".join(f"{k}={v}\n" for k, v in pg.items()))
    (tmp_path / "app.env").write_text(app)
    assert BASH is not None
    return subprocess.run(  # noqa: S603 (고정 스크립트, 합성 입력)
        [BASH, str(SCRIPT)],
        env={"ORBIT_SECRETS_DIR": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )


def test_valid_files_pass(tmp_path: Path) -> None:
    assert _run(tmp_path, GOOD_PG).returncode == 0


def test_quoted_valid_value_and_inline_comment_pass(tmp_path: Path) -> None:
    pg = {
        **GOOD_PG,
        "ORBIT_APP_PASSWORD": '"pgapp0synthetic" # c',
        "POSTGRES_PASSWORD": "x1  # 주석",
    }
    assert _run(tmp_path, pg).returncode == 0


def test_hash_without_leading_space_is_part_of_value(tmp_path: Path) -> None:
    assert _run(tmp_path, {**GOOD_PG, "ORBIT_APP_PASSWORD": "a#x"}).returncode == 0


@pytest.mark.parametrize(
    "value",
    [
        "",
        '""',
        "''",
        "   ",
        "orbit_dev_app_only",
        '"orbit_dev_app_only"',
        "'orbit_dev_x'",
        "orbit_dev_x # c",
        '"orbit_dev_app_only" # c',
        "'orbit_dev_x' #c",
        "#x",
        " #x",
    ],
)
def test_empty_or_dev_default_is_rejected(tmp_path: Path, value: str) -> None:
    result = _run(tmp_path, {**GOOD_PG, "ORBIT_APP_PASSWORD": value})
    assert result.returncode == 1, result.stderr
    assert "ORBIT_APP_PASSWORD" in result.stderr


def test_missing_key_is_rejected(tmp_path: Path) -> None:
    pg = {k: v for k, v in GOOD_PG.items() if k != "ORBIT_OWNER_PASSWORD"}
    result = _run(tmp_path, pg)
    assert result.returncode == 1
    assert "ORBIT_OWNER_PASSWORD" in result.stderr


@pytest.mark.parametrize(
    "line",
    [
        "ORBIT_OWNER_PASSWORD=x\n",
        "ORBIT_MIGRATION_DATABASE_URL=postgresql+psycopg://u:p@h/db\n",
        "ORBIT_DATABASE_URL=postgresql+psycopg://orbit_owner:p@h/db\n",
        "ORBIT_DATABASE_URL=postgresql+psycopg://ORBIT_OWNER:p@h/db\n",
        "ORBIT_DATABASE_URL=postgresql+psycopg://Orbit_Owner:p@h/db\n",
    ],
)
def test_owner_credentials_in_app_env_are_rejected(tmp_path: Path, line: str) -> None:
    result = _run(tmp_path, GOOD_PG, GOOD_APP + line)
    assert result.returncode == 1
    assert "app.env" in result.stderr
