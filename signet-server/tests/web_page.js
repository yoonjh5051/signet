// web/app.js 를 가짜 DOM 과 가짜 API 서버로 돌려 알림 화면을 본다. test_web.py 가 부른다: node web_page.js <app.js>
// 테스트마다 {이름: 값} 을 JSON 한 줄로 낸다.
"use strict";
const fs = require("fs"), vm = require("vm");

function El(tag) { this.tag = tag; this.kids = []; this.attr = {}; this.on = {}; this.style = {}; this.value = ""; }
El.prototype = {
  appendChild(c) { this.kids.push(c); return c; },
  addEventListener(k, f) { this.on[k] = f; },
  setAttribute(k, v) { this.attr[k] = v; },
  getAttribute(k) { return this.attr[k]; },
  replaceChildren(...a) { this.kids = a.flat().filter(Boolean); },
  querySelectorAll() { return []; }, focus() {}, remove() {},
};
const all = (e, f, out = []) => { if (e && e.kids) { if (f(e)) out.push(e); e.kids.forEach(k => all(k, f, out)); } return out; };
const text = e => (e.textContent || "") + (e.text || "") + (e.kids || []).map(text).join("|");
const app = new El("div"), polls = [];
const count = t => text(app).split(t).length - 1;
const button = t => all(app, e => e.tag === "button" && (e.textContent === t || (e.kids || []).some(k => k.text === t)))[0];
const reply = (status, body) => ({ ok: status < 300, status, json: () => Promise.resolve(body), headers: { get: () => null } });
const ev = (id, title) => ({ id, type: "deploy_started", title, at: new Date().toISOString(), severity: "critical" });
const wait = ms => new Promise(r => setTimeout(r, ms));
// 정해진 시간이 아니라 그 일이 일어날 때까지 기다린다. 느린 러너에서는 첫 그리기만으로 수십 ms 가 지난다
async function until(what, ok) {
  for (const t = Date.now(); !ok(); await wait(5)) if (Date.now() - t > 10000) throw new Error(what + " 을 기다리다 끝남. 화면: " + text(app).slice(0, 300));
}

let refuse = process.argv[3] === "drop" ? "drop" : "502";       // 첫 로그아웃은 서버에 닿지 않는다
let me = { account: "boss", role: "admin" };
// "flaky": 처음 묻는 것마다 한 번씩 실패한다(502 와 끊김을 번갈아). 실패한 것이 화면에 남지 않는지 본다
const flaky = process.argv[3] === "flaky", asked = {}, urls = [];
const status = { stacks: [{ name: "shop", state: "idle", in_sync: true, watch_error: { since: "2026-12-24T00:00:00Z", reason: "WATCH-REASON" } }] };
function fetch(url) {
  const u = url.replace("/ops/v1", "");
  if (flaky) {
    urls.push(u);
    const k = u.split("?")[0];
    asked[k] = (asked[k] || 0) + 1;
    if (k !== "/web/me" && asked[k] === 1) return k === "/signers" || k === "/deploys/1-a" ? Promise.reject(new Error("끊김")) : Promise.resolve(reply(502, {}));
    if (k === "/deploys") return Promise.resolve(reply(200, { deploys: [{ id: "1-a", stack: "shop", result: "succeeded" }] }));
    if (k === "/deploys/1-a") return Promise.resolve(reply(200, { log: "LOG-TEXT" }));
    if (k === "/signers") return Promise.resolve(reply(200, { signers: [{ principal: "KEY-NAME" }] }));
  }
  if (u === "/web/me") return Promise.resolve(me ? reply(200, me) : reply(401, {}));
  if (u === "/web/login") { me = { account: "bob", role: "viewer" }; return Promise.resolve(reply(200, {})); }
  if (u === "/web/logout" && refuse) return refuse === "drop" ? Promise.reject(new Error("끊김")) : Promise.resolve(reply(502, {}));
  if (u === "/web/logout") { me = null; return Promise.resolve(reply(200, {})); }
  if (u.startsWith("/events?tail")) return Promise.resolve(reply(200, { events: [ev("000010", "FIRST")], cursor: "000010" }));
  if (u.startsWith("/events")) return new Promise((yes, no) => polls.push({ who: me.account, yes, no }));
  return Promise.resolve(reply(200, status));
}
const ctx = {
  document: { getElementById: () => app, createElement: t => new El(t), createTextNode: t => ({ text: t }), addEventListener() {}, hidden: false },
  window: { scrollY: 0, scrollTo() {} }, location: { hash: "#events" }, history: { replaceState() {} },
  fetch, setTimeout: flaky ? (f, ms) => setTimeout(f, ms / 100) : setTimeout, clearTimeout, console, Date, Promise, JSON, isNaN, encodeURIComponent, decodeURIComponent,
};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[2], "utf8"), ctx);

async function flakyPage() {
  const got = {}, tab = t => button(t).on.click();
  await until("화면", () => button("개요"));
  tab("개요");
  await until("상태 실패 안내", () => count("상태를 불러오지 못했습니다"));
  await until("다시 받은 상태", () => count("WATCH-REASON"));
  got.err = count("상태를 불러오지 못했습니다");
  tab("알림");
  got.early = count("알림 없음");                      // 아직 받지 못한 것을 없다고 하지 않는다
  await until("지난 알림", () => count("FIRST"));
  got.first = urls.filter(u => u.startsWith("/events")).slice(0, 2).map(u => u.split("&")[0]);
  for (const [name, lost, ok] of [["배포", "불러오지 못했습니다", "shop"], ["서명 키", "불러오지 못했습니다", "KEY-NAME"]]) {
    tab(name);
    await until(name + " 실패 안내", () => count(lost));
    tab(name);
    await until(name, () => count(ok));
  }
  tab("배포");
  const row = () => all(app, e => e.tag === "tr" && e.className === "click")[0];
  await until("배포 줄", row);
  row().on.click();
  await until("로그 실패 안내", () => count("로그를 불러올 수 없습니다"));
  row().on.click();
  row().on.click();
  await until("로그", () => count("LOG-TEXT"));
  console.log(JSON.stringify(got));
  process.exit(0);
}

(flaky ? flakyPage : async () => {
  const got = {};
  await until("첫 조회", () => polls.length);
  // 알림 탭을 켜 둔 채 새 알림이 온다
  polls.shift().yes(reply(200, { events: [ev("000011", "NEW")], cursor: "000011" }));
  await until("다음 조회", () => polls.length);
  got.drawn = count("NEW");
  button("개요").on.click();
  got.watch = count("WATCH-REASON");
  got.badge = [count("확인 불가"), count("0 / 1")];         // 새 커밋을 받지 못하는 스택은 최신으로 세지 않는다
  button("알림").on.click();
  // 기다리는 조회를 둔 채 로그아웃하고 다른 계정으로 들어간다. 앞 조회는 뒤늦게 답하거나 끊긴다
  const old = polls.shift();
  button("로그아웃").on.click();
  await until("로그아웃 실패 안내", () => count("로그아웃하지 못했습니다"));
  got.still = !!button("로그아웃");
  refuse = null;
  button("로그아웃").on.click();
  const form = () => all(app, e => e.tag === "form")[0];
  await until("로그인 화면", form);
  form().on.submit({ preventDefault() {} });
  await until("새 계정의 조회", () => polls.length);
  if (process.argv[3] === "drop") old.no(new Error("끊김"));
  else old.yes(reply(200, { events: [ev("000012", "BOSS-ONLY")], cursor: "000012" }));
  await wait(30);
  got.polls = polls.map(p => p.who);
  polls.splice(0).forEach(p => p.yes(reply(200, { events: [ev("000013", "SAME")], cursor: "000013" })));
  await until("새 계정의 다음 조회", () => polls.length);
  Object.assign(got, { old: count("BOSS-ONLY") + count("NEW"), same: count("SAME"), after: polls.map(p => p.who) });
  console.log(JSON.stringify(got));
  process.exit(0);
})().catch(e => { console.error(e); process.exit(1); });
