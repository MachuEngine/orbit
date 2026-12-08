"""run·도구·한도 Prometheus 지표 (ADR-0046). 라벨은 작은 고정 집합만 쓴다.

workspace_id·run_id·각종 ID·인자·검색어·모델 출력·오류 메시지는 라벨과 값 어디에도 넣지 않는다.
앱 프로세스 하나가 run을 실행하므로(ADR-0022) 기본 레지스트리를 쓴다.
"""

from collections import OrderedDict

from prometheus_client import Counter, Histogram

from orbit.assistant.tools import SUBMIT_ANSWER
from orbit.runflow.reminder_tool import CREATE_REMINDER
from orbit.runflow.write_tools import LOCAL_TOOLS, READ_TOOLS, WRITE_TOOLS

RUNS = Counter("orbit_runs_total", "종료한 run 수", ["status"])
RUN_SECONDS = Histogram(
    "orbit_run_duration_seconds",
    "run 소요 시간",
    buckets=(1, 2, 5, 10, 20, 30, 60, 120, 300, 600, 1800, 3600, 86400),
)
RUN_STEPS = Histogram("orbit_run_steps", "run 단계 수", buckets=(1, 2, 3, 4, 6, 8, 12, 16, 24, 32))
RUN_COST = Counter("orbit_run_cost_usd_total", "종료한 run의 비용 합(USD)")
RUN_TOKENS = Counter("orbit_run_tokens_total", "종료한 run의 토큰 합", ["direction"])
TOOL_CALLS = Counter("orbit_tool_calls_total", "도구 호출 수", ["tool", "outcome"])
TOOL_SECONDS = Histogram(
    "orbit_tool_duration_seconds",
    "도구 실행 지연",
    ["tool"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
TOOL_DUPLICATES = Counter(
    "orbit_tool_duplicate_calls_total", "한 run 안의 같은 도구·같은 인자 반복 호출 수", ["tool"]
)
LIMIT_REJECTIONS = Counter("orbit_limit_rejections_total", "한도 거절 수", ["reason"])

# 라벨 값이 모델 출력에서 오지 않게, 알려진 도구 이름만 그대로 쓰고 나머지는 하나로 묶는다.
UNKNOWN_TOOL = "other"
KNOWN_TOOLS = frozenset(READ_TOOLS | LOCAL_TOOLS | WRITE_TOOLS | {CREATE_REMINDER, SUBMIT_ANSWER})
_ENDED_MAX_RUNS = 1000


def tool_label(name: str, known: frozenset[str] | set[str]) -> str:
    return name if name in known else UNKNOWN_TOOL


_ended: OrderedDict[str, None] = OrderedDict()


def mark_run_ended(run_key: str) -> bool:
    """처음 부르면 True. 같은 run에 `advance_run`이 겹쳐 들어와도 종료 지표·로그를 한 번만 낸다.

    복구 재실행은 `advance_run` 진입 시 terminal 검사(graph.py)가 이미 막는다. 이 가드는 같은
    프로세스 안의 동시 처리만 막는다.

    한계: `_ENDED_MAX_RUNS`개를 넘어 밀려난 run이 다시 종료 처리되면 지표가 두 번 날 수 있다.

    shortcut: 프로세스 메모리 기준이다. 프로세스를 나누면 DB 표시로 바꾼다.
    """
    if run_key in _ended:
        return False
    _ended[run_key] = None
    while len(_ended) > _ENDED_MAX_RUNS:
        _ended.popitem(last=False)
    return True
