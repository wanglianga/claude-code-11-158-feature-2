"""联播协同端到端演示：真实 HTTP + 独立 uvicorn 进程 + 全新 SQLite。

    .venv/bin/python joint_demo.py

五个场景：
  S1 标准算例·共同放行（A@100/B@110 → 110 一起回接，A 实填 10s、B 不填）
  S2 标准算例·逐台放行（A@100、B@110，均不填，A 多听 10s 过渡）
  S3 规定剧情：主台撤回未开始窗口 / 某地方退出联播 / 地方稿临时加长重算余量
  S4 规定剧情：另一台回接失败 → 120 应急台号 + 缺播异常，A 不被拉回
  S5 本地模拟端：切换成功/拒绝/状态查询、回复丢失幂等、错过安全点等下一点
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

PASS, FAIL = 0, 0
PY = sys.executable

MAIN, A, B = "jmain-token", "ja-token", "jb-token"


def check(label, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {label}")
    else:
        FAIL += 1
        print(f"  ✗ {label} {extra}")


class Server:
    def __init__(self, port):
        self.port = port
        self.tmp = tempfile.mkdtemp(prefix="joint-e2e-")
        self.db = os.path.join(self.tmp, "joint.db")
        self.proc = None

    def start(self):
        env = dict(os.environ, NEWSROOM_DB=self.db)
        self.proc = subprocess.Popen(
            [PY, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.port)],
            cwd=os.path.dirname(os.path.abspath(__file__)),
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(120):
            try:
                self.call("GET", "/api/joint/state", MAIN)
                return self
            except Exception:
                time.sleep(0.1)
        raise RuntimeError("server did not start")

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(timeout=10)

    def call(self, method, path, token=None, body=None, raw=False):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["X-Token"] = token
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}" + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                payload = r.read()
                if raw:
                    return r.status, payload
                return r.status, json.loads(payload.decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:
            payload = e.read().decode("utf-8") or "{}"
            try:
                return e.code, json.loads(payload)
            except ValueError:
                return e.code, {"detail": payload}

    def state(self, token=MAIN):
        return self.call("GET", "/api/joint/state", token)[1]

    def st(self, code, token=MAIN):
        return next(x for x in self.state(token)["stations"] if x["code"] == code)

    def advance(self, secs, token=MAIN):
        code, r = self.call("POST", "/api/joint/clock/advance", token, {"seconds": secs})
        assert code == 200, r
        return r["now_sec"]

    def confirm(self, code, token):
        sid = f"ST-{code}"
        return self.call("POST", f"/api/joint/stations/{sid}/end-confirm", token, {})


def scenario_collect_canonical():
    print("\n== S1 标准算例 · 共同放行策略（收齐确认 → 110 共同安全点一起回接）")
    s = Server(8201).start()
    try:
        st = s.state()
        cc = st["canonical_case"]
        check("标准算例纯算：共同放行点 110", cc["collect"]["release_sec"] == 110)
        ca = next(x for x in cc["collect"]["stations"] if x["station_id"] == "ST-A")
        cb = next(x for x in cc["collect"]["stations"] if x["station_id"] == "ST-B")
        check("标准算例：A 填 10 秒 [100,110]、B 填 0",
              ca["fill_sec"] == 10 and ca["fill_interval"] == [100, 110] and cb["fill_sec"] == 0)

        check("时钟种子在第 90 秒", st["clock"]["now_sec"] == 90)
        check("W1 窗口逐条跨过 JM-02/JM-03 两条主台稿件",
              [i["id"] for i in next(w for w in st["windows"] if w["id"] == "W1")["crossed_items"]]
              == ["JM-02", "JM-03"])

        check("推进到第 100 秒", s.advance(10) == 100)
        code, r = s.confirm("A", A)
        check("A 导播人工确认地方结束@100（事实二，不触发回接）",
              code == 200 and r["confirm_sec"] == 100 and r["missed_safe"] is False)
        code, r = s.call("POST", "/api/joint/sim/switch", A,
                         {"station_id": "ST-A", "source_key": "A-FILL-OK", "command_id": "demo-fill-A"})
        check("A 切入已批准填充音源等待（模拟端成功）",
              code == 200 and r["outcome"] == "success" and r["actual_source_key"] == "A-FILL-OK")

        check("推进到第 110 秒", s.advance(10) == 110)
        code, r = s.confirm("B", B)
        check("B 导播确认地方结束@110", code == 200 and r["confirm_sec"] == 110)
        code, r = s.call("POST", "/api/joint/coordinate/collect-release", MAIN, {})
        check("主台收齐两台确认后共同放行@110，两台切源均成功",
              code == 200 and r["release_sec"] == 110 and r["all_ok"] is True
              and [x["outcome"] for x in r["results"]] == ["success", "success"], r)

        a, b = s.st("A"), s.st("B")
        check("只有本台切源成功才记实际回接：A/B returned@110",
              a["returned_at_sec"] == 110 and b["returned_at_sec"] == 110)
        check("界面按真实来源区间计算：A 实际填充 10s、B 填充 0s",
              a["actual_fill_sec"] == 10 and b["actual_fill_sec"] == 0,
              (a["actual_fill_sec"], b["actual_fill_sec"]))
        fill = next(i for i in a["intervals"] if i["source_kind"] == "fill")
        check("A 填充区间真实为 [100,110]", (fill["start_sec"], fill["end_sec"]) == (100, 110))
        check("B 没有填充区间", not [i for i in b["intervals"] if i["source_kind"] == "fill"])
        q = s.call("GET", "/api/joint/sim/stations/A/status", A)[1]
        check("本地模拟端状态查询：A 实际在总台联播主源",
              q["actual_source"]["source_key"] == "MAIN-NET")
        st = s.state()
        check("全局汇总不是一台完成当全体：2/2 回接、all_returned",
              st["summary"]["returned_count"] == 2 and st["summary"]["all_returned"] is True)
        check("窗口值守待办自动结清，下一共同段网络准备转绿",
              all(t["status"] == "done" for t in st["todos"] if t["kind"] == "window_watch")
              and next(p for p in st["prep_checks"] if p["code"] == "network_join")["ok"])
        m = s.st("M")
        check("主台实际播放全程未被地方编排改变（MAIN-NET 单区间）",
              m["current_source_key"] == "MAIN-NET"
              and len([i for i in m["intervals"] if i["source_key"] == "MAIN-NET"]) == 1)
    finally:
        s.stop()


def scenario_per_station_canonical():
    print("\n== S2 标准算例 · 逐台放行策略（各台接首个安全点）")
    s = Server(8202).start()
    try:
        code, _ = s.call("POST", "/api/joint/strategy", MAIN, {"strategy": "per_station"})
        check("主台选择逐台放行策略（地方导播无需切换）", code == 200)
        check("推进到第 100 秒", s.advance(10) == 100)
        s.confirm("A", A)
        code, r = s.call("POST", "/api/joint/coordinate/release-station", MAIN, {"station_id": "ST-A"})
        check("A 在安全点 100 逐台回接成功", code == 200 and r["release_sec"] == 100
              and r["outcome"] == "success", r)
        code, _ = s.call("POST", "/api/joint/coordinate/release-station", MAIN, {"station_id": "ST-B"})
        check("B 尚未确认结束，放行被拒（不替 B 完成）", code == 409)
        check("推进到第 110 秒", s.advance(10) == 110)
        s.confirm("B", B)
        code, r = s.call("POST", "/api/joint/coordinate/release-station", MAIN, {"station_id": "ST-B"})
        check("B 在安全点 110 逐台回接成功", code == 200 and r["release_sec"] == 110)
        st = s.state()
        a, b = s.st("A"), s.st("B")
        check("A 回接区间起点 100、B 起点 110",
              next(i for i in a["intervals"] if i["source_kind"] == "network")["start_sec"] == 100
              and next(i for i in b["intervals"] if i["source_kind"] == "network")["start_sec"] == 110)
        check("两路均无填充用时", a["actual_fill_sec"] == 0 and b["actual_fill_sec"] == 0)
        row_a = next(x for x in st["live_comparison"]["per_station"]["stations"]
                     if x["station_id"] == "ST-A")
        check("界面按真实区间算出：A 比 B 多听 10 秒可选过渡",
              row_a["transition_extra_sec"] == 10, row_a)
        code, r = s.call("POST", "/api/joint/coordinate/release-station", MAIN, {"station_id": "ST-A"})
        check("重复放行已回接的 A 为幂等 no-op（不重复切）",
              code == 200 and r["outcome"] == "already_returned")
        check("策略互斥：per_station 下共同放行被拒",
              s.call("POST", "/api/joint/coordinate/collect-release", MAIN, {})[0] == 409)
    finally:
        s.stop()


def scenario_withdraw_exit_extend():
    print("\n== S3 剧情：撤回未开始窗口 · 地方退出联播 · 地方稿加长重算余量")
    s = Server(8203).start()
    try:
        # --- 剧情 1：主台撤回尚未开始的窗口
        code, r = s.call("POST", "/api/joint/stations/ST-B/plan", B, {
            "window_id": "W2",
            "items": [{"source_key": "B-LOC-NEWS", "title": "西江午后本地稿", "duration_sec": 40}]})
        check("B 为 W2（第 200 秒才开始）编排替换单", code == 200, r)
        code, _ = s.call("POST", "/api/joint/windows/W2/withdraw", MAIN,
                         {"reason": "主台调整午后编排，W2 取消"})
        check("主台撤回尚未开始的 W2 成功", code == 200)
        st = s.state()
        w2 = next(w for w in st["windows"] if w["id"] == "W2")
        check("W2 状态 withdrawn，跨稿记录保留", w2["status"] == "withdrawn" and len(w2["all_main_items"]) == 7)
        b = s.st("B")
        w2plan = next(p for p in [b["plan"]] if p and p["window_id"] == "W2")
        check("W2 地方替换单同步作废", w2plan["status"] == "cancelled")
        check("撤回产生责任待办并进入交班",
              any(t["kind"] == "window_withdraw" and t["status"] == "open" for t in st["todos"]))
        check("已开始的 W1 不允许撤回",
              s.call("POST", "/api/joint/windows/W1/withdraw", MAIN, {})[0] == 409)
        code, r = s.call("POST", "/api/joint/windows", MAIN, {
            "title": "夜间应急小窗口", "start_sec": 300, "end_sec": 360,
            "safe_points": [310, 330, 360], "common_start_sec": 360, "replaceable": ["JM-06"]})
        check("主台可发布新窗口 W3", code == 200 and r["window_id"] == "W3", r)
        check("新窗口尚未开始即可撤回",
              s.call("POST", f"/api/joint/windows/{r['window_id']}/withdraw", MAIN, {})[0] == 200)
        check("地方令牌不能撤回窗口（403）",
              s.call("POST", "/api/joint/windows/W1/withdraw", A, {})[0] == 403)

        # --- 剧情 3：地方稿临时加长，重算回接余量，不动主台
        main_before = [(i["id"], i["start_sec"], i["end_sec"]) for i in s.state()["main_items"]]
        code, r = s.call("POST", "/api/joint/plan-items/PAI-A1/extend", A,
                         {"delta_sec": 15, "note": "采访对象多讲了一段"})
        check("A 地方稿 +15s（40→55）", code == 200 and r["duration_sec"] == 55, r)
        check("重算：顺排结束 115、下一安全点 120、回接余量 5s",
              r["projected_end_sec"] == 115 and r["next_safe_sec"] == 120 and r["margin_sec"] == 5, r)
        st = s.state()
        check("主台串联单区间与主台实际来源完全不变",
              [(i["id"], i["start_sec"], i["end_sec"]) for i in st["main_items"]] == main_before
              and s.st("M")["current_source_key"] == "MAIN-NET")
        code, r = s.call("POST", "/api/joint/plan-items/PAI-A1/extend", A, {"delta_sec": 10})
        check("再加长会越过窗口/共同段 → 拒绝（不得动前后必播）", code == 409 and "超出窗口" in r["detail"])

        # --- 剧情 2：某地方退出联播
        check("推进到第 95 秒", s.advance(5) == 95)
        code, r = s.call("POST", "/api/joint/stations/ST-B/exit", B,
                         {"reason": "西江台因本地重要直播临时退出本次联播"})
        check("B 登记退出联播成功", code == 200 and r["status"] == "exited", r)
        b = s.st("B")
        check("B 切到本台自办源 B-OWN（唯一在播来源），替换单作废",
              b["phase"] == "exited" and b["current_source_key"] == "B-OWN"
              and b["plan"]["status"] == "cancelled")
        check("退出产生主台责任待办",
              any(t["kind"] == "station_exit" and t["status"] == "open" for t in s.state()["todos"]))

        check("推进到第 100 秒", s.advance(5) == 100)
        s.confirm("A", A)
        code, r = s.call("POST", "/api/joint/coordinate/collect-release", MAIN, {})
        check("共同放行只收参加台 A（B 已退出，不被统计）",
              code == 200 and [x["code"] for x in r["results"]] == ["A"] and r["all_ok"] is True, r)
        check("推进到第 121 秒（越过共同必接点）", s.advance(21) == 121)
        st = s.state()
        check("退出的 B 不被缺播守卫处理，仍在 B-OWN",
              s.st("B")["current_source_key"] == "B-OWN"
              and not [a for a in st["anomalies"] if a["station_code"] == "B" and a["kind"] == "missing_common"])
        check("已回接的 A 不被拉回重播：仍 MAIN-NET@100",
              s.st("A")["returned_at_sec"] == 100 and s.st("A")["current_source_key"] == "MAIN-NET")
        check("汇总：参加台 1、回接 1、全体完成（退出台不计入）",
              st["summary"]["participant_count"] == 1 and st["summary"]["all_returned"] is True)
    finally:
        s.stop()


def scenario_return_failure_emergency():
    print("\n== S4 剧情：另一台回接失败 → 120 应急台号 + 缺播异常，A 不被拉回")
    s = Server(8204).start()
    try:
        s.advance(10)  # 100
        s.confirm("A", A)
        s.call("POST", "/api/joint/sim/switch", A,
               {"station_id": "ST-A", "source_key": "A-FILL-OK", "command_id": "demo-fill-A"})
        s.advance(10)  # 110
        s.confirm("B", B)
        code, _ = s.call("POST", "/api/joint/sim/fault", MAIN,
                         {"station_id": "ST-B", "mode": "reject_once"})
        check("预置 B 模拟端下一次切换拒绝", code == 200)
        code, r = s.call("POST", "/api/joint/coordinate/collect-release", MAIN, {})
        check("共同放行部分失败：A 成功、B 被模拟端拒绝（命令≠听见）",
              code == 200 and r["all_ok"] is False
              and next(x for x in r["results"] if x["code"] == "A")["outcome"] == "success"
              and next(x for x in r["results"] if x["code"] == "B")["outcome"] == "rejected", r)
        b = s.st("B")
        check("B 没有记实际回接，实际来源仍是地方稿",
              b["returned_at_sec"] is None and b["current_source_key"] == "B-LOC-NEWS")
        st = s.state()
        check("挂出 B 回接失败异常与责任待办",
              any(a["kind"] == "return_failed" and a["status"] == "open" for a in st["anomalies"])
              and any(t["kind"] == "return_failed" and t["station_id"] == "ST-B"
                      and t["status"] == "open" for t in st["todos"]))

        # 回复丢失重放：同一确定性命令再次放行，应幂等返回已拒绝记录，不产生第二次切换
        code, r2 = s.call("POST", "/api/joint/coordinate/collect-release", MAIN, {})
        rb = next(x for x in r2["results"] if x["code"] == "B")
        check("同一切源操作回复丢失：重放同一命令幂等（deduped，不重复切回）",
              code == 200 and rb["outcome"] == "rejected" and rb.get("deduped") is True, rb)
        check("B 的 collect 命令记录只有一条",
              len([x for x in s.st("B")["records"] if x["command_id"] == "collect-110-ST-B"]) == 1)
        q = s.call("GET", "/api/joint/sim/stations/B/status", MAIN)[1]
        check("先查询实际来源：B 仍在地方稿区间", q["actual_source"]["source_key"] == "B-LOC-NEWS")

        code, r = s.call("POST", "/api/joint/clock/advance", MAIN, {"seconds": 10})  # ->120
        check("时钟到 120，守卫对未回接的 B 触发应急切源",
              code == 200 and any(g["station_id"] == "ST-B" for g in r["guards"])
              and not any(g["station_id"] == "ST-A" for g in r["guards"]), r)
        b = s.st("B")
        check("B 按预案切到本地应急台号 B-EMERG（第 120 秒区间起点）",
              b["phase"] == "emergency" and b["current_source_key"] == "B-EMERG"
              and next(i for i in b["intervals"] if i["source_key"] == "B-EMERG")["start_sec"] == 120)
        st = s.state()
        mc = next((a for a in st["anomalies"] if a["kind"] == "missing_common" and a["status"] == "open"), None)
        check("挂缺播异常：预期 JM-04 共同段、第 120 秒起", mc is not None and mc["at_sec"] == 120
              and mc["station_code"] == "B")
        check("缺播责任待办落到 B 台与主台",
              any(t["kind"] == "missing_common" and t["station_id"] == "ST-B" for t in st["todos"]))
        a = s.st("A")
        check("已正常回接的 A 不被拉回重播：仍 MAIN-NET@110 且只有一条网络区间",
              a["returned_at_sec"] == 110 and a["current_source_key"] == "MAIN-NET"
              and len([i for i in a["intervals"] if i["source_kind"] == "network"]) == 1)
        check("不得谎称全体准点：汇总 1/2 回接、存在未闭环异常",
              st["summary"]["all_returned"] is False and st["summary"]["returned_count"] == 1
              and st["summary"]["open_anomaly_count"] >= 2)

        s.advance(1)  # 121
        mc = next(a for a in s.state()["anomalies"]
                  if a["kind"] == "missing_common" and a["status"] == "open")
        check("实际缺播内容用时按真实区间累计：第 121 秒为 1s", mc["missing_sec"] == 1, mc["missing_sec"])
        s.advance(9)  # 130
        mc = next(a for a in s.state()["anomalies"]
                  if a["kind"] == "missing_common" and a["status"] == "open")
        check("第 130 秒累计缺播 10s（不是按计划覆盖实际）", mc["missing_sec"] == 10)
        b = s.st("B")
        check("守卫幂等：B 应急区间/命令各只有一条",
              len([i for i in b["intervals"] if i["source_key"] == "B-EMERG"]) == 1
              and len([x for x in b["records"] if x["command_id"] == "emerg-ST-B-120"]) == 1)
        # 音源试听端点可用
        code, wav = s.call("GET", "/api/joint/source/B-EMERG/tone.wav?token=" + B, raw=True)
        check("本地模拟音源 WAV 可获取（200 audio/wav，非空）",
              code == 200 and len(wav) > 1000 and wav[:4] == b"RIFF", len(wav))
    finally:
        s.stop()


def scenario_sim_idempotency_missed():
    print("\n== S5 本地模拟端：成功/拒绝/查询 · 回复丢失幂等 · 错过安全点等待")
    s = Server(8205).start()
    try:
        code, r1 = s.call("POST", "/api/joint/sim/switch", A,
                          {"station_id": "ST-A", "source_key": "A-FILL-OK", "command_id": "lost-cmd-1"})
        check("A 切换批准填充成功", code == 200 and r1["outcome"] == "success")
        code, r2 = s.call("POST", "/api/joint/sim/switch", A,
                          {"station_id": "ST-A", "source_key": "A-FILL-OK", "command_id": "lost-cmd-1"})
        check("回复丢失后重放同一命令：deduped，不重复执行", code == 200 and r2.get("deduped") is True)
        a = s.st("A")
        check("同一 command_id 切换记录仅一条、填充区间仅一条",
              len([x for x in a["records"] if x["command_id"] == "lost-cmd-1"]) == 1
              and len([i for i in a["intervals"] if i["source_key"] == "A-FILL-OK"]) == 1)
        code, r3 = s.call("POST", "/api/joint/sim/switch", A,
                          {"station_id": "ST-A", "source_key": "A-FILL-OK", "command_id": "same-src"})
        check("切到当前已在来源：unchanged no-op", code == 200 and r3.get("unchanged") is True)
        code, _ = s.call("POST", "/api/joint/sim/switch", A,
                         {"station_id": "ST-B", "source_key": "B-FILL-OK"})
        check("A 令牌不能操作 B 模拟端（403）", code == 403)
        code, _ = s.call("POST", "/api/joint/sim/switch", A,
                         {"station_id": "ST-A", "source_key": "A-FILL-NO"})
        check("未批准填充音源切换被业务规则拒绝（409）", code == 409)

        s.call("POST", "/api/joint/strategy", MAIN, {"strategy": "per_station"})
        s.advance(11)  # 90 -> 101 刚错过 100
        code, r = s.confirm("B", B)
        check("B 在 101s 确认结束：标记错过安全点，下一点 110",
              code == 200 and r["missed_safe"] is True and r["next_safe_sec"] == 110)
        code, _ = s.call("POST", "/api/joint/coordinate/release-station", MAIN, {"station_id": "ST-B"})
        check("非安全点放行被拒，只能等下一个", code == 409)
        code, r = s.call("POST", "/api/joint/sim/switch", B,
                         {"station_id": "ST-B", "source_key": "B-FILL-OK", "command_id": "b-fill-101"})
        check("等待音源为已批准填充，切换成功且不与主台叠播（本台唯一源）",
              code == 200 and r["outcome"] == "success")
        s.advance(9)  # ->110
        code, r = s.call("POST", "/api/joint/coordinate/release-station", MAIN, {"station_id": "ST-B"})
        check("到 110 安全点逐台回接成功", code == 200 and r["outcome"] == "success")
        check("B 真实填充用时 9s [101,110]", s.st("B")["actual_fill_sec"] == 9)

        code, _ = s.call("POST", "/api/joint/sim/fault", A, {"station_id": "ST-A", "mode": "reject_all"})
        code, r = s.call("POST", "/api/joint/sim/switch", A,
                         {"station_id": "ST-A", "source_key": "A-LOC-NEWS", "command_id": "reject-cmd"})
        check("模拟端可显式拒绝切换（result=rejected）", code == 200 and r["outcome"] == "rejected")
        q = s.call("GET", "/api/joint/sim/stations/A/status", A)[1]
        check("拒绝后状态查询：听众实际仍在 A-FILL-OK（命令≠听见）",
              q["actual_source"]["source_key"] == "A-FILL-OK"
              and q["last_command"]["result"] == "rejected")
    finally:
        s.stop()


def main():
    for fn in (scenario_collect_canonical, scenario_per_station_canonical,
               scenario_withdraw_exit_extend, scenario_return_failure_emergency,
               scenario_sim_idempotency_missed):
        fn()
    print(f"\n联播协同演示结果：{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
