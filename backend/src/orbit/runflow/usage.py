"""run 비용·토큰 합산과 종료 로그 (ADR-0044 §2·§3).

`advance_run` 한 번(= 작업 한 번)의 LLM 호출(Agent, 계획·분류)과 가드 판정(Jev) 비용을 모은다.
합계는 끝날 때 `run` 행에 더한다. 승인 대기를 사이에 둔 run은 구간마다 더해지므로 합이 run 전체가
된다.
로그에는 ID·상태·숫자만 넣는다(본문·주소·이름·프롬프트 금지).
"""

import dataclasses
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import text

from orbit.db.session import AsyncDatabase
from orbit.llm.interface import LLM, RecordingLLM, UsageRecorder
from orbit.runflow.deps import RunDeps
from orbit.runflow.guards import ContentGuard, GuardVerdict, IntentGuard
from orbit.runflow.metrics import (
    KNOWN_TOOLS,
    RUN_COST,
    RUN_SECONDS,
    RUN_STEPS,
    RUN_TOKENS,
    RUNS,
    TOOL_DUPLICATES,
    mark_run_ended,
    tool_label,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class UsageTotals:
    cost_usd: float  # 아는 비용만 합한 값
    input_tokens: int
    output_tokens: int
    cost_incomplete: bool  # 비용을 모르는 호출이 있었다


class RunUsage:
    def __init__(self) -> None:
        self.recorder = UsageRecorder()
        self._guard_cost = 0.0
        self._guard_incomplete = False

    def add_guard(self, verdict: GuardVerdict) -> None:
        if verdict.cost_usd is None:
            self._guard_incomplete = True
        else:
            self._guard_cost += verdict.cost_usd

    def totals(self) -> UsageTotals:
        usage = self.recorder.total_usage
        incomplete = self._guard_incomplete or any(
            r.cost_usd is None or r.cost_incomplete for r in self.recorder.records
        )
        return UsageTotals(
            cost_usd=self.recorder.known_cost_usd + self._guard_cost,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_incomplete=incomplete,
        )


class _CountingGuard:
    """가드 판정 비용을 모으고 나머지는 안쪽 가드에 맡긴다(`name`·`mode` 등은 그대로 전달)."""

    def __init__(self, inner: Any, usage: RunUsage) -> None:
        self._inner = inner
        self._usage = usage

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def judge(self, *args: Any, **kwargs: Any) -> GuardVerdict:
        verdict: GuardVerdict = await self._inner.judge(*args, **kwargs)
        self._usage.add_guard(verdict)
        return verdict


def with_usage(deps: RunDeps, usage: RunUsage) -> RunDeps:
    """LLM과 가드를 계량 래퍼로 감싼 의존성 사본. 원본은 바꾸지 않는다."""
    llm: LLM = RecordingLLM(deps.llm, usage.recorder)
    return dataclasses.replace(
        deps,
        llm=llm,
        content_guard=(
            None
            if deps.content_guard is None
            else cast(ContentGuard, _CountingGuard(deps.content_guard, usage))
        ),
        intent_guard=(
            None
            if deps.intent_guard is None
            else cast(IntentGuard, _CountingGuard(deps.intent_guard, usage))
        ),
    )


async def add_run_usage(
    db: AsyncDatabase, ws: uuid.UUID, run_id: uuid.UUID, totals: UsageTotals
) -> None:
    """합계를 run 행에 더한다(원자적 증분). 호출자가 실패를 삼켜 run 처리 결과를 바꾸지 않는다."""
    async with db.workspace_session(ws) as s:
        await s.execute(
            text(
                "UPDATE run SET cost_usd = COALESCE(cost_usd, 0) + CAST(:cost AS numeric),"
                " input_tokens = COALESCE(input_tokens, 0) + :inp,"
                " output_tokens = COALESCE(output_tokens, 0) + :out"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {
                "cost": totals.cost_usd,
                "inp": totals.input_tokens,
                "out": totals.output_tokens,
                "id": run_id,
                "ws": ws,
            },
        )


async def log_run_end(
    db: AsyncDatabase,
    ws: uuid.UUID,
    run_id: uuid.UUID,
    *,
    cost_incomplete: bool,
    now: datetime,
) -> None:
    """run이 종료 상태면 한 줄을 남긴다. 아니면 아무것도 하지 않는다."""
    async with db.workspace_session(ws) as s:
        row = (
            await s.execute(
                text(
                    "SELECT status, cost_usd, input_tokens, output_tokens, created_at,"
                    " (SELECT count(*) FROM run_message m WHERE m.workspace_id = r.workspace_id"
                    "  AND m.run_id = r.id AND m.role = 'assistant') AS steps"
                    " FROM run r WHERE id = :id AND workspace_id = :ws"
                ),
                {"id": run_id, "ws": ws},
            )
        ).one_or_none()
        if row is None or row.status not in ("succeeded", "failed", "cancelled"):
            return
        # 효율 필드(ADR-0046 §3). 실행된 도구 호출만 센다(nodes `executed` 표시). 같은 도구·같은
        # 인자(jsonb 동등)의 두 번째 이후가 반복이다. 인자는 DB 안에서만 비교하고 읽어 오지 않는다.
        eff = (
            await s.execute(
                text(
                    "WITH calls AS ("
                    " SELECT m.content->>'step' AS step, c->>'id' AS id, c->>'name' AS name,"
                    " c->'arguments' AS args FROM"
                    " (SELECT content FROM run_message WHERE run_id = :id AND workspace_id = :ws"
                    "  AND role = 'assistant'"
                    "  AND jsonb_typeof(content->'tool_calls') = 'array') m,"
                    " jsonb_array_elements(m.content->'tool_calls') c),"
                    " done AS (SELECT content->>'step' AS step, content->>'tool_call_id' AS id,"
                    " (content->>'is_error')::boolean AS is_error FROM run_message"
                    " WHERE run_id = :id AND workspace_id = :ws AND role = 'tool'"
                    " AND content->>'executed' = 'true')"
                    " SELECT c.name, count(*) AS calls,"
                    " count(*) FILTER (WHERE d.is_error) AS errors,"
                    " count(*) - count(DISTINCT c.args) AS dups"
                    " FROM done d JOIN calls c ON c.step = d.step AND c.id = d.id"
                    " GROUP BY c.name"
                ),
                {"id": run_id, "ws": ws},
            )
        ).all()
    tool_calls = sum(int(r.calls) for r in eff)
    tool_errors = sum(int(r.errors) for r in eff)
    per_tool_dups = [(str(r.name), int(r.dups)) for r in eff]
    duplicate_calls = sum(d for _, d in per_tool_dups)
    duration = (now - row.created_at).total_seconds()
    cost = float(row.cost_usd) if row.cost_usd is not None else 0.0
    if not mark_run_ended(str(run_id)):
        return  # 같은 run의 겹친 처리. 이미 냈다
    RUNS.labels(row.status).inc()
    RUN_SECONDS.observe(duration)
    RUN_STEPS.observe(row.steps)
    RUN_COST.inc(cost)
    RUN_TOKENS.labels("input").inc(row.input_tokens or 0)
    RUN_TOKENS.labels("output").inc(row.output_tokens or 0)
    for name, dups in per_tool_dups:
        if dups:
            TOOL_DUPLICATES.labels(tool_label(name, KNOWN_TOOLS)).inc(dups)
    logger.info(
        "run 종료: run_id=%s workspace_id=%s status=%s steps=%d input_tokens=%d output_tokens=%d"
        " cost_usd=%s cost_incomplete=%s duration_s=%.1f"
        " tool_calls=%d tool_errors=%d duplicate_calls=%d",
        run_id,
        ws,
        row.status,
        row.steps,
        row.input_tokens or 0,
        row.output_tokens or 0,
        row.cost_usd if row.cost_usd is not None else 0,
        str(cost_incomplete).lower(),
        duration,
        tool_calls,
        tool_errors,
        duplicate_calls,
    )
