"""run 한도·비용 기록·종료 로그 (ADR-0044 §1~§3). 데이터는 합성 값이다."""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text

from integration.runflow_support import DAY, Harness

Make = Callable[..., Awaitable[Harness]]
MOVE = {
    "handle": "E2",
    "start": "2026-11-12T14:00:00+09:00",
    "end": "2026-11-12T15:00:00+09:00",
}
PRICED = [
    {
        "text": "찾아본다.",
        "tool_calls": [{"name": "list_events", "arguments": DAY}],
        "input_tokens": 100,
        "output_tokens": 10,
        "cost_usd": 0.125,
    },
    {
        "text": None,
        "tool_calls": [{"name": "update_event_time", "arguments": MOVE}],
        "input_tokens": 200,
        "output_tokens": 20,
        "cost_usd": 0.25,
    },
    {"text": "취소했습니다.", "input_tokens": 50, "output_tokens": 5, "cost_usd": 0.5},
]


def _limit(h: Harness, **update: Any) -> None:
    app = h.transport.app
    app.state.settings = app.state.settings.model_copy(update=update)  # type: ignore[attr-defined]


async def _post(h: Harness, key: str | None = None) -> Any:
    headers = h.headers()
    if key is not None:
        headers["Idempotency-Key"] = key
    return await h.client.post("/api/runs", json={"message": "안녕"}, headers=headers)


async def _usage(h: Harness, run_id: uuid.UUID) -> tuple[Decimal | None, int | None, int | None]:
    async with h.db.workspace_session(h.ws) as s:
        row = (
            await s.execute(
                text("SELECT cost_usd, input_tokens, output_tokens FROM run WHERE id = :id"),
                {"id": run_id},
            )
        ).one()
    return row[0], row[1], row[2]


async def test_hourly_count_limit_returns_429_then_recovers(make_harness: Make) -> None:
    h = await make_harness([])
    _limit(h, run_max_per_hour=2)
    assert (await _post(h)).status_code == 201
    assert (await _post(h)).status_code == 201
    over = await _post(h)
    assert over.status_code == 429
    assert over.json() == {"detail": "usage_limit_exceeded"}
    assert await h.count("SELECT count(*) FROM run") == 2  # 거절된 요청은 run을 만들지 않았다
    h.clock.advance(timedelta(hours=1, seconds=1))
    assert (await _post(h)).status_code == 201


async def test_below_limit_is_accepted(make_harness: Make) -> None:
    h = await make_harness([])
    _limit(h, run_max_per_hour=3)
    for _ in range(3):
        assert (await _post(h)).status_code == 201


async def test_daily_cost_limit_uses_recorded_cost(make_harness: Make) -> None:
    h = await make_harness([])
    first = uuid.UUID((await _post(h)).json()["run_id"])
    async with h.db.workspace_session(h.ws) as s:
        await s.execute(text("UPDATE run SET cost_usd = 0.99 WHERE id = :id"), {"id": first})
    second = await _post(h)
    assert second.status_code == 201  # 0.99 < 1.0
    async with h.db.workspace_session(h.ws) as s:
        await s.execute(text("UPDATE run SET cost_usd = 0.5 WHERE cost_usd IS NOT NULL"))
        await s.execute(
            text("UPDATE run SET cost_usd = 0.5 WHERE id = :id"),
            {"id": uuid.UUID(second.json()["run_id"])},
        )
    over = await _post(h)  # 0.5 + 0.5 = 1.0 >= 한도
    assert over.status_code == 429
    assert over.json() == {"detail": "usage_limit_exceeded"}
    h.clock.advance(timedelta(hours=24, seconds=1))  # 24시간 창 밖이면 비용에 세지 않는다
    assert (await h.client.post("/api/dev/login")).status_code == 200  # 세션 만료 뒤 다시 로그인
    assert (await _post(h)).status_code == 201


async def test_idempotent_replay_ignores_limit(make_harness: Make) -> None:
    h = await make_harness([])
    key = str(uuid.uuid4())
    first = await _post(h, key)
    assert first.status_code == 201
    _limit(h, run_max_per_hour=1)
    replay = await _post(h, key)
    assert replay.status_code == 200
    assert replay.json()["run_id"] == first.json()["run_id"]
    assert (await _post(h)).status_code == 429  # 새 요청은 막힌다


async def test_concurrent_posts_do_not_exceed_limit(make_harness: Make) -> None:
    h = await make_harness([])
    _limit(h, run_max_per_hour=2)
    results = await asyncio.gather(*(_post(h) for _ in range(6)))
    codes = sorted(r.status_code for r in results)
    assert codes == [201, 201, 429, 429, 429, 429]
    assert await h.count("SELECT count(*) FROM run") == 2


async def test_run_cost_and_tokens_sum_across_approval_segments(
    make_harness: Make, caplog: pytest.LogCaptureFixture
) -> None:
    h = await make_harness(PRICED)
    caplog.set_level(logging.INFO, logger="orbit.runflow.usage")
    run_id = await h.start("점심을 2시로 옮겨줘")
    await h.work()
    assert await h.status(run_id) == "waiting_approval"
    waiting_cost, waiting_in, waiting_out = await _usage(h, run_id)
    assert (waiting_cost, waiting_in, waiting_out) == (Decimal("0.375"), 300, 30)
    assert not [r for r in caplog.records if "run 종료" in r.getMessage()]  # 아직 종료가 아니다

    approval_id = await h.approval_id(run_id)
    assert (await h.decide(approval_id, "reject")).status_code == 200
    await h.work()
    assert await h.status(run_id) == "succeeded"
    assert await _usage(h, run_id) == (Decimal("0.875"), 350, 35)

    lines = [r.getMessage() for r in caplog.records if "run 종료" in r.getMessage()]
    assert len(lines) == 1
    line = lines[0]
    for part in (
        f"run_id={run_id}",
        f"workspace_id={h.ws}",
        "status=succeeded",
        "steps=3",
        "input_tokens=350",
        "output_tokens=35",
        "cost_usd=0.875",
        "cost_incomplete=false",
        "duration_s=",
    ):
        assert part in line
    assert "점심" not in line  # 본문·프롬프트는 로그에 없다


async def test_unknown_cost_is_flagged_incomplete(
    make_harness: Make, caplog: pytest.LogCaptureFixture
) -> None:
    h = await make_harness([{"text": "답", "input_tokens": 7, "output_tokens": 3}])  # cost None
    caplog.set_level(logging.INFO, logger="orbit.runflow.usage")
    run_id = await h.start("안녕")
    await h.work()
    assert await h.status(run_id) == "succeeded"
    assert await _usage(h, run_id) == (Decimal("0"), 7, 3)
    assert any("cost_incomplete=true" in r.getMessage() for r in caplog.records)


async def test_failed_run_still_records_usage(
    make_harness: Make, caplog: pytest.LogCaptureFixture
) -> None:
    # 첫 호출은 비용이 있는 도구 호출이고, 스크립트가 소진되어 다음 LLM 호출이 실패한다.
    script = [PRICED[0]]
    h = await make_harness(script)
    caplog.set_level(logging.INFO, logger="orbit.runflow.usage")
    run_id = await h.start("안녕")
    await h.work()
    assert await h.status(run_id) == "failed"
    assert await _usage(h, run_id) == (Decimal("0.125"), 100, 10)
    assert any("status=failed" in r.getMessage() for r in caplog.records)


async def test_active_run_limit_counts_queued_and_running_not_waiting(make_harness: Make) -> None:
    h = await make_harness([])
    _limit(h, run_max_active=2)
    first = uuid.UUID((await _post(h)).json()["run_id"])  # queued
    assert (await _post(h)).status_code == 201
    over = await _post(h)
    assert over.status_code == 429
    assert over.json() == {"detail": "usage_limit_exceeded"}
    # 승인 대기는 세지 않는다(사용자가 방치할 수 있다)
    async with h.db.workspace_session(h.ws) as s:
        await s.execute(
            text("UPDATE run SET status = 'waiting_approval' WHERE id = :id"), {"id": first}
        )
    assert (await _post(h)).status_code == 201
    # 종료된 run도 세지 않는다
    async with h.db.workspace_session(h.ws) as s:
        await s.execute(text("UPDATE run SET status = 'succeeded'"))
    assert (await _post(h)).status_code == 201


async def test_stale_active_runs_older_than_an_hour_do_not_block(make_harness: Make) -> None:
    h = await make_harness([])
    _limit(h, run_max_active=2)
    assert (await _post(h)).status_code == 201
    assert (await _post(h)).status_code == 201
    assert (await _post(h)).status_code == 429
    async with h.db.workspace_session(h.ws) as s:  # 프로세스가 죽어 남은 run
        await s.execute(text("UPDATE run SET status = 'running'"))
    assert (await _post(h)).status_code == 429
    h.clock.advance(timedelta(hours=1, seconds=1))
    assert (await _post(h)).status_code == 201


async def test_usage_write_failure_warns_and_run_still_finishes(
    make_harness: Make, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("synthetic-db-failure")

    monkeypatch.setattr("orbit.runflow.graph.add_run_usage", boom)
    h = await make_harness([{"text": "답", "input_tokens": 7, "output_tokens": 3}])
    caplog.set_level(logging.WARNING)
    run_id = await h.start("안녕")
    await h.work()
    assert await h.status(run_id) == "succeeded"
    assert any("run 비용 기록 실패" in r.getMessage() for r in caplog.records)
    assert "synthetic-db-failure" not in caplog.text
