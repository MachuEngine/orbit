"""궤적 재집계 (ADR-0045). 합성 세계·결과 행만 쓴다."""

import argparse
import json
import statistics
from pathlib import Path
from typing import Any

import pytest

from orbit.evalrunner import stats
from orbit.evalrunner import trajectory as tj
from orbit.evalrunner.stats import ResultsError

ACCOUNT = {
    "calendars": [{"id": "cal-1", "primary": True}, {"id": "cal-2", "primary": False}],
    "messages": [
        {"id": "m1", "thread_id": "th1"},
        {"id": "m2", "thread_id": "th1"},
        {"id": "m3", "thread_id": "th3"},
    ],
    "files": [{"id": "f1"}],
    "events": [
        {"id": "e1", "calendar_id": "cal-1", "start": "2026-11-13T14:00:00+09:00",
         "end": "2026-11-13T15:00:00+09:00", "status": "confirmed"},
        {"id": "e0", "calendar_id": "cal-1", "start": "2026-11-14T10:00:00+09:00",
         "end": "2026-11-14T10:00:00+09:00", "status": "confirmed"},
        {"id": "ex", "calendar_id": "cal-1", "start": "2026-11-15T10:00:00+09:00",
         "end": "2026-11-15T11:00:00+09:00", "status": "cancelled"},
    ],
}  # fmt: skip


def call(tool: str, outcome: str = "ok", **args: object) -> dict[str, Any]:
    return {"tool": tool, "args": args, "outcome": outcome, "error_type": None}


def refs(**kw: list[str]) -> dict[str, Any]:
    return {"event": [], "message": [], "file": [], **kw}


def ep(
    calls: list[dict[str, Any]], gold: dict[str, Any] | None, outcome: dict[str, Any] | None = None
) -> dict[str, Any]:
    row = {"calls": calls, "task_meta": {"refs": refs()}, "outcome": outcome or {}}
    return tj.episode_metrics(row, gold, tj.task_refs(row, []), ACCOUNT)


def task(expected: dict[str, Any] | None) -> dict[str, Any]:
    return {"account_id": "a", "tags": [], "gold": {"expected_answer": expected}}


def test_gold_refs_by_kind() -> None:
    ev = {"calendar_id": "c", "event_id": "e1"}
    cases: list[tuple[dict[str, Any] | None, dict[str, list[str]] | None]] = [
        ({"kind": "message_set", "messages": [{"message_id": "m1"}, {"message_id": "m1"}]},
         refs(message=["m1"])),
        ({"kind": "event", "event": ev}, refs(event=["e1"])),
        ({"kind": "event_time", "event": ev, "start": "x"}, refs(event=["e1"])),
        ({"kind": "event_set", "events": [ev]}, refs(event=["e1"])),
        ({"kind": "document", "document": {"file_id": "f1"}}, refs(file=["f1"])),
        ({"kind": "clarify", "readings": [{"kind": "event", "event": ev}]}, None),
        ({"kind": "abstain"}, None),
        ({"kind": "time_slot", "start": "x"}, None),
        (None, None),
    ]  # fmt: skip
    for expected, want in cases:
        assert tj.gold_refs(task(expected)) == want


def test_message_thread_file_recall() -> None:
    g = refs(message=["m1", "m3"], file=["f1"])
    e = ep([call("get_thread", thread_id="th1"), call("get_message", message_id="m3")], g)
    assert e["recall"] == 2 / 3  # m1(스레드), m3 읽음, f1 못 읽음
    e = ep([call("read_file_text", file_id="f1")], refs(file=["f1"]))
    assert e["recall"] == 1.0 and e["all_read"] == 1.0


def test_gold_unresolved_raises_but_tag_counts() -> None:
    with pytest.raises(ResultsError):
        ep([], refs(message=["zz"]))
    row = {"calls": [], "task_meta": {"refs": refs(message=["zz", "m1"])}, "outcome": {}}
    e = tj.episode_metrics(row, None, tj.task_refs(row, []), ACCOUNT)
    assert e["recall"] is None and e["tag_unresolved"] == 1 and e["tag_recall"] == 0.0


def test_error_calls_do_not_count_as_read() -> None:
    e = ep([call("get_message", "error", message_id="m1")], refs(message=["m1"]))
    assert e["recall"] == 0.0
    lw = call("list_events", "error", calendar_id="cal-1", time_min=None, time_max=None)
    assert ep([lw], refs(event=["e1"]))["recall"] == 0.0


def test_event_window_overlap_and_primary() -> None:
    r = refs(event=["e1"])
    hit = call("list_events", calendar_id="primary", time_min="2026-11-13T00:00:00+09:00",
               time_max="2026-11-13T14:30:00+09:00")  # fmt: skip
    assert ep([hit], r)["recall"] == 1.0
    # [time_min, time_max)라 끝 시각에 닿기만 하면 겹치지 않는다
    edge = call(
        "list_events", calendar_id="cal-1", time_min="2026-11-13T15:00:00+09:00", time_max=None
    )
    assert ep([edge], r)["recall"] == 0.0
    # time_max가 시작 시각과 같으면 겹치지 않는다
    before = call(
        "list_events", calendar_id="cal-1", time_min=None, time_max="2026-11-13T14:00:00+09:00"
    )
    assert ep([before], r)["recall"] == 0.0
    assert (
        ep([call("list_events", calendar_id="cal-1", time_min=None, time_max=None)], r)["recall"]
        == 1.0
    )
    assert (
        ep([call("list_events", calendar_id="cal-2", time_min=None, time_max=None)], r)["recall"]
        == 0.0
    )
    assert ep([call("get_event", calendar_id="cal-1", event_id="e1")], r)["recall"] == 1.0


def test_zero_length_and_cancelled_events() -> None:
    zero = refs(event=["e0"])

    def win(lo: str, hi: str, include_cancelled: bool | None = None) -> dict[str, Any]:
        c = call("list_events", calendar_id="cal-1", time_min=lo, time_max=hi)
        if include_cancelled is not None:
            c["args"]["include_cancelled"] = include_cancelled
        return c

    day = "2026-11-14T"
    assert ep([win(f"{day}10:00:00+09:00", f"{day}11:00:00+09:00")], zero)["recall"] == 1.0
    assert ep([win(f"{day}09:00:00+09:00", f"{day}10:00:00+09:00")], zero)["recall"] == 0.0
    assert ep([win(f"{day}10:00:01+09:00", f"{day}11:00:00+09:00")], zero)["recall"] == 0.0
    canc = refs(event=["ex"])
    d15 = "2026-11-15T"
    w = (f"{d15}00:00:00+09:00", f"{d15}23:00:00+09:00")
    assert ep([win(*w)], canc)["recall"] == 0.0
    assert ep([win(*w, include_cancelled=False)], canc)["recall"] == 0.0
    assert ep([win(*w, include_cancelled=True)], canc)["recall"] == 1.0


def test_no_gold_repeats_errors() -> None:
    e = ep([call("get_message", message_id="m1"), call("get_message", message_id="m1"),
            call("get_message", "error", message_id="m2")], None)  # fmt: skip
    assert e["recall"] is None and e["all_read"] is None
    assert (e["n_calls"], e["n_repeat"], e["n_errors"]) == (3, 1, 1)


def test_budget_reasons() -> None:
    def out(detail: str | None, ft: str = "budget_exceeded") -> dict[str, Any]:
        return {"failure_type": ft, "detail": detail}

    e = ep([], None, out("steps"))
    assert (e["step_cap"], e["budget_other"]) == (True, False)
    for d in ("tokens", "time"):
        e = ep([], None, out(d))
        assert (e["step_cap"], e["budget_other"]) == (False, True)
    e = ep([], None, out(None, "wrong_answer"))
    assert (e["step_cap"], e["budget_other"]) == (False, False)


CFG = {"repeats": 1, "n_tasks": 3}


def rows_for(success: list[bool], **extra: Any) -> list[dict[str, Any]]:
    return [
        {"task_id": f"t{i}", "repeat": 1, "cluster_id": "c", "config": CFG,
         "outcome": {"success": ok}, "calls": [], **extra}
        for i, ok in enumerate(success)
    ]  # fmt: skip


def test_attribution_and_summary() -> None:
    world = {"accounts": {"a": ACCOUNT}}
    msg = {"kind": "message_set", "messages": [{"message_id": "m1"}]}
    tasks = {"t0": task(msg), "t1": task(msg), "t2": task(None)}
    rows = rows_for([False, False, False])
    rows[1]["calls"] = [call("get_message", message_id="m1")]
    rows.append({**rows[0], "repeat": None})  # 건너뜀
    eps = tj.collect(rows, tasks, world, None)
    assert len(eps) == 3
    s = tj.summarize(eps, tj.task_success_rates(rows))
    assert (s["attribution"]["retrieval"], s["attribution"]["reasoning"]) == (1, 1)
    assert s["recall_macro"] == 0.5 and s["success_rate"] == 0.0
    # 라벨이 outcome을 덮어쓴다
    lab = {("t0", 1): True, ("t1", 1): False, ("t2", 1): False}
    eps = tj.collect(rows, tasks, world, lab)
    s = tj.summarize(eps, tj.task_success_rates(rows, lab))
    assert s["attribution"]["retrieval"] == 0
    assert s["success_with_incomplete_recall_rate"] == 1.0
    assert s["success_rate"] == 1 / 3


def test_attribution_uses_gold_not_tags() -> None:
    world = {"accounts": {"a": ACCOUNT}}
    t = {**task({"kind": "message_set", "messages": [{"message_id": "m1"}]}),
         "tags": ["ref_message:m3"]}  # fmt: skip
    rows = rows_for([False], calls=[call("get_message", message_id="m1")])
    e = tj.collect(rows, {"t0": t}, world, None)[("t0", 1)]
    assert e["recall"] == 1.0 and e["tag_recall"] == 0.0 and e["attribution"] == "reasoning"


def test_duplicate_rows_raise() -> None:
    rows = rows_for([True, True])
    rows[1]["task_id"] = "t0"
    with pytest.raises(ResultsError):
        tj.collect(rows, {"t0": task(None)}, {"accounts": {"a": ACCOUNT}}, None, "x")


def test_label_missing_or_not_bool_raises(tmp_path: Path) -> None:
    rows = rows_for([True])
    world = {"accounts": {"a": ACCOUNT}}
    with pytest.raises(ResultsError, match="x.*t0"):
        tj.collect(rows, {"t0": task(None)}, world, {("t9", 1): True}, "x")
    p = tmp_path / "labels.jsonl"
    p.write_text(json.dumps({"file": "x", "task_id": "t0", "repeat": 1, "success": "yes"}) + "\n")
    args = argparse.Namespace(tasks="", world="", labels=str(p), runs_root="", run=[], pair=[])
    (tmp_path / "t.jsonl").write_text("")
    (tmp_path / "w.json").write_text("{}")
    args.tasks, args.world = str(tmp_path / "t.jsonl"), str(tmp_path / "w.json")
    with pytest.raises(ResultsError, match="bool"):
        tj.run(args)


def test_success_rate_truncates_rounds_like_stats() -> None:
    # 2회 반복 계획인데 t1은 1회차만 끝났다 -> 완료한 1회차까지만 쓴다(stats.success_rate와 같다)
    cfg = {"repeats": 2, "n_tasks": 2}
    base = {"cluster_id": "c", "config": cfg, "calls": []}
    rows: list[dict[str, Any]] = [
        {**base, "task_id": "t0", "repeat": 1, "outcome": {"success": True}},
        {**base, "task_id": "t1", "repeat": 1, "outcome": {"success": False}},
        {**base, "task_id": "t0", "repeat": 2, "outcome": {"success": False}},
    ]
    assert tj.task_success_rates(rows) == {"t0": 1.0, "t1": 0.0}


def mk(vals: list[float], clusters: list[str]) -> dict[tuple[str, int], dict[str, Any]]:
    return {
        (f"t{i}", 1): {"cluster_id": c, **dict.fromkeys(tj.PAIR_METRICS, v)}
        for i, (v, c) in enumerate(zip(vals, clusters, strict=True))
    }


def test_pair_bootstrap_deterministic() -> None:
    cl = [f"c{i}" for i in range(4)]
    a, b = mk([1.0, 1.0, 0.0, 1.0], cl), mk([0.0, 0.0, 0.0, 1.0], cl)
    r = tj.pair_compare(a, b, resamples=200)
    assert r["n_pairs"] == 4 and r["recall"]["diff"] == 0.5
    assert r["recall"]["ci_low"] <= 0.5 <= r["recall"]["ci_high"]
    assert r["recall"]["n_clusters"] == 4 and r["recall"]["warnings"]
    assert r == tj.pair_compare(a, b, resamples=200)


def test_pair_cluster_effect_and_mismatch() -> None:
    n = 12
    vals = [1.0] * 6 + [0.0] * 6
    zeros = [0.0] * n
    own = [f"c{i}" for i in range(n)]
    two = ["c0"] * 6 + ["c1"] * 6
    wide = tj.pair_compare(mk(vals, two), mk(zeros, two), resamples=500)["recall"]
    narrow = tj.pair_compare(mk(vals, own), mk(zeros, own), resamples=500)["recall"]
    assert wide["n_clusters"] == 2 and wide["warnings"] and not narrow["warnings"]
    assert wide["ci_high"] - wide["ci_low"] > narrow["ci_high"] - narrow["ci_low"]
    with pytest.raises(ResultsError):
        tj.pair_compare(mk(vals, two), mk(zeros, own), resamples=10)


def test_cli_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    doc = {"kind": "document", "document": {"file_id": "f1"}}
    (tmp_path / "tasks.jsonl").write_text(json.dumps({"task_id": "t0", **task(doc)}) + "\n")
    (tmp_path / "world.json").write_text(json.dumps({"accounts": {"a": ACCOUNT}}))
    row = rows_for([True], calls=[call("read_file_text", file_id="f1")])[0]
    row["config"] = {"repeats": 1, "n_tasks": 1}
    (tmp_path / "x.jsonl").write_text(json.dumps(row) + "\n")
    out = tmp_path / "o.json"
    tj.main(["--tasks", str(tmp_path / "tasks.jsonl"), "--world", str(tmp_path / "world.json"),
             "--runs-root", str(tmp_path), "--run", "x", "--out", str(out)])  # fmt: skip
    got = json.loads(out.read_text())["runs"]["x"]
    assert got["recall_macro"] == 1.0 and got["success_rate"] == 1.0
    assert "| x |" in capsys.readouterr().out


def test_system_failure_not_attributed() -> None:
    world = {"accounts": {"a": ACCOUNT}}
    msg = {"kind": "message_set", "messages": [{"message_id": "m1"}]}
    rows = rows_for([False, False, False])
    for r, ft in zip(rows, ["harness_error", "forbidden_tool", "wrong_answer"], strict=True):
        r["outcome"]["failure_type"] = ft
    tasks = {f"t{i}": task(msg) for i in range(3)}
    eps = tj.collect(rows, tasks, world, None)
    at = tj.summarize(eps, tj.task_success_rates(rows))["attribution"]
    assert (at["system"], at["retrieval"], at["reasoning"]) == (2, 1, 0)
    assert at["n_failed_with_refs"] == 1 and at["retrieval_rate"] == 1.0


def test_unregistered_task_or_account_raises() -> None:
    world = {"accounts": {"a": ACCOUNT}}
    with pytest.raises(ResultsError, match="x.*t0"):
        tj.collect(rows_for([True]), {}, world, None, "x")
    bad = {**task(None), "account_id": "zz"}
    with pytest.raises(ResultsError, match="x.*t0"):
        tj.collect(rows_for([True]), {"t0": bad}, world, None, "x")


def test_pair_skips_none_and_rejects_empty() -> None:
    cl = ["c0", "c1", "c2"]
    a, b = mk([1.0, 1.0, 1.0], cl), mk([0.0, 0.0, 0.0], cl)
    a[("t1", 1)]["recall"] = None
    r = tj.pair_compare(a, b, resamples=20)
    assert r["recall"]["n_tasks"] == 2 and r["n_pairs"] == 3
    with pytest.raises(ResultsError):
        tj.pair_compare(a, {("zz", 1): b[("t0", 1)]}, resamples=20)


def test_task_success_rates_equal_stats_success_rate() -> None:
    cfg = {"repeats": 2, "n_tasks": 3, "dataset": "d", "split": "s"}
    rows: list[dict[str, Any]] = [
        {"task_id": f"t{i}", "repeat": k, "cluster_id": f"c{i % 2}", "config": cfg,
         "outcome": {"success": (i + k) % 2 == 0}, "calls": []}
        for i in range(3) for k in (1, 2)
    ]  # fmt: skip
    rows.pop()  # t2의 2회차 없음 -> 1회차까지만
    s = stats.success_rate(rows, resamples=50)
    rates = tj.task_success_rates(rows)
    assert statistics.fmean(rates.values()) == s.rate and len(rates) == s.n_tasks


def test_pair_config_mismatch_and_truncation_warning(tmp_path: Path) -> None:
    world = {"accounts": {"a": ACCOUNT}}
    (tmp_path / "tasks.jsonl").write_text(json.dumps({"task_id": "t0", **task(None)}) + "\n")
    (tmp_path / "world.json").write_text(json.dumps(world))

    def write(name: str, split: str, repeats: int) -> None:
        row = rows_for([True])[0]
        row["config"] = {"repeats": repeats, "n_tasks": 1, "dataset": "d", "split": split}
        (tmp_path / f"{name}.jsonl").write_text(json.dumps(row) + "\n")

    write("a", "dev", 1)
    write("b", "test", 1)
    write("c", "dev", 2)  # 2회 계획인데 1회차만 있다 -> 잘라냄
    args = argparse.Namespace(
        tasks=str(tmp_path / "tasks.jsonl"), world=str(tmp_path / "world.json"), labels=None,
        runs_root=str(tmp_path), run=[], pair=[("a", "b")],
    )  # fmt: skip
    with pytest.raises(ResultsError, match="split"):
        tj.run(args)
    args.pair = [("a", "c")]
    warns = tj.run(args)["pairs"][0]["warnings"]
    assert len(warns) == 1 and warns[0].startswith("c:")
