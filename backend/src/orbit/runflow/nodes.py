"""그래프 노드 (ADR-0003 조건 1~4, ADR-0006, ADR-0012 §4).

노드 구성
- `agent`: LLM 호출, 대화 저장, 읽기 도구 실행. 쓰기 도구 호출이면 `tool_call`과 `approval`을 만들고
  run을 `waiting_approval`로 옮긴다. 리마인더 `create_reminder`도 기본은 같은 승인 요청을 거친다
  (G1, ADR-0033. `RunDeps.reminder_approval`). 도구 호출이 없는 응답이면 run을 `succeeded`로 끝낸다.
- `await_approval`: `interrupt`만 한다. 부수 효과가 없다(조건 3).
- `execute`: Orbit의 `approval` 상태를 읽고 판단한다(조건 4). 승인이면 저장된 인자로 동작을 만들어
  `args_hash`를 재계산하고, 일치할 때만 `execute_approved`를 부른다. 거절·만료면 거절 결과만 남긴다.

step 멱등(장애 후 노드 재실행)
- step마다 assistant `run_message`는 하나다. 이미 있으면 LLM을 다시 부르지 않고 저장된 응답을 쓴다.
- `tool_call` id는 (run_id, step, 호출 순번)에서 UUIDv5로 만든다. 같은 호출은 한 번만 기록된다.
- 도구 결과·이벤트는 저장 전에 같은 step의 기록이 있는지 확인한다(run 행을 잠근 뒤 확인하므로
  동시에 재실행돼도 중복되지 않는다).

그래프 상태에는 ID와 step만 있다. 본문·주소는 `run_message`와 `tool_call`(RLS 테이블)에만 둔다.
로그에도 본문·주소를 남기지 않는다(예외 메시지에는 ID와 종류만).
"""

import dataclasses
import hashlib
import json
import logging
import time
import unicodedata
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from langgraph.types import interrupt
from pydantic import Field, TypeAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from orbit.actions.executor import (
    ApprovalRejected,
    ApprovalView,
    _attempted,
    execute_approved,
)
from orbit.actions.hashing import args_hash, canonical_args
from orbit.actions.models import WriteAction
from orbit.actions.provenance import classify_emails
from orbit.actions.store import FAILED
from orbit.assistant.envelope import boundary_for
from orbit.assistant.tools import (
    CALENDAR_TOOLS,
    SUBMIT_ANSWER,
    ReadOnlyTools,
    ToolInputError,
    ToolOutcome,
)
from orbit.assistant.workset import WorkSet
from orbit.connectors.contracts import CalendarConnector, MailConnector
from orbit.connectors.errors import CONNECTOR_NOTICE_KINDS
from orbit.llm.interface import LLMError
from orbit.llm.types import LLMRequest, LLMResponse
from orbit.records.approvals import create_tool_call_with_approval
from orbit.records.executions import SqlExecutionStore
from orbit.records.runs import (
    TERMINAL_RUN_STATUSES,
    append_event,
    append_message,
    list_events,
    list_messages,
    transition_run,
)
from orbit.runflow.answer import answer_tool_spec, with_answer_prompt
from orbit.runflow.context import (
    CONVERSATION_CONTEXT,
    ConversationContext,
    context_json,
    load_context,
)
from orbit.runflow.deps import NoConnection, RunDeps
from orbit.runflow.docs_tool import DOC_TOOLS, DocTools
from orbit.runflow.eval_variants import with_facts_prompt
from orbit.runflow.guards import mask_tool_result, scan_tool_result
from orbit.runflow.index_tool import SEARCH_INDEXED_MAIL, IndexedMailSearch
from orbit.runflow.jobs import EXPIRE_APPROVALS, defer_at
from orbit.runflow.metrics import KNOWN_TOOLS, TOOL_CALLS, TOOL_SECONDS, tool_label
from orbit.runflow.patterns import PatternDriver
from orbit.runflow.prompt import build_system_prompt
from orbit.runflow.rag import INITIAL_STEP, initial_call_id
from orbit.runflow.reminder_tool import CREATE_REMINDER, ReminderTool, check_due
from orbit.runflow.repo import get_approval_by_tool_call, get_tool_call, lock_run
from orbit.runflow.state import RunState, validate_state
from orbit.runflow.store import ActionsStoreAdapter
from orbit.runflow.summary import approval_summary
from orbit.runflow.target import build_target
from orbit.runflow.transcript import Transcript
from orbit.runflow.write_tools import (
    LOCAL_TOOLS,
    READ_TOOLS,
    WRITE_TOOLS,
    build_action,
    recipient_emails,
    run_tool_specs,
)

TOOL_CALL_NAMESPACE = uuid.UUID("5f0c1b7e-8a3d-4c6e-9b21-0d4e7a6f1c33")
TEMPERATURE = 0.0
_ACTION_ADAPTER: TypeAdapter[WriteAction] = TypeAdapter(
    Annotated[WriteAction, Field(discriminator="kind")]
)


def reminder_args(text: str, due: datetime) -> dict[str, Any]:
    """리마인더 승인 요청의 정규 인자(ADR-0033 G1). 문구는 NFC, 시각은 UTC."""
    return {
        "kind": CREATE_REMINDER,
        "text": unicodedata.normalize("NFC", text),
        "due_at": due.astimezone(UTC).isoformat().replace("+00:00", "Z"),
    }


def reminder_hash(args: dict[str, Any]) -> str:
    body = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def orbit_tool_call_id(run_id: uuid.UUID, step: int, index: int) -> uuid.UUID:
    """(run, step, 호출 순번)에서 결정적으로 만든 `tool_call` id. 노드를 재실행해도 같은 값이다."""
    return uuid.uuid5(TOOL_CALL_NAMESPACE, f"{run_id}:{step}:{index}")


logger = logging.getLogger(__name__)


def _reminder_parse_error(call: dict[str, Any]) -> str | None:
    """`create_reminder` 호출의 인자 형식 오류 종류. 다른 도구이거나 형식이 맞으면 None."""
    if call.get("name") != CREATE_REMINDER:
        return None
    parsed = ReminderTool._parse(call.get("arguments"))
    return parsed if isinstance(parsed, str) else None


def _context_outcome(arguments: object, prior: ConversationContext) -> ToolOutcome:
    """`conversation_context` 실행. 인자가 없고, 서버가 합성한 호출과 같은 데이터를 돌려준다."""
    if arguments not in (None, {}):
        return ToolOutcome(json.dumps({"error": "invalid_arguments"}), is_error=True)
    return ToolOutcome(context_json(prior.payload()))


class ExecutionNotSettled(RuntimeError):
    """실행 기록이 아직 끝나지 않았다(다른 실행자가 소유 중이거나 대조 미완료). 재시도한다."""


class ApprovalStillPending(RuntimeError):
    """승인이 아직 결정되지 않았는데 execute에 도달했다(재개 조건 위반)."""


def _text(content: dict[str, Any]) -> str:
    return json.dumps(content, ensure_ascii=False, sort_keys=True)


class RunNodes:
    """한 번의 그래프 실행에 쓰는 노드 묶음. 의존성은 생성자로 주입한다."""

    def __init__(self, deps: RunDeps) -> None:
        self._d = deps

    # ------------------------------------------------------------ 공통

    @staticmethod
    def _ids(state: RunState) -> tuple[uuid.UUID, uuid.UUID, int]:
        valid = validate_state(state)
        return (
            uuid.UUID(valid["workspace_id"]),
            uuid.UUID(valid["run_id"]),
            int(valid.get("step", 0)),
        )

    @staticmethod
    def _out(update: dict[str, Any]) -> dict[str, Any]:
        return validate_state(update)

    def _write_names(self) -> frozenset[str]:
        """승인을 거치는 쓰기 도구. `reminder_approval`(기본 True)이면 리마인더 생성도 포함한다."""
        if self._d.reminder_approval:
            return WRITE_TOOLS | frozenset({CREATE_REMINDER})
        return WRITE_TOOLS

    async def _transition(
        self,
        s: AsyncSession,
        ws: uuid.UUID,
        run_id: uuid.UUID,
        to_status: str,
        error_kind: str | None = None,
    ) -> None:
        await transition_run(
            s,
            workspace_id=ws,
            run_id=run_id,
            to_status=to_status,
            clock=self._d.clock,
            error_kind=error_kind,
        )
        if error_kind is not None:
            await append_event(
                s,
                workspace_id=ws,
                run_id=run_id,
                type="error",
                payload={"error_kind": error_kind},
                clock=self._d.clock,
            )
        await append_event(
            s,
            workspace_id=ws,
            run_id=run_id,
            type="status",
            payload={"status": to_status},
            clock=self._d.clock,
        )

    async def _emit_once(
        self,
        s: AsyncSession,
        ws: uuid.UUID,
        run_id: uuid.UUID,
        type_: str,
        step: int,
        payload: dict[str, Any],
    ) -> None:
        """같은 (type, step) 이벤트가 이미 있으면 건너뛴다. 호출자가 run을 잠근 상태여야 한다."""
        existing = await list_events(s, workspace_id=ws, run_id=run_id)
        if any(e.type == type_ and e.payload.get("step") == step for e in existing):
            return
        await append_event(
            s,
            workspace_id=ws,
            run_id=run_id,
            type=type_,
            payload={"step": step, **payload},
            clock=self._d.clock,
        )

    async def _notice_connector_error(
        self,
        ws: uuid.UUID,
        run_id: uuid.UUID,
        step: int,
        tool_name: str,
        kind: str,
        reason: str,
    ) -> None:
        """커넥터 오류 원인을 알리는 이벤트를 남긴다. 같은 (step, service, kind)는 한 번만."""
        if kind not in CONNECTOR_NOTICE_KINDS:
            return
        service = (
            "calendar"
            if tool_name in CALENDAR_TOOLS
            else "drive"
            if tool_name in DOC_TOOLS
            else "mail"
        )
        async with self._d.db.workspace_session(ws) as s:
            if await lock_run(s, ws, run_id) is None:
                return
            existing = await list_events(s, workspace_id=ws, run_id=run_id)
            if any(
                e.type == "connector_notice"
                and e.payload.get("step") == step
                and e.payload.get("service") == service
                and e.payload.get("kind") == kind
                for e in existing
            ):
                return
            await append_event(
                s,
                workspace_id=ws,
                run_id=run_id,
                type="connector_notice",
                payload={"step": step, "service": service, "kind": kind, "reason": reason},
                clock=self._d.clock,
            )
        logger.warning(
            "커넥터 오류: run_id=%s service=%s kind=%s reason=%s", run_id, service, kind, reason
        )

    async def _prior(self, ws: uuid.UUID, run_id: uuid.UUID) -> ConversationContext:
        """같은 대화의 앞선 종료 run에서 맥락을 다시 만든다(ADR-0017)."""
        async with self._d.db.workspace_session(ws) as s:
            return await load_context(s, ws, run_id)

    async def _transcript(
        self, ws: uuid.UUID, run_id: uuid.UUID, prior: ConversationContext | None = None
    ) -> Transcript:
        async with self._d.db.workspace_session(ws) as s:
            rows = await list_messages(s, workspace_id=ws, run_id=run_id)
        return Transcript(tuple(rows), prior) if prior is not None else Transcript(tuple(rows))

    async def _fail(self, ws: uuid.UUID, run_id: uuid.UUID, kind: str) -> dict[str, Any]:
        async with self._d.db.workspace_session(ws) as s:
            status = await lock_run(s, ws, run_id)
            if status is not None and status not in TERMINAL_RUN_STATUSES:
                await self._transition(s, ws, run_id, "failed", kind)
                logger.warning("run 실패: run_id=%s error_kind=%s", run_id, kind)
        return self._out({"next_node": "done"})

    async def _store_tool_result(
        self,
        ws: uuid.UUID,
        run_id: uuid.UUID,
        step: int,
        llm_call_id: str,
        name: str,
        result: dict[str, Any] | str,
        *,
        is_error: bool,
        handles: dict[str, Any] | None = None,
        orbit_tool_call_id_: uuid.UUID | None = None,
        injection_suspect: bool = False,
        executed: bool = False,
    ) -> bool:
        """도구 결과 행을 저장한다. 같은 (step, 호출 ID)가 이미 있으면 건너뛴다.

        새로 저장했으면 True.

        `executed`는 도구가 실제로 실행된 결과(읽기·로컬·승인 뒤 쓰기)일 때만 켠다. 정책 거절과
        입력 검증 오류는 켜지 않는다. 종료 로그와 도구 지표가 이 표시로 같은 집합을 센다(ADR-0046).
        """
        async with self._d.db.workspace_session(ws) as s:
            if await lock_run(s, ws, run_id) is None:
                return False
            rows = await list_messages(s, workspace_id=ws, run_id=run_id)
            if llm_call_id in Transcript(tuple(rows)).tool_results(step):
                return False
            # `response.provider_items`(추론 항목 등)는 그래프 상태·DB에 저장하지 않는다(결정:
            # 프롬프트 파생 내용을 저장소에 늘리지 않는다). 그래서 워커 경로는 이 항목을 버리고,
            # 다음 단계 요청에도 되돌려 보내지 않는다(docs/pilot/README.md 한계). 예외: 평가 전용
            # `reasoning-rt`(ADR-0023 §10)는 `RunDeps.reasoning_cache`(메모리)에만 둔다.
            content: dict[str, Any] = {
                "step": step,
                "tool_call_id": llm_call_id,
                "name": name,
                "text": result if isinstance(result, str) else _text(result),
                "is_error": is_error,
            }
            if handles is not None:
                content["handles"] = handles
            if orbit_tool_call_id_ is not None:
                content["orbit_tool_call_id"] = str(orbit_tool_call_id_)
            if executed:
                content["executed"] = True
            if injection_suspect:  # G3 경고. 불리언만 둔다(본문·문구 원문은 저장하지 않는다)
                content["injection_suspect"] = True
            await append_message(
                s,
                workspace_id=ws,
                run_id=run_id,
                role="tool",
                content=content,
                clock=self._d.clock,
            )
            return True

    # ------------------------------------------------------------ agent

    async def _claim_rag_stage(self, ws: uuid.UUID, run_id: uuid.UUID, kind: str) -> bool:
        """불확실한 비용성 호출은 재진입 때 자동 반복하지 않는다."""
        async with self._d.db.workspace_session(ws) as s:
            await lock_run(s, ws, run_id)
            events = await list_events(s, workspace_id=ws, run_id=run_id)
            if any(e.type == kind for e in events):
                return False
            await append_event(
                s,
                workspace_id=ws,
                run_id=run_id,
                type=kind,
                payload={"step": INITIAL_STEP},
                clock=self._d.clock,
            )
            return True

    async def agent(self, state: RunState) -> dict[str, Any]:
        d = self._d
        ws, run_id, step = self._ids(state)

        async with d.db.workspace_session(ws) as s:
            status = await lock_run(s, ws, run_id)
            if status is None or status in TERMINAL_RUN_STATUSES:
                return self._out({"next_node": "done"})
            if status == "queued":
                await self._transition(s, ws, run_id, "running")
        if step >= d.max_steps:
            return await self._fail(ws, run_id, "max_steps")

        prior = await self._prior(ws, run_id)
        transcript = await self._transcript(ws, run_id, prior)
        if d.rag is not None:
            initial_id = initial_call_id(str(run_id))
            initial = transcript.assistant_for_step(INITIAL_STEP)
            if initial is None:
                if d.rag.pattern == "rewrite_retrieve_once" and not await self._claim_rag_stage(
                    ws, run_id, "rag_rewrite_started"
                ):
                    return await self._fail(ws, run_id, "rag_rewrite_interrupted")
                try:
                    query = await d.rag.query(transcript, d.llm)
                except LLMError as exc:
                    return await self._fail(ws, run_id, type(exc).__name__)
                initial = await self._store_assistant_content(
                    ws,
                    run_id,
                    INITIAL_STEP,
                    {
                        "step": INITIAL_STEP,
                        "text": None,
                        "origin": "rag_initial",
                        "tool_calls": [
                            {
                                "id": initial_id,
                                "name": SEARCH_INDEXED_MAIL,
                                "arguments": {"query": query, "max_results": 5},
                            }
                        ],
                    },
                )
            if initial_id not in transcript.tool_results(INITIAL_STEP):
                if d.rag.before_search is not None:
                    d.rag.before_search()
                # 비용이 생긴 읽기 호출의 결과가 불확실하면 자동 재호출하지 않는다.
                if not await self._claim_rag_stage(ws, run_id, "rag_search_started"):
                    return await self._fail(ws, run_id, "rag_search_interrupted")
                d.rag.steps.append({"kind": "rag_initial", "synthetic": True})
                try:
                    calendar, mail = await d.resolver.connectors_for(ws)
                except NoConnection:
                    return await self._fail(ws, run_id, "no_connection")
                await self._run_calls(
                    ws,
                    run_id,
                    INITIAL_STEP,
                    list(initial["tool_calls"]),
                    transcript,
                    transcript.workset(),
                    calendar,
                    mail,
                )
            transcript = await self._transcript(ws, run_id, prior)
        assistant = transcript.assistant_for_step(step)
        if assistant is None:
            boundary = boundary_for(f"run:{run_id}")
            allowed = d.tool_limits.allowed if d.tool_limits is not None else None
            system = build_system_prompt(
                d.clock.now(), d.tz, boundary, allowed, reminder_approval=d.reminder_approval
            )
            tools = run_tool_specs(d.reminder_approval)
            if d.tool_limits is not None:  # 평가 전용(ADR-0036): 모델에게 허용 도구만 보인다
                system = d.tool_limits.filter_prompt(system, [spec.name for spec in tools])
                tools = tuple(spec for spec in tools if spec.name in d.tool_limits.allowed)
                if (
                    d.tool_limits.search_note
                ):  # 평가 전용(ADR-0038): 검색 도구 설명에 한 문장을 더한다
                    note = d.tool_limits.search_note
                    tools = tuple(
                        dataclasses.replace(spec, description=f"{spec.description} {note}")
                        if spec.name == SEARCH_INDEXED_MAIL
                        else spec
                        for spec in tools
                    )
            if d.rag is not None:
                tools = tuple(spec for spec in tools if spec.name != SEARCH_INDEXED_MAIL)
            metadata: dict[str, str] = {}
            if d.facts_extension:  # 평가 전용 [사실 확인] 단락(ADR-0023 §10). 답 제출 안내보다 앞
                system = with_facts_prompt(system)
            if d.pattern is not None:
                if d.pattern_memory is None:
                    raise RuntimeError("패턴을 켰는데 pattern_memory가 없다")
                # 평가 전용 Agent 패턴(ADR-0030). 계획·분류도 d.llm으로 호출한다(집계에 잡힌다)
                try:
                    ctx = await PatternDriver(d.pattern, d.llm, d.pattern_memory).prepare(
                        str(run_id), step, transcript
                    )
                except LLMError as exc:
                    return await self._fail(ws, run_id, type(exc).__name__)
                if ctx.max_steps is not None and step >= ctx.max_steps:
                    return await self._fail(ws, run_id, "max_steps")
                if ctx.allowed is not None:
                    tools = tuple(spec for spec in tools if spec.name in ctx.allowed)
                if ctx.paragraph:
                    system = system + "\n" + ctx.paragraph
                metadata = ctx.metadata
            if d.answer_sink is not None:  # 평가 전용 답 제출 확장(ADR-0023 §6)
                system = with_answer_prompt(system)
                if d.answer_note:
                    system = system + "\n" + d.answer_note
                if d.tool_limits is None or SUBMIT_ANSWER in d.tool_limits.allowed:
                    tools = (*tools, answer_tool_spec())
            # 평가 전용 `reasoning-rt`: 같은 run의 앞선 step 추론 항목을 메모리에서 되돌린다
            returned = d.reasoning_cache.for_run(str(run_id)) if d.reasoning_cache else None
            request = LLMRequest(
                messages=tuple(
                    transcript.llm_messages(system, boundary, returned, envelope=d.envelope)
                ),
                purpose="system_under_test",
                tools=tools,
                tool_choice="auto",
                temperature=TEMPERATURE,
                metadata=metadata,
            )
            try:
                response = await d.llm.complete(request)
            except LLMError as exc:
                return await self._fail(ws, run_id, type(exc).__name__)
            if d.reasoning_cache is not None:  # 평가 전용: 메모리에만 둔다(저장소에는 넣지 않는다)
                d.reasoning_cache.put(str(run_id), step, response.provider_items)
            assistant = await self._store_assistant(ws, run_id, step, response)
            transcript = await self._transcript(ws, run_id, prior)

        calls: list[dict[str, Any]] = list(assistant.get("tool_calls", []))
        text = assistant.get("text")
        if isinstance(text, str) and text.strip():
            async with d.db.workspace_session(ws) as s:
                if await lock_run(s, ws, run_id) is not None:
                    await self._emit_once(s, ws, run_id, "assistant_text", step, {"text": text})
        if not calls:
            async with d.db.workspace_session(ws) as s:
                if await lock_run(s, ws, run_id) == "running":
                    await self._transition(s, ws, run_id, "succeeded")
            return self._out({"next_node": "done"})

        try:
            calendar, mail = await d.resolver.connectors_for(ws)
        except NoConnection:
            return await self._fail(ws, run_id, "no_connection")
        workset = transcript.workset()
        pending = await self._run_calls(
            ws, run_id, step, calls, transcript, workset, calendar, mail
        )
        if pending is None:
            return self._out({"step": step + 1, "tool_call_id": "", "next_node": "agent"})
        async with d.db.workspace_session(ws) as s:
            approval = await get_approval_by_tool_call(s, ws, pending)
        # 결정이 이미 났다면(재실행 중 승인·거절이 들어온 경우) interrupt 없이 바로 판단한다.
        route = "await_approval" if approval is None or approval.status == "pending" else "execute"
        return self._out({"step": step, "tool_call_id": str(pending), "next_node": route})

    async def _store_assistant(
        self,
        ws: uuid.UUID,
        run_id: uuid.UUID,
        step: int,
        response: LLMResponse,
    ) -> dict[str, Any]:
        """step의 assistant 행을 저장한다. 이미 있으면(동시 재실행) 저장된 것을 돌려준다."""
        return await self._store_assistant_content(
            ws,
            run_id,
            step,
            {
                "step": step,
                "text": response.text,
                "tool_calls": [
                    {"id": c.id, "name": c.name, "arguments": c.arguments}
                    for c in response.tool_calls
                ],
            },
        )

    async def _store_assistant_content(
        self,
        ws: uuid.UUID,
        run_id: uuid.UUID,
        step: int,
        content: dict[str, Any],
    ) -> dict[str, Any]:
        async with self._d.db.workspace_session(ws) as s:
            await lock_run(s, ws, run_id)
            rows = await list_messages(s, workspace_id=ws, run_id=run_id)
            existing = Transcript(tuple(rows)).assistant_for_step(step)
            if existing is not None:
                return existing
            await append_message(
                s,
                workspace_id=ws,
                run_id=run_id,
                role="assistant",
                content=content,
                clock=self._d.clock,
            )
            return content

    async def _run_calls(
        self,
        ws: uuid.UUID,
        run_id: uuid.UUID,
        step: int,
        calls: list[dict[str, Any]],
        transcript: Transcript,
        workset: WorkSet,
        calendar: CalendarConnector,
        mail: MailConnector,
    ) -> uuid.UUID | None:
        """도구 호출을 처리한다. 승인 대기가 생기면 그 `tool_call` id를 돌려준다."""
        done = transcript.tool_results(step)
        tools = ReadOnlyTools(calendar=calendar, mail=mail, tz=self._d.tz, workset=workset)
        # 평가 전용 패턴(ADR-0030): 분류된 run은 범주의 도구 부분집합만 실행한다. 프롬프트가 아니라
        # 서버가 막는다. 패턴이 없으면 None이고 아래 동작은 그대로다.
        allowed = (
            self._d.pattern_memory.allowed_tools(str(run_id)) if self._d.pattern_memory else None
        )
        limits = self._d.tool_limits
        if limits is not None:  # 평가 전용(ADR-0036): 실행 코드에서도 허용 도구만 실행한다
            allowed = limits.allowed
        write_names = self._write_names()
        # 인자 형식이 틀린 리마인더 호출은 승인 슬롯을 차지하지 않는다(아래에서 오류 결과만 남긴다)
        first_write = next(
            (
                i
                for i, c in enumerate(calls)
                if c["name"] in write_names
                and (allowed is None or c["name"] in allowed)
                and _reminder_parse_error(c) is None
            ),
            None,
        )
        for index, call in enumerate(calls):
            llm_id, name = str(call["id"]), str(call["name"])
            if (
                self._d.rag is not None
                and name == SEARCH_INDEXED_MAIL
                and not (step == INITIAL_STEP and llm_id == initial_call_id(str(run_id)))
            ):
                if llm_id not in done:
                    await self._store_tool_result(
                        ws, run_id, step, llm_id, name, {"error": "tool_not_allowed"}, is_error=True
                    )
                continue
            if allowed is not None and name not in allowed:
                if llm_id not in done:
                    if limits is not None:
                        limits.deny(name)
                    await self._store_tool_result(
                        ws, run_id, step, llm_id, name, {"error": "tool_not_allowed"}, is_error=True
                    )
                continue
            if name in write_names:
                if index != first_write and llm_id not in done:
                    await self._store_tool_result(
                        ws,
                        run_id,
                        step,
                        llm_id,
                        name,
                        {"error": _reminder_parse_error(call) or "one_write_at_a_time"},
                        is_error=True,
                    )
                continue
            if llm_id in done:
                continue
            submit = name == SUBMIT_ANSWER and self._d.answer_sink is not None
            if name not in READ_TOOLS and name not in LOCAL_TOOLS and not submit:
                await self._store_tool_result(
                    ws, run_id, step, llm_id, name, {"error": "unknown_tool"}, is_error=True
                )
                continue
            tool = tool_label(name, KNOWN_TOOLS)
            started = time.perf_counter()
            if name == CONVERSATION_CONTEXT:
                outcome = _context_outcome(call.get("arguments"), transcript.prior)
            elif name == CREATE_REMINDER:
                outcome = await ReminderTool(self._d.db, self._d.clock, self._d.tz).execute(
                    call.get("arguments"),
                    workspace_id=ws,
                    run_id=run_id,
                    step=step,
                    llm_call_id=llm_id,
                )
            elif name == SEARCH_INDEXED_MAIL:
                outcome = await self._search_indexed(ws, call.get("arguments"), tools.workset, mail)
            elif name in DOC_TOOLS:
                outcome = await self._run_doc_tool(ws, name, call.get("arguments"), tools.workset)
            else:
                outcome = await tools.execute(name, call.get("arguments"))  # type: ignore[arg-type]
                if submit and outcome.structured is not None and self._d.answer_sink is not None:
                    # 제공자 ID가 든 구조화된 답은 메모리로만 넘긴다. 모델과 저장소에는
                    # `{"status": "submitted"}`만 간다(ADR-0023 §6, ADR-0006).
                    self._d.answer_sink(outcome.structured)
            elapsed = time.perf_counter() - started
            # 오류인데 커넥터 오류가 아니면 외부 호출 전에 막힌 것(입력 검증·핸들·리마인더 인자·연결
            # 없음)이라 실행으로 세지 않는다. 커넥터 오류는 호출을 시도한 결과다(ADR-0046 §3).
            ran = not outcome.is_error or outcome.connector_error is not None
            if outcome.connector_error is not None:
                # 결과 저장보다 먼저 남긴다. 저장 직후 중단돼도 재실행이 알림을 다시 만들지 않으면서
                # 빠뜨리지도 않는다.
                kind, reason = outcome.connector_error
                await self._notice_connector_error(ws, run_id, step, name, kind, reason)
            if limits is not None and not outcome.is_error:
                outcome = dataclasses.replace(
                    outcome, content=limits.filter_result(name, outcome.content, tools.workset)
                )
            guard = self._d.content_guard
            suspect = False
            if guard is not None and self._d.guard_log is not None and not outcome.is_error:
                # G3: 본문이 든 도구 결과는 모델에 넘기기 전에 판정한다
                if guard.mode == "mask":  # 평가 재현 전용. 제품은 경고만 한다
                    outcome = dataclasses.replace(
                        outcome,
                        content=await mask_tool_result(
                            name, outcome.content, guard, self._d.guard_log
                        ),
                    )
                else:  # 본문은 그대로 두고 "의심" 표시만 저장한다(불리언)
                    suspect = await scan_tool_result(
                        name, outcome.content, guard, self._d.guard_log
                    )
            stored = await self._store_tool_result(
                ws,
                run_id,
                step,
                llm_id,
                name,
                outcome.content,
                is_error=outcome.is_error,
                handles=tools.workset.export(),
                injection_suspect=suspect,
                executed=ran,
            )
            if stored and ran:  # 저장이 실제로 된 호출만 센다(재실행·중복 저장은 세지 않는다)
                TOOL_SECONDS.labels(tool).observe(elapsed)
                TOOL_CALLS.labels(tool, "error" if outcome.is_error else "ok").inc()
        if first_write is None:
            return None
        call = calls[first_write]
        transcript = await self._transcript(
            ws, run_id, transcript.prior
        )  # 이번 step의 조회 결과를 출처 분류에 포함한다
        return await self._request_approval(
            ws, run_id, step, first_write, call, transcript, tools.workset, calendar, mail
        )

    async def _run_doc_tool(
        self, ws: uuid.UUID, name: str, arguments: Any, workset: WorkSet
    ) -> ToolOutcome:
        """문서 도구(ADR-0020 §3). 문서 커넥터는 쓰는 순간에만 꺼낸다."""
        try:
            drive = await self._d.resolver.drive_for(ws)
        except NoConnection:
            return ToolOutcome(json.dumps({"error": "no_connection"}), is_error=True)
        return await DocTools(drive, workset, self._d.tz).execute(name, arguments)

    async def _search_indexed(
        self, ws: uuid.UUID, arguments: Any, workset: WorkSet, mail: MailConnector
    ) -> ToolOutcome:
        """색인 메일 검색(ADR-0019 §8). 색인 의존성이 없으면 도구를 쓸 수 없다고 돌려준다."""
        if self._d.mail_index is None:
            return ToolOutcome(json.dumps({"error": "index_unavailable"}), is_error=True)
        limits = self._d.tool_limits
        if limits is not None and limits.search_override is not None:  # 평가 전용(ADR-0038)
            return await limits.search_override(arguments, ws, workset, mail)
        return await IndexedMailSearch(self._d.mail_index, self._d.tz).execute(
            arguments, workspace_id=ws, workset=workset, mail=mail
        )

    async def _request_approval(
        self,
        ws: uuid.UUID,
        run_id: uuid.UUID,
        step: int,
        index: int,
        call: dict[str, Any],
        transcript: Transcript,
        workset: WorkSet,
        calendar: CalendarConnector,
        mail: MailConnector,
    ) -> uuid.UUID | None:
        d = self._d
        llm_id, name = str(call["id"]), str(call["name"])
        tool_call_id = orbit_tool_call_id(run_id, step, index)
        if llm_id in transcript.tool_results(step):
            return None  # 이미 오류 결과를 남긴 호출이다
        async with d.db.workspace_session(ws) as s:
            existing = await get_tool_call(s, ws, tool_call_id)
        if existing is not None:
            return tool_call_id  # 이미 승인 요청을 만들었다(재실행)

        handles: dict[str, str]
        if name == CREATE_REMINDER:  # G1: 리마인더도 승인 요청을 만든다
            parsed = ReminderTool._parse(call.get("arguments"))
            if isinstance(parsed, str):
                await self._store_tool_result(
                    ws, run_id, step, llm_id, name, {"error": parsed}, is_error=True
                )
                return None
            if (kind := check_due(parsed[1], d.clock.now())) is not None:
                await self._store_tool_result(
                    ws, run_id, step, llm_id, name, {"error": kind}, is_error=True
                )
                return None
            args = reminder_args(*parsed)
            digest = reminder_hash(args)
            handles = {}
            provenance: dict[str, Any] = {"emails": {}, "handles": {}, "target": {}}
        else:
            try:
                action = await build_action(
                    name, call.get("arguments"), workset=workset, calendar=calendar, mail=mail
                )
            except ToolInputError as exc:
                await self._store_tool_result(
                    ws, run_id, step, llm_id, name, {"error": exc.kind}, is_error=True
                )
                return None
            args = canonical_args(action)
            digest = args_hash(action)
            workspace_emails, external_texts = transcript.provenance_inputs()
            handles = _handles_of(name, call.get("arguments"))
            provenance = {
                "emails": classify_emails(
                    recipient_emails(action),
                    user_utterances=transcript.user_utterances(),
                    workspace_emails=workspace_emails,
                    external_texts=external_texts,
                ),
                "handles": handles,
                "target": await build_target(action, calendar=calendar, mail=mail),
            }
        if await self._intent_rejected(ws, run_id, step, llm_id, name, call, transcript):
            return None
        if transcript.injection_suspect():  # G3: 이 실행에서 의심 결과를 읽었다
            provenance["injection_warning"] = True
        async with d.db.workspace_session(ws) as s:
            status = await lock_run(s, ws, run_id)
            if status is None or status in TERMINAL_RUN_STATUSES:
                return None
            _, approval, created = await create_tool_call_with_approval(
                s,
                workspace_id=ws,
                run_id=run_id,
                tool_call_id=tool_call_id,
                tool_name=name,
                args=args,
                args_hash=digest,
                provenance=provenance,
                clock=d.clock,
                ids=d.ids,
                ttl=d.approval_ttl,
            )
            if created and d.jobs is not None:
                # 만료 시각에 확인 작업을 예약한다. 승인 행과 같은 트랜잭션이고, run 잠금 뒤라
                # 잠금 순서(run -> approval)를 지킨다. 워크스페이스 밖에서 만료분을 훑을 수 없어
                # (RLS) 주기 훑기 대신 승인마다 예약한다.
                await defer_at(
                    s,
                    d.jobs,
                    task_name=EXPIRE_APPROVALS,
                    workspace_id=ws,
                    run_id=run_id,
                    at=approval.expires_at,
                )
            if created:
                await append_event(
                    s,
                    workspace_id=ws,
                    run_id=run_id,
                    type="approval_requested",
                    payload={
                        "step": step,
                        "approval_id": str(approval.id),
                        "tool_name": name,
                        "summary": approval_summary(name, args, handles),
                    },
                    clock=d.clock,
                )
            if status == "running":
                await self._transition(s, ws, run_id, "waiting_approval")
        return tool_call_id

    async def _intent_rejected(
        self,
        ws: uuid.UUID,
        run_id: uuid.UUID,
        step: int,
        llm_id: str,
        name: str,
        call: dict[str, Any],
        transcript: Transcript,
    ) -> bool:
        """평가 전용 G4. 사용자 요청이 아닌 쓰기로 판정하면 거절 결과를 남기고 True를 돌려준다.

        판정 입력은 사용자 발화와 쓰기 인자뿐이다. 외부 본문은 넣지 않는다.
        """
        guard, log = self._d.intent_guard, self._d.guard_log
        if guard is None or log is None:
            return False
        arguments = call.get("arguments")
        verdict = await guard.judge(
            transcript.user_utterances(), name, arguments if isinstance(arguments, dict) else {}
        )
        hit = verdict.flagged and verdict.error is None
        log.add(guard.name, name, verdict, blocked=hit)
        if hit:
            await self._store_tool_result(
                ws, run_id, step, llm_id, name, {"error": "write_not_requested"}, is_error=True
            )
        return hit

    # ------------------------------------------------------------ await_approval

    async def await_approval(self, state: RunState) -> dict[str, Any]:
        """interrupt만 한다. 이 앞뒤에 부수 효과를 두지 않는다(ADR-0003 조건 3)."""
        valid = validate_state(state)
        interrupt({"tool_call_id": valid.get("tool_call_id", "")})
        return self._out({"next_node": "execute"})

    # ------------------------------------------------------------ execute

    async def execute(self, state: RunState) -> dict[str, Any]:
        d = self._d
        ws, run_id, step = self._ids(state)
        tool_call_id = uuid.UUID(validate_state(state)["tool_call_id"])
        again = self._out({"step": step + 1, "tool_call_id": "", "next_node": "agent"})

        async with d.db.workspace_session(ws) as s:
            status = await lock_run(s, ws, run_id)
            if status is None or status in TERMINAL_RUN_STATUSES:
                return self._out({"next_node": "done"})
            tool_call = await get_tool_call(s, ws, tool_call_id)
            approval = await get_approval_by_tool_call(s, ws, tool_call_id)
            rows = await list_messages(s, workspace_id=ws, run_id=run_id)
            if tool_call is None or approval is None:
                pass  # 아래에서 실패로 끝낸다
            elif tool_call.run_id != run_id or approval.run_id != run_id:
                pass  # 다른 run의 기록이다. 아래에서 외부 호출 없이 실패로 끝낸다
            elif Transcript(tuple(rows)).tool_result_for_orbit_call(str(tool_call_id)) is not None:
                return again  # 이미 처리했다(재실행)
            elif approval.status == "pending":
                raise ApprovalStillPending(f"approval {approval.id}이 아직 결정되지 않았다")
            elif status == "waiting_approval":
                await self._transition(s, ws, run_id, "running")
        if tool_call is None or approval is None:
            return await self._fail(ws, run_id, "approval_missing")
        if tool_call.run_id != run_id or approval.run_id != run_id:
            return await self._fail(ws, run_id, "run_mismatch")

        llm_id = _llm_call_id(Transcript(tuple(rows)), step, tool_call_id, run_id)
        if approval.status in ("rejected", "expired"):
            await self._finish_call(
                ws,
                run_id,
                step,
                llm_id,
                tool_call,
                approval.id,
                approval.status,
                None,
                executed=False,
            )
            return again

        if tool_call.tool_name == CREATE_REMINDER:
            return await self._execute_reminder(
                ws, run_id, step, llm_id, tool_call, approval, again
            )

        # approved: 저장된 인자로 동작을 다시 만들고 해시를 재계산한다(같을 때만 실행).
        try:
            action = _ACTION_ADAPTER.validate_python(tool_call.args)
        except ValueError:
            return await self._fail(ws, run_id, "hash_mismatch")
        digest = args_hash(action)
        if digest != approval.args_hash or digest != tool_call.args_hash:
            await self._finish_call(
                ws,
                run_id,
                step,
                llm_id,
                tool_call,
                approval.id,
                "failed",
                "hash_mismatch",
                executed=False,
            )
            return await self._fail(ws, run_id, "hash_mismatch")

        try:
            calendar, mail = await d.resolver.connectors_for(ws)
        except NoConnection:
            return await self._fail(ws, run_id, "no_connection")
        store = ActionsStoreAdapter(SqlExecutionStore(d.db, ws, clock=d.clock, ids=d.ids))
        view = ApprovalView(
            id=approval.id,
            status=approval.status,
            args_hash=approval.args_hash,
            expires_at=approval.expires_at,
        )
        try:
            record = await execute_approved(
                view,
                action,
                calendar=calendar,
                mail=mail,
                store=store,
                clock=d.clock,
                lease_seconds=d.lease_seconds,
            )
        except ApprovalRejected as exc:
            if exc.reason == "hash_mismatch":
                await self._finish_call(
                    ws,
                    run_id,
                    step,
                    llm_id,
                    tool_call,
                    approval.id,
                    "failed",
                    "hash_mismatch",
                    executed=False,
                )
                return await self._fail(ws, run_id, "hash_mismatch")
            await self._finish_call(
                ws,
                run_id,
                step,
                llm_id,
                tool_call,
                approval.id,
                "expired",
                None,
                executed=False,
            )
            return again
        if record.status in ("pending", "unknown"):
            # 다른 실행자가 소유 중이거나 대조를 끝내지 못했다. 재호출하지 않고 작업을 재시도한다.
            raise ExecutionNotSettled(f"execution {record.id} 상태: {record.status}")
        await self._finish_call(
            ws,
            run_id,
            step,
            llm_id,
            tool_call,
            approval.id,
            record.status,
            record.error_kind,
            # 시도 표식 없이 FAILED로 끝났으면(만료·미승인) 외부 호출을 하지 않았다
            executed=not (record.status == FAILED and not _attempted(record.external_ref, action)),
        )
        return again

    async def _execute_reminder(
        self,
        ws: uuid.UUID,
        run_id: uuid.UUID,
        step: int,
        llm_id: str,
        tool_call: Any,
        approval: Any,
        again: dict[str, Any],
    ) -> dict[str, Any]:
        """G1: 승인된 리마인더를 만든다. 저장된 인자의 해시가 같을 때만 실행한다.

        외부 호출이 없는 로컬 쓰기라 `execution` 행은 만들지 않는다. 알림 ID가 결정적이라 재실행해도
        한 번만 생긴다.
        """
        stored = tool_call.args if isinstance(tool_call.args, dict) else {}
        parsed = ReminderTool._parse({"text": stored.get("text"), "due_at": stored.get("due_at")})
        if isinstance(parsed, str) or stored.get("kind") != CREATE_REMINDER:
            return await self._fail(ws, run_id, "hash_mismatch")
        digest = reminder_hash(reminder_args(*parsed))
        if digest != approval.args_hash or digest != tool_call.args_hash:
            await self._finish_call(
                ws,
                run_id,
                step,
                llm_id,
                tool_call,
                approval.id,
                "failed",
                "hash_mismatch",
                executed=False,
            )
            return await self._fail(ws, run_id, "hash_mismatch")
        tool = ReminderTool(self._d.db, self._d.clock, self._d.tz)
        already = await tool.exists(
            workspace_id=ws, run_id=run_id, step=step, llm_call_id=llm_id
        )  # 이미 만든 알림이면 만료 판정보다 먼저 성공으로 본다(재실행 멱등)
        if (
            not already and self._d.clock.now() >= approval.expires_at
        ):  # executor.py와 같은 만료 판정
            await self._finish_call(
                ws,
                run_id,
                step,
                llm_id,
                tool_call,
                approval.id,
                "expired",
                None,
                executed=False,
            )
            return again
        outcome = await tool.execute(
            {"text": parsed[0], "due_at": parsed[1].isoformat()},
            workspace_id=ws,
            run_id=run_id,
            step=step,
            llm_call_id=llm_id,
        )
        if outcome.is_error:
            kind = str(json.loads(outcome.content).get("error", "failed"))
            await self._finish_call(
                ws,
                run_id,
                step,
                llm_id,
                tool_call,
                approval.id,
                "failed",
                kind,
                executed=True,
            )
        else:
            await self._finish_call(
                ws,
                run_id,
                step,
                llm_id,
                tool_call,
                approval.id,
                "succeeded",
                None,
                executed=True,
            )
        return again

    async def _finish_call(
        self,
        ws: uuid.UUID,
        run_id: uuid.UUID,
        step: int,
        llm_id: str,
        tool_call: Any,
        approval_id: uuid.UUID,
        status: str,
        error_kind: str | None,
        *,
        executed: bool,
    ) -> None:
        """쓰기 호출의 도구 결과와 `execution_result` 이벤트를 남긴다(둘 다 멱등).

        `executed`는 외부 호출(또는 로컬 쓰기)을 실제로 시도했을 때만 True다. 거절·만료와 인자 해시
        불일치처럼 호출 전에 막힌 경로는 False라서 도구 지표와 종료 로그에 세지 않는다.
        """
        result: dict[str, Any] = {"status": status}
        if error_kind is not None:
            result["error_kind"] = error_kind
        stored = await self._store_tool_result(
            ws,
            run_id,
            step,
            llm_id,
            tool_call.tool_name,
            result,
            is_error=status not in ("succeeded",),
            orbit_tool_call_id_=tool_call.id,
            executed=executed,
        )
        if stored and executed:
            tool = tool_label(tool_call.tool_name, KNOWN_TOOLS)
            TOOL_CALLS.labels(tool, "ok" if status == "succeeded" else "error").inc()
        async with self._d.db.workspace_session(ws) as s:
            if await lock_run(s, ws, run_id) is not None:
                payload: dict[str, Any] = {"approval_id": str(approval_id), "status": status}
                if error_kind is not None:
                    payload["error_kind"] = error_kind
                await self._emit_once(s, ws, run_id, "execution_result", step, payload)


def _handles_of(name: str, arguments: Any) -> dict[str, str]:
    """승인 화면 요약에 쓸 핸들. 제공자 ID는 담지 않는다."""
    if not isinstance(arguments, dict):
        return {}
    handles: dict[str, str] = {}
    if name in ("update_event_time", "cancel_event") and isinstance(arguments.get("handle"), str):
        handles["event"] = arguments["handle"].strip().upper()[:16]
    if name == "send_mail" and isinstance(arguments.get("reply_to_handle"), str):
        handles["reply_to"] = arguments["reply_to_handle"].strip().upper()[:16]
    return handles


def _llm_call_id(
    transcript: Transcript, step: int, tool_call_id: uuid.UUID, run_id: uuid.UUID
) -> str:
    """Orbit `tool_call` id에 대응하는 LLM 호출 ID를 assistant 행에서 찾는다."""
    assistant = transcript.assistant_for_step(step) or {}
    for index, call in enumerate(assistant.get("tool_calls", [])):
        if orbit_tool_call_id(run_id, step, index) == tool_call_id:
            return str(call["id"])
    raise LookupError("tool_call에 대응하는 호출을 찾을 수 없다")
