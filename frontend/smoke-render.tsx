/* 前端运行时渲染冒烟（无 Chromium 环境下用 jsdom + react-dom/client）。
 * 用法：
 *   tsx smoke-render.tsx joint /tmp/joint-fixture-seed.json
 *   tsx smoke-render.tsx joint /tmp/joint-fixture-incident.json
 *   tsx smoke-render.tsx app
 */
import { JSDOM } from "jsdom";
import React from "react";
import { createRoot } from "react-dom/client";

const mode = process.argv[2];
const fixturePath = process.argv[3];
const expectArgs = process.argv.slice(4);
const failures: string[] = [];
const consoleErrors: string[] = [];

const dom = new JSDOM("<!doctype html><html><body><div id='root'></div></body></html>", {
  url: "http://localhost:8000/",
  pretendToBeVisual: true,
});
const w = dom.window as unknown as Record<string, any>;
(globalThis as any).window = dom.window;
(globalThis as any).document = dom.window.document;
Object.defineProperty(globalThis, "navigator", { value: dom.window.navigator, configurable: true });
(globalThis as any).localStorage = dom.window.localStorage;
(globalThis as any).HTMLElement = dom.window.HTMLElement;
(globalThis as any).HTMLInputElement = dom.window.HTMLInputElement;
(globalThis as any).HTMLSelectElement = dom.window.HTMLSelectElement;
(globalThis as any).HTMLButtonElement = dom.window.HTMLButtonElement;
(globalThis as any).Node = dom.window.Node;
(globalThis as any).getComputedStyle = dom.window.getComputedStyle;

const originalError = console.error;
console.error = (...args: unknown[]) => {
  const msg = args.map((a) => (typeof a === "string" ? a : (a as Error)?.message ?? "")).join(" ");
  if (!msg.includes("Warning:") && !msg.includes("React will try to recreate")) consoleErrors.push(msg);
  originalError.call(console, ...args);
};
dom.window.addEventListener("error", (e) => failures.push(`window error: ${(e as ErrorEvent).message}`));

async function main() {
  if (mode === "app") {
    (globalThis as any).fetch = async (url: string) => {
      if (String(url).includes("/api/users")) {
        return new Response(JSON.stringify({ users: [
          { id: "jmain-1", name: "梁铮", role: "director", title: "主台协同导播", token: "jmain-token" },
          { id: "jdir-a", name: "周岚", role: "director", title: "东海A台导播", token: "ja-token" },
        ] }), { status: 200, headers: { "Content-Type": "application/json" } });
      }
      return new Response("{}", { status: 200 });
    };
    const { default: App } = await import("./src/App");
    const container = document.getElementById("root")!;
    createRoot(container).render(React.createElement(App));
    await new Promise((r) => setTimeout(r, 600));
    const text = container.textContent ?? "";
    for (const want of ["广播直播编务协作台", "梁铮", "周岚", "联播协同"]) {
      if (!text.includes(want)) failures.push(`App 渲染缺少文本: ${want}`);
    }
  } else {
    const fixture = JSON.parse(await import("node:fs/promises").then((fs) => fs.readFile(fixturePath!, "utf8")));
    (globalThis as any).fetch = async (url: string) => {
      if (String(url).includes("/api/joint/state")) {
        return new Response(JSON.stringify(fixture), { status: 200, headers: { "Content-Type": "application/json" } });
      }
      return new Response("{}", { status: 200 });
    };
    const { default: JointDesk } = await import("./src/components/JointDesk");
    const container = document.getElementById("root")!;
    const run = async () => null;
    createRoot(container).render(React.createElement(JointDesk, { run }));
    await new Promise((r) => setTimeout(r, 800));
    const text = container.textContent ?? "";
    for (const want of expectArgs) {
      if (!text.includes(want)) failures.push(`JointDesk 渲染缺少文本: ${want}`);
    }
    // Every station card should render its timeline bars (divs with tl-bar)
    const bars = container.querySelectorAll(".tl-bar").length;
    if (bars < 10) failures.push(`时间轴条带数量过少: ${bars}`);
    const cards = container.querySelectorAll(".station-card").length;
    if (cards !== 3) failures.push(`台站卡片数量应为 3，实际 ${cards}`);
  }

  // Give React a tick to flush any delayed errors
  await new Promise((r) => setTimeout(r, 200));
  const realErrors = consoleErrors.filter((m) => /Uncaught|TypeError|ReferenceError|Cannot read|is not a function|Failed to/.test(m));
  if (realErrors.length) failures.push(...realErrors.slice(0, 5).map((m) => `console error: ${m.slice(0, 300)}`));

  if (failures.length) {
    console.log("SMOKE_FAIL", mode, fixturePath ?? "");
    failures.forEach((f) => console.log("  ✗", f));
    process.exit(1);
  }
  console.log(`SMOKE_OK ${mode} ${fixturePath ?? ""} (tl-bars=${dom.window.document.querySelectorAll(".tl-bar").length})`);
  process.exit(0);
}

main().catch((e) => { console.error(e); process.exit(1); });
