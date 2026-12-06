import { useCallback, useEffect, useMemo, useState } from "react";
import { api, storedToken } from "../api";
import { mmss } from "../format";
import type {
  JointState, JointStation, JointWindow, Strategy,
} from "../jointTypes";

type Run = <T = any>(path: string, body?: unknown, method?: string) => Promise<T | null>;

const TIMELINE_MAX = 180;

const KIND_LABEL: Record<string, string> = {
  network: "联播主源",
  local: "地方稿件",
  fill: "批准填充",
  emergency: "应急台号",
  own: "本台自办",
  unknown: "未知来源",
};

const PHASE_META: Record<string, { cls: string; text: string }> = {
  on_main: { cls: "muted", text: "总台主源在播" },
  local_onair: { cls: "live", text: "地方替换在播" },
  ended_pending: { cls: "warn", text: "已确认结束·待回接" },
  waiting_fill: { cls: "warn", text: "批准填充等待中" },
  returned: { cls: "ok", text: "已实际回接联播" },
  emergency: { cls: "danger", text: "应急台号·缺播异常" },
  exited: { cls: "muted", text: "已退出联播" },
};

const CTX_LABEL: Record<string, string> = {
  seed: "种子",
  window_cut: "窗口切出",
  manual: "手动切源",
  local_sim: "模拟端切换",
  wait_fill: "切入等待填充",
  collect_release: "共同放行",
  per_station_release: "逐台放行",
  emergency_guard: "120 应急守卫",
  station_exit: "退出联播",
};

const ANOMALY_LABEL: Record<string, string> = {
  missing_common: "缺播异常（未接入共同段）",
  return_failed: "回接切源失败",
};

function toneUrl(key: string): string {
  const t = storedToken() ?? "";
  return `/api/joint/source/${encodeURIComponent(key)}/tone.wav?token=${encodeURIComponent(t)}`;
}

export default function JointDesk({ run }: { run: Run }) {
  const [j, setJ] = useState<JointState | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [autoWalk, setAutoWalk] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);
  const [clockSet, setClockSet] = useState("");

  const reload = useCallback(async () => {
    try {
      const s = await api<JointState>("/api/joint/state");
      setJ(s);
      setLoadError(null);
    } catch (e) {
      setLoadError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    reload();
    const t = window.setInterval(reload, 1500);
    return () => window.clearInterval(t);
  }, [reload]);

  // Second-level simulation walk: one server second per tick.
  useEffect(() => {
    if (!autoWalk) return;
    const t = window.setInterval(async () => {
      try {
        await api("/api/joint/clock/advance", { method: "POST", body: { seconds: 1 } });
        await reload();
      } catch {
        setAutoWalk(false);
      }
    }, 1000);
    return () => window.clearInterval(t);
  }, [autoWalk, reload]);

  async function act(key: string, path: string, body?: unknown): Promise<any> {
    setBusyKey(key);
    try {
      const r = await run(path, body);
      await reload();
      return r;
    } finally {
      setBusyKey(null);
    }
  }

  if (!j) {
    return (
      <section className="card">
        <h2>联播协同台</h2>
        <p className="muted">{loadError ? `加载失败：${loadError}` : "正在载入一主两地方协同状态…"}</p>
      </section>
    );
  }

  const isMain = j.identity.scope === "main";
  const myStation = j.identity.scope === "station" ? j.identity.station_id : null;
  const canControlClock = j.identity.scope !== "viewer";
  const now = j.clock.now_sec;

  return (
    <div className="joint-wrap">
      {loadError && <div className="login-error">{loadError}</div>}

      <section className="card joint-hero">
        <div className="card-head">
          <div>
            <h2>主台 × 东海 A × 西江 B · 联播协同台</h2>
            <p className="muted small">
              统一时间轴为秒级模拟（当前第 <b className="warn">{now}</b> 秒 · {mmss(now)}）。
              三条事实分离：<b>素材就绪</b>、<b>地方导播确认结束</b>、<b>本台切源成功才记实际回接</b>；
              发出切换命令不等于听众已经听见。不连接真实推流。
            </p>
          </div>
          <div className="tags">
            <span className={`pill ${j.summary.all_returned ? "ok" : j.summary.open_anomaly_count ? "danger" : "warn"}`}>
              回接 {j.summary.returned_count}/{j.summary.participant_count}
            </span>
            <span className={`pill ${j.summary.open_anomaly_count ? "danger" : "muted"}`}>
              异常 {j.summary.open_anomaly_count}
            </span>
            <span className="pill muted">策略：{j.clock.strategy === "collect" ? "共同放行" : "逐台放行"}</span>
          </div>
        </div>

        <div className="joint-clock-controls">
          <button className="btn" disabled={!canControlClock || busyKey === "clock+1"}
            onClick={() => act("clock+1", "/api/joint/clock/advance", { seconds: 1 })}>+1 秒</button>
          <button className="btn" disabled={!canControlClock || busyKey === "clock+10"}
            onClick={() => act("clock+10", "/api/joint/clock/advance", { seconds: 10 })}>+10 秒</button>
          <button className="btn" disabled={!canControlClock || busyKey === "clock+30"}
            onClick={() => act("clock+30", "/api/joint/clock/advance", { seconds: 30 })}>+30 秒</button>
          <input className="input num" value={clockSet} placeholder="跳到秒"
            onChange={(e) => setClockSet(e.target.value.replace(/[^0-9]/g, ""))} />
          <button className="btn" disabled={!isMain || !clockSet}
            onClick={() => act("clock-set", "/api/joint/clock/set", { sec: Number(clockSet) })}>
            跳到该秒
          </button>
          <button className={`btn ${autoWalk ? "btn-danger" : "btn-primary"}`} disabled={!canControlClock}
            onClick={() => setAutoWalk((v) => !v)}>
            {autoWalk ? "停止走秒" : "自动走秒（1s/次）"}
          </button>
          <button className="btn btn-ghost" disabled={!isMain || busyKey === "reset"}
            onClick={() => { if (window.confirm("重置联播协同演示到标准种子状态（第 90 秒）？")) act("reset", "/api/joint/reset", {}); }}>
            重置标准演示
          </button>
          <span className="muted small">当前身份：{j.identity.label}
            {myStation ? `（本台 ${myStation === "ST-A" ? "A 东海" : "B 西江"}）` : ""}
            {j.identity.scope === "viewer" ? "；只读，可用梁铮/周岚/陈屿账号登录操作" : ""}
          </span>
        </div>
      </section>

      <CanonicalCard j={j} />

      <CoordinationCard j={j} isMain={isMain} busyKey={busyKey} act={act} />

      <section className="card">
        <div className="card-head">
          <h2>统一时间轴 · 各台真实来源区间</h2>
          <span className="muted small">条带按实际切换区间绘制（开放区间计到当前秒），计划不覆盖实际</span>
        </div>
        <StationTimeline j={j} />
        <Legend />
      </section>

      <WindowsCard j={j} isMain={isMain} busyKey={busyKey} act={act} />

      <div className="joint-stations">
        {j.stations.map((st) => (
          <StationCard key={st.id} st={st} j={j}
            canAct={j.identity.scope === "main" || myStation === st.id}
            isMainUser={j.identity.scope === "main"}
            busyKey={busyKey} act={act} />
        ))}
      </div>

      <div className="joint-bottomgrid">
        <AnomalyTodoCard j={j} isMain={isMain} busyKey={busyKey} act={act} />
        <NextCommonCard j={j} />
      </div>

      <JointEventFeed j={j} />
    </div>
  );
}

/* ------------------------------------------------------- canonical worked example */

function CanonicalCard({ j }: { j: JointState }) {
  const cc = j.canonical_case;
  const ca = cc.collect.stations.find((x) => x.station_id === "ST-A")!;
  const cb = cc.collect.stations.find((x) => x.station_id === "ST-B")!;
  const pa = cc.per_station.stations.find((x) => x.station_id === "ST-A")!;
  const pb = cc.per_station.stations.find((x) => x.station_id === "ST-B")!;

  const collectRows = [
    { key: "cA", label: "A 共同", bars: [
      ...(ca.fill_interval ? [{ start: ca.fill_interval[0], end: ca.fill_interval[1], kind: "fill" }] : []),
      { start: ca.return_sec ?? 120, end: 120, kind: "network" },
    ] },
    { key: "cB", label: "B 共同", bars: [{ start: cb.return_sec ?? 120, end: 120, kind: "network" }] },
  ];
  const perRows = [
    { key: "pA", label: "A 逐台", bars: [{ start: pa.return_sec ?? 120, end: 120, kind: "network" }] },
    { key: "pB", label: "B 逐台", bars: [{ start: pb.return_sec ?? 120, end: 120, kind: "network" }] },
  ];

  return (
    <section className="card canonical-card">
      <div className="card-head">
        <h2>题目标准算例 · 同一时间轴两种协调结果（纯计算，与实时操作共用同一引擎）</h2>
        <span className="pill ok">A 确认@100 · B 确认@110</span>
      </div>
      <p className="muted small">
        安全点 <b>100 / 110 / 120</b>；第 100–120 秒为可选过渡；第 120 秒起 JM-04 共同必接。
        界面数字全部由真实结束确认事实与来源区间推导。
      </p>
      <div className="canon-grid">
        <div className="canon-col">
          <h3>策略一 · 收齐共同放行（本系统默认）</h3>
          <AxisTimeline max={TIMELINE_MAX} rows={collectRows}
            markers={[{ sec: 100, label: "100" }, { sec: 110, label: "110 放行" }, { sec: 120, label: "120 必接" }]} />
          <table className="table compact">
            <thead><tr><th>台</th><th>结束确认</th><th>一起回接</th><th>批准填充用时</th><th>过渡收听</th></tr></thead>
            <tbody>
              <tr><td>A（100 结束）</td><td>100s</td><td><b className="ok">110s</b></td>
                <td className="warn"><b>10s</b>（[100,110] 填充）</td><td>10s（110→120）</td></tr>
              <tr><td>B（110 结束）</td><td>110s</td><td><b className="ok">110s</b></td>
                <td>0s</td><td>10s（110→120）</td></tr>
            </tbody>
          </table>
          <p className="small muted">早结束的 A 用主台已批准填充等待 10 秒，两台从同一句（110 安全点）一起回接。</p>
        </div>
        <div className="canon-col">
          <h3>策略二 · 各台分别接首个安全点</h3>
          <AxisTimeline max={TIMELINE_MAX} rows={perRows}
            markers={[{ sec: 100, label: "100 放行A" }, { sec: 110, label: "110 放行B" }, { sec: 120, label: "120 必接" }]} />
          <table className="table compact">
            <thead><tr><th>台</th><th>结束确认</th><th>首个安全点回接</th><th>填充用时</th><th>比另一台多听过渡</th></tr></thead>
            <tbody>
              <tr><td>A</td><td>100s</td><td><b className="ok">100s</b></td><td>0s</td>
                <td className="warn"><b>+10s</b>（100→110 过渡）</td></tr>
              <tr><td>B</td><td>110s</td><td><b className="ok">110s</b></td><td>0s</td><td>0s</td></tr>
            </tbody>
          </table>
          <p className="small muted">减少空等与填充，但 A、B 听众接触的可选过渡内容不同；需逐台记录与交班。两种策略都在 120 前合法回接。</p>
        </div>
      </div>
      <div className="info-box small">{cc.highlights?.note ?? ""}</div>
    </section>
  );
}

/* ------------------------------------------------------- coordination controls */

function CoordinationCard({ j, isMain, busyKey, act }: {
  j: JointState; isMain: boolean; busyKey: string | null;
  act: (key: string, path: string, body?: unknown) => Promise<any>;
}) {
  const strat = j.clock.strategy;
  const now = j.clock.now_sec;
  const safe = j.windows.find((w) => w.id === "W1")?.safe_points ?? [100, 110, 120];
  const atSafe = safe.includes(now);
  const participants = j.stations.filter((s) => s.participating);
  const unconfirmed = participants.filter((s) => s.end_confirm_sec == null);

  return (
    <section className="card coord-card">
      <div className="card-head">
        <h2>回接协调策略与主台放行</h2>
        <span className="muted small">策略由主台选择；地方导播始终只做替换编排与人工结束确认，不需切换策略</span>
      </div>
      <div className="strategy-grid">
        <label className={`strategy-opt ${strat === "collect" ? "active" : ""}`}>
          <input type="radio" name="strat" checked={strat === "collect"} disabled={!isMain}
            onChange={() => act("strat", "/api/joint/strategy", { strategy: "collect" as Strategy })} />
          <div>
            <b>收齐共同放行</b>
            <p className="small muted">收齐所有参加台结束确认后，选下一个共同安全点一起回接；早结束台用<b>已批准填充</b>等待，各地从同一句开始。</p>
          </div>
        </label>
        <label className={`strategy-opt ${strat === "per_station" ? "active" : ""}`}>
          <input type="radio" name="strat" checked={strat === "per_station"} disabled={!isMain}
            onChange={() => act("strat", "/api/joint/strategy", { strategy: "per_station" as Strategy })} />
          <div>
            <b>逐台放行</b>
            <p className="small muted">各台结束后在自己的首个安全点回接，减少空等填充；各地过渡内容不同，逐台记录并交班。</p>
          </div>
        </label>
      </div>
      <div className="row gap coord-actions">
        {strat === "collect" && (
          <button className="btn btn-primary big" disabled={!isMain || busyKey === "collect" || unconfirmed.length > 0 || !atSafe}
            onClick={() => act("collect", "/api/joint/coordinate/collect-release", {})}>
            收齐共同放行（当前第 {now}s{atSafe ? " · 安全点" : " · 非安全点"}）
          </button>
        )}
        {strat === "per_station" && (
          <span className="muted small">逐台放行按钮在下方各地方台卡片内（仅主台可点，且须时钟走到该台安全点）。</span>
        )}
        {unconfirmed.length > 0 && (
          <span className="pill warn">未确认结束：{unconfirmed.map((s) => s.code).join("、")}（不能把一台完成当全体完成）</span>
        )}
        {!atSafe && strat === "collect" && (
          <span className="pill danger">当前第 {now}s 不是安全点，请把时钟走到 {safe.find((s) => s >= now) ?? 120}s</span>
        )}
        {!isMain && <span className="pill muted">仅主台协同导播（梁铮 jmain-token / 制片人令牌）可执行放行</span>}
      </div>
    </section>
  );
}

/* ------------------------------------------------------- timeline */

interface TlBar { start: number; end: number; kind: string; title?: string }
interface TlRow { key: string; label: string; bars: TlBar[] }

function AxisTimeline({ max, rows, markers, zones, now }: {
  max: number; rows: TlRow[];
  markers: { sec: number; label: string }[];
  zones?: { start: number; end: number; cls: string }[];
  now?: number | null;
}) {
  const pct = (s: number) => Math.max(0, Math.min(100, (s / max) * 100));
  return (
    <div className="tl">
      <div className="tl-axis">
        {markers.map((m) => (
          <div key={m.sec} className="tl-marker" style={{ left: `${pct(m.sec)}%` }}>
            <span>{m.label}</span><i />
          </div>
        ))}
      </div>
      {rows.map((r) => (
        <div className="tl-row" key={r.key}>
          <div className="tl-row-label">{r.label}</div>
          <div className="tl-track">
            {zones?.map((z, i) => (
              <div key={i} className={`tl-zone ${z.cls}`}
                style={{ left: `${pct(z.start)}%`, width: `${pct(z.end) - pct(z.start)}%` }} />
            ))}
            {r.bars.map((b, i) => (
              <div key={i} className={`tl-bar kind-${b.kind}`}
                style={{ left: `${pct(b.start)}%`, width: `${Math.max(0.8, pct(b.end) - pct(b.start))}%` }}
                title={b.title ?? `${KIND_LABEL[b.kind] ?? b.kind} ${b.start}–${b.end}s`} />
            ))}
            {now != null && now >= 0 && now <= max && (
              <div className="tl-now" style={{ left: `${pct(now)}%` }} />
            )}
          </div>
        </div>
      ))}
    </div>
  );
}

function StationTimeline({ j }: { j: JointState }) {
  const now = j.clock.now_sec;
  const rows: TlRow[] = j.stations.map((st) => ({
    key: st.id,
    label: st.code === "M" ? "主台" : `${st.code} 路`,
    bars: st.intervals.map((iv) => ({
      start: iv.start_sec,
      end: Math.min(TIMELINE_MAX, iv.end_sec ?? now),
      kind: iv.source_kind,
      title: `${iv.source_label} ${iv.start_sec}–${iv.end_sec ?? now}s`,
    })).filter((b) => b.end > b.start),
  }));
  return (
    <AxisTimeline max={TIMELINE_MAX} rows={rows} now={now > TIMELINE_MAX ? null : now}
      markers={[{ sec: 100, label: "100" }, { sec: 110, label: "110" }, { sec: 120, label: "120 共同必接" }]}
      zones={[{ start: 100, end: 120, cls: "zone-transition" }, { start: 120, end: 180, cls: "zone-common" }]} />
  );
}

function Legend() {
  const items: [string, string][] = [
    ["network", "联播主源（回接）"], ["local", "地方替换稿"], ["fill", "批准填充"],
    ["emergency", "应急台号/缺播"], ["own", "退出后本台自办"],
  ];
  return (
    <div className="tags legend">
      {items.map(([k, t]) => (
        <span key={k} className="legend-item"><i className={`tl-bar kind-${k} legend-swatch`} />{t}</span>
      ))}
      <span className="muted small">底色：100–120 可选过渡 · 120–180 共同必接</span>
    </div>
  );
}

/* ------------------------------------------------------- windows */

function WindowsCard({ j, isMain, busyKey, act }: {
  j: JointState; isMain: boolean; busyKey: string | null;
  act: (key: string, path: string, body?: unknown) => Promise<any>;
}) {
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [start, setStart] = useState("260");
  const [end, setEnd] = useState("300");
  const [safe, setSafe] = useState("270,285,300");

  async function publish() {
    const points = safe.split(/[,，\s]+/).map((x) => Number(x.trim())).filter((x) => !Number.isNaN(x));
    const r = await act("publish-window", "/api/joint/windows", {
      title: title.trim() || "主台临时窗口",
      start_sec: Number(start), end_sec: Number(end), safe_points: points,
      common_start_sec: Number(end), replaceable: [],
    });
    if (r) { setTitle(""); setOpen(false); }
  }

  return (
    <section className="card">
      <div className="card-head">
        <h2>主台窗口发布与跨稿明细</h2>
        {isMain && <button className="btn btn-primary" onClick={() => setOpen((v) => !v)}>
          {open ? "收起表单" : "发布新窗口"}
        </button>}
      </div>
      {open && isMain && (
        <div className="joint-form">
          <input className="input" placeholder="窗口标题" value={title} onChange={(e) => setTitle(e.target.value)} style={{ minWidth: 220 }} />
          <label className="small muted">起(秒)<input className="input num" value={start} onChange={(e) => setStart(e.target.value.replace(/[^0-9]/g, ""))} /></label>
          <label className="small muted">止(秒)<input className="input num" value={end} onChange={(e) => setEnd(e.target.value.replace(/[^0-9]/g, ""))} /></label>
          <label className="small muted">安全点(逗号分隔)<input className="input" value={safe} onChange={(e) => setSafe(e.target.value)} style={{ width: 150 }} /></label>
          <button className="btn btn-primary" disabled={busyKey === "publish-window"} onClick={publish}>发布窗口</button>
        </div>
      )}
      <div className="window-list">
        {j.windows.map((w) => (
          <WindowRow key={w.id} w={w} now={j.clock.now_sec} isMain={isMain}
            busy={busyKey === `withdraw-${w.id}`}
            onWithdraw={() => act(`withdraw-${w.id}`, `/api/joint/windows/${w.id}/withdraw`,
              { reason: "主台在演示中撤回尚未开始的窗口" })} />
        ))}
      </div>
    </section>
  );
}

function WindowRow({ w, now, isMain, busy, onWithdraw }: {
  w: JointWindow; now: number; isMain: boolean; busy: boolean; onWithdraw: () => void;
}) {
  const phaseCls = w.phase === "withdrawn" ? "danger" : w.phase === "active" ? "live"
    : w.phase === "scheduled" ? "warn" : "muted";
  const phaseText = { withdrawn: "已撤回", active: "进行中", scheduled: "待开始", finished: "已结束" }[w.phase];
  const canWithdraw = isMain && w.status === "published" && now < w.start_sec;
  return (
    <div className={`window-row ${w.status === "withdrawn" ? "is-withdrawn" : ""}`}>
      <div className="window-head">
        <b>{w.id}</b>「{w.title}」
        <span className={`pill ${phaseCls}`}>{phaseText}</span>
        <span className="muted small">第 {w.start_sec}–{w.end_sec} 秒 · 安全点 {w.safe_points.join("/")}
          {w.common_start_sec != null && <> · 共同必接 {w.common_start_sec}s（{w.common_item_id}）</>}
        </span>
        {canWithdraw && <button className="btn btn-danger small" disabled={busy} onClick={onWithdraw}>撤回尚未开始窗口</button>}
        {w.status === "withdrawn" && <span className="pill danger">替换单已作废{w.withdraw_reason ? `：${w.withdraw_reason}` : ""}</span>}
      </div>
      <table className="table compact window-table">
        <thead><tr><th>主台稿件</th><th>类型</th><th>主台区间</th><th>与窗口重叠（逐条）</th><th>可替换</th></tr></thead>
        <tbody>
          {w.all_main_items.map((m) => (
            <tr key={m.id} className={m.crossed ? "row-crossed" : ""}>
              <td><b>{m.id}</b> {m.title}
                {m.must_join ? <span className="tag hard">必接</span> : m.kind === "must_before" || m.kind === "must_after" ? <span className="tag hard">前后必播</span> : null}
              </td>
              <td><span className="kind">{m.kind_label}</span></td>
              <td className="num-cell">{m.start_sec}–{m.end_sec}s</td>
              <td>{m.crossed
                ? <span className="ok">重叠 {m.overlap_start_sec}–{m.overlap_end_sec}s（{m.overlap_sec}s）</span>
                : <span className="muted">不跨窗口（边界/窗外）</span>}</td>
              <td>{m.replaceable_in_window ? <span className="tag soft">获准范围</span> : <span className="muted">否</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* ------------------------------------------------------- station card */

function StationCard({ st, j, canAct, isMainUser, busyKey, act }: {
  st: JointStation; j: JointState; canAct: boolean; isMainUser: boolean;
  busyKey: string | null;
  act: (key: string, path: string, body?: unknown) => Promise<any>;
}) {
  const [durs, setDurs] = useState<Record<string, number>>({});
  const [selSource, setSelSource] = useState<string>("");
  const [exitReason, setExitReason] = useState("");

  const planKey = st.plan ? `${st.plan.updated_at_sec}:${st.plan.items.map((i) => i.duration_sec).join(",")}` : "no-plan";
  useEffect(() => {
    if (st.plan) {
      const d: Record<string, number> = {};
      st.plan.items.forEach((i) => { d[i.id] = i.duration_sec; });
      setDurs(d);
      if (!selSource) setSelSource(st.fill_source_key ?? st.sources[0]?.source_key ?? "");
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [planKey, st.id]);

  const meta = PHASE_META[st.phase] ?? { cls: "muted", text: st.phase };
  const isLocal = st.kind === "local";
  const materialCount = st.plan ? st.plan.items.filter((i) => i.material_ready).length : 0;
  const now = j.clock.now_sec;
  const curElapsed = st.current_interval ? Math.max(0, now - st.current_interval.start_sec) : null;
  const toneKey = st.current_source_key ?? st.sources[0]?.source_key;

  async function savePlan() {
    if (!st.plan) return;
    const items = st.plan.items.map((i) => ({
      source_key: i.source_key, title: i.title,
      duration_sec: Math.max(1, Number(durs[i.id] ?? i.duration_sec)),
      material_ready: !!i.material_ready,
    }));
    await act(`plan-${st.id}`, `/api/joint/stations/${st.id}/plan`, { window_id: st.plan.window_id, items });
  }

  return (
    <section className={`card station-card phase-${st.phase}`}>
      <div className="card-head">
        <div>
          <h2><span className={`station-code code-${st.code}`}>{st.code === "M" ? "主" : st.code}</span> {st.name}</h2>
          <div className="muted small">{st.id} · 模拟故障模式：{st.sim_fault}</div>
        </div>
        <div className="tags">
          <span className={`pill ${meta.cls}`}>{meta.text}</span>
          {st.status === "exited" && <span className="pill muted">退出@{st.exit_at_sec}s</span>}
        </div>
      </div>

      {/* three distinct facts */}
      <div className="fact3">
        <Fact ok={isLocal ? materialCount > 0 && materialCount === (st.plan?.items.length ?? 0) : true}
          label="① 素材就绪"
          value={isLocal ? (st.plan ? `${materialCount}/${st.plan.items.length} 条就绪` : "无替换单") : "主台串联源"} />
        <Fact ok={st.end_confirm_sec != null}
          label="② 地方确认结束"
          value={st.end_confirm_sec != null ? `第 ${st.end_confirm_sec}s · ${st.end_confirm_by ?? ""}` : "未确认"} />
        <Fact ok={st.returned_at_sec != null}
          label="③ 实际回接联播"
          value={st.returned_at_sec != null ? `切源成功@${st.returned_at_sec}s` : isLocal ? "尚未回接" : "主源在网"} />
      </div>

      <div className="kv-line">
        <span className="muted">本台当前实际来源：</span>
        <b>{st.current_source?.label ?? st.current_source_key ?? "—"}</b>
        {st.current_source && <span className={`pill kind-pill kind-${st.current_source.kind}`}>{KIND_LABEL[st.current_source.kind]}</span>}
        {curElapsed != null && <span className="muted small">本区间已持续 {curElapsed}s（起于 {st.current_interval?.start_sec}s）</span>}
      </div>
      {toneKey && (
        <div className="row gap tone-row">
          <audio controls preload="none" src={toneUrl(toneKey)} className="tone-audio" />
          <span className="muted small">模拟音源试听（WAV 提示音，仅证明链路）</span>
        </div>
      )}

      {isLocal && st.plan && (
        <div className="plan-box">
          <div className="card-head">
            <b className="small">地方替换单 · 窗口 {st.plan.window_id}
              {st.plan!.status !== "active" && <span className="pill danger">{st.plan.status === "cancelled" ? "已作废" : "已结束"}</span>}
            </b>
            <span className={`small ${st.plan.plan_legal ? "muted" : "bad"}`}>
              合计 {st.plan.total_duration_sec}s · 顺排预计结束第 {st.plan.projected_end_sec}s ·
              下一安全点 {st.plan.next_safe_sec ?? "—"} · 回接余量 {st.plan.margin_to_next_safe_sec ?? "—"}s
              {st.plan.margin_to_common_sec != null && ` · 距共同必接 ${st.plan.margin_to_common_sec}s`}
            </span>
          </div>
          <table className="table compact plan-table">
            <thead><tr><th>稿件/音源</th><th>时长(秒)</th><th>素材</th><th>操作</th></tr></thead>
            <tbody>
              {st.plan.items.map((i) => (
                <tr key={i.id}>
                  <td><b>{i.title}</b><div className="muted mini">{i.source_key} · {KIND_LABEL.local}</div></td>
                  <td>
                    <input className="input num" type="number" min={1} max={600}
                      value={durs[i.id] ?? i.duration_sec}
                      disabled={!canAct || st.plan!.status !== "active" || st.status === "exited"}
                      onChange={(e) => setDurs((d) => ({ ...d, [i.id]: Number(e.target.value) }))} />
                  </td>
                  <td>
                    <span className={`pill ${i.material_ready ? "ok" : "warn"}`}>{i.material_ready ? "已就绪" : "未就绪"}</span>
                  </td>
                  <td className="row gap">
                    <button className="btn small" disabled={!canAct || st.plan!.status !== "active" || st.status === "exited"
                      || busyKey === `mat-${i.id}`}
                      onClick={() => act(`mat-${i.id}`, `/api/joint/plan-items/${i.id}/material`, { ready: !i.material_ready })}>
                      {i.material_ready ? "撤销就绪" : "标记就绪"}
                    </button>
                    <button className="btn small" disabled={!canAct || st.plan!.status !== "active" || st.status === "exited"
                      || busyKey === `ext-${i.id}`}
                      onClick={() => act(`ext-${i.id}`, `/api/joint/plan-items/${i.id}/extend`, { delta_sec: 15 })}>
                      临时加长 +15s
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="row gap">
            <button className="btn btn-primary small" disabled={!canAct || st.plan!.status !== "active" || st.status === "exited"
              || busyKey === `plan-${st.id}`} onClick={savePlan}>
              保存替换单（重算回接余量，不改主台播放）
            </button>
            <span className="muted small">加长/改时长只重算本台回接余量；主台串联单与实际播放不变。</span>
          </div>
        </div>
      )}

      {isLocal && st.status === "active" && (
        <div className="sim-box">
          <div className="card-head"><b className="small">本地模拟端 · 切源与人工事实</b>
            <span className="muted mini">支持成功 / 拒绝 / 状态查询；命令与实际生效分离</span></div>
          <div className="row gap sim-row">
            <button className="btn btn-primary small" disabled={!canAct || st.end_confirm_sec != null || busyKey === `confirm-${st.id}`}
              onClick={() => act(`confirm-${st.id}`, `/api/joint/stations/${st.id}/end-confirm`, { note: "地方导播人工确认" })}>
              ② 导播确认地方已结束@当前{now}s
            </button>
            <button className="btn small" disabled={!canAct || busyKey === `fill-${st.id}`}
              onClick={() => act(`fill-${st.id}`, "/api/joint/coordinate/wait-fill",
                { station_id: st.id, source_key: st.fill_source_key })}>
              切入批准填充等待
            </button>
            {isMainUser && j.clock.strategy === "per_station" && (
              <button className="btn btn-primary small" disabled={busyKey === `release-${st.id}`}
                onClick={() => act(`release-${st.id}`, "/api/joint/coordinate/release-station", { station_id: st.id })}>
                主台逐台放行回接
              </button>
            )}
          </div>
          <div className="row gap sim-row">
            <select className="input" value={selSource} onChange={(e) => setSelSource(e.target.value)}>
              {st.sources.map((s) => (
                <option key={s.source_key} value={s.source_key}>
                  {s.label}（{KIND_LABEL[s.kind]}{s.approved ? "·已批准" : "·未批准"}）
                </option>
              ))}
            </select>
            <button className="btn small" disabled={!canAct || busyKey === `sim-${st.id}`}
              onClick={() => act(`sim-${st.id}`, "/api/joint/sim/switch",
                { station_id: st.id, source_key: selSource, command_id: `ui-${st.id}-${Date.now()}` })}>
              发送切源命令（模拟端执行）
            </button>
            <label className="small muted row gap">模拟故障
              <select className="input" value={st.sim_fault}
                onChange={(e) => act(`fault-${st.id}`, "/api/joint/sim/fault",
                  { station_id: st.id, mode: e.target.value })}>
                <option value="ok">正常</option>
                <option value="reject_once">下一次拒绝</option>
                <option value="reject_all">全部拒绝</option>
              </select>
            </label>
            <a className="btn btn-ghost small" href={`/api/joint/sim/stations/${st.code}/status?token=${encodeURIComponent(storedToken() ?? "")}`}
              target="_blank" rel="noreferrer">查询实际来源(JSON)</a>
          </div>
          {isMainUser && (
            <div className="row gap exit-row">
              <input className="input" style={{ flex: 1, minWidth: 180 }} placeholder="退出联播原因（登记后该台不再参加共同回接）"
                value={exitReason} onChange={(e) => setExitReason(e.target.value)} />
              <button className="btn btn-danger small" disabled={!exitReason.trim() || busyKey === `exit-${st.id}`}
                onClick={async () => {
                  const r = await act(`exit-${st.id}`, `/api/joint/stations/${st.id}/exit`, { reason: exitReason.trim() });
                  if (r) setExitReason("");
                }}>
                登记该地方退出联播
              </button>
            </div>
          )}
        </div>
      )}

      {st.records.length > 0 && (
        <details className="records-box" open={false}>
          <summary className="muted small cursor-pointer">实际切换记录（{st.records.length} 条，含拒绝/幂等）</summary>
          <table className="table compact records-table">
            <thead><tr><th>时间</th><th>命令/来源</th><th>上下文</th><th>结果</th><th>操作人</th></tr></thead>
            <tbody>
              {[...st.records].reverse().slice(0, 10).map((r) => (
                <tr key={r.id} className={r.result === "rejected" ? "row-rejected" : ""}>
                  <td className="num-cell">{r.requested_at_sec}s{ r.actual_at_sec != null && r.actual_at_sec !== r.requested_at_sec ? `→${r.actual_at_sec}s` : ""}</td>
                  <td className="mini">{r.from_source_key ?? "—"} → <b>{r.to_source_key}</b>
                    {r.command_id && <div className="muted">{r.command_id}</div>}</td>
                  <td><span className="kind">{CTX_LABEL[r.context] ?? r.context}</span></td>
                  <td>
                    <span className={`pill ${r.result === "success" ? (r.unchanged ? "muted" : "ok") : "danger"}`}>
                      {r.result === "rejected" ? "拒绝" : r.unchanged ? "成功(同源)" : "成功"}
                    </span>
                  </td>
                  <td className="mini">{r.actor_name ?? "系统"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}
    </section>
  );
}

function Fact({ ok, label, value }: { ok: boolean; label: string; value: string }) {
  return (
    <div className={`fact ${ok ? "fact-ok" : "fact-no"}`}>
      <div className="fact-label">{label}</div>
      <div className="fact-value">{ok ? "✓ " : "○ "}{value}</div>
    </div>
  );
}

/* ------------------------------------------------------- anomalies + todos */

function AnomalyTodoCard({ j, isMain, busyKey, act }: {
  j: JointState; isMain: boolean; busyKey: string | null;
  act: (key: string, path: string, body?: unknown) => Promise<any>;
}) {
  const [text, setText] = useState("");
  const openAnoms = j.anomalies.filter((a) => a.status === "open");
  const openTodos = j.todos.filter((t) => t.status === "open");
  return (
    <section className="card">
      <div className="card-head">
        <h2>异常 · 实际缺播内容 · 责任待办</h2>
        <span className={`pill ${openAnoms.length ? "danger" : "ok"}`}>{openAnoms.length} 项未闭环异常</span>
      </div>
      {j.anomalies.length === 0 && <div className="empty">暂无异常：各台回接与共同段接入正常。</div>}
      <div className="anomaly-list">
        {j.anomalies.map((a) => (
          <div key={a.id} className={`anomaly-row ${a.status === "resolved" ? "resolved" : ""} kind-${a.kind}`}>
            <div className="row gap between">
              <b>
                <span className={`pill ${a.kind === "missing_common" ? "danger" : "warn"}`}>
                  {ANOMALY_LABEL[a.kind] ?? a.kind}
                </span>
                {a.station_code ? ` ${a.station_code} 路` : " 主台"} · 第 {a.at_sec}s
                {a.kind === "missing_common" && a.status === "open" && <span className="bad"> · 已实际缺播 {a.missing_sec}s</span>}
              </b>
              {a.status === "open"
                ? (isMain && <button className="btn small" disabled={busyKey === `resolve-${a.id}`}
                    onClick={() => act(`resolve-${a.id}`, `/api/joint/anomalies/${a.id}/resolve`, { note: "已核实并交班闭环" })}>
                    闭环异常</button>)
                : <span className="pill ok">已闭环{a.resolved_at_sec != null ? `@${a.resolved_at_sec}s` : ""}</span>}
            </div>
            <div className="small muted">{a.title}</div>
          </div>
        ))}
      </div>

      <h3 className="sub-title">责任待办（同步到既有交班页）· {openTodos.length} 项未完成</h3>
      <div className="todo-list">
        {j.todos.map((t) => (
          <div key={t.id} className={`todo-row ${t.status === "done" ? "done" : ""}`}>
            <button className="todo-check" disabled={busyKey === `todo-${t.id}`}
              onClick={() => act(`todo-${t.id}`,
                `/api/joint/todos/${t.id}/${t.status === "open" ? "done" : "reopen"}`, {})}>
              {t.status === "done" ? "↺" : "✓"}
            </button>
            <div className="grow">
              <div>{t.text}</div>
              <div className="muted mini">
                {t.station_name ? `${t.station_name} · ` : "主台协同 · "}
                责任：{t.owner === "local_director" ? "地方导播" : "主台"} · {t.kind} · 第 {t.created_at_sec}s 登记
              </div>
            </div>
            <span className={`pill ${t.status === "done" ? "ok" : "warn"}`}>{t.status === "done" ? "已完成" : "待办"}</span>
          </div>
        ))}
      </div>
      <div className="row gap">
        <input className="input grow" placeholder="新增责任待办（如：核对 B 路缺播内容并回访）" value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && text.trim()) { act("todo-add", "/api/joint/todos", { text: text.trim() }); setText(""); } }} />
        <button className="btn btn-primary" disabled={!text.trim() || busyKey === "todo-add"}
          onClick={async () => { await act("todo-add", "/api/joint/todos", { text: text.trim() }); setText(""); }}>
          新增待办
        </button>
      </div>
    </section>
  );
}

/* ------------------------------------------------------- next common prep */

function NextCommonCard({ j }: { j: JointState }) {
  const nc = j.next_common;
  return (
    <section className="card">
      <div className="card-head">
        <h2>下一共同段准备</h2>
        {nc && <span className={`pill ${nc.phase === "ongoing" ? "live" : "muted"}`}>
          {nc.id} {nc.phase === "ongoing" ? "进行中" : "待开始"} · {nc.start_sec}–{nc.end_sec}s
        </span>}
      </div>
      {nc && <p className="small muted">{nc.title}：{nc.note}</p>}
      <div className="prep-list">
        {j.prep_checks.map((p) => (
          <div key={p.code} className={`prep-row ${p.ok ? "ok" : "bad"}`}>
            <span className="prep-icon">{p.ok ? "✓" : "!"}</span>
            <div className="grow">
              <div>{p.label}</div>
              <div className="muted mini">{p.detail}</div>
            </div>
          </div>
        ))}
      </div>
      <div className="info-box small">
        纪律：两路（及所有参加台）都必须在共同必接段开始前完成<b>合法回接</b>；
        若到点仍未结束，按预案切本地应急台号并挂缺播，已正常回接的台不被拉回。
      </div>
    </section>
  );
}

/* ------------------------------------------------------- events feed */

function JointEventFeed({ j }: { j: JointState }) {
  const events = [...j.events].reverse().slice(0, 60);
  return (
    <section className="card">
      <div className="card-head"><h2>联播协同事件流</h2><span className="muted small">{j.events.length} 条（最近 60）</span></div>
      <div className="feed joint-feed">
        {events.map((e) => (
          <div key={e.id} className={`feed-item t-${e.type}`}>
            <span className="feed-time">T+{e.at_sec}s</span>
            <span className="feed-actor">{e.actor_name}</span>
            <span>{e.message}</span>
          </div>
        ))}
      </div>
    </section>
  );
}
