"""run 한도·비용 기록·종료 로그 (ADR-0044 §1~§3). 데이터는 합성 값이다."""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from prometheus_client import REGISTRY
from sqlalchemy import create_engine, text

from integration.runflow_support import ACCOUNT, DAY, FlakyCalendar, Harness, StubResolver
from orbit.connectors.contracts import ConnectorError
from orbit.runflow.usage import log_run_end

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


def _runs_total(status: str) -> float:
    return REGISTRY.get_sample_value("orbit_runs_total", {"status": status}) or 0.0


def _tool_calls(tool: str, outcome: str) -> float:
    labels = {"tool": tool, "outcome": outcome}
    return REGISTRY.get_sample_value("orbit_tool_calls_total", labels) or 0.0


async def test_efficiency_counts_only_executed_calls_and_matches_metrics(
    make_harness: Make, caplog: pytest.LogCaptureFixture
) -> None:
    script = [
        {
            "text": None,
            "tool_calls": [
                {"name": "list_events", "arguments": DAY},
                {"name": "list_events", "arguments": dict(reversed(DAY.items()))},  # 반복
                {"name": "no_such_tool", "arguments": {}},  # 정책 거절: 세지 않는다
            ],
        },
        {"text": "끝", "tool_calls": []},
    ]
    h = await make_harness(script)
    caplog.set_level(logging.INFO, logger="orbit.runflow.usage")
    calls, dups = _tool_calls("list_events", "ok"), _dups("list_events")
    ended = _runs_total("succeeded")
    run_id = await h.start("일정")
    await h.work()
    assert await h.status(run_id) == "succeeded"
    line = next(r.getMessage() for r in caplog.records if "run 종료" in r.getMessage())
    assert "tool_calls=2 tool_errors=0 duplicate_calls=1" in line
    assert _tool_calls("list_events", "ok") == calls + 2
    assert _dups("list_events") == dups + 1
    assert _runs_total("succeeded") == ended + 1


async def test_hash_mismatch_is_not_counted_as_executed_call(
    make_harness: Make, owner_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    h = await make_harness(PRICED)
    caplog.set_level(logging.INFO, logger="orbit.runflow.usage")
    run_id = await h.start("점심을 2시로 옮겨줘")
    await h.work()
    approval_id = await h.approval_id(run_id)
    engine = create_engine(owner_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": str(h.ws)}
            )
            conn.execute(
                text(
                    "UPDATE tool_call SET args = jsonb_set(args, '{event_id}', '\"evalice001\"')"
                    " WHERE run_id = :r"
                ),
                {"r": run_id},
            )
    finally:
        engine.dispose()
    writes = _tool_calls("update_event_time", "error") + _tool_calls("update_event_time", "ok")
    assert (await h.decide(approval_id, "approve")).status_code == 200
    await h.work()
    assert await h.status(run_id) == "failed"
    assert (
        _tool_calls("update_event_time", "error") + _tool_calls("update_event_time", "ok") == writes
    )
    line = next(r.getMessage() for r in caplog.records if "run 종료" in r.getMessage())
    assert "tool_calls=1 tool_errors=0" in line  # list_events만 센다


async def test_expired_approval_is_not_counted_as_executed_call(
    make_harness: Make, caplog: pytest.LogCaptureFixture
) -> None:
    h = await make_harness(PRICED)
    caplog.set_level(logging.INFO, logger="orbit.runflow.usage")
    run_id = await h.start("점심을 2시로 옮겨줘")
    await h.work()
    approval_id = await h.approval_id(run_id)
    writes = _tool_calls("update_event_time", "error") + _tool_calls("update_event_time", "ok")
    assert (await h.decide(approval_id, "approve")).status_code == 200
    h.clock.advance(timedelta(minutes=16))  # 승인 뒤 실행 전에 만료 시각이 지났다
    await h.work()
    assert await h.status(run_id) == "succeeded"  # 모델이 실패 결과를 받고 답한다
    assert h.write_calls() == []  # 외부 호출을 시도하지 않았다
    assert (
        _tool_calls("update_event_time", "error") + _tool_calls("update_event_time", "ok") == writes
    )
    line = next(r.getMessage() for r in caplog.records if "run 종료" in r.getMessage())
    assert "tool_calls=1 tool_errors=0" in line  # list_events만 센다


class _FailingUpdateCalendar(FlakyCalendar):
    async def update_event(self, *args: Any, **kwargs: Any) -> Any:
        raise ConnectorError("합성 오류", reason="synthetic")


async def test_failed_external_attempt_is_counted_as_executed_call(
    make_harness: Make, caplog: pytest.LogCaptureFixture
) -> None:
    h = await make_harness(PRICED)
    caplog.set_level(logging.INFO, logger="orbit.runflow.usage")
    run_id = await h.start("점심을 2시로 옮겨줘")
    await h.work()
    approval_id = await h.approval_id(run_id)
    h.deps.resolver = StubResolver(
        _FailingUpdateCalendar(h.conns.calendar[ACCOUNT]), h.conns.mail[ACCOUNT]
    )
    errors = _tool_calls("update_event_time", "error")
    assert (await h.decide(approval_id, "approve")).status_code == 200
    await h.work()
    assert _tool_calls("update_event_time", "error") == errors + 1
    line = next(r.getMessage() for r in caplog.records if "run 종료" in r.getMessage())
    assert "tool_calls=2 " in line  # list_events + 시도한 쓰기 1회


async def test_duplicate_metric_matches_end_log_per_tool(
    make_harness: Make, caplog: pytest.LogCaptureFixture
) -> None:
    other = {"start": "2026-11-13T00:00:00+09:00", "end": "2026-11-14T00:00:00+09:00"}
    script = [
        {
            "text": None,
            "tool_calls": [
                {"name": "list_events", "arguments": DAY},
                {"name": "list_events", "arguments": dict(reversed(DAY.items()))},
                {"name": "list_events", "arguments": other},
                {"name": "search_mail", "arguments": {"query": "a"}},
                {"name": "search_mail", "arguments": {"query": "a"}},
                {"name": "search_mail", "arguments": {"query": "a"}},
            ],
        },
        {"text": "끝", "tool_calls": []},
    ]
    h = await make_harness(script)
    caplog.set_level(logging.INFO, logger="orbit.runflow.usage")
    events, mail = _dups("list_events"), _dups("search_mail")
    run_id = await h.start("일정")
    await h.work()
    assert await h.status(run_id) == "succeeded"
    line = next(r.getMessage() for r in caplog.records if "run 종료" in r.getMessage())
    assert "duplicate_calls=3" in line
    assert _dups("list_events") == events + 1
    assert _dups("search_mail") == mail + 2


async def test_invalid_read_arguments_are_not_counted_as_executed_call(
    make_harness: Make, caplog: pytest.LogCaptureFixture
) -> None:
    script = [
        {
            "text": None,
            "tool_calls": [
                {"name": "list_events", "arguments": DAY},
                {"name": "list_events", "arguments": {"bogus": 1}},  # 입력 검증 오류: 세지 않는다
            ],
        },
        {"text": "끝", "tool_calls": []},
    ]
    h = await make_harness(script)
    caplog.set_level(logging.INFO, logger="orbit.runflow.usage")
    ok, err = _tool_calls("list_events", "ok"), _tool_calls("list_events", "error")
    run_id = await h.start("일정")
    await h.work()
    assert await h.status(run_id) == "succeeded"
    line = next(r.getMessage() for r in caplog.records if "run 종료" in r.getMessage())
    assert "tool_calls=1 tool_errors=0" in line
    assert _tool_calls("list_events", "ok") == ok + 1
    assert _tool_calls("list_events", "error") == err


async def test_log_run_end_twice_counts_duplicates_once(make_harness: Make) -> None:
    script = [
        {
            "text": None,
            "tool_calls": [
                {"name": "list_events", "arguments": DAY},
                {"name": "list_events", "arguments": DAY},
            ],
        },
        {"text": "끝", "tool_calls": []},
    ]
    h = await make_harness(script)
    dups = _dups("list_events")
    run_id = await h.start("일정")
    await h.work()
    assert _dups("list_events") == dups + 1
    await log_run_end(h.db, h.ws, run_id, cost_incomplete=False, now=h.clock.now())
    assert _dups("list_events") == dups + 1


def _dups(tool: str) -> float:
    return REGISTRY.get_sample_value("orbit_tool_duplicate_calls_total", {"tool": tool}) or 0.0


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
    ended = _runs_total("succeeded")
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
    assert _runs_total("succeeded") == ended + 1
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
        "tool_calls=1 ",  # 읽기 한 번. 거절된 쓰기는 실행하지 않아 세지 않는다
        "tool_errors=0 ",
        "duplicate_calls=0",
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
