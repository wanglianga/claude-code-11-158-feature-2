"""联播协同域测试：标准算例、双策略、错过安全点、120 应急缺播、
切换幂等/拒绝/查询、窗口撤回、地方退出、稿件加长重算、鉴权与待办。"""

import os

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("NEWSROOM_DB", "/tmp/joint-placeholder.db")

from app.joint import canonical_case, compute_strategy_outcomes  # noqa: E402
from app.main import create_app  # noqa: E402

MAIN = {"X-Token": "jmain-token"}
A = {"X-Token": "ja-token"}
B = {"X-Token": "jb-token"}
PROD = {"X-Token": "prod-token"}
VIEWER = {"X-Token": "host-token"}


@pytest.fixture()
def c(tmp_path, monkeypatch):
    path = str(tmp_path / "joint.db")
    monkeypatch.setenv("NEWSROOM_DB", path)
    with TestClient(create_app()) as client:
        yield client


def state(c, token=MAIN):
    r = c.get("/api/joint/state", headers=token)
    assert r.status_code == 200, r.text
    return r.json()


def station(s, code):
    return next(x for x in s["stations"] if x["code"] == code)


def advance(c, secs, token=MAIN):
    r = c.post("/api/joint/clock/advance", headers=token, json={"seconds": secs})
    assert r.status_code == 200, r.text
    return r.json()["now_sec"]


def confirm(c, code, token):
    sid = f"ST-{code}"
    r = c.post(f"/api/joint/stations/{sid}/end-confirm", headers=token, json={})
    assert r.status_code == 200, r.text
    return r.json()


def switch(c, token, body):
    return c.post("/api/joint/sim/switch", headers=token, json=body)


# ---------------------------------------------------------------- pure engine

def test_canonical_case_matches_task_numbers():
    case = canonical_case()
    assert case["collect"]["release_sec"] == 110
    ca = next(x for x in case["collect"]["stations"] if x["station_id"] == "ST-A")
    cb = next(x for x in case["collect"]["stations"] if x["station_id"] == "ST-B")
    assert (ca["return_sec"], ca["fill_sec"]) == (110, 10)
    assert ca["fill_interval"] == [100, 110]
    assert (cb["return_sec"], cb["fill_sec"]) == (110, 0)
    pa = next(x for x in case["per_station"]["stations"] if x["station_id"] == "ST-A")
    pb = next(x for x in case["per_station"]["stations"] if x["station_id"] == "ST-B")
    assert (pa["return_sec"], pa["fill_sec"], pa["transition_extra_sec"]) == (100, 0, 10)
    assert (pb["return_sec"], pb["fill_sec"], pb["transition_extra_sec"]) == (110, 0, 0)
    # missed safe point 101 -> next 110, fill 9s
    out = compute_strategy_outcomes({"ST-B": 101}, [100, 110, 120], 120)
    row = out["per_station"]["stations"][0]
    assert row["return_sec"] == 110 and row["fill_sec"] == 9


# ---------------------------------------------------------------- seed / state

def test_seed_window_crosses_exactly_two_main_scripts(c):
    s = state(c)
    assert s["clock"]["now_sec"] == 90
    w1 = next(w for w in s["windows"] if w["id"] == "W1")
    assert w1["start_sec"] == 60 and w1["end_sec"] == 120
    assert w1["safe_points"] == [100, 110, 120]
    assert [i["id"] for i in w1["crossed_items"]] == ["JM-02", "JM-03"]
    jm2 = next(i for i in w1["crossed_items"] if i["id"] == "JM-02")
    jm3 = next(i for i in w1["crossed_items"] if i["id"] == "JM-03")
    assert (jm2["overlap_start_sec"], jm2["overlap_end_sec"], jm2["overlap_sec"]) == (60, 100, 40)
    assert (jm3["overlap_start_sec"], jm3["overlap_end_sec"], jm3["overlap_sec"]) == (100, 120, 20)
    # JM-01 ends exactly at window start and JM-04 starts at window end: not "crossed"
    assert all(i["id"] not in ["JM-01", "JM-04"] for i in w1["crossed_items"])
    a = station(s, "A")
    assert a["phase"] == "local_onair"
    assert a["current_source_key"] == "A-LOC-NEWS"
    assert a["plan"]["projected_end_sec"] == 100
    assert a["plan"]["margin_to_common_sec"] == 20
    b = station(s, "B")
    assert b["plan"]["projected_end_sec"] == 110
    assert s["summary"]["all_returned"] is False


def test_state_requires_token_and_identity_mapping(c):
    assert c.get("/api/joint/state").status_code == 401
    s = state(c, VIEWER)
    assert s["identity"]["scope"] == "viewer"
    r = c.post("/api/joint/clock/advance", headers=VIEWER, json={"seconds": 1})
    assert r.status_code == 403
    s = state(c, PROD)
    assert s["identity"]["scope"] == "main"  # 既有制片人令牌视同主台协同


# ---------------------------------------------------------------- collect path

def test_collect_strategy_live_intervals_match_canonical(c):
    advance(c, 10)  # 90 -> 100
    info_a = confirm(c, "A", A)
    assert info_a["confirm_sec"] == 100 and info_a["missed_safe"] is False
    r = switch(c, A, {"station_id": "ST-A", "source_key": "A-FILL-OK",
                     "command_id": "fill-A-100"})
    assert r.status_code == 200 and r.json()["outcome"] == "success"

    advance(c, 10)  # -> 110
    confirm(c, "B", B)
    r = c.post("/api/joint/coordinate/collect-release", headers=MAIN, json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["release_sec"] == 110 and body["all_ok"] is True
    assert [x["outcome"] for x in body["results"]] == ["success", "success"]

    s = state(c)
    a, b = station(s, "A"), station(s, "B")
    assert a["returned_at_sec"] == 110 and b["returned_at_sec"] == 110
    assert a["phase"] == "returned" and b["phase"] == "returned"
    # Real source intervals drive the numbers, not the plan.
    assert a["actual_fill_sec"] == 10
    assert b["actual_fill_sec"] == 0
    fill_iv = next(i for i in a["intervals"] if i["source_kind"] == "fill")
    assert (fill_iv["start_sec"], fill_iv["end_sec"], fill_iv["duration_sec"]) == (100, 110, 10)
    net_a = [i for i in a["intervals"] if i["source_kind"] == "network"]
    assert len(net_a) == 1 and net_a[0]["start_sec"] == 110
    assert not [i for i in b["intervals"] if i["source_kind"] == "fill"]
    assert s["summary"]["returned_count"] == 2 and s["summary"]["all_returned"] is True
    # Standing watch todo auto-closed; prep network check green.
    assert all(t["status"] == "done" for t in s["todos"] if t["kind"] == "window_watch")
    assert next(p for p in s["prep_checks"] if p["code"] == "network_join")["ok"] is True
    # Main station playback untouched.
    m = station(s, "M")
    assert m["current_source_key"] == "MAIN-NET"
    assert len([i for i in m["intervals"] if i["source_key"] == "MAIN-NET"]) == 1
    jm02 = next(i for i in s["main_items"] if i["id"] == "JM-02")
    assert (jm02["start_sec"], jm02["end_sec"]) == (60, 100)


def test_collect_requires_all_confirmations_and_safe_clock(c):
    advance(c, 10)  # 100
    confirm(c, "A", A)
    # B not confirmed -> refused, one station done is not all done
    r = c.post("/api/joint/coordinate/collect-release", headers=MAIN, json={})
    assert r.status_code == 409 and "全体完成" in r.json()["detail"] or "不能把一台完成" in r.json()["detail"]
    # clock at 100 but computed group release with only A is 100; still B missing above.
    # Advance to 105: A confirmed@100; group point recomputed to next safe >= max target...
    advance(c, 5)  # 105
    confirm(c, "B", B)  # B confirms at 105, missed 100 -> target 110
    r = c.post("/api/joint/coordinate/collect-release", headers=MAIN, json={})
    assert r.status_code == 409 and "安全点" in r.json()["detail"]


def test_strategy_switch_mismatch_rejected(c):
    assert c.post("/api/joint/strategy", headers=MAIN, json={"strategy": "per_station"}).status_code == 200
    r = c.post("/api/joint/coordinate/collect-release", headers=MAIN, json={})
    assert r.status_code == 409 and "逐台放行" in r.json()["detail"]
    assert c.post("/api/joint/strategy", headers=MAIN, json={"strategy": "collect"}).status_code == 200
    r = c.post("/api/joint/coordinate/release-station", headers=MAIN, json={"station_id": "ST-A"})
    assert r.status_code == 409 and "共同放行" in r.json()["detail"]
    # local token cannot switch strategy
    assert c.post("/api/joint/strategy", headers=A, json={"strategy": "per_station"}).status_code == 403


# ---------------------------------------------------------------- per-station path

def test_per_station_strategy_canonical(c):
    c.post("/api/joint/strategy", headers=MAIN, json={"strategy": "per_station"})
    advance(c, 10)  # 100
    confirm(c, "A", A)
    r = c.post("/api/joint/coordinate/release-station", headers=MAIN, json={"station_id": "ST-A"})
    assert r.status_code == 200, r.text
    assert r.json()["release_sec"] == 100 and r.json()["outcome"] == "success"
    # B not confirmed yet
    r = c.post("/api/joint/coordinate/release-station", headers=MAIN, json={"station_id": "ST-B"})
    assert r.status_code == 409 and "结束" in r.json()["detail"]
    advance(c, 10)  # 110
    confirm(c, "B", B)
    r = c.post("/api/joint/coordinate/release-station", headers=MAIN, json={"station_id": "ST-B"})
    assert r.status_code == 200
    s = state(c)
    a, b = station(s, "A"), station(s, "B")
    assert a["returned_at_sec"] == 100 and b["returned_at_sec"] == 110
    assert a["actual_fill_sec"] == 0 and b["actual_fill_sec"] == 0
    net_a = next(i for i in a["intervals"] if i["source_kind"] == "network")
    net_b = next(i for i in b["intervals"] if i["source_kind"] == "network")
    assert net_a["start_sec"] == 100 and net_b["start_sec"] == 110
    live = s["live_comparison"]["per_station"]["stations"]
    row_a = next(x for x in live if x["station_id"] == "ST-A")
    assert row_a["transition_extra_sec"] == 10  # A 比 B 多听 10 秒过渡
    # idempotent repeat release for A -> already returned
    r = c.post("/api/joint/coordinate/release-station", headers=MAIN, json={"station_id": "ST-A"})
    assert r.status_code == 200 and r.json()["outcome"] == "already_returned"


def test_missed_safe_point_uses_approved_fill_until_next(c):
    c.post("/api/joint/strategy", headers=MAIN, json={"strategy": "per_station"})
    advance(c, 11)  # 90 -> 101, just missed 100
    info = confirm(c, "B", B)
    assert info["missed_safe"] is True and info["next_safe_sec"] == 110
    r = c.post("/api/joint/coordinate/release-station", headers=MAIN, json={"station_id": "ST-B"})
    assert r.status_code == 409 and "不是安全点" in r.json()["detail"]
    # unapproved fill must be refused
    r = switch(c, B, {"station_id": "ST-B", "source_key": "B-FILL-NO"})
    assert r.status_code == 409 and "批准" in r.json()["detail"]
    # unknown source 404
    assert switch(c, B, {"station_id": "ST-B", "source_key": "NOPE"}).status_code == 404
    # approved fill switch succeeds at 101
    r = switch(c, B, {"station_id": "ST-B", "source_key": "B-FILL-OK", "command_id": "fill-b-101"})
    assert r.status_code == 200 and r.json()["outcome"] == "success"
    advance(c, 9)  # -> 110
    r = c.post("/api/joint/coordinate/release-station", headers=MAIN, json={"station_id": "ST-B"})
    assert r.status_code == 200, r.text
    s = state(c)
    b = station(s, "B")
    assert b["returned_at_sec"] == 110
    assert b["actual_fill_sec"] == 9  # real interval [101,110]
    fill = next(i for i in b["intervals"] if i["source_kind"] == "fill")
    assert (fill["start_sec"], fill["end_sec"]) == (101, 110)


# ---------------------------------------------------------------- failure + deadline

def test_return_failure_then_emergency_deadline_and_a_not_pulled(c):
    advance(c, 10)  # 100
    confirm(c, "A", A)
    switch(c, A, {"station_id": "ST-A", "source_key": "A-FILL-OK", "command_id": "fill-a-100"})
    advance(c, 10)  # 110
    confirm(c, "B", B)
    # Make B's next switch fail once (the collect return command)
    r = c.post("/api/joint/sim/fault", headers=MAIN, json={"station_id": "ST-B", "mode": "reject_once"})
    assert r.status_code == 200
    r = c.post("/api/joint/coordinate/collect-release", headers=MAIN, json={})
    assert r.status_code == 200
    body = r.json()
    assert body["all_ok"] is False
    res_b = next(x for x in body["results"] if x["code"] == "B")
    assert res_b["outcome"] == "rejected"
    s = state(c)
    b = station(s, "B")
    assert b["returned_at_sec"] is None and b["current_source_key"] == "B-LOC-NEWS"
    assert any(a["kind"] == "return_failed" and a["status"] == "open" for a in s["anomalies"])
    assert any(t["kind"] == "return_failed" and t["status"] == "open" for t in s["todos"])
    a = station(s, "A")
    a_net_records = [r for r in a["records"] if r["to_source_key"] == "MAIN-NET"]
    assert len(a_net_records) == 1 and a_net_records[0]["actual_at_sec"] == 110

    # Advance across the 120 common deadline -> emergency guard for B only
    r = c.post("/api/joint/clock/advance", headers=MAIN, json={"seconds": 10})  # -> 120
    assert r.status_code == 200
    guard_stations = [g["station_id"] for g in r.json()["guards"]]
    assert "ST-B" in guard_stations and "ST-A" not in guard_stations
    s = state(c)
    b = station(s, "B")
    assert b["phase"] == "emergency" and b["current_source_key"] == "B-EMERG"
    mc = next(a for a in s["anomalies"] if a["kind"] == "missing_common" and a["status"] == "open")
    assert mc["at_sec"] == 120 and mc["station_code"] == "B"
    em = next(i for i in b["intervals"] if i["source_key"] == "B-EMERG")
    assert em["start_sec"] == 120 and em["end_sec"] is None
    # A is still on main and was not switched again
    a = station(s, "A")
    assert a["current_source_key"] == "MAIN-NET" and a["returned_at_sec"] == 110
    assert len([i for i in a["intervals"] if i["source_kind"] == "network"]) == 1
    # No false "all complete"
    assert s["summary"]["all_returned"] is False
    assert s["summary"]["returned_count"] == 1

    advance(c, 1)  # 121
    s = state(c)
    mc = next(a for a in s["anomalies"] if a["kind"] == "missing_common" and a["status"] == "open")
    assert mc["missing_sec"] == 1  # actual missing common content accumulates from real interval
    advance(c, 9)  # 130
    s = state(c)
    mc = next(a for a in s["anomalies"] if a["kind"] == "missing_common" and a["status"] == "open")
    assert mc["missing_sec"] == 10
    b = station(s, "B")
    assert len([i for i in b["intervals"] if i["source_key"] == "B-EMERG"]) == 1  # guard idempotent
    assert len([r for r in b["records"] if r["command_id"] == "emerg-ST-B-120"]) == 1


def test_b_never_ends_deadline_emergency_without_failed_return(c):
    # B never confirms; at 120 guard cuts emergency and raises missing broadcast.
    advance(c, 30)  # 90 -> 120
    r = c.post("/api/joint/clock/advance", headers=MAIN, json={"seconds": 1})  # 121
    assert r.status_code == 200
    s = state(c)
    b = station(s, "B")
    assert b["status"] == "active" and b["current_source_key"] == "B-EMERG"
    assert any(a["kind"] == "missing_common" for a in s["anomalies"])
    # A also never confirmed -> A gets emergency too (both routes cannot claim on time)
    a = station(s, "A")
    assert a["current_source_key"] == "A-EMERG"


# ---------------------------------------------------------------- idempotency / sim

def test_lost_reply_command_idempotent_and_status_query(c):
    # First command succeeds; the "reply is lost" -> replay same command id.
    r1 = switch(c, A, {"station_id": "ST-A", "source_key": "A-FILL-OK", "command_id": "lost-cmd-1"})
    assert r1.status_code == 200 and r1.json()["outcome"] == "success"
    r2 = switch(c, A, {"station_id": "ST-A", "source_key": "A-FILL-OK", "command_id": "lost-cmd-1"})
    assert r2.json()["deduped"] is True
    s = state(c)
    a = station(s, "A")
    assert len([r for r in a["records"] if r["command_id"] == "lost-cmd-1"]) == 1
    assert len([i for i in a["intervals"] if i["source_key"] == "A-FILL-OK"]) == 1
    # Status query reports the ACTUAL source, not the last command intent.
    q = c.get("/api/joint/sim/stations/A/status", headers=A)
    assert q.status_code == 200
    assert q.json()["actual_source"]["source_key"] == "A-FILL-OK"
    # A fresh command targeting the same active source is a no-op (no second interval)
    r3 = switch(c, A, {"station_id": "ST-A", "source_key": "A-FILL-OK", "command_id": "same-src"})
    assert r3.json().get("unchanged") is True
    assert len([i for i in station(state(c), "A")["intervals"] if i["source_key"] == "A-FILL-OK"]) == 1
    # Cross-station permission: A token cannot drive B's simulator
    r4 = switch(c, A, {"station_id": "ST-B", "source_key": "B-FILL-OK"})
    assert r4.status_code == 403
    # Rejected switch (fault all) leaves actual source unchanged
    c.post("/api/joint/sim/fault", headers=A, json={"station_id": "ST-A", "mode": "reject_all"})
    r5 = switch(c, A, {"station_id": "ST-A", "source_key": "A-LOC-NEWS", "command_id": "reject-cmd"})
    assert r5.status_code == 200 and r5.json()["outcome"] == "rejected"
    q = c.get("/api/joint/sim/stations/A/status", headers=A).json()
    assert q["actual_source"]["source_key"] == "A-FILL-OK"
    assert q["last_command"]["result"] == "rejected"


# ---------------------------------------------------------------- windows / exit / plan

def test_withdraw_future_window_and_publish_lifecycle(c):
    # Attach a replacement plan to W2 first, then withdraw W2 -> plan cancelled.
    r = c.post("/api/joint/stations/ST-B/plan", headers=B, json={
        "window_id": "W2",
        "items": [{"source_key": "B-LOC-NEWS", "title": "西江午后本地稿", "duration_sec": 40}]})
    assert r.status_code == 200, r.text
    s = state(c)
    w2_plan = next(p for st in s["stations"] if st["code"] == "B" for p in [st["plan"]]
                   if p and p["window_id"] == "W2")
    assert w2_plan["status"] == "active"
    r = c.post("/api/joint/windows/W2/withdraw", headers=MAIN, json={"reason": "主台调整午后编排"})
    assert r.status_code == 200
    s = state(c)
    w2 = next(w for w in s["windows"] if w["id"] == "W2")
    assert w2["status"] == "withdrawn" and w2["phase"] == "withdrawn"
    b = station(s, "B")
    assert b["plan"]["window_id"] == "W2" and b["plan"]["status"] == "cancelled"
    assert any(t["kind"] == "window_withdraw" for t in s["todos"])
    # Cannot withdraw the active W1 (started at 60, clock 90)
    assert c.post("/api/joint/windows/W1/withdraw", headers=MAIN, json={}).status_code == 409
    # Double withdraw refused; local token forbidden
    assert c.post("/api/joint/windows/W2/withdraw", headers=MAIN, json={}).status_code == 409
    assert c.post("/api/joint/windows/W1/withdraw", headers=A, json={}).status_code == 403
    # Publish a new future window then withdraw it
    r = c.post("/api/joint/windows", headers=MAIN, json={
        "title": "夜间特别窗口", "start_sec": 300, "end_sec": 360,
        "safe_points": [310, 330, 360], "common_start_sec": 360, "replaceable": ["JM-06"]})
    assert r.status_code == 200, r.text
    wid = r.json()["window_id"]
    assert c.post(f"/api/joint/windows/{wid}/withdraw", headers=MAIN, json={}).status_code == 200
    # Invalid window
    r = c.post("/api/joint/windows", headers=MAIN, json={
        "title": "bad", "start_sec": 100, "end_sec": 100, "safe_points": [100]})
    assert r.status_code == 422


def test_station_exit_excludes_from_coordination_and_guard(c):
    advance(c, 5)  # 95
    r = c.post("/api/joint/stations/ST-B/exit", headers=B, json={"reason": "西江台临时退出联播"})
    assert r.status_code == 200, r.text
    s = state(c)
    b = station(s, "B")
    assert b["status"] == "exited" and b["phase"] == "exited"
    assert b["current_source_key"] == "B-OWN"
    own = next(i for i in b["intervals"] if i["source_key"] == "B-OWN")
    assert own["start_sec"] == 95
    assert b["plan"]["status"] == "cancelled"
    # Coordination now only involves A
    advance(c, 5)  # 100
    confirm(c, "A", A)
    r = c.post("/api/joint/coordinate/collect-release", headers=MAIN, json={})
    assert r.status_code == 200, r.text
    assert [x["code"] for x in r.json()["results"]] == ["A"]
    assert r.json()["all_ok"] is True
    # Advance past deadline: exited B is skipped, returned A untouched
    advance(c, 21)  # 100 -> 121
    s = state(c)
    assert station(s, "B")["current_source_key"] == "B-OWN"
    assert not [a for a in s["anomalies"] if a["station_code"] == "B" and a["kind"] == "missing_common"]
    a = station(s, "A")
    assert a["returned_at_sec"] == 100 and a["current_source_key"] == "MAIN-NET"
    assert s["summary"]["participant_count"] == 1 and s["summary"]["all_returned"] is True


def test_extend_local_script_recomputes_margin_without_touching_main(c):
    s0 = state(c)
    main_before = [(i["id"], i["start_sec"], i["end_sec"]) for i in s0["main_items"]]
    m_before = station(s0, "M")["intervals"]
    # Extend A's seeded script PAI-A1 by 15s: 40 -> 55, projected end 115
    r = c.post("/api/joint/plan-items/PAI-A1/extend", headers=A, json={"delta_sec": 15})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["duration_sec"] == 55 and body["projected_end_sec"] == 115
    assert body["next_safe_sec"] == 120 and body["margin_sec"] == 5
    s = state(c)
    a = station(s, "A")
    assert a["plan"]["projected_end_sec"] == 115
    assert a["plan"]["margin_to_next_safe_sec"] == 5
    assert a["plan"]["plan_legal"] is True
    # Another +10 would spill past window end 120 -> rejected
    r = c.post("/api/joint/plan-items/PAI-A1/extend", headers=A, json={"delta_sec": 10})
    assert r.status_code == 409 and "超出窗口" in r.json()["detail"]
    # Main rundown and main source history unchanged
    s2 = state(c)
    assert [(i["id"], i["start_sec"], i["end_sec"]) for i in s2["main_items"]] == main_before
    assert [(i["source_key"], i["start_sec"]) for i in station(s2, "M")["intervals"]] == \
           [(i["source_key"], i["start_sec"]) for i in m_before]
    assert station(s2, "M")["current_source_key"] == "MAIN-NET"
    # Saving an over-long full plan is also rejected
    r = c.post("/api/joint/stations/ST-A/plan", headers=A, json={
        "window_id": "W1",
        "items": [{"source_key": "A-LOC-NEWS", "title": "太长", "duration_sec": 70}]})
    assert r.status_code == 409


def test_material_ready_and_joint_todo_lifecycle(c):
    r = c.post("/api/joint/plan-items/PAI-A1/material", headers=A, json={"ready": False})
    assert r.status_code == 200
    s = state(c)
    item = next(i for i in station(s, "A")["plan"]["items"] if i["id"] == "PAI-A1")
    assert item["material_ready"] == 0
    c.post("/api/joint/plan-items/PAI-A1/material", headers=A, json={"ready": True})
    r = c.post("/api/joint/todos", headers=MAIN, json={"text": "核对 A 路填充音源审批单", "station_id": "ST-A"})
    assert r.status_code == 200
    tid = r.json()["id"]
    assert c.post(f"/api/joint/todos/{tid}/done", headers=MAIN, json={}).status_code == 200
    s = state(c)
    t = next(x for x in s["todos"] if x["id"] == tid)
    assert t["status"] == "done" and t["global_todo_id"]
    # mirrored global handover todo is done too
    from app.db import connect
    conn = connect()
    try:
        grow = conn.execute("SELECT status FROM todos WHERE id=?", (t["global_todo_id"],)).fetchone()
        assert grow["status"] == "done"
    finally:
        conn.close()
    assert c.post(f"/api/joint/todos/{tid}/reopen", headers=MAIN, json={}).status_code == 200
    # anomaly resolve is main-only
    advance(c, 30)  # ->120 creates emergencies
    s = state(c)
    aid = next(a["id"] for a in s["anomalies"] if a["kind"] == "missing_common")
    assert c.post(f"/api/joint/anomalies/{aid}/resolve", headers=A, json={}).status_code == 403
    assert c.post(f"/api/joint/anomalies/{aid}/resolve", headers=MAIN,
                  json={"note": "已核对缺播并补交班"}).status_code == 200


def test_reset_restores_canonical_seed(c):
    advance(c, 30)
    confirm(c, "A", A)
    r = c.post("/api/joint/reset", headers=A)
    assert r.status_code == 403  # only main
    r = c.post("/api/joint/reset", headers=MAIN)
    assert r.status_code == 200
    s = r.json()["state"]
    assert s["clock"]["now_sec"] == 90 and s["clock"]["strategy"] == "collect"
    a = station(s, "A")
    assert a["returned_at_sec"] is None and a["current_source_key"] == "A-LOC-NEWS"
    assert s["anomalies"] == []
    assert len(s["events"]) >= 5
