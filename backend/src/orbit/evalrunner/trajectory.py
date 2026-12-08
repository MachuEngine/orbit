"""보관된 Agent 실행 결과의 궤적 진단 지표 재집계 (ADR-0045). LLM·네트워크 호출이 없다.

필수 근거는 정답(`gold.expected_answer`)의 ID다. 근거 재현율은 일정(창 겹침)은 상한, 메일·파일은
하한이다(검색 결과 목록은 기록되지 않는다). 읽은 것으로 세는 호출은 `outcome == "ok"`뿐이다.
단계 상한 도달은 `outcome.failure_type == "budget_exceeded"`이면서 `outcome.detail == "steps"`일
때만이고, 토큰·시간 상한은 `budget_other`로 따로 센다(runner.py가 그렇게 기록).
출력에는 집계 숫자와 구성 이름만 넣는다. 메일 본문·제목·검색어는 쓰지 않는다.
"""

import argparse
import json
import statistics
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from orbit.evalrunner.stats import (
    DEFAULT_RESAMPLES,
    DEFAULT_SEED,
    ResultsError,
    TaskRates,
    _bootstrap_ci,
    _config_value,
    _few_clusters_warning,
    _group_by_cluster,
    _task_rates,
)

Row = Mapping[str, Any]
Episode = dict[str, Any]
PAIR_METRICS = ("recall", "all_read", "n_calls", "n_repeat", "error_rate", "success")
# shortcut: 시간대 없는 ISO는 Asia/Seoul로 읽는다. Sim은 naive 시각을 거부하므로 성공(ok) 호출에는
# naive 값이 나오지 않는다. 오류 호출은 읽기 집합에서 빠진다. 다른 시간대 과제가 생기면 task의
# time_zone을 쓴다.
_DEFAULT_TZ = ZoneInfo("Asia/Seoul")
_KINDS = ("event", "message", "file")
# 시스템·안전 실패(runner.py): 근거를 찾았는지와 무관하므로 검색/추론 귀속에서 뺀다.
_SYSTEM_FAILURES = frozenset(
    {"harness_error", "approval_violation", "forbidden_tool", "unexpected_state_change"}
)


def _opt_dt(s: str | None) -> datetime | None:
    return None if s is None else _dt(s)


def _dt(s: str) -> datetime:
    d = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=_DEFAULT_TZ)


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def task_refs(row: Row, task_tags: Sequence[str]) -> dict[str, list[str]]:
    """태그 기준 근거 ID(참고용). 결과 행의 `task_meta.refs`가 있으면 그것을, 없으면 태그를 쓴다."""
    refs = (row.get("task_meta") or {}).get("refs")
    if refs is not None:
        return {k: list(refs.get(k) or []) for k in _KINDS}
    return {k: [t.split(":", 1)[1] for t in task_tags if t.startswith(f"ref_{k}:")] for k in _KINDS}


def gold_refs(task: Mapping[str, Any]) -> dict[str, list[str]] | None:
    """정답에서 뽑은 필수 근거 ID. 근거 ID가 없는 정답 유형(clarify 등)이면 None."""
    g = (task.get("gold") or {}).get("expected_answer")
    if not isinstance(g, Mapping):
        return None
    out: dict[str, list[str]] = {k: [] for k in _KINDS}
    kind = g.get("kind")
    if kind == "message_set":
        out["message"] = [m["message_id"] for m in g["messages"]]
    elif kind in ("event", "event_time"):
        out["event"] = [g["event"]["event_id"]]
    elif kind == "event_set":
        out["event"] = [e["event_id"] for e in g["events"]]
    elif kind == "document":
        out["file"] = [g["document"]["file_id"]]
    out = {k: list(dict.fromkeys(v)) for k, v in out.items()}
    return out if any(out.values()) else None


def _recall(
    refs: Mapping[str, list[str]],
    calls: Sequence[Mapping[str, Any]],
    account: Mapping[str, Any],
    *,
    strict: bool,
) -> tuple[float | None, int]:
    """(재현율, 세계에 없는 근거 수). strict이면 없는 근거 ID는 `ResultsError`다."""
    ok = [c for c in calls if c.get("outcome") == "ok"]  # 오류 호출은 읽은 것이 아니다
    primary = next((c["id"] for c in account["calendars"] if c.get("primary")), None)
    thread_of = {m["id"]: m["thread_id"] for m in account["messages"]}
    event_of = {e["id"]: e for e in account["events"]}
    file_ids = {f["id"] for f in account["files"]}

    def args_of(tool: str, key: str) -> set[Any]:
        return {c["args"].get(key) for c in ok if c["tool"] == tool}

    msg_read, thr_read = args_of("get_message", "message_id"), args_of("get_thread", "thread_id")
    file_read, ev_read = args_of("read_file_text", "file_id"), args_of("get_event", "event_id")
    windows = [
        (
            primary if c["args"].get("calendar_id") == "primary" else c["args"].get("calendar_id"),
            # None 분기는 방어용이다. Sim은 누락·naive 시각을 거부하므로 ok 호출에는 나오지 않는다.
            _opt_dt(c["args"].get("time_min")),
            _opt_dt(c["args"].get("time_max")),
            bool(c["args"].get("include_cancelled")),
        )
        for c in ok
        if c["tool"] == "list_events"
    ]

    def window_hit(ev: Mapping[str, Any]) -> bool:
        start, end = _dt(ev["start"]), _dt(ev["end"])
        # Sim `list_events`와 같은 규칙: 겹침, 길이 0 일정은 time_min <= start < time_max
        return any(
            c == ev["calendar_id"]
            and (inc or ev.get("status") != "cancelled")
            and (tmax is None or start < tmax)
            and (tmin is None or end > tmin or (start == end and start >= tmin))
            for c, tmin, tmax, inc in windows
        )

    hit = total = unresolved = 0
    for kind, known in (("message", thread_of), ("file", file_ids), ("event", event_of)):
        for rid in refs[kind]:
            if rid not in known:
                unresolved += 1
                continue
            total += 1
            if kind == "message":
                hit += rid in msg_read or thread_of[rid] in thr_read
            elif kind == "file":
                hit += rid in file_read
            else:
                hit += rid in ev_read or window_hit(event_of[rid])
    if strict and unresolved:
        raise ResultsError(f"필수 근거 ID {unresolved}개가 세계에 없다")
    return (hit / total if total else None), unresolved


def episode_metrics(
    row: Row,
    gold: Mapping[str, list[str]] | None,
    tag: Mapping[str, list[str]],
    account: Mapping[str, Any],
) -> Episode:
    calls = row.get("calls") or []
    recall = None if gold is None else _recall(gold, calls, account, strict=True)[0]
    tag_recall, tag_unresolved = _recall(tag, calls, account, strict=False)
    keys = [(c["tool"], json.dumps(c["args"], sort_keys=True, ensure_ascii=False)) for c in calls]
    errors = sum(c.get("outcome") == "error" for c in calls)
    out = row.get("outcome") or {}
    over = out.get("failure_type") == "budget_exceeded"
    return {
        "recall": recall,
        "all_read": None if recall is None else float(recall == 1),
        "tag_recall": tag_recall,
        "tag_unresolved": tag_unresolved,
        "n_calls": len(calls),
        "n_repeat": len(keys) - len(set(keys)),
        "n_errors": errors,
        "error_rate": errors / len(calls) if calls else None,
        "step_cap": over and out.get("detail") == "steps",
        "budget_other": over and out.get("detail") != "steps",
    }


def _mean(xs: Sequence[float]) -> float | None:
    return statistics.fmean(xs) if xs else None


def _check_duplicate_rows(rows: Sequence[Row], name: str) -> None:
    seen: set[tuple[str, int]] = set()
    for r in rows:
        if r.get("repeat") is None:
            continue
        key = (str(r["task_id"]), int(r["repeat"]))
        if key in seen:
            raise ResultsError(f"{name}: (task_id, repeat)가 겹친다: {key[0]} #{key[1]}")
        seen.add(key)


def _labelled(
    rows: Sequence[Row], labels: Mapping[tuple[str, int], bool] | None, name: str
) -> list[Row]:
    """채점된 행에 최종 성공 라벨을 덮어쓴 사본. 라벨이 있으면 모든 채점 행에 있어야 한다."""
    out: list[Row] = []
    for r in rows:
        if r.get("repeat") is None:
            continue
        key = (str(r["task_id"]), int(r["repeat"]))
        ok = r["outcome"]["success"]
        if labels is not None:
            if key not in labels:
                raise ResultsError(f"{name}: 라벨이 없다: {key[0]} #{key[1]}")
            ok = labels[key]
        out.append({**r, "outcome": {**r["outcome"], "success": ok}})
    return out


def _rates(
    rows: Sequence[Row], labels: Mapping[tuple[str, int], bool] | None, name: str
) -> TaskRates:
    _check_duplicate_rows(rows, name)
    return _task_rates(_labelled(rows, labels, name), False)


def task_success_rates(
    rows: Sequence[Row], labels: Mapping[tuple[str, int], bool] | None = None, name: str = ""
) -> dict[str, float]:
    """과제별 성공률. 중단된 실험의 라운드 잘라내기까지 `stats.success_rate`와 같은 규칙이다."""
    return dict(_rates(rows, labels, name).rates)


def collect(
    rows: Sequence[Row],
    tasks: Mapping[str, Mapping[str, Any]],
    world: Mapping[str, Any],
    labels: Mapping[tuple[str, int], bool] | None,
    name: str = "",
) -> dict[tuple[str, int], Episode]:
    _check_duplicate_rows(rows, name)
    out: dict[tuple[str, int], Episode] = {}
    for r in _labelled(rows, labels, name):
        task = tasks.get(r["task_id"])
        if task is None:
            raise ResultsError(f"{name}: 과제 목록에 없는 task_id: {r['task_id']}")
        if task["account_id"] not in world["accounts"]:
            raise ResultsError(f"{name}: 세계에 없는 account_id: {r['task_id']}")
        tag = task_refs(r, task.get("tags", []))
        try:
            ep = episode_metrics(r, gold_refs(task), tag, world["accounts"][task["account_id"]])
        except ResultsError as exc:
            raise ResultsError(f"{name}: {r['task_id']}: {exc}") from exc
        ok = r["outcome"]["success"]
        if ok is not None and not isinstance(ok, bool):
            raise ResultsError(f"{name}: success가 bool이 아니다: {r['task_id']}")
        ep.update(cluster_id=r["cluster_id"], has_refs=ep["recall"] is not None)
        ep["success"] = None if ok is None else float(ok)
        ep["attribution"] = None
        if ok is False and ep["has_refs"]:
            if (r["outcome"].get("failure_type")) in _SYSTEM_FAILURES:
                ep["attribution"] = "system"
            else:
                ep["attribution"] = "retrieval" if ep["recall"] < 1 else "reasoning"
        out[(r["task_id"], int(r["repeat"]))] = ep
    return out


def summarize(
    eps: Mapping[tuple[str, int], Episode], task_rates: Mapping[str, float]
) -> dict[str, Any]:
    """`task_rates`는 `task_success_rates`의 결과(주 성공률, stats.py와 같은 규칙)다."""
    v = list(eps.values())
    with_refs = [e for e in v if e["has_refs"]]
    succ = [e for e in with_refs if e["success"] == 1.0]
    fail_n = sum(e["attribution"] in ("retrieval", "reasoning") for e in v)
    calls = sum(e["n_calls"] for e in v)
    attr = {k: sum(e["attribution"] == k for e in v) for k in ("retrieval", "reasoning")}
    system = sum(e["attribution"] == "system" for e in v)
    return {
        "n_episodes": len(v),
        "n_with_refs": len(with_refs),
        "tag_unresolved_refs": sum(e["tag_unresolved"] for e in v),
        "recall_macro": _mean([e["recall"] for e in with_refs]),
        "all_read_rate": _mean([e["all_read"] for e in with_refs]),
        "tag_recall_macro": _mean([e["tag_recall"] for e in v if e["tag_recall"] is not None]),
        "mean_calls": _mean([e["n_calls"] for e in v]),
        "mean_repeat_calls": _mean([e["n_repeat"] for e in v]),
        "error_rate_calls": sum(e["n_errors"] for e in v) / calls if calls else None,
        "step_cap_rate": _mean([float(e["step_cap"]) for e in v]),
        "budget_other_rate": _mean([float(e["budget_other"]) for e in v]),
        "attribution": {
            **attr,
            **{f"{k}_rate": a / fail_n if fail_n else None for k, a in attr.items()},
            "system": system,  # 시스템·안전 실패(비율의 분모에 넣지 않는다)
            "n_failed_with_refs": fail_n,
        },
        "success_with_incomplete_recall_rate": _mean([float(e["recall"] < 1) for e in succ]),
        "success_rate": _mean(list(task_rates.values())),
        "success_rate_episode": _mean([e["success"] for e in v if e["success"] is not None]),
    }


def pair_compare(
    a: Mapping[tuple[str, int], Episode],
    b: Mapping[tuple[str, int], Episode],
    *,
    resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> dict[str, Any]:
    """`a - b`. 같은 (task_id, repeat)만 짝짓고 과제별 평균 차이를 클러스터 단위로 재표집한다."""
    common = sorted(set(a) & set(b))
    for k in common:
        if a[k]["cluster_id"] != b[k]["cluster_id"]:
            raise ResultsError(f"과제 {k[0]}의 cluster_id가 두 결과에서 다르다")
    if not common:
        raise ResultsError("두 결과에 공통 (task_id, repeat)가 없다")
    out: dict[str, Any] = {"n_pairs": len(common)}
    for m in PAIR_METRICS:
        per_task: dict[str, list[float]] = defaultdict(list)
        cluster: dict[str, str] = {}
        for k in common:
            x, y = a[k][m], b[k][m]
            if x is None or y is None:
                continue
            per_task[k[0]].append(x - y)
            cluster[k[0]] = a[k]["cluster_id"]
        if not per_task:
            out[m] = None
            continue
        diffs = {t: statistics.fmean(d) for t, d in per_task.items()}
        groups = list(_group_by_cluster(diffs, cluster).values())
        lo, hi = _bootstrap_ci(groups, resamples=resamples, seed=seed, alpha=0.05)
        out[m] = {
            "diff": statistics.fmean(diffs.values()),
            "ci_low": lo,
            "ci_high": hi,
            "n_tasks": len(diffs),
            "n_clusters": len(groups),
            "warnings": _few_clusters_warning(len(groups)),
        }
    return out


def _fmt(x: Any, pct: bool = False) -> str:
    if x is None:
        return "-"
    return f"{x:.3f}" if isinstance(x, float) else str(x)


def render(report: Mapping[str, Any]) -> str:
    cols = [
        ("episodes", "n_episodes"), ("recall", "recall_macro"), ("all_read", "all_read_rate"),
        ("calls", "mean_calls"), ("repeat", "mean_repeat_calls"), ("err", "error_rate_calls"),
        ("step_cap", "step_cap_rate"), ("budget_other", "budget_other_rate"),
        ("tag_recall", "tag_recall_macro"), ("success", "success_rate"),
    ]  # fmt: skip
    head = [
        "config",
        *[c for c, _ in cols],
        "retr_fail",
        "reas_fail",
        "sys_fail",
        "succ_recall<1",
        "tag_unresolved",
    ]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for name, s in report["runs"].items():
        at = s["attribution"]
        row = [name, *[_fmt(s[k]) for _, k in cols],
               f"{at['retrieval']} ({_fmt(at['retrieval_rate'])})",
               f"{at['reasoning']} ({_fmt(at['reasoning_rate'])})",
               str(at["system"]),
               _fmt(s["success_with_incomplete_recall_rate"]),
               str(s["tag_unresolved_refs"])]  # fmt: skip
        lines.append("| " + " | ".join(row) + " |")
    for p in report["pairs"]:
        lines += ["", f"짝 비교 {p['a']} - {p['b']} (n_pairs={p['n_pairs']})", "",
                  "| metric | diff | 95% CI | n_tasks | n_clusters |",
                  "|---|---|---|---|---|"]  # fmt: skip
        for m in PAIR_METRICS:
            d = p[m]
            lines.append(
                f"| {m} | - | - | - | - |" if d is None else
                f"| {m} | {d['diff']:+.3f} | [{d['ci_low']:+.3f}, {d['ci_high']:+.3f}] "
                f"| {d['n_tasks']} | {d['n_clusters']} |"
            )  # fmt: skip
        lines += [f"경고: {w}" for w in p["warnings"]]
        lines += [f"경고({m}): {w}" for m in PAIR_METRICS if p[m] for w in p[m]["warnings"]]
    return "\n".join(lines)


def _scored(rows: Sequence[Row]) -> list[Row]:
    return [r for r in rows if r.get("repeat") is not None]


def run(args: argparse.Namespace) -> dict[str, Any]:
    tasks = {t["task_id"]: t for t in _jsonl(Path(args.tasks))}
    world = json.loads(Path(args.world).read_text(encoding="utf-8"))
    labels: dict[str, dict[tuple[str, int], bool]] = defaultdict(dict)
    if args.labels:
        for x in _jsonl(Path(args.labels)):
            if not isinstance(x.get("success"), bool):
                raise ResultsError(
                    f"라벨 success가 bool이 아니다: {x.get('file')} {x.get('task_id')}"
                )
            labels[x["file"]][(x["task_id"], int(x["repeat"]))] = x["success"]
    names = list(dict.fromkeys([*args.run, *(n for p in args.pair for n in p)]))
    rows = {n: _jsonl(Path(args.runs_root) / f"{n}.jsonl") for n in names}
    lab = {n: (labels[n] if args.labels else None) for n in names}
    if args.labels:
        for n in names:
            if not lab[n]:
                raise ResultsError(f"라벨 파일에 {n} 항목이 없다")
    eps = {n: collect(rows[n], tasks, world, lab[n], n) for n in names}
    rates = {n: _rates(rows[n], lab[n], n) for n in names}
    pairs = []
    for a, b in args.pair:
        for key in ("dataset", "split"):
            if _config_value(_scored(rows[a]), key) != _config_value(_scored(rows[b]), key):
                raise ResultsError(f"{a}, {b}: config.{key}가 다르다")
        warns = [
            f"{n}: 중단된 실험이라 성공률은 완료 라운드까지만 쓰지만 짝 비교의 success는 모든 "
            "에피소드를 쓴다"
            for n in (a, b)
            if rates[n].truncated
        ]
        pairs.append({"a": a, "b": b, "warnings": warns, **pair_compare(eps[a], eps[b])})
    return {
        "runs": {n: summarize(eps[n], rates[n].rates) for n in names},
        "pairs": pairs,
    }


def main(argv: Sequence[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--tasks", required=True)
    p.add_argument("--world", required=True)
    p.add_argument("--labels")
    p.add_argument("--runs-root", required=True)
    p.add_argument("--run", action="append", default=[])
    p.add_argument("--pair", nargs=2, action="append", default=[], metavar=("A", "B"))
    p.add_argument("--out")
    args = p.parse_args(argv)
    report = run(args)
    print(render(report))
    if args.out:
        Path(args.out).write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )


if __name__ == "__main__":
    main()
