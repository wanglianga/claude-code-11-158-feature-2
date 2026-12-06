"""主台 + 两地方台联播协同域。

与既有“编务协作台”（newsroom）共用同一个 SQLite，但使用独立的一组
``joint_*`` 表与独立的秒级统一时间轴。本模块不连接真实设备：

* 主台发布窗口（起止、可替换稿件范围、回接安全点、必须全台接入的共同段）；
* 地方替换单（逐条稿件/音源、时长、素材就绪事实）与人工结束确认；
* 每台唯一在播来源 + 真实来源区间 + 切换记录（本地模拟端可成功/拒绝/查询）；
* 两种回接协调策略（collect 收齐共同放行 / per_station 逐台放行）的纯计算，
  以及 120 秒共同必接点的应急台号与缺播异常守卫；
* 责任待办、异常、事件与聚合状态。

三条事实严格分离：素材就绪 ``material_ready``、导播确认地方结束
``end_confirm_sec``、本台切源成功后才写的 ``returned_at_sec``。
"""

from __future__ import annotations

import json
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .db import add_todo, connect, log_event, write_tx
from .models import current_user

# ---------------------------------------------------------------- constants

SESSION_ID = "J1"
PRIMARY_WINDOW = "W1"

# 题目统一时间轴标准算例：A@100、B@110 确认结束；安全点 100/110/120；
# 100–120 为可选过渡；120 起共同必接。
CANONICAL_SAFE_POINTS = [100, 110, 120]
CANONICAL_OPTIONAL_START = 100
CANONICAL_COMMON_START = 120

SEED_NOW_SEC = 90
W1_START = 60
W1_END = 120

MAIN_SCOPE_USERS = {"jmain-1", "prod-1", "dir-1", "dir-2"}
STATION_SCOPE_USERS = {"jdir-a": "ST-A", "jdir-b": "ST-B"}

JOINT_USERS = [
    ("jmain-1", "梁铮", "director", "主台协同导播（窗口发布/放行）", "jmain-token"),
    ("jdir-a", "周岚", "director", "东海市台 A 路地方导播", "ja-token"),
    ("jdir-b", "陈屿", "director", "西江市台 B 路地方导播", "jb-token"),
]

# 主台统一串联单上的稿件（统一时间轴秒区间）。
MAIN_ITEMS = [
    ("JM-01", 1, "总台开场与要闻提要", "前必播", 0, 60, "must_before", 1,
     "窗口之前的必播段，地方不得改动"),
    ("JM-02", 2, "全国要闻联播·窗口覆盖段一", "可替换范围", 60, 100, "replaceable", 0,
     "W1 窗口覆盖的主台稿件，地方可在获准范围内替换"),
    ("JM-03", 3, "联播过渡专题（可选过渡）", "可选过渡", 100, 120, "transition", 0,
     "100–120 为可选过渡区，回接安全点 100 / 110"),
    ("JM-04", 4, "《全国联播·正午共同段》", "共同必接", 120, 180, "common", 1,
     "第 120 秒起所有参加台必须接入的共同段"),
    ("JM-05", 5, "整点台号与下档预告", "后必播", 180, 200, "must_after", 1,
     "共同段之后的必播台号段"),
    ("JM-06", 6, "午后第二窗口覆盖稿", "可替换范围", 200, 240, "replaceable", 0,
     "W2 窗口覆盖稿（用于演示窗口撤回）"),
    ("JM-07", 7, "《午后新闻·共同开场》", "共同必接", 240, 300, "common", 1,
     "下一共同段，W2 结束后必须全台接入"),
]

WINDOWS_SEED = [
    {
        "id": "W1", "title": "正午联播·地方插播窗口（A/B 两路）",
        "start": W1_START, "end": W1_END, "safe": [100, 110, 120],
        "common_item": "JM-04", "common_start": CANONICAL_COMMON_START,
        "replaceable": ["JM-02", "JM-03"], "created_by": "jmain-1", "created_at": 0,
    },
    {
        "id": "W2", "title": "午后第二插播窗口（撤回演示用）",
        "start": 200, "end": 240, "safe": [210, 225, 240],
        "common_item": "JM-07", "common_start": 240,
        "replaceable": ["JM-06"], "created_by": "jmain-1", "created_at": 0,
    },
]

STATIONS_SEED = [
    {"id": "ST-MAIN", "code": "M", "name": "中央主台（总台串联）", "kind": "main",
     "user_id": "jmain-1", "current": "MAIN-NET", "fill": None, "emerg": None, "own": "MAIN-NET"},
    {"id": "ST-A", "code": "A", "name": "东海市广播电视台（A 路）", "kind": "local",
     "user_id": "jdir-a", "current": "A-LOC-NEWS", "fill": "A-FILL-OK",
     "emerg": "A-EMERG", "own": "A-OWN"},
    {"id": "ST-B", "code": "B", "name": "西江市广播电视台（B 路）", "kind": "local",
     "user_id": "jdir-b", "current": "B-LOC-NEWS", "fill": "B-FILL-OK",
     "emerg": "B-EMERG", "own": "B-OWN"},
]

# source_key, station_id, label, kind, approved, planned_sec, freq, note
SOURCES_SEED = [
    ("MAIN-NET", "ST-MAIN", "总台联播主源（中央串联）", "network", 1, 0, 440.0,
     "所有地方台合法回接的目标共同源"),
    ("A-LOC-NEWS", "ST-A", "东海本地替换稿《滨江产业带要闻》", "local", 1, 40, 523.25,
     "A 路地方替换单主稿音源"),
    ("A-FILL-OK", "ST-A", "东海批准填充《天气与城市服务》", "fill", 1, 60, 587.33,
     "主台已批准的等待填充音源；只能单台使用，不得与主台叠播"),
    ("A-FILL-NO", "ST-A", "东海未批准填充《商业宣传片》", "fill", 0, 30, 659.25,
     "未经主台批准，切入必须被拒绝"),
    ("A-EMERG", "ST-A", "东海应急台号循环", "emergency", 1, 0, 392.0,
     "超过共同必接点仍未回接时，按预案切入的本地应急台号"),
    ("A-OWN", "ST-A", "东海自办台号（退出联播后）", "own", 1, 0, 494.0,
     "地方退出联播后继续保持的本台节目源"),
    ("B-LOC-NEWS", "ST-B", "西江本地替换稿《老旧小区改造》", "local", 1, 50, 523.25,
     "B 路地方替换单主稿音源"),
    ("B-FILL-OK", "ST-B", "西江批准填充《民生提示滚动》", "fill", 1, 60, 587.33,
     "主台已批准的等待填充音源"),
    ("B-FILL-NO", "ST-B", "西江未批准填充《广告段》", "fill", 0, 30, 659.25,
     "未经主台批准，切入必须被拒绝"),
    ("B-EMERG", "ST-B", "西江应急台号循环", "emergency", 1, 0, 392.0,
     "超过共同必接点仍未回接时的本地应急台号"),
    ("B-OWN", "ST-B", "西江自办台号（退出联播后）", "own", 1, 0, 494.0,
     "地方退出联播后的本台源"),
]

PLANS_SEED = [
    {
        "id": "PLAN-A-W1", "station": "ST-A", "window": "W1", "by": "jdir-a",
        "items": [
            {"id": "PAI-A1", "seq": 1, "source": "A-LOC-NEWS",
             "title": "东海要闻·滨江产业带", "dur": 40, "ready": 1, "ready_at": 50},
        ],
    },
    {
        "id": "PLAN-B-W1", "station": "ST-B", "window": "W1", "by": "jdir-b",
        "items": [
            {"id": "PBI-B1", "seq": 1, "source": "B-LOC-NEWS",
             "title": "西江民生·老旧小区改造", "dur": 50, "ready": 1, "ready_at": 50},
        ],
    },
]

JOINT_SCHEMA = """
CREATE TABLE IF NOT EXISTS joint_session (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  now_sec INTEGER NOT NULL DEFAULT 90,
  strategy TEXT NOT NULL DEFAULT 'collect' CHECK (strategy IN ('collect','per_station')),
  version INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS joint_main_items (
  id TEXT PRIMARY KEY,
  seq INTEGER NOT NULL,
  title TEXT NOT NULL,
  kind_label TEXT NOT NULL,
  start_sec INTEGER NOT NULL,
  end_sec INTEGER NOT NULL,
  kind TEXT NOT NULL,
  must_join INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS joint_windows (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  start_sec INTEGER NOT NULL,
  end_sec INTEGER NOT NULL,
  safe_points_json TEXT NOT NULL,
  common_item_id TEXT,
  common_start_sec INTEGER,
  replaceable_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'published' CHECK (status IN ('published','withdrawn')),
  created_by TEXT,
  created_at_sec INTEGER NOT NULL DEFAULT 0,
  withdrawn_at_sec INTEGER,
  withdraw_reason TEXT
);

CREATE TABLE IF NOT EXISTS joint_stations (
  id TEXT PRIMARY KEY,
  code TEXT NOT NULL,
  name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('main','local')),
  user_id TEXT,
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','exited')),
  exit_at_sec INTEGER,
  exit_reason TEXT,
  sim_fault TEXT NOT NULL DEFAULT 'ok'
    CHECK (sim_fault IN ('ok','reject_once','reject_all')),
  current_source_key TEXT,
  fill_source_key TEXT,
  emergency_source_key TEXT,
  own_source_key TEXT,
  end_confirm_sec INTEGER,
  end_confirm_by TEXT,
  returned_at_sec INTEGER
);

CREATE TABLE IF NOT EXISTS joint_sources (
  source_key TEXT PRIMARY KEY,
  station_id TEXT NOT NULL,
  label TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('network','local','fill','emergency','own')),
  approved INTEGER NOT NULL DEFAULT 0,
  planned_sec INTEGER NOT NULL DEFAULT 0,
  freq REAL NOT NULL DEFAULT 440,
  note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS joint_plans (
  id TEXT PRIMARY KEY,
  station_id TEXT NOT NULL,
  window_id TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active'
    CHECK (status IN ('active','cancelled','done')),
  created_by TEXT,
  updated_at_sec INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS joint_plan_items (
  id TEXT PRIMARY KEY,
  plan_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  source_key TEXT NOT NULL,
  title TEXT NOT NULL,
  duration_sec INTEGER NOT NULL,
  material_ready INTEGER NOT NULL DEFAULT 0,
  material_ready_at_sec INTEGER
);

CREATE TABLE IF NOT EXISTS joint_intervals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  station_id TEXT NOT NULL,
  source_key TEXT NOT NULL,
  start_sec INTEGER NOT NULL,
  end_sec INTEGER,
  command_id TEXT,
  context TEXT NOT NULL DEFAULT 'manual',
  note TEXT NOT NULL DEFAULT ''
);

CREATE UNIQUE INDEX IF NOT EXISTS one_open_joint_interval
  ON joint_intervals(station_id) WHERE end_sec IS NULL;

CREATE TABLE IF NOT EXISTS joint_switch_records (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  command_id TEXT UNIQUE,
  station_id TEXT NOT NULL,
  from_source_key TEXT,
  to_source_key TEXT NOT NULL,
  context TEXT NOT NULL DEFAULT 'manual',
  result TEXT NOT NULL CHECK (result IN ('success','rejected','sent')),
  requested_at_sec INTEGER NOT NULL,
  actual_at_sec INTEGER,
  actor_id TEXT,
  actor_name TEXT,
  sim_outcome TEXT,
  unchanged INTEGER NOT NULL DEFAULT 0,
  detail_json TEXT
);

CREATE TABLE IF NOT EXISTS joint_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at_sec INTEGER NOT NULL,
  actor_name TEXT NOT NULL DEFAULT '系统',
  type TEXT NOT NULL,
  station_id TEXT,
  message TEXT NOT NULL,
  detail_json TEXT
);

CREATE TABLE IF NOT EXISTS joint_todos (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  station_id TEXT,
  text TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'responsibility',
  owner TEXT NOT NULL DEFAULT 'main',
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','done')),
  created_at_sec INTEGER NOT NULL,
  done_at_sec INTEGER,
  global_todo_id INTEGER
);

CREATE TABLE IF NOT EXISTS joint_anomalies (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  severity TEXT NOT NULL DEFAULT 'high',
  station_id TEXT,
  at_sec INTEGER NOT NULL,
  title TEXT NOT NULL,
  expected_json TEXT NOT NULL DEFAULT '{}',
  actual_json TEXT NOT NULL DEFAULT '{}',
  missing_sec INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','resolved')),
  created_at_sec INTEGER NOT NULL,
  resolved_at_sec INTEGER,
  note TEXT NOT NULL DEFAULT ''
);
"""


# ---------------------------------------------------------------- pure engine

def next_safe_at_or_after(t: int | None, safe_points: list[int]) -> int | None:
    if t is None:
        return None
    for s in sorted(safe_points):
        if s >= t:
            return s
    return None


def compute_strategy_outcomes(
    confirms: dict[str, int],
    safe_points: list[int] = CANONICAL_SAFE_POINTS,
    common_start: int = CANONICAL_COMMON_START,
) -> dict:
    """Compute legal return intervals for both coordination policies.

    ``confirms`` maps station id -> second at which the local director
    confirmed the local program had ended (a real fact). Everything here is
    derived from those facts; it never rewrites them.
    """
    per_station_rows = []
    targets: list[int] = []
    for sid, c in confirms.items():
        target = next_safe_at_or_after(c, safe_points)
        targets.append(target if target is not None else common_start + 9999)
        fill_sec = max(0, (target - c) if target is not None else 0)
        per_station_rows.append({
            "station_id": sid,
            "confirm_sec": c,
            "return_sec": target,
            "fill_sec": fill_sec,
            "fill_interval": [c, target] if target is not None and fill_sec > 0 else None,
            "transition_listen_sec": max(0, common_start - target) if target is not None else None,
            "legal": target is not None and target <= common_start,
        })
    latest_return = max((r["return_sec"] or 0) for r in per_station_rows) if per_station_rows else None
    for row in per_station_rows:
        row["transition_extra_sec"] = (
            max(0, latest_return - row["return_sec"]) if row["return_sec"] is not None else None
        )

    group_release = max(targets) if targets else None
    if group_release is not None and group_release > common_start:
        group_release = None  # no common safe point left before mandatory join
    collect_rows = []
    for sid, c in confirms.items():
        ret = group_release
        fill_sec = max(0, (ret - c) if ret is not None else 0)
        collect_rows.append({
            "station_id": sid,
            "confirm_sec": c,
            "return_sec": ret,
            "fill_sec": fill_sec,
            "fill_interval": [c, ret] if ret is not None and fill_sec > 0 else None,
            "transition_listen_sec": max(0, common_start - ret) if ret is not None else None,
            "legal": ret is not None and ret <= common_start,
        })
    return {
        "safe_points": list(safe_points),
        "optional_window": [CANONICAL_OPTIONAL_START, common_start],
        "common_start_sec": common_start,
        "collect": {"strategy": "collect", "release_sec": group_release, "stations": collect_rows},
        "per_station": {"strategy": "per_station", "stations": per_station_rows},
    }


def canonical_case() -> dict:
    """The exact worked example from the task statement (A@100, B@110)."""
    outcomes = compute_strategy_outcomes({"ST-A": 100, "ST-B": 110})
    outcomes["input"] = {
        "A_confirm_sec": 100,
        "B_confirm_sec": 110,
        "safe_points": [100, 110, 120],
        "optional_transition": [100, 120],
        "common_must_join_at": 120,
    }
    outcomes["highlights"] = {
        "collect_release_sec": 110,
        "collect_A_fill_sec": 10,
        "collect_B_fill_sec": 0,
        "per_A_return_sec": 100,
        "per_B_return_sec": 110,
        "per_fill_all_sec": 0,
        "per_A_extra_transition_sec": 10,
        "note": "共同放行在 110：A 用已批准填充等 10 秒、B 不填；"
                "逐台放行 A@100、B@110，均不填，但 A 比 B 多听 10 秒可选过渡。",
    }
    return outcomes


# ---------------------------------------------------------------- seeding

def _seed_users(conn) -> None:
    for uid, name, role, title, token in JOINT_USERS:
        conn.execute(
            "INSERT OR IGNORE INTO users (id,name,role,title,token) VALUES (?,?,?,?,?)",
            (uid, name, role, title, token),
        )


def _jlog(conn, at_sec: int, actor_name: str, type_: str, message: str,
          station_id: str | None = None, detail: dict | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO joint_events (at_sec,actor_name,type,station_id,message,detail_json)"
        " VALUES (?,?,?,?,?,?)",
        (at_sec, actor_name, type_, station_id, message,
         json.dumps(detail, ensure_ascii=False) if detail is not None else None),
    )
    return int(cur.lastrowid)


def add_jtodo(conn, now: int, text: str, station_id: str | None, owner: str,
              kind: str = "responsibility", actor_user_id: str | None = "jmain-1") -> int:
    cur = conn.execute(
        "INSERT INTO joint_todos (station_id,text,kind,owner,status,created_at_sec)"
        " VALUES (?,?,?,?, 'open', ?)",
        (station_id, text, kind, owner, now),
    )
    jid = int(cur.lastrowid)
    # Mirror into the existing newsroom handover list so the 交班页 also sees it.
    g = conn.execute(
        "INSERT INTO todos (text, segment_id, created_by, created_at_sec, status, auto)"
        " VALUES (?, NULL, ?, ?, 'open', 0)",
        (f"[联播协同] {text}", actor_user_id, float(now)),
    )
    gid = int(g.lastrowid)
    conn.execute("UPDATE joint_todos SET global_todo_id=? WHERE id=?", (gid, jid))
    return jid


def seed_joint(conn) -> None:
    _seed_users(conn)
    conn.execute(
        "INSERT INTO joint_session (id,title,now_sec,strategy,version) VALUES (?,?,?,?,0)",
        (SESSION_ID, "主台与地方台联播协同演练（一主两地方 · 秒级时间模拟）",
         SEED_NOW_SEC, "collect"),
    )
    for mid, seq, title, kind_label, start, end, kind, must, note in MAIN_ITEMS:
        conn.execute(
            "INSERT INTO joint_main_items (id,seq,title,kind_label,start_sec,end_sec,kind,"
            "must_join,note) VALUES (?,?,?,?,?,?,?,?,?)",
            (mid, seq, title, kind_label, start, end, kind, must, note),
        )
    for w in WINDOWS_SEED:
        conn.execute(
            "INSERT INTO joint_windows (id,title,start_sec,end_sec,safe_points_json,"
            "common_item_id,common_start_sec,replaceable_json,status,created_by,created_at_sec)"
            " VALUES (?,?,?,?,?,?,?,?, 'published',?,?)",
            (w["id"], w["title"], w["start"], w["end"], json.dumps(w["safe"]),
             w["common_item"], w["common_start"], json.dumps(w["replaceable"], ensure_ascii=False),
             w["created_by"], w["created_at"]),
        )
    for s in STATIONS_SEED:
        conn.execute(
            "INSERT INTO joint_stations (id,code,name,kind,user_id,status,sim_fault,"
            "current_source_key,fill_source_key,emergency_source_key,own_source_key)"
            " VALUES (?,?,?,?,?, 'active', 'ok', ?,?,?,?)",
            (s["id"], s["code"], s["name"], s["kind"], s["user_id"],
             s["current"], s["fill"], s["emerg"], s["own"]),
        )
    for key, sid, label, kind, approved, planned, freq, note in SOURCES_SEED:
        conn.execute(
            "INSERT INTO joint_sources (source_key,station_id,label,kind,approved,planned_sec,"
            "freq,note) VALUES (?,?,?,?,?,?,?,?)",
            (key, sid, label, kind, approved, planned, freq, note),
        )
    for p in PLANS_SEED:
        conn.execute(
            "INSERT INTO joint_plans (id,station_id,window_id,status,created_by,updated_at_sec,note)"
            " VALUES (?,?,?,?,?,?,?)",
            (p["id"], p["station"], p["window"], "active", p["by"], 50, "地方替换单（种子）"),
        )
        for it in p["items"]:
            conn.execute(
                "INSERT INTO joint_plan_items (id,plan_id,seq,source_key,title,duration_sec,"
                "material_ready,material_ready_at_sec) VALUES (?,?,?,?,?,?,?,?)",
                (it["id"], p["id"], it["seq"], it["source"], it["title"], it["dur"],
                 it["ready"], it["ready_at"]),
            )

    # Seed the real source history: main on MAIN-NET from 0; at window start 60
    # both local stations were switched to their replacement sources (success).
    conn.execute(
        "INSERT INTO joint_intervals (station_id,source_key,start_sec,end_sec,command_id,context,note)"
        " VALUES ('ST-MAIN','MAIN-NET',0,NULL,'seed-main-0','seed','主台串联主源全程在网')",
    )
    conn.execute(
        "INSERT INTO joint_switch_records (command_id,station_id,from_source_key,to_source_key,"
        "context,result,requested_at_sec,actual_at_sec,actor_id,actor_name,sim_outcome,unchanged,detail_json)"
        " VALUES ('seed-main-0','ST-MAIN',NULL,'MAIN-NET','seed','success',0,0,"
        "'jmain-1','梁铮','ok',0,'{}')",
    )
    for sid, loc, actor_id, actor_name in [
        ("ST-A", "A-LOC-NEWS", "jdir-a", "周岚"),
        ("ST-B", "B-LOC-NEWS", "jdir-b", "陈屿"),
    ]:
        cmd = f"seed-cut-{sid}-60"
        conn.execute(
            "INSERT INTO joint_intervals (station_id,source_key,start_sec,end_sec,command_id,context,note)"
            " VALUES (?,?,60,NULL,?,'window_cut','W1 窗口开始按替换单切到地方音源')",
            (sid, loc, cmd),
        )
        conn.execute(
            "INSERT INTO joint_switch_records (command_id,station_id,from_source_key,to_source_key,"
            "context,result,requested_at_sec,actual_at_sec,actor_id,actor_name,sim_outcome,unchanged,detail_json)"
            " VALUES (?,?, 'MAIN-NET',?,'window_cut','success',60,60,?,?, 'ok',0,'{}')",
            (cmd, sid, loc, actor_id, actor_name),
        )

    _jlog(conn, 0, "梁铮", "window_publish",
          "主台发布 W1 窗口：统一时间轴第 60–120 秒可插入地方内容；"
          "可替换 JM-02/JM-03；回接安全点 100/110/120；第 120 秒 JM-04 共同段必须全台接入。",
          detail={"window": "W1"})
    _jlog(conn, 50, "周岚", "material_ready", "A 路替换稿《东海要闻·滨江产业带》本地音源已就绪。", "ST-A")
    _jlog(conn, 50, "陈屿", "material_ready", "B 路替换稿《西江民生·老旧小区改造》本地音源已就绪。", "ST-B")
    _jlog(conn, 60, "协同系统", "window_cut",
          "W1 窗口开始：A、B 两路按各自替换单从总台主源切到本地替换音源，模拟切换均成功。")
    _jlog(conn, SEED_NOW_SEC, "协同系统", "clock",
          "秒级时间模拟停在第 90 秒：A/B 正在播地方替换稿，地方导播尚未确认结束。")
    add_jtodo(
        conn, SEED_NOW_SEC,
        "W1 进行中：等待 A（计划第 100 秒）/B（计划第 110 秒）确认地方结束；"
        "第 120 秒 JM-04 共同段前必须完成合法回接，不得把一台完成当作全体完成。",
        None, "main", "window_watch", actor_user_id="jmain-1",
    )


def init_joint_db(path: str | None = None) -> None:
    conn = connect(path)
    try:
        conn.executescript(JOINT_SCHEMA)
        if conn.execute("SELECT COUNT(*) AS n FROM joint_session").fetchone()["n"]:
            return
        with write_tx(conn):
            seed_joint(conn)
    finally:
        conn.close()


def reset_joint(conn) -> None:
    # Clear mirrored handover todos from earlier runs of this demo domain.
    conn.execute("DELETE FROM todos WHERE text LIKE '[联播协同]%'")
    for table in [
        "joint_anomalies", "joint_todos", "joint_events", "joint_switch_records",
        "joint_intervals", "joint_plan_items", "joint_plans", "joint_sources",
        "joint_stations", "joint_windows", "joint_main_items", "joint_session",
    ]:
        conn.execute(f"DELETE FROM {table}")
    seed_joint(conn)


# ---------------------------------------------------------------- identity

def joint_identity(user: dict) -> dict:
    if user["id"] in STATION_SCOPE_USERS:
        return {"scope": "station", "station_id": STATION_SCOPE_USERS[user["id"]],
                "role": "local_director", "label": "地方导播"}
    if user["id"] in MAIN_SCOPE_USERS:
        return {"scope": "main", "station_id": "ST-MAIN", "role": "main_coordinator",
                "label": "主台协同"}
    return {"scope": "viewer", "station_id": None, "role": "viewer", "label": "围观"}


def require_main(ident: dict) -> None:
    if ident["scope"] != "main":
        raise HTTPException(403, "该操作仅主台协同导播可执行（请用梁铮 jmain-token 登录）")


def require_station(ident: dict, station_id: str) -> None:
    if ident["scope"] == "main":
        return
    if ident["scope"] == "station" and ident["station_id"] == station_id:
        return
    raise HTTPException(403, "只能操作本台（A/B）的协同与模拟端")


def resolve_station(conn, ref: str | None):
    if not ref:
        return None
    return conn.execute(
        "SELECT * FROM joint_stations WHERE id=? OR code=?", (ref, ref)
    ).fetchone()


def session_now(conn) -> int:
    return int(conn.execute("SELECT now_sec FROM joint_session WHERE id=?", (SESSION_ID,)).fetchone()["now_sec"])


def bump_joint_version(conn) -> None:
    conn.execute("UPDATE joint_session SET version=version+1 WHERE id=?", (SESSION_ID,))


# ---------------------------------------------------------------- switch core

def current_source_key(conn, station_id: str) -> str | None:
    row = conn.execute(
        "SELECT source_key FROM joint_intervals WHERE station_id=? AND end_sec IS NULL"
        " ORDER BY id DESC LIMIT 1", (station_id,)).fetchone()
    return row["source_key"] if row else None


def switch_source(
    conn, station_id: str, target_key: str, *, at_sec: int,
    actor: dict | None = None, context: str = "manual",
    command_id: str | None = None, forced_outcome: Literal["success", "reject"] | None = None,
    detail: dict | None = None,
) -> dict:
    """Execute one source switch through the local simulation side.

    Idempotent on ``command_id``: a lost reply is recovered by replaying the
    same command, which returns the stored result instead of switching again.
    A switch to the already-active source is a no-op (never opens a second
    interval, so a station always has exactly one effective source).
    """
    if command_id:
        old = conn.execute(
            "SELECT * FROM joint_switch_records WHERE command_id=?", (command_id,)
        ).fetchone()
        if old:
            return {"record": dict(old), "deduped": True, "outcome": old["result"],
                    "actual_source_key": current_source_key(conn, station_id)}

    st_row = conn.execute("SELECT * FROM joint_stations WHERE id=?", (station_id,)).fetchone()
    if not st_row:
        raise HTTPException(404, f"台站 {station_id} 不存在")
    st = dict(st_row)
    src_row = conn.execute(
        "SELECT * FROM joint_sources WHERE source_key=? AND station_id=?",
        (target_key, station_id),
    ).fetchone()
    if src_row is None and target_key == "MAIN-NET":
        src_row = conn.execute("SELECT * FROM joint_sources WHERE source_key='MAIN-NET'").fetchone()
    if src_row is None:
        raise HTTPException(404, f"音源 {target_key} 不属于 {st['name']}，模拟端拒绝未知音源")
    src = dict(src_row)

    if src["kind"] in ("fill", "emergency") and not src["approved"]:
        raise HTTPException(
            409,
            f"音源「{src['label']}」未经主台批准，不能作为等待/应急音源；"
            "等待音源必须已批准且任一时刻只生效一个来源。",
        )

    if forced_outcome in ("success", "reject"):
        outcome = forced_outcome
        sim_mode = forced_outcome
    else:
        outcome = "reject" if st["sim_fault"] in ("reject_once", "reject_all") else "success"
        sim_mode = st["sim_fault"]

    cur_key = st["current_source_key"] or current_source_key(conn, station_id)
    cur_open = conn.execute(
        "SELECT * FROM joint_intervals WHERE station_id=? AND end_sec IS NULL"
        " ORDER BY id DESC LIMIT 1", (station_id,)).fetchone()

    cur = conn.execute(
        "INSERT INTO joint_switch_records (command_id,station_id,from_source_key,to_source_key,"
        "context,result,requested_at_sec,actual_at_sec,actor_id,actor_name,sim_outcome,unchanged,"
        "detail_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (command_id, station_id, cur_key, target_key, context,
         "success" if outcome == "success" else "rejected", at_sec,
         at_sec if outcome == "success" else None,
         actor["id"] if actor else None, actor["name"] if actor else "协同系统",
         sim_mode, 1 if (outcome == "success" and cur_key == target_key) else 0,
         json.dumps(detail or {}, ensure_ascii=False)),
    )
    rec = dict(conn.execute("SELECT * FROM joint_switch_records WHERE id=?", (cur.lastrowid,)).fetchone())

    if outcome == "reject":
        if st["sim_fault"] == "reject_once" and forced_outcome is None:
            conn.execute("UPDATE joint_stations SET sim_fault='ok' WHERE id=?", (station_id,))
        _jlog(conn, at_sec, actor["name"] if actor else "协同系统", "switch_rejected",
              f"切换到「{src['label']}」被本地模拟端拒绝（{sim_mode}）；"
              f"{st['code']} 路实际仍在「{_source_label(conn, cur_key)}」，命令不等于听众已听见。",
              station_id)
        return {"record": rec, "deduped": False, "outcome": "rejected",
                "actual_source_key": cur_key}

    if cur_key == target_key:
        _jlog(conn, at_sec, actor["name"] if actor else "协同系统", "switch_noop",
              f"{st['code']} 路当前已在「{src['label']}」，同源自切换不重复生效。", station_id)
        return {"record": rec, "deduped": False, "outcome": "success", "unchanged": True,
                "actual_source_key": target_key}

    if cur_open:
        conn.execute("UPDATE joint_intervals SET end_sec=? WHERE id=?", (at_sec, cur_open["id"]))
    conn.execute(
        "INSERT INTO joint_intervals (station_id,source_key,start_sec,end_sec,command_id,context,note)"
        " VALUES (?,?,?,NULL,?,?,?)",
        (station_id, target_key, at_sec, command_id, context,
         f"切换到 {src['label']}"),
    )
    conn.execute("UPDATE joint_stations SET current_source_key=? WHERE id=?", (target_key, station_id))

    returned = False
    if src["kind"] == "network" and st["kind"] == "local" and st["returned_at_sec"] is None:
        conn.execute("UPDATE joint_stations SET returned_at_sec=? WHERE id=?", (at_sec, station_id))
        returned = True

    _jlog(
        conn, at_sec, actor["name"] if actor else "协同系统",
        "return_connected" if returned else "switch_success",
        (f"{st['code']} 路切源成功：「{_source_label(conn, cur_key)}」→「{src['label']}」"
         f"（第 {at_sec} 秒实际生效）。"
         + ("本台切源成功，记为实际回接联播。" if returned else "")),
        station_id,
        detail={"from": cur_key, "to": target_key, "returned": returned},
    )
    return {"record": rec, "deduped": False, "outcome": "success",
            "returned": returned, "actual_source_key": target_key}


def _source_label(conn, key: str | None) -> str:
    if not key:
        return "无来源"
    row = conn.execute("SELECT label FROM joint_sources WHERE source_key=?", (key,)).fetchone()
    return row["label"] if row else key


# ---------------------------------------------------------------- guards

def open_anomaly(conn, station_id: str, kind: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM joint_anomalies WHERE station_id=? AND kind=? AND status='open'"
        " ORDER BY id DESC LIMIT 1", (station_id, kind)).fetchone()
    return dict(row) if row else None


def run_deadline_guards(conn, now: int, actor: dict | None = None) -> list[dict]:
    """At/after the common mandatory point, stations not legally back on the
    network are moved to their pre-configured local emergency channel and a
    missing-broadcast anomaly is raised. Already-returned stations are never
    touched (a successful A is not pulled back)."""
    fired = []
    window = conn.execute("SELECT * FROM joint_windows WHERE id=?", (PRIMARY_WINDOW,)).fetchone()
    if not window or window["status"] == "withdrawn":
        return fired
    common_start = int(window["common_start_sec"] or CANONICAL_COMMON_START)
    if now < common_start:
        return fired

    for st_row in conn.execute(
        "SELECT * FROM joint_stations WHERE kind='local' AND status='active' ORDER BY id"
    ):
        st = dict(st_row)
        if st["returned_at_sec"] is not None:
            continue  # 已正常回接的台不被拉回重播
        anomaly = open_anomaly(conn, st["id"], "missing_common")
        if anomaly is None:
            cur_key = st["current_source_key"]
            cur_label = _source_label(conn, cur_key)
            cur = conn.execute(
                "INSERT INTO joint_anomalies (kind,severity,station_id,at_sec,title,"
                "expected_json,actual_json,missing_sec,status,created_at_sec)"
                " VALUES ('missing_common','critical',?,?,?,?,?,0,'open',?)",
                (st["id"], common_start,
                 f"{st['code']} 台未在第 {common_start} 秒共同段前合法回接，"
                 f"按预案切本地应急台号并挂缺播异常",
                 json.dumps({"common_item": window["common_item_id"],
                              "common_start_sec": common_start}, ensure_ascii=False),
                 json.dumps({"source_at_deadline": cur_key, "source_label": cur_label},
                            ensure_ascii=False),
                 now),
            )
            aid = int(cur.lastrowid)
            add_jtodo(
                conn, common_start,
                f"{st['code']} 台（{st['name']}）错过 {common_start}s 共同必接："
                "已切本地应急台号，需核查实际缺播内容与填充/过渡区间，落实责任并交班。",
                st["id"], "local_director", "missing_common",
                actor_user_id=st["user_id"] or "jmain-1",
            )
            _jlog(conn, common_start, "协同系统", "missing_common",
                  f"{st['code']} 台直到第 {now} 秒仍未完成合法回接，两路协调均不能谎称准点；"
                  f"按预先配置在第 {common_start} 秒切入「{_source_label(conn, st['emergency_source_key'])}」"
                  "并挂缺播异常。", st["id"])
            anomaly = dict(conn.execute("SELECT * FROM joint_anomalies WHERE id=?", (aid,)).fetchone())

        # Pre-configured emergency cut; deterministic command id makes the
        # guard idempotent across repeated clock ticks.
        res = switch_source(
            conn, st["id"], st["emergency_source_key"], at_sec=common_start,
            actor=actor, context="emergency_guard",
            command_id=f"emerg-{st['id']}-{common_start}",
            detail={"guard": "deadline", "now_sec": now},
        )
        fired.append({"station_id": st["id"], "anomaly_id": anomaly["id"],
                      "switch": res["outcome"], "deduped": res.get("deduped", False)})
    return fired


# ---------------------------------------------------------------- state view

def _participants(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM joint_stations WHERE kind='local' AND status='active' ORDER BY code")]


def refresh_watch_todos(conn, now: int) -> None:
    """Close the standing window-watch todo once every active participant is
    actually back on the network (one station done is not all done)."""
    participants = _participants(conn)
    if not participants or not all(s["returned_at_sec"] is not None for s in participants):
        return
    for t in conn.execute(
        "SELECT * FROM joint_todos WHERE status='open' AND kind='window_watch'"
    ).fetchall():
        conn.execute("UPDATE joint_todos SET status='done', done_at_sec=? WHERE id=?",
                     (now, t["id"]))
        if t["global_todo_id"]:
            conn.execute("UPDATE todos SET status='done' WHERE id=? AND status='open'",
                         (t["global_todo_id"],))


def _interval_usage(conn, station_id: str, now: int) -> dict[str, int]:
    usage: dict[str, int] = {}
    rows = conn.execute(
        "SELECT i.source_key, i.start_sec, i.end_sec, s.kind AS kind"
        " FROM joint_intervals i LEFT JOIN joint_sources s ON s.source_key=i.source_key"
        " WHERE i.station_id=? ORDER BY i.id", (station_id,)).fetchall()
    for r in rows:
        end = r["end_sec"] if r["end_sec"] is not None else now
        dur = max(0, int(end) - int(r["start_sec"]))
        usage[r["kind"] or "unknown"] = usage.get(r["kind"] or "unknown", 0) + dur
    return usage


def _station_view(conn, st_row, now: int) -> dict:
    st = dict(st_row)
    sid = st["id"]
    sources = [dict(r) for r in conn.execute(
        "SELECT * FROM joint_sources WHERE station_id=? ORDER BY source_key", (sid,))]
    source_map = {s["source_key"]: s for s in sources}
    # MAIN-NET is a shared network source owned by ST-MAIN but targeted by locals.
    all_source_map = {r["source_key"]: dict(r) for r in conn.execute(
        "SELECT * FROM joint_sources")}
    source_map.update({k: v for k, v in all_source_map.items() if k not in source_map})

    intervals = []
    for r in conn.execute(
        "SELECT * FROM joint_intervals WHERE station_id=? ORDER BY id", (sid,)):
        iv = dict(r)
        end = iv["end_sec"] if iv["end_sec"] is not None else now
        iv["duration_sec"] = max(0, int(end) - int(iv["start_sec"]))
        iv["open"] = iv["end_sec"] is None
        src = all_source_map.get(iv["source_key"])
        iv["source_label"] = src["label"] if src else iv["source_key"]
        iv["source_kind"] = src["kind"] if src else "unknown"
        intervals.append(iv)

    records = [dict(r) for r in conn.execute(
        "SELECT * FROM joint_switch_records WHERE station_id=? ORDER BY id DESC LIMIT 24", (sid,))]
    records.reverse()

    plan_row = conn.execute(
        "SELECT * FROM joint_plans WHERE station_id=? ORDER BY id DESC LIMIT 1", (sid,)).fetchone()
    plan = None
    if plan_row:
        plan = dict(plan_row)
        items = [dict(r) for r in conn.execute(
            "SELECT * FROM joint_plan_items WHERE plan_id=? ORDER BY seq, id", (plan["id"],))]
        plan["items"] = items
        total = sum(int(i["duration_sec"]) for i in items)
        plan["total_duration_sec"] = total
        win = conn.execute("SELECT * FROM joint_windows WHERE id=?", (plan["window_id"],)).fetchone()
        if win:
            w = dict(win)
            safe = json.loads(w["safe_points_json"])
            projected_end = int(w["start_sec"]) + total
            nxt = next_safe_at_or_after(projected_end, safe)
            plan["window_start_sec"] = w["start_sec"]
            plan["window_end_sec"] = w["end_sec"]
            plan["projected_end_sec"] = projected_end
            plan["next_safe_sec"] = nxt
            plan["margin_to_next_safe_sec"] = (nxt - projected_end) if nxt is not None else None
            plan["margin_to_common_sec"] = (
                int(w["common_start_sec"]) - projected_end if w["common_start_sec"] else None)
            plan["plan_legal"] = projected_end <= int(w["end_sec"])
            plan["safe_points"] = safe

    usage = _interval_usage(conn, sid, now)
    cur_key = st["current_source_key"] or current_source_key(conn, sid)
    cur_src = source_map.get(cur_key) or (
        dict(conn.execute("SELECT * FROM joint_sources WHERE source_key='MAIN-NET'").fetchone())
        if cur_key == "MAIN-NET" else None)

    safe_points = CANONICAL_SAFE_POINTS
    w1 = conn.execute("SELECT safe_points_json FROM joint_windows WHERE id=?", (PRIMARY_WINDOW,)).fetchone()
    if w1:
        safe_points = json.loads(w1["safe_points_json"])
    target_safe = next_safe_at_or_after(st["end_confirm_sec"], safe_points)

    anomalies = [dict(r) for r in conn.execute(
        "SELECT * FROM joint_anomalies WHERE station_id=? ORDER BY id DESC", (sid,))]
    for a in anomalies:
        a["expected"] = json.loads(a.pop("expected_json") or "{}")
        a["actual"] = json.loads(a.pop("actual_json") or "{}")
        if a["kind"] == "missing_common" and a["status"] == "open":
            overlap = max(0, now - int(a["at_sec"]))
            a["missing_sec"] = overlap

    if st["status"] == "exited":
        phase = "exited"
    elif open_anomaly(conn, sid, "missing_common"):
        phase = "emergency"
    elif st["returned_at_sec"] is not None:
        phase = "returned"
    elif cur_src and cur_src["kind"] == "emergency":
        phase = "emergency"
    elif st["end_confirm_sec"] is not None and cur_src and cur_src["kind"] == "fill":
        phase = "waiting_fill"
    elif st["end_confirm_sec"] is not None:
        phase = "ended_pending"
    elif cur_src and cur_src["kind"] == "local":
        phase = "local_onair"
    else:
        phase = "on_main"

    return {
        **st,
        "sources": sources,
        "current_source": cur_src,
        "current_interval": next((iv for iv in intervals if iv["open"]), None),
        "intervals": intervals,
        "records": records,
        "plan": plan,
        "usage_sec": usage,
        "actual_fill_sec": usage.get("fill", 0),
        "actual_local_sec": usage.get("local", 0),
        "actual_emergency_sec": usage.get("emergency", 0),
        "actual_network_sec": usage.get("network", 0),
        "target_safe_sec": target_safe,
        "phase": phase,
        "anomalies": anomalies,
        "participating": st["kind"] == "local" and st["status"] == "active",
    }


def _window_view(conn, w_row, now: int) -> dict:
    w = dict(w_row)
    safe = json.loads(w["safe_points_json"])
    replaceable = json.loads(w["replaceable_json"] or "[]")
    items = []
    for r in conn.execute("SELECT * FROM joint_main_items ORDER BY seq"):
        mi = dict(r)
        os_, oe = max(mi["start_sec"], w["start_sec"]), min(mi["end_sec"], w["end_sec"])
        crossed = os_ < oe
        mi["crossed"] = crossed
        mi["overlap_start_sec"] = os_ if crossed else None
        mi["overlap_end_sec"] = oe if crossed else None
        mi["overlap_sec"] = max(0, oe - os_) if crossed else 0
        mi["replaceable_in_window"] = mi["id"] in replaceable
        items.append(mi)
    if w["status"] == "withdrawn":
        phase = "withdrawn"
    elif now < w["start_sec"]:
        phase = "scheduled"
    elif now <= w["end_sec"]:
        phase = "active"
    else:
        phase = "finished"
    w["safe_points"] = safe
    w["replaceable"] = replaceable
    w["crossed_items"] = [i for i in items if i["crossed"]]
    w["all_main_items"] = items
    w["phase"] = phase
    return w


def build_joint_state(conn, user: dict | None = None) -> dict:
    sess = dict(conn.execute("SELECT * FROM joint_session WHERE id=?", (SESSION_ID,)).fetchone())
    now = int(sess["now_sec"])
    ident = joint_identity(user) if user else {"scope": "viewer", "station_id": None, "role": "viewer", "label": "围观"}

    windows = [_window_view(conn, r, now) for r in conn.execute(
        "SELECT * FROM joint_windows ORDER BY start_sec")]
    stations = [_station_view(conn, r, now) for r in conn.execute(
        "SELECT * FROM joint_stations ORDER BY kind DESC, code")]
    main_items = [dict(r) for r in conn.execute("SELECT * FROM joint_main_items ORDER BY seq")]

    events = []
    for r in conn.execute("SELECT * FROM joint_events ORDER BY id DESC LIMIT 120"):
        e = dict(r)
        try:
            e["detail"] = json.loads(e.pop("detail_json") or "null")
        except ValueError:
            e["detail"] = None
        events.append(e)
    events.reverse()

    todos = []
    for r in conn.execute(
        "SELECT t.*, s.name AS station_name FROM joint_todos t"
        " LEFT JOIN joint_stations s ON s.id=t.station_id ORDER BY t.status, t.id DESC"):
        todos.append(dict(r))

    anomalies = []
    for r in conn.execute("SELECT * FROM joint_anomalies ORDER BY id DESC"):
        a = dict(r)
        a["expected"] = json.loads(a.pop("expected_json") or "{}")
        a["actual"] = json.loads(a.pop("actual_json") or "{}")
        srow = conn.execute("SELECT name,code FROM joint_stations WHERE id=?", (a["station_id"],)).fetchone()
        a["station_name"] = srow["name"] if srow else None
        a["station_code"] = srow["code"] if srow else None
        if a["kind"] == "missing_common" and a["status"] == "open":
            a["missing_sec"] = max(0, now - int(a["at_sec"]))
        anomalies.append(a)

    records = [dict(r) for r in conn.execute(
        "SELECT * FROM joint_switch_records ORDER BY id DESC LIMIT 60")]
    records.reverse()

    local_stations = [s for s in stations if s["kind"] == "local"]
    participants = [s for s in local_stations if s["participating"]]
    confirmed = {s["id"]: s["end_confirm_sec"] for s in participants if s["end_confirm_sec"] is not None}
    live_comparison = compute_strategy_outcomes(confirmed) if len(confirmed) >= 1 else None

    common_items = [m for m in main_items if m["kind"] == "common"]
    next_common = None
    for m in common_items:
        if m["end_sec"] >= now:
            next_common = {**m, "phase": "ongoing" if m["start_sec"] <= now else "upcoming"}
            break
    open_anom = [a for a in anomalies if a["status"] == "open"]
    open_todos = [t for t in todos if t["status"] == "open"]
    prep_checks = []
    if next_common:
        net_ready = [s for s in participants if s["returned_at_sec"] is not None or
                     (s["current_source"] and s["current_source"]["kind"] == "network")]
        prep_checks.append({
            "code": "common_segment", "label": f"共同段 {next_common['id']}「{next_common['title']}」"
                                                f"第 {next_common['start_sec']}–{next_common['end_sec']} 秒",
            "ok": True, "detail": "主台共同段编排固定，不随地方加长改变",
        })
        prep_checks.append({
            "code": "network_join",
            "label": f"参加台实际在网（切源成功回接）{len(net_ready)}/{len(participants)}",
            "ok": len(net_ready) == len(participants) and len(participants) > 0,
            "detail": "；".join(f"{s['code']}={'已回接@'+str(s['returned_at_sec']) if s['returned_at_sec'] else '未回接'}"
                                for s in participants),
        })
        prep_checks.append({
            "code": "anomalies", "label": f"未闭环异常 {len(open_anom)} 项",
            "ok": len(open_anom) == 0,
            "detail": "；".join(f"{a['station_code'] or '主台'}:{a['kind']}" for a in open_anom) or "无",
        })
        w2 = next((w for w in windows if w["id"] == "W2"), None)
        prep_checks.append({
            "code": "next_window",
            "label": f"下一窗口 W2（第 {w2['start_sec']}–{w2['end_sec']} 秒）状态："
                     f"{ {'scheduled':'待开始','active':'进行中','withdrawn':'已撤回','finished':'已结束'}.get(w2['phase'], w2['phase']) if w2 else '无'}",
            "ok": w2 is not None and w2["status"] == "published",
            "detail": "撤回后地方替换单同步作废" if w2 and w2["status"] == "withdrawn" else "可继续编排",
        })
        prep_checks.append({
            "code": "todos", "label": f"责任待办未完成 {len(open_todos)} 项",
            "ok": len(open_todos) == 0,
            "detail": "；".join(t["text"][:40] for t in open_todos[:4]) or "全部完成",
        })

    return {
        "session": sess,
        "identity": ident,
        "clock": {"now_sec": now, "strategy": sess["strategy"], "version": sess["version"]},
        "windows": windows,
        "main_items": main_items,
        "stations": stations,
        "sources": [dict(r) for r in conn.execute("SELECT * FROM joint_sources ORDER BY source_key")],
        "records": records,
        "events": events,
        "todos": todos,
        "anomalies": anomalies,
        "canonical_case": canonical_case(),
        "live_comparison": live_comparison,
        "next_common": next_common,
        "prep_checks": prep_checks,
        "summary": {
            "local_count": len(local_stations),
            "participant_count": len(participants),
            "confirmed_count": len(confirmed),
            "returned_count": sum(1 for s in participants if s["returned_at_sec"] is not None),
            "all_returned": bool(participants) and all(s["returned_at_sec"] is not None for s in participants),
            "open_anomaly_count": len(open_anom),
            "open_todo_count": len(open_todos),
            "now_sec": now,
            "common_start_sec": CANONICAL_COMMON_START,
        },
    }


# ---------------------------------------------------------------- request models

class ClockAdvanceIn(BaseModel):
    seconds: int = Field(ge=1, le=600)
    note: str | None = None


class ClockSetIn(BaseModel):
    sec: int = Field(ge=0, le=7200)


class WindowIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    start_sec: int = Field(ge=0, le=7200)
    end_sec: int = Field(ge=1, le=7200)
    safe_points: list[int] = Field(min_length=1)
    common_start_sec: int | None = None
    common_item_id: str | None = None
    replaceable: list[str] = Field(default_factory=list)
    note: str | None = None


class WindowWithdrawIn(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class StrategyIn(BaseModel):
    strategy: Literal["collect", "per_station"]


class PlanItemIn(BaseModel):
    source_key: str = Field(min_length=1, max_length=60)
    title: str = Field(min_length=1, max_length=120)
    duration_sec: int = Field(ge=1, le=600)
    material_ready: bool = False


class PlanIn(BaseModel):
    window_id: str = "W1"
    items: list[PlanItemIn] = Field(min_length=1)
    note: str | None = None


class MaterialIn(BaseModel):
    ready: bool


class ExtendIn(BaseModel):
    delta_sec: int = Field(ge=1, le=300)
    note: str | None = None


class EndConfirmIn(BaseModel):
    note: str | None = None


class ExitIn(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


class SimSwitchIn(BaseModel):
    station_id: str | None = None
    station_code: str | None = None
    source_key: str = Field(min_length=1, max_length=60)
    command_id: str | None = Field(default=None, max_length=120)
    outcome: Literal["success", "reject"] | None = None
    context: str | None = None


class FaultIn(BaseModel):
    station_id: str
    mode: Literal["ok", "reject_once", "reject_all"]


class ReleaseStationIn(BaseModel):
    station_id: str


class WaitFillIn(BaseModel):
    station_id: str
    source_key: str | None = None
    command_id: str | None = None


class CollectReleaseIn(BaseModel):
    command_id: str | None = None


class JointTodoIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    station_id: str | None = None
    owner: Literal["main", "local_director"] = "main"


class AnomalyResolveIn(BaseModel):
    note: str | None = None


# ---------------------------------------------------------------- routes

def register_joint(app: FastAPI) -> None:
    @app.get("/api/joint/state")
    def joint_state(user=Depends(current_user)):
        c = connect()
        try:
            return build_joint_state(c, user)
        finally:
            c.close()

    @app.post("/api/joint/reset")
    def joint_reset(user=Depends(current_user)):
        ident = joint_identity(user)
        require_main(ident)
        c = connect()
        try:
            with write_tx(c):
                reset_joint(c)
            return {"ok": True, "state": build_joint_state(c, user)}
        finally:
            c.close()

    @app.post("/api/joint/clock/advance")
    def joint_clock_advance(body: ClockAdvanceIn, user=Depends(current_user)):
        ident = joint_identity(user)
        if ident["scope"] == "viewer":
            raise HTTPException(403, "围观身份不能操作秒级模拟时钟")
        c = connect()
        try:
            with write_tx(c):
                now = session_now(c) + body.seconds
                if now > 7200:
                    raise HTTPException(409, "模拟时钟最多推进到第 7200 秒")
                c.execute("UPDATE joint_session SET now_sec=? WHERE id=?", (now, SESSION_ID))
                guards = run_deadline_guards(c, now, user)
                bump_joint_version(c)
            return {"ok": True, "now_sec": now, "guards": guards}
        finally:
            c.close()

    @app.post("/api/joint/clock/set")
    def joint_clock_set(body: ClockSetIn, user=Depends(current_user)):
        ident = joint_identity(user)
        require_main(ident)
        c = connect()
        try:
            with write_tx(c):
                c.execute("UPDATE joint_session SET now_sec=? WHERE id=?", (body.sec, SESSION_ID))
                guards = run_deadline_guards(c, body.sec, user)
                bump_joint_version(c)
            return {"ok": True, "now_sec": body.sec, "guards": guards}
        finally:
            c.close()

    @app.post("/api/joint/strategy")
    def joint_strategy(body: StrategyIn, user=Depends(current_user)):
        ident = joint_identity(user)
        require_main(ident)
        c = connect()
        try:
            with write_tx(c):
                c.execute("UPDATE joint_session SET strategy=? WHERE id=?", (body.strategy, SESSION_ID))
                _jlog(c, session_now(c), user["name"], "strategy_set",
                      f"主台将回接协调策略切换为："
                      f"{'收齐所有参加台就绪后选共同安全点一起回接（共同放行）' if body.strategy == 'collect' else '各台完成后分别接首个安全点（逐台放行）'}。"
                      "地方导播无需切换策略，仍按替换单编排并人工确认结束。")
                bump_joint_version(c)
            return {"ok": True, "strategy": body.strategy}
        finally:
            c.close()

    @app.post("/api/joint/windows")
    def publish_window(body: WindowIn, user=Depends(current_user)):
        ident = joint_identity(user)
        require_main(ident)
        c = connect()
        try:
            with write_tx(c):
                now = session_now(c)
                if body.end_sec <= body.start_sec:
                    raise HTTPException(422, "窗口结束必须晚于开始")
                safe = sorted(set(body.safe_points))
                if any(not (body.start_sec <= s <= body.end_sec + (body.common_start_sec or body.end_sec))
                       for s in safe):
                    raise HTTPException(422, "安全点必须落在窗口起止（含共同必接点）范围内")
                n = c.execute("SELECT COUNT(*) AS n FROM joint_windows").fetchone()["n"]
                wid = f"W{n + 1}"
                while c.execute("SELECT 1 FROM joint_windows WHERE id=?", (wid,)).fetchone():
                    wid = f"W{wid[1:] + 'x'}"
                c.execute(
                    "INSERT INTO joint_windows (id,title,start_sec,end_sec,safe_points_json,"
                    "common_item_id,common_start_sec,replaceable_json,status,created_by,created_at_sec)"
                    " VALUES (?,?,?,?,?,?,?,?,'published',?,?)",
                    (wid, body.title, body.start_sec, body.end_sec, json.dumps(safe),
                     body.common_item_id, body.common_start_sec,
                     json.dumps(body.replaceable, ensure_ascii=False), user["id"], now),
                )
                _jlog(c, now, user["name"], "window_publish",
                      f"主台发布窗口 {wid}「{body.title}」：第 {body.start_sec}–{body.end_sec} 秒，"
                      f"安全点 {safe}，可替换范围 {body.replaceable or '未指定'}。",
                      detail={"window": wid})
                add_jtodo(c, now, f"新窗口 {wid} 已发布，通知 A/B 地方台在获准范围内编排替换单",
                          None, "local_director", "window_publish", actor_user_id=user["id"])
                bump_joint_version(c)
                return {"ok": True, "window_id": wid}
        finally:
            c.close()

    @app.post("/api/joint/windows/{wid}/withdraw")
    def withdraw_window(wid: str, body: WindowWithdrawIn, user=Depends(current_user)):
        ident = joint_identity(user)
        require_main(ident)
        c = connect()
        try:
            with write_tx(c):
                now = session_now(c)
                w = c.execute("SELECT * FROM joint_windows WHERE id=?", (wid,)).fetchone()
                if not w:
                    raise HTTPException(404, "窗口不存在")
                w = dict(w)
                if w["status"] == "withdrawn":
                    raise HTTPException(409, f"窗口 {wid} 已撤回，不能重复撤回")
                if now >= int(w["start_sec"]):
                    raise HTTPException(
                        409,
                        f"窗口 {wid} 已于第 {w['start_sec']} 秒开始（当前第 {now} 秒），"
                        "不能撤回；已发生的替换、切换与实际记录全部保留。",
                    )
                c.execute(
                    "UPDATE joint_windows SET status='withdrawn', withdrawn_at_sec=?,"
                    " withdraw_reason=? WHERE id=?",
                    (now, body.reason or "主台撤回尚未开始的窗口", wid),
                )
                c.execute("UPDATE joint_plans SET status='cancelled' WHERE window_id=? AND status='active'",
                          (wid,))
                _jlog(c, now, user["name"], "window_withdraw",
                      f"主台撤回尚未开始的窗口 {wid}「{w['title']}」（原定第 {w['start_sec']} 秒开始）："
                      "该窗口地方替换单一并作废，窗口前/后必播段与主台实际播放不受影响。"
                      + (f" 原因：{body.reason}" if body.reason else ""),
                      detail={"window": wid})
                add_jtodo(c, now, f"窗口 {wid} 已撤回：通知相关地方台作废该窗口替换单，"
                                 "不得再执行该窗口内替换，并准备下一共同段。",
                          None, "local_director", "window_withdraw", actor_user_id=user["id"])
                bump_joint_version(c)
                return {"ok": True, "window_id": wid, "status": "withdrawn"}
        finally:
            c.close()

    @app.post("/api/joint/stations/{sid}/plan")
    def save_plan(sid: str, body: PlanIn, user=Depends(current_user)):
        ident = joint_identity(user)
        c = connect()
        try:
            with write_tx(c):
                st = resolve_station(c, sid)
                if not st or st["kind"] != "local":
                    raise HTTPException(404, "地方台不存在")
                sid = st["id"]
                require_station(ident, sid)
                now = session_now(c)
                if st["status"] == "exited":
                    raise HTTPException(409, f"{st['code']} 台已退出联播，不能再编排替换单")
                win = c.execute("SELECT * FROM joint_windows WHERE id=?", (body.window_id,)).fetchone()
                if not win:
                    raise HTTPException(404, "窗口不存在")
                win = dict(win)
                if win["status"] == "withdrawn":
                    raise HTTPException(409, f"窗口 {body.window_id} 已撤回，替换单不能保存")

                # Validate every item belongs to this station's local sources.
                given_keys = []
                for it in body.items:
                    src = c.execute(
                        "SELECT * FROM joint_sources WHERE source_key=? AND station_id=?",
                        (it.source_key, sid)).fetchone()
                    if not src:
                        raise HTTPException(404, f"音源 {it.source_key} 不属于该台")
                    if src["kind"] != "local":
                        raise HTTPException(409, f"替换单只能使用本台地方稿件音源，"
                                                 f"「{it.source_key}」是 {src['kind']} 类音源")
                    given_keys.append(it.source_key)
                total = sum(it.duration_sec for it in body.items)
                projected_end = int(win["start_sec"]) + total
                if projected_end > int(win["end_sec"]):
                    raise HTTPException(
                        409,
                        f"替换单合计 {total}s 从窗口起点第 {win['start_sec']}s 顺排将到第 "
                        f"{projected_end}s，超出窗口结束第 {win['end_sec']}s；地方只能在获准窗口内替换，"
                        "不得越过窗口动前后必播/共同段。请改短稿件。",
                    )

                plan = c.execute("SELECT * FROM joint_plans WHERE station_id=? AND window_id=?",
                                 (sid, body.window_id)).fetchone()
                if plan:
                    pid = plan["id"]
                    old_ready = {r["source_key"]: dict(r) for r in c.execute(
                        "SELECT * FROM joint_plan_items WHERE plan_id=?", (pid,))}
                    c.execute("DELETE FROM joint_plan_items WHERE plan_id=?", (pid,))
                    c.execute("UPDATE joint_plans SET status='active', updated_at_sec=?, note=?"
                              " WHERE id=?", (now, body.note or "", pid))
                else:
                    pid = f"PLAN-{sid}-{body.window_id}"
                    c.execute(
                        "INSERT INTO joint_plans (id,station_id,window_id,status,created_by,"
                        "updated_at_sec,note) VALUES (?,?,?, 'active', ?,?,?)",
                        (pid, sid, body.window_id, user["id"], now, body.note or ""))
                    old_ready = {}
                for seq, it in enumerate(body.items, start=1):
                    prev = old_ready.get(it.source_key)
                    ready = 1 if (it.material_ready or (prev and prev["material_ready"])) else 0
                    ready_at = now if it.material_ready else (prev["material_ready_at_sec"] if prev else None)
                    c.execute(
                        "INSERT INTO joint_plan_items (id,plan_id,seq,source_key,title,duration_sec,"
                        "material_ready,material_ready_at_sec) VALUES (?,?,?,?,?,?,?,?)",
                        (f"ITEM-{pid}-{seq}", pid, seq, it.source_key, it.title,
                         it.duration_sec, ready, ready_at),
                    )
                safe = json.loads(win["safe_points_json"])
                nxt = next_safe_at_or_after(projected_end, safe)
                _jlog(c, now, user["name"], "plan_saved",
                      f"{st['code']} 台保存 {body.window_id} 地方替换单：{len(body.items)} 条稿件、"
                      f"合计 {total}s，顺排预计结束第 {projected_end}s；"
                      f"下一安全点 {nxt}（回接余量 {nxt - projected_end if nxt is not None else '—'}s），"
                      "主台实际播放不因此改变。", sid,
                      detail={"total": total, "projected_end": projected_end, "next_safe": nxt})
                bump_joint_version(c)
                return {"ok": True, "plan_id": pid, "total_sec": total,
                        "projected_end_sec": projected_end, "next_safe_sec": nxt}
        finally:
            c.close()

    @app.post("/api/joint/plan-items/{iid}/material")
    def set_item_material(iid: str, body: MaterialIn, user=Depends(current_user)):
        ident = joint_identity(user)
        c = connect()
        try:
            with write_tx(c):
                it = c.execute("SELECT * FROM joint_plan_items WHERE id=?", (iid,)).fetchone()
                if not it:
                    raise HTTPException(404, "替换单稿件不存在")
                plan = c.execute("SELECT * FROM joint_plans WHERE id=?", (it["plan_id"],)).fetchone()
                st = c.execute("SELECT * FROM joint_stations WHERE id=?", (plan["station_id"],)).fetchone()
                require_station(ident, st["id"])
                now = session_now(c)
                c.execute("UPDATE joint_plan_items SET material_ready=?, material_ready_at_sec=? WHERE id=?",
                          (1 if body.ready else 0, now if body.ready else None, iid))
                _jlog(c, now, user["name"], "material_ready" if body.ready else "material_unready",
                      f"{st['code']} 路替换稿「{it['title']}」本地素材"
                      f"{'就绪' if body.ready else '撤销就绪'}（素材就绪事实，不等于已结束或已回接）。",
                      st["id"])
                bump_joint_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/joint/plan-items/{iid}/extend")
    def extend_item(iid: str, body: ExtendIn, user=Depends(current_user)):
        """Lengthen one local script: recompute return margin only.

        Main-station actual playback is never touched; if the new total would
        spill past the window end the change is rejected.
        """
        ident = joint_identity(user)
        c = connect()
        try:
            with write_tx(c):
                now = session_now(c)
                it = c.execute("SELECT * FROM joint_plan_items WHERE id=?", (iid,)).fetchone()
                if not it:
                    raise HTTPException(404, "替换单稿件不存在")
                plan = c.execute("SELECT * FROM joint_plans WHERE id=?", (it["plan_id"],)).fetchone()
                st = c.execute("SELECT * FROM joint_stations WHERE id=?", (plan["station_id"],)).fetchone()
                require_station(ident, st["id"])
                win = c.execute("SELECT * FROM joint_windows WHERE id=?", (plan["window_id"],)).fetchone()
                items = c.execute("SELECT duration_sec FROM joint_plan_items WHERE plan_id=?",
                                  (plan["id"],)).fetchall()
                total = sum(int(r["duration_sec"]) for r in items) + body.delta_sec
                projected_end = int(win["start_sec"]) + total
                if projected_end > int(win["end_sec"]):
                    raise HTTPException(
                        409,
                        f"「{it['title']}」加长 {body.delta_sec}s 后替换单合计 {total}s、"
                        f"预计结束第 {projected_end}s，超出窗口结束 {win['end_sec']}s，"
                        "会侵占必须全台接入的共同段；请减少加长量或改编排。",
                    )
                new_dur = int(it["duration_sec"]) + body.delta_sec
                c.execute("UPDATE joint_plan_items SET duration_sec=? WHERE id=?", (new_dur, iid))
                safe = json.loads(win["safe_points_json"])
                nxt = next_safe_at_or_after(projected_end, safe)
                _jlog(c, now, user["name"], "plan_extend",
                      f"{st['code']} 路地方稿「{it['title']}」临时加长 {body.delta_sec}s"
                      f"（{it['duration_sec']}→{new_dur}s）；替换单预计结束重算为第 {projected_end}s，"
                      f"回接余量重算：下一安全点 {nxt}、余量 "
                      f"{nxt - projected_end if nxt is not None else '—'}s，"
                      "主台实际播放与共同段时刻不变。" + (f" 备注：{body.note}" if body.note else ""),
                      st["id"], detail={"item": iid, "delta": body.delta_sec,
                                        "projected_end": projected_end, "next_safe": nxt})
                bump_joint_version(c)
                return {"ok": True, "duration_sec": new_dur, "total_sec": total,
                        "projected_end_sec": projected_end, "next_safe_sec": nxt,
                        "margin_sec": (nxt - projected_end) if nxt is not None else None}
        finally:
            c.close()

    @app.post("/api/joint/stations/{sid}/end-confirm")
    def end_confirm(sid: str, body: EndConfirmIn, user=Depends(current_user)):
        ident = joint_identity(user)
        c = connect()
        try:
            with write_tx(c):
                st = resolve_station(c, sid)
                if not st or st["kind"] != "local":
                    raise HTTPException(404, "地方台不存在")
                sid = st["id"]
                require_station(ident, sid)
                st = dict(st)
                if st["status"] == "exited":
                    raise HTTPException(409, f"{st['code']} 台已退出联播")
                if st["end_confirm_sec"] is not None:
                    raise HTTPException(409, "地方结束已人工确认，该事实不可覆盖；如需更正请交班记录")
                now = session_now(c)
                safe = json.loads(c.execute(
                    "SELECT safe_points_json FROM joint_windows WHERE id=?", (PRIMARY_WINDOW,)
                ).fetchone()["safe_points_json"])
                target = next_safe_at_or_after(now, safe)
                c.execute("UPDATE joint_stations SET end_confirm_sec=?, end_confirm_by=? WHERE id=?",
                          (now, user["name"], sid))
                missed = now not in safe
                hint = (f"当前第 {now}s 不是安全点，刚错过安全点，只能等下一个安全点 {target}s；"
                        "等待期间必须切入已批准填充音源，且不能与主台叠播。"
                        if missed and target is not None else
                        f"当前第 {now}s 正是安全点，可按策略放行回接。")
                _jlog(c, now, user["name"], "local_end_confirmed",
                      f"{st['code']} 台地方导播 {user['name']} 人工确认地方节目已结束（第 {now}s）。"
                      f"这是结束事实，不等于已回接；{hint}"
                      + (f" 备注：{body.note}" if body.note else ""), sid,
                      detail={"confirm_sec": now, "next_safe": target, "missed_safe": missed})
                bump_joint_version(c)
                return {"ok": True, "confirm_sec": now, "next_safe_sec": target,
                        "missed_safe": missed, "hint": hint}
        finally:
            c.close()

    @app.post("/api/joint/stations/{sid}/exit")
    def exit_station(sid: str, body: ExitIn, user=Depends(current_user)):
        ident = joint_identity(user)
        c = connect()
        try:
            with write_tx(c):
                st = resolve_station(c, sid)
                if not st or st["kind"] != "local":
                    raise HTTPException(404, "地方台不存在")
                sid = st["id"]
                if ident["scope"] != "main" and not (
                    ident["scope"] == "station" and ident["station_id"] == sid):
                    raise HTTPException(403, "无权登记该台退出联播")
                st = dict(st)
                if st["status"] == "exited":
                    raise HTTPException(409, f"{st['code']} 台已退出联播")
                now = session_now(c)
                c.execute("UPDATE joint_stations SET status='exited', exit_at_sec=?, exit_reason=?"
                          " WHERE id=?", (now, body.reason, sid))
                c.execute("UPDATE joint_plans SET status='cancelled' WHERE station_id=? AND status='active'",
                          (sid,))
                # The exiting station keeps its own local channel (legitimate
                # opt-out), via the same single-source switch core.
                switch_source(c, sid, st["own_source_key"], at_sec=now, actor=user,
                              context="station_exit", command_id=f"exit-{sid}-{now}",
                              detail={"reason": body.reason})
                _jlog(c, now, user["name"], "station_exit",
                      f"{st['code']} 台（{st['name']}）退出联播：{body.reason}。"
                      "其替换单作废，不再参加 120 共同段协调与回接统计；主台需按剩余参加台组织放行，"
                      "退出后的本台节目源与切换记录保留。", sid)
                add_jtodo(c, now, f"{st['code']} 台已退出联播：主台更新共同放行范围，"
                                 "核对剩余各台回接与下一共同段准备",
                          None, "main", "station_exit", actor_user_id=user["id"])
                bump_joint_version(c)
                return {"ok": True, "station_id": sid, "status": "exited"}
        finally:
            c.close()

    @app.post("/api/joint/sim/switch")
    def sim_switch(body: SimSwitchIn, user=Depends(current_user)):
        ident = joint_identity(user)
        c = connect()
        try:
            with write_tx(c):
                st = resolve_station(c, body.station_id or body.station_code)
                if not st:
                    raise HTTPException(404, "台站不存在（可用 ST-A / A / ST-B / B / ST-MAIN）")
                sid = st["id"]
                require_station(ident, sid)
                now = session_now(c)
                res = switch_source(
                    c, sid, body.source_key, at_sec=now, actor=user,
                    context=body.context or "local_sim", command_id=body.command_id,
                    forced_outcome=body.outcome,
                )
                bump_joint_version(c)
                return {"ok": True, "station_id": sid, "station_code": st["code"],
                        "now_sec": now, **res}
        finally:
            c.close()

    @app.get("/api/joint/sim/stations/{code}/status")
    def sim_status(code: str, user=Depends(current_user)):
        c = connect()
        try:
            st = resolve_station(c, code)
            if not st:
                raise HTTPException(404, "台站不存在")
            view = _station_view(c, st, session_now(c))
            last = c.execute(
                "SELECT * FROM joint_switch_records WHERE station_id=? ORDER BY id DESC LIMIT 1",
                (st["id"],)).fetchone()
            return {
                "station_id": st["id"], "code": st["code"], "name": st["name"],
                "sim_fault": st["sim_fault"], "status": st["status"],
                "actual_source": view["current_source"],
                "actual_interval": view["current_interval"],
                "last_command": dict(last) if last else None,
                "sources": view["sources"],
                "note": "查询的是模拟端实际来源区间；发出过切换命令不代表已生效。",
            }
        finally:
            c.close()

    @app.post("/api/joint/sim/fault")
    def sim_fault(body: FaultIn, user=Depends(current_user)):
        ident = joint_identity(user)
        c = connect()
        try:
            with write_tx(c):
                st = resolve_station(c, body.station_id)
                if not st:
                    raise HTTPException(404, "台站不存在")
                require_station(ident, st["id"])
                c.execute("UPDATE joint_stations SET sim_fault=? WHERE id=?", (body.mode, st["id"]))
                _jlog(c, session_now(c), user["name"], "sim_fault",
                      f"{st['code']} 路本地模拟端故障模式设为 {body.mode}"
                      + ("（下一次切换将被拒绝并自动恢复）" if body.mode == "reject_once"
                         else "（此后所有切换拒绝）" if body.mode == "reject_all" else "（恢复正常）"),
                      st["id"])
                bump_joint_version(c)
                return {"ok": True, "station_id": st["id"], "sim_fault": body.mode}
        finally:
            c.close()

    @app.post("/api/joint/coordinate/wait-fill")
    def wait_fill(body: WaitFillIn, user=Depends(current_user)):
        ident = joint_identity(user)
        c = connect()
        try:
            with write_tx(c):
                st = resolve_station(c, body.station_id)
                if not st or st["kind"] != "local":
                    raise HTTPException(404, "地方台不存在")
                sid = st["id"]
                require_station(ident, sid)
                target = body.source_key or dict(st)["fill_source_key"]
                res = switch_source(c, sid, target, at_sec=session_now(c), actor=user,
                                    context="wait_fill", command_id=body.command_id)
                bump_joint_version(c)
                return {"ok": True, **res}
        finally:
            c.close()

    @app.post("/api/joint/coordinate/collect-release")
    def collect_release(body: CollectReleaseIn, user=Depends(current_user)):
        """Collect-all policy: every participating station must have confirmed
        local end; release together at the next common safe point."""
        ident = joint_identity(user)
        require_main(ident)
        c = connect()
        try:
            with write_tx(c):
                sess = dict(c.execute("SELECT strategy,now_sec FROM joint_session WHERE id=?",
                                      (SESSION_ID,)).fetchone())
                now = int(sess["now_sec"])
                if sess["strategy"] != "collect":
                    raise HTTPException(409, "当前策略是逐台放行（per_station）；"
                                            "请在主台切换到“共同放行”策略后再执行收齐放行。")
                w1 = dict(c.execute("SELECT * FROM joint_windows WHERE id=?", (PRIMARY_WINDOW,)).fetchone())
                safe = json.loads(w1["safe_points_json"])
                participants = _participants(c)
                missing = [s["code"] for s in participants if s["end_confirm_sec"] is None]
                if missing:
                    raise HTTPException(409,
                        f"还有参加台未人工确认地方结束：{('、'.join(missing))}；"
                        "不能把一台完成当成全体完成，暂不能收齐共同放行。")
                confirms = {s["id"]: int(s["end_confirm_sec"]) for s in participants}
                outcomes = compute_strategy_outcomes(confirms, safe, int(w1["common_start_sec"]))
                release_sec = outcomes["collect"]["release_sec"]
                if release_sec is None:
                    raise HTTPException(409, "已没有可在共同必接段前使用的共同安全点，不能合法共同放行。")
                if now not in safe:
                    nxt = next_safe_at_or_after(now, safe)
                    raise HTTPException(409,
                        f"当前第 {now}s 不在回接安全点上；共同放行应在安全点执行，下一个安全点为 {nxt}s。")
                if now != release_sec:
                    raise HTTPException(409,
                        f"按各台结束确认计算的共同放行点为第 {release_sec}s，"
                        f"与当前模拟时刻第 {now}s 不一致；请把时钟走到第 {release_sec}s 再放行（不拿计划覆盖实际）。")

                results = []
                all_ok = True
                for s in participants:
                    sid = s["id"]
                    if s["returned_at_sec"] is not None:
                        results.append({"station_id": sid, "code": s["code"], "outcome": "already_returned",
                                        "returned_at_sec": s["returned_at_sec"]})
                        continue
                    cmd = body.command_id and f"{body.command_id}-{sid}" or f"collect-{release_sec}-{sid}"
                    res = switch_source(c, sid, "MAIN-NET", at_sec=now, actor=user,
                                         context="collect_release", command_id=cmd,
                                         detail={"policy": "collect", "release_sec": release_sec})
                    results.append({"station_id": sid, "code": s["code"], **{
                        k: res[k] for k in ("outcome", "deduped", "returned", "actual_source_key") if k in res}})
                    if res["outcome"] != "success":
                        all_ok = False
                        if open_anomaly(c, sid, "return_failed") is None:
                            c.execute(
                                "INSERT INTO joint_anomalies (kind,severity,station_id,at_sec,title,"
                                "expected_json,actual_json,missing_sec,status,created_at_sec)"
                                " VALUES ('return_failed','high',?,?,?,?,?,0,'open',?)",
                                (sid, now,
                                 f"{s['code']} 台共同放行切源被本地模拟端拒绝，实际仍未回联播",
                                 "{}",
                                 json.dumps({"target": "MAIN-NET", "at_sec": now}, ensure_ascii=False),
                                 now))
                            add_jtodo(c, now,
                                      f"{s['code']} 台共同放行回接失败（模拟端拒绝）：先查询实际来源，"
                                      "勿重复切回；排除故障后用同一命令或新安全点重试，并交班记录。",
                                      sid, "local_director", "return_failed",
                                      actor_user_id=user["id"])
                _jlog(c, now, user["name"], "collect_release",
                      f"主台执行共同放行：第 {release_sec}s 安全点，收齐 {len(participants)} 台结束确认后"
                      f"一起回接；结果 " + "、".join(f"{r['code']}={r['outcome']}" for r in results)
                      + ("。全部切源成功，均记实际回接。" if all_ok else "；存在回接失败，已挂异常与责任待办。"),
                      detail={"release_sec": release_sec, "results": results})
                refresh_watch_todos(c, now)
                bump_joint_version(c)
                return {"ok": True, "policy": "collect", "release_sec": release_sec,
                        "all_ok": all_ok, "results": results}
        finally:
            c.close()

    @app.post("/api/joint/coordinate/release-station")
    def release_station(body: ReleaseStationIn, user=Depends(current_user)):
        """Per-station policy: release one station at the current safe point."""
        ident = joint_identity(user)
        require_main(ident)
        c = connect()
        try:
            with write_tx(c):
                sess = dict(c.execute("SELECT strategy,now_sec FROM joint_session WHERE id=?",
                                      (SESSION_ID,)).fetchone())
                now = int(sess["now_sec"])
                if sess["strategy"] != "per_station":
                    raise HTTPException(409, "当前策略是共同放行（collect）；"
                                            "逐台放行仅在 per_station 策略下使用。")
                st = resolve_station(c, body.station_id)
                if not st or st["kind"] != "local":
                    raise HTTPException(404, "地方台不存在")
                st = dict(st)
                if st["status"] == "exited":
                    raise HTTPException(409, f"{st['code']} 台已退出联播，无需放行")
                if st["end_confirm_sec"] is None:
                    raise HTTPException(409, f"{st['code']} 台尚未人工确认地方结束")
                w1 = dict(c.execute("SELECT * FROM joint_windows WHERE id=?", (PRIMARY_WINDOW,)).fetchone())
                safe = json.loads(w1["safe_points_json"])
                if now not in safe:
                    nxt = next_safe_at_or_after(now, safe)
                    raise HTTPException(409,
                        f"当前第 {now}s 不是安全点；{st['code']} 台只能在安全点回接，"
                        f"下一个安全点 {nxt}s，等待音源须为已批准填充且不与主台叠播。")
                if now < int(st["end_confirm_sec"]):
                    raise HTTPException(409, "当前时刻早于该台结束确认时刻，不能回接")
                if st["returned_at_sec"] is not None:
                    return {"ok": True, "outcome": "already_returned",
                            "station_id": st["id"], "returned_at_sec": st["returned_at_sec"]}
                cmd = f"per-release-{now}-{st['id']}"
                res = switch_source(c, st["id"], "MAIN-NET", at_sec=now, actor=user,
                                     context="per_station_release", command_id=cmd,
                                     detail={"policy": "per_station"})
                if res["outcome"] != "success":
                    if open_anomaly(c, st["id"], "return_failed") is None:
                        c.execute(
                            "INSERT INTO joint_anomalies (kind,severity,station_id,at_sec,title,"
                            "expected_json,actual_json,missing_sec,status,created_at_sec)"
                            " VALUES ('return_failed','high',?,?,?,?,?,0,'open',?)",
                            (st["id"], now, f"{st['code']} 台逐台放行切源被拒绝，实际未回联播",
                             "{}",
                             json.dumps({"target": "MAIN-NET", "at_sec": now}, ensure_ascii=False), now))
                    add_jtodo(c, now, f"{st['code']} 台逐台回接失败：查询实际来源后重试，逐台记录并交班。",
                              st["id"], "local_director", "return_failed", actor_user_id=user["id"])
                _jlog(c, now, user["name"], "per_station_release",
                      f"逐台放行 {st['code']} 台于第 {now}s 安全点回接：{res['outcome']}。",
                      st["id"])
                refresh_watch_todos(c, now)
                bump_joint_version(c)
                return {"ok": True, "policy": "per_station", "release_sec": now,
                        "station_id": st["id"], **res}
        finally:
            c.close()

    @app.post("/api/joint/todos")
    def create_joint_todo(body: JointTodoIn, user=Depends(current_user)):
        c = connect()
        try:
            with write_tx(c):
                now = session_now(c)
                jid = add_jtodo(c, now, body.text, body.station_id, body.owner,
                                "manual", actor_user_id=user["id"])
                bump_joint_version(c)
                return {"ok": True, "id": jid}
        finally:
            c.close()

    @app.post("/api/joint/todos/{tid}/done")
    def done_joint_todo(tid: int, user=Depends(current_user)):
        c = connect()
        try:
            with write_tx(c):
                now = session_now(c)
                t = c.execute("SELECT * FROM joint_todos WHERE id=?", (tid,)).fetchone()
                if not t:
                    raise HTTPException(404, "待办不存在")
                c.execute("UPDATE joint_todos SET status='done', done_at_sec=? WHERE id=?", (now, tid))
                if t["global_todo_id"]:
                    c.execute("UPDATE todos SET status='done' WHERE id=? AND status='open'",
                              (t["global_todo_id"],))
                bump_joint_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/joint/todos/{tid}/reopen")
    def reopen_joint_todo(tid: int, user=Depends(current_user)):
        c = connect()
        try:
            with write_tx(c):
                t = c.execute("SELECT * FROM joint_todos WHERE id=?", (tid,)).fetchone()
                if not t:
                    raise HTTPException(404, "待办不存在")
                c.execute("UPDATE joint_todos SET status='open', done_at_sec=NULL WHERE id=?", (tid,))
                if t["global_todo_id"]:
                    c.execute("UPDATE todos SET status='open' WHERE id=?", (t["global_todo_id"],))
                bump_joint_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.post("/api/joint/anomalies/{aid}/resolve")
    def resolve_anomaly(aid: int, body: AnomalyResolveIn, user=Depends(current_user)):
        ident = joint_identity(user)
        require_main(ident)
        c = connect()
        try:
            with write_tx(c):
                a = c.execute("SELECT * FROM joint_anomalies WHERE id=?", (aid,)).fetchone()
                if not a:
                    raise HTTPException(404, "异常不存在")
                c.execute("UPDATE joint_anomalies SET status='resolved', resolved_at_sec=?, note=? WHERE id=?",
                          (session_now(c), body.note or "主台已核实并闭环", aid))
                _jlog(c, session_now(c), user["name"], "anomaly_resolved",
                      f"异常 #{aid}（{a['kind']}，台 {a['station_id']}）已闭环：{body.note or '已核实处置'}。")
                bump_joint_version(c)
                return {"ok": True}
        finally:
            c.close()

    @app.get("/api/joint/source/{key}/tone.wav", include_in_schema=False)
    def joint_tone(key: str, user=Depends(current_user)):
        from .audio import _tone_wav

        c = connect()
        try:
            row = c.execute("SELECT freq,label FROM joint_sources WHERE source_key=?", (key,)).fetchone()
        finally:
            c.close()
        if not row:
            raise HTTPException(404, "音源不存在")
        wav = _tone_wav(duration_sec=2.0, freq=float(row["freq"] or 440))
        return StreamingResponse(
            iter([wav]), media_type="audio/wav",
            headers={"Content-Disposition": f'inline; filename="{key}.wav"'},
        )
