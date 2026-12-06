import { useEffect, useState } from "react";
import { api } from "../api";
import type { User } from "../types";

const ROLE_HINT: Record<string, string> = {
  producer: "编排串联单、批准恢复方案、退回稿件",
  reporter: "提交稿件、标记音源就绪、查看退回意见",
  host: "确认提纲、压缩后重新确认提纲",
  director: "开始/结束播出、暂停时钟、记录实际",
};

const ID_HINT: Record<string, string> = {
  "jmain-1": "联播协同·主台：发布窗口、选择回接策略、共同放行、撤回窗口、闭环异常",
  "jdir-a": "联播协同·东海 A 台导播：替换单编排、素材就绪、确认结束、本地切源模拟",
  "jdir-b": "联播协同·西江 B 台导播：替换单编排、素材就绪、确认结束、本地切源模拟",
};

export default function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [users, setUsers] = useState<User[]>([]);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api<{ users: User[] }>("/api/users")
      .then((r) => setUsers(r.users))
      .catch((e) => setErr(e.message));
  }, []);

  return (
    <div className="login card">
      <div className="login-head">
        <h1>广播直播编务协作台</h1>
        <p>午间新闻 12:00 档 · 12:12 整点联播硬点前收口</p>
        <p>新增「联播协同」：主台 + 东海 A / 西江 B 两地方台，窗口插播、秒级时间模拟、双策略回接与缺播守卫。</p>
        <p className="muted">选择演示身份进入。本应用不连接真实电台设备，音源为本地模拟。</p>
      </div>
      {err && <div className="login-error">{err}</div>}
      <div className="login-grid">
        {users.map((u) => (
          <button key={u.id} className={`login-user role-${u.role}`} onClick={() => onLogin(u)}>
            <span className="lu-name">
              {u.name} <em>{u.title}</em>
            </span>
            <span className="lu-hint">{ID_HINT[u.id] ?? ROLE_HINT[u.role]}</span>
            <span className="lu-id">{u.id}</span>
          </button>
        ))}
        {users.length === 0 && !err && <div className="muted">正在加载演示账号…</div>}
      </div>
      <div className="login-foot muted">
        令牌保存在本机，可随时切换身份；同一时间只有一个节目、一个正式在播段。
      </div>
    </div>
  );
}
