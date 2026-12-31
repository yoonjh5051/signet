/* signet 기본 웹 화면.
 *
 * 서버가 준 글자(커밋 제목, 이벤트 설명, 배포 로그, 스택 이름)는 저장소에 push 할 수 있는 사람이 정하는 값이다.
 * 그래서 화면에는 전부 글자 그대로(textContent)만 넣는다. 마크업으로 풀어 넣는 길을 쓰지 않는다.
 */
(function () {
  "use strict";

  var API = "/ops/v1";
  var root = document.getElementById("app");
  var S = { me: null, tab: "overview", status: null, deploys: null, events: [], signers: null, accounts: null, repos: null,
            open: null, detail: {}, cursor: "", live: false, asking: null, busy: {}, err: null, unseen: 0, lost: {} };
  var timers = { status: 0, events: 0 };

  // ── 작은 도구 ──
  function h(tag, attrs) {
    var el = document.createElement(tag), i, k, c;
    for (k in attrs || {}) {
      if (attrs[k] === null || attrs[k] === undefined || attrs[k] === false) continue;
      if (k === "class") el.className = attrs[k];
      else if (k === "text") el.textContent = attrs[k];
      else if (k.slice(0, 2) === "on") el.addEventListener(k.slice(2), attrs[k]);
      else el.setAttribute(k, attrs[k] === true ? "" : attrs[k]);
    }
    for (i = 2; i < arguments.length; i++) {
      c = arguments[i];
      if (c === null || c === undefined || c === false) continue;
      if (Array.isArray(c)) c.forEach(function (x) { if (x) el.appendChild(typeof x === "string" ? document.createTextNode(x) : x); });
      else el.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    }
    return el;
  }
  function known(v, unit) { return v === null || v === undefined ? "알 수 없음" : v + unit; }
  function sha(s) { return s ? String(s).slice(0, 7) : "–"; }
  function ago(iso) {
    if (!iso) return "–";
    var s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
    if (isNaN(s)) return "–";
    if (s < 60) return "방금";
    if (s < 3600) return Math.floor(s / 60) + "분 전";
    if (s < 86400) return Math.floor(s / 3600) + "시간 전";
    if (s < 86400 * 30) return Math.floor(s / 86400) + "일 전";
    return new Date(iso).toLocaleDateString("ko-KR");
  }
  function clock(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    return isNaN(d) ? "" : d.toLocaleString("ko-KR", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }
  function secs(n) {
    if (typeof n !== "number") return "";
    return n < 60 ? n + "초" : Math.floor(n / 60) + "분 " + (n % 60) + "초";
  }
  function safeUrl(u) { return typeof u === "string" && /^https:\/\/[A-Za-z0-9.-]+(?::[0-9]+)?(?:\/[^\s"'<>]*)?$/.test(u) ? u : null; }

  // 로그인이 바뀌면 올라간다. 앞 로그인의 요청이 뒤늦게 답을 받으면 버린다(다음 계정의 화면에 섞이지 않게).
  var login = 0;
  function api(method, path, body) {
    var mine = login, gone = function () { return new Promise(function () {}); };
    var opt = { method: method, credentials: "same-origin", cache: "no-store", headers: {} };
    if (method === "POST") {
      opt.headers["Content-Type"] = "application/json";
      opt.headers["X-Signet-Web"] = "1";
      opt.body = JSON.stringify(body || {});
    }
    return fetch(API + path, opt).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (mine !== login) return gone();
        if (r.status === 401 && path !== "/web/login") { signedOut(); }
        return { ok: r.ok, status: r.status, data: j, retry: r.headers.get("Retry-After") };
      });
    }).catch(function (e) {
      if (mine !== login) return gone();
      throw e;
    });
  }

  var toastBox = h("div", { class: "toasts", role: "status" });
  function toast(text, bad) {
    var t = h("div", { class: "toast" + (bad ? " bad" : ""), text: text });
    toastBox.appendChild(t);
    setTimeout(function () { t.remove(); }, bad ? 6000 : 3500);
  }

  var WORDS = {
    invalid_credentials: "아이디 또는 비밀번호가 올바르지 않습니다.",
    otp_required: "인증 코드를 입력하세요.",
    otp_invalid: "인증 코드가 올바르지 않습니다.",
    otp_setup_required: "OTP 설정이 필요합니다.",
    rate_limited: "로그인 시도 횟수를 초과했습니다. 10분 후 다시 시도하세요.",
    otp_locked: "인증 코드 입력이 잠겼습니다. 잠시 후 다시 시도하세요.",
    forbidden: "권한이 없습니다.",
    weak_password: "비밀번호는 10자 이상이어야 합니다.",
    invalid_name: "이름 형식이 올바르지 않습니다.",
    invalid_role: "역할을 선택하세요.",
    invalid_token: "토큰 형식이 올바르지 않습니다.",
    invalid_repo: "저장소를 선택하세요.",
    invalid_branch: "브랜치 이름이 올바르지 않습니다.",
    self: "자기 계정에는 할 수 없습니다.",
    session_required: "세션이 만료되었습니다.",
    not_found: "지원하지 않는 기능입니다."
  };
  function word(res) { return WORDS[res.data && res.data.error] || "요청 실패 (" + res.status + ")"; }

  // ── 로그인 ──
  function signedOut() {
    if (!S.me) return;
    login++;
    S.me = null; S.status = null; S.deploys = null; S.events = []; S.cursor = "";
    S.signers = null; S.detail = {}; S.open = null; S.unseen = 0; S.err = null; S.live = false; S.lost = {};
    clearTimeout(timers.status); clearTimeout(timers.events);
    draw();
  }
  function loginView() {
    var needOtp = false, err = h("div", { class: "error", role: "alert" });
    var user = h("input", { name: "username", autocomplete: "username", autocapitalize: "none", spellcheck: "false", required: true });
    var pass = h("input", { name: "password", type: "password", autocomplete: "current-password", required: true });
    var otp = h("input", { name: "otp", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "7", placeholder: "6자리" });
    var otpField = h("label", { class: "field", hidden: true }, h("span", { text: "인증 코드" }), otp);
    var keep = h("input", { type: "checkbox", name: "remember" });
    var keepField = h("label", { class: "check", hidden: true }, keep, h("span", { text: "이 브라우저에서 OTP 요구 안 함 (30일)" }));
    var go = h("button", { class: "btn primary", type: "submit", text: "로그인" });
    var form = h("form", { onsubmit: function (e) {
      e.preventDefault();
      go.disabled = true; err.textContent = "";
      var body = { username: user.value.trim(), password: pass.value };
      if (needOtp && otp.value.trim()) { body.otp = otp.value.trim(); if (keep.checked) body.remember = true; }
      api("POST", "/web/login", body).then(function (res) {
        go.disabled = false;
        if (res.ok) return boot();
        if (res.data.error === "otp_required") {
          needOtp = true; otpField.hidden = false; keepField.hidden = false; otp.focus();
          err.textContent = "";
          return;
        }
        err.textContent = word(res);
        if (res.data.error === "otp_invalid") { otp.value = ""; otp.focus(); }
      }).catch(function () { go.disabled = false; err.textContent = "서버에 연결할 수 없습니다."; });
    } },
      h("h1", { text: "Signet" }),
      h("label", { class: "field" }, h("span", { text: "아이디" }), user),
      h("label", { class: "field" }, h("span", { text: "비밀번호" }), pass),
      otpField, keepField, err, go);
    setTimeout(function () { user.focus(); }, 0);
    return h("div", { class: "login" }, form);
  }

  // ── 불러오기 ──
  function loadStatus() {
    clearTimeout(timers.status);
    if (!S.me) return;
    api("GET", "/status").then(function (res) {
      if (!S.me) return;
      var first = !S.status;
      if (res.ok) { S.status = res.data; S.err = null; }
      else S.err = res.status === 503 ? "상태를 불러오는 중입니다." : "상태를 불러오지 못했습니다. " + word(res);
      if ((S.tab === "overview" || first) && !S.asking) draw();
    }).catch(function () { S.err = "서버에 연결할 수 없습니다."; if (S.tab === "overview") draw(); })
      .then(function () { timers.status = setTimeout(loadStatus, 30000); });
  }
  function loadDeploys() {
    api("GET", "/deploys?limit=50").then(function (res) {
      S.lost.deploys = !res.ok;
      if (res.ok) S.deploys = res.data.deploys || [];
    }).catch(function () { S.lost.deploys = true; }).then(function () { if (S.me && S.tab === "deploys") draw(); });
  }
  function loadSigners() {
    api("GET", "/signers").then(function (res) {
      S.lost.signers = !res.ok;
      if (res.ok) S.signers = res.data;
    }).catch(function () { S.lost.signers = true; }).then(function () { if (S.me && S.tab === "signers") draw(); });
  }
  function loadDetail(id) {
    api("GET", "/deploys/" + encodeURIComponent(id)).then(function (res) {
      S.detail[id] = res.ok ? res.data : { error: true };
    }).catch(function () { S.detail[id] = { error: true }; })
      .then(function () { if (S.me && S.tab === "deploys" && S.open === id) draw(); });
  }
  // 알림: 탭 하나에 연결 하나. 처음에는 최근 것을 한 번 받고, 그다음부터 새 것을 기다린다.
  function pollEvents(first) {
    clearTimeout(timers.events);
    if (!S.me) return;
    var q = first ? "/events?tail=1&limit=100" : "/events?since=" + encodeURIComponent(S.cursor) + "&wait=25";
    var started = Date.now();
    api("GET", q).then(function (res) {
      if (!S.me) return;
      if (!res.ok) throw new Error("events");
      var evs = res.data.events || [], wasLive = S.live, unseen = S.unseen;
      if (res.data.cursor) S.cursor = res.data.cursor;
      if (evs.length) {
        S.events = evs.slice().reverse().concat(S.events).slice(0, 300);
        if (!first) {
          if (S.tab !== "events") S.unseen += evs.filter(function (e) { return e.severity === "critical"; }).length;
          loadStatus();
          if (S.deploys) loadDeploys();
        }
      }
      S.live = true;
      if (!first) evs.forEach(function (e) {        // 거부된 요청은 바로 알린다
        if (/_rejected$/.test(e.type || "") && e.type !== "deploy_rejected") toast((e.title || "요청 거부") + (e.detail ? ": " + e.detail : ""), true);
      });
      // 알림 탭은 새 알림이 오거나 "재연결 중"이 풀리면 다시 그린다. 다른 탭은 메뉴의 개수가 바뀔 때만
      if (S.tab === "events" ? first || evs.length || !wasLive : S.unseen !== unseen) draw();
      // 바로 빈 응답이 오면(기다리는 자리가 찼을 때) 1초 쉰다
      timers.events = setTimeout(pollEvents, !evs.length && Date.now() - started < 1000 ? 1000 : 0);
    }).catch(function () {
      S.live = false;
      if (S.tab === "events") draw();
      // 처음 것을 받지 못했으면 다시 처음 것을 받는다. 위치 없이 이어 물으면 서버는 지난 알림을 주지 않는다
      timers.events = setTimeout(function () { pollEvents(!S.cursor); }, 8000);
    });
  }

  // ── 그리기 ──
  var STATE = {
    idle: ["최신", "ok"], deploying: ["배포 중", "info run"], pending: ["대기", "info"], paused: ["일시정지", "warn"],
    failed: ["실패", "bad"], rejected: ["거부", "bad"], skipped: ["건너뜀", "warn"], waiting_repo: ["저장소 대기", "idle"],
    waiting_approval: ["승인 대기", "warn"], unseen: ["확인 불가", "bad"]
  };
  var RESULT = { succeeded: ["성공", "ok"], failed: ["실패", "bad"], rejected: ["거부", "bad"], skipped: ["건너뜀", "warn"], observed: ["감지", "idle"] };
  function badge(map, key) {
    var m = map[key] || [key || "알 수 없음", "idle"];
    return h("span", { class: "badge " + m[1], text: m[0] });
  }

  function stackRow(st) {
    var sig = st.signature || {}, ci = st.ci || {}, last = st.last_deploy || {}, name = st.name;
    var url = safeUrl(st.url);
    var sigEl = !st.github_tip ? null :
      sig.status === "valid" ? h("span", { class: "sig ok", text: "서명 " + (sig.principal || "") }) :
      h("span", { class: "sig bad", text: sig.status === "none" ? "서명 없음" : (sig.note || "미등록 키") });
    var ciText = { passed: "통과", failed: "실패", pending: "진행 중", none: "없음", unknown: "확인 불가" }[ci.state];
    var why = (st.state === "failed" || st.state === "rejected" || st.state === "skipped") && last.reason
      ? (last.failed_step ? last.failed_step + " · " : "") + last.reason
      : st.state === "paused" && st.paused ? (st.paused.reason || "사유 없음") + " · " + (st.paused.by || "")
      : st.state === "waiting_approval" && st.approval ? (st.approval.approvers ? "승인자 " + st.approval.approvers.join(", ") : "관리자 승인 필요") +
        (st.approval.since ? " · " + ago(st.approval.since) : "") : null;

    return h("tr", null,
      h("td", null,
        h("div", { class: "name" }, url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: name }) : name,
          st.group ? h("span", { class: "tag", text: st.group }) : null,
          st.mode !== "enforce" ? h("span", { class: "tag", text: "관찰" }) : null),
        h("div", { class: "line2 mono repo", text: (st.host ? st.host + "/" : "") + (st.repo || "") + " @ " + (st.branch || "") })),
      h("td", { "data-label": "상태" }, badge(STATE, st.state === "idle" && st.watch_error ? "unseen" : st.state),       // 새 커밋을 받지 못하면 최신인지 알 수 없다
        st.watch_error ? h("div", { class: "line2 sig bad", text: ago(st.watch_error.since) + "부터 새 커밋을 받지 못함" }) : null, why ? h("div", { class: "line2", text: why }) : null),
      h("td", { "data-label": "마지막 커밋" },
        h("div", null, h("span", { class: "mono", text: sha(st.github_tip) }), " ", sigEl),
        h("div", { class: "line2 subject", title: st.github_tip_subject || "", text: st.github_tip_subject || "" })),
      h("td", { "data-label": "CI", class: "nowrap" }, ciText ? h("span", { class: ci.state === "failed" ? "sig bad" : "", text: ciText }) : h("span", { class: "muted", text: "–" })),
      h("td", { "data-label": "배포본", class: "nowrap" },
        h("div", { class: "mono", text: sha(st.deployed_commit) }),
        h("div", { class: "line2", text: st.deployed_at ? ago(st.deployed_at) : "" })));
  }

  function overview() {
    var s = S.status;
    if (!s) return [S.err ? h("div", { class: "notice bad", text: S.err }) : null,
      h("div", { class: "panel" }, h("div", { class: "skeleton" }), h("div", { class: "skeleton" }), h("div", { class: "skeleton" }))];
    var stacks = s.stacks || [], host = s.host || {}, cont = s.containers || {};
    var trouble = stacks.filter(function (x) { return x.state === "failed" || x.state === "rejected"; });
    var unhealthy = cont.unhealthy || [];
    var stale = (Date.now() - Date.parse(s.generated_at)) / 1000 > 180;
    var disks = host.disk || [], worst = disks.reduce(function (m, d) { return Math.max(m, d.used_pct || 0); }, 0);
    var certDays = host.cert_expires_at ? Math.floor((Date.parse(host.cert_expires_at) - Date.now()) / 86400000) : null;
    var synced = stacks.filter(function (x) { return x.in_sync && !x.watch_error; }).length;

    var issues = [];
    if (stale) issues.push("상태 갱신 지연 · 마지막 갱신 " + ago(s.generated_at));
    stacks.forEach(function (x) { if (x.watch_error) issues.push(x.name + ": 새 커밋을 받지 못함 · " + x.watch_error.reason); });
    trouble.forEach(function (x) { issues.push(x.name + ": " + ((x.last_deploy || {}).reason || STATE[x.state][0])); });
    unhealthy.forEach(function (n) { issues.push("컨테이너 비정상: " + n); });
    if (s.github && s.github.token && s.github.token !== "ok") issues.push("GitHub 토큰 거부됨 · CI 확인 불가");
    if (s.notify && s.notify.ok === false) issues.push("외부 알림 전송 실패");
    if (host.reboot_required) issues.push("재부팅 필요");

    function stat(label, value, small, cls, alert) {
      return h("div", { class: "stat" + (cls ? " " + cls : "") }, h("dt", { text: label }),
        h("dd", null, value, small ? h("small", { class: alert ? "alert" : "", text: small }) : null));
    }
    var out = [
      h("div", { class: "head-row" },
        h("div", null, h("h1", { text: "개요" }),
          h("p", { class: "sub", text: "스택 " + stacks.length + "개 · 마지막 갱신 " + ago(s.generated_at) })),
        null),
      S.err ? h("div", { class: "notice bad", text: S.err }) : null,
      issues.length ? h("div", { class: "notice" + (trouble.length || unhealthy.length || stacks.some(function (x) { return x.watch_error; }) ? " bad" : "") },
        h("b", { text: "주의 " + issues.length + "건" }), h("ul", null, issues.map(function (t) { return h("li", { text: t }); }))) : null,
      h("dl", { class: "stats" },
        stat("최신 스택", synced + " / " + stacks.length, trouble.length ? "문제 " + trouble.length : "", "", true),
        stat("컨테이너", cont.running === undefined ? "–" : cont.running + " / " + cont.total, unhealthy.length ? "비정상 " + unhealthy.length : "", "", true),
        stat("디스크 사용", disks.length ? worst + "%" : "–", disks.length > 1 ? "최대" : "", worst >= 90 ? "bad" : worst >= 80 ? "warn" : ""),
        stat("인증서 만료", certDays === null ? "–" : certDays < 0 ? "만료됨" : certDays + "일", "", certDays !== null && certDays < 14 ? "bad" : certDays !== null && certDays < 30 ? "warn" : "")),
      h("h2", { text: "스택" })
    ];
    out.push(stacks.length ? h("div", { class: "panel" }, h("table", { class: "stack" },
      h("thead", null, h("tr", null, [["스택", "c-name"], ["상태", "c-state"], ["마지막 커밋", ""], ["CI", "c-ci"], ["배포본", "c-dep"]].map(function (t) { return h("th", { class: t[1], text: t[0] }); }))),
      h("tbody", null, stacks.map(stackRow)))) :
      h("div", { class: "panel" }, h("div", { class: "empty" }, h("b", { text: "스택 없음" }), "sudo signet add-stack 으로 추가")));

    var cards = [];
    if (disks.length) cards.push(h("div", { class: "card" }, h("h3", { text: "디스크" }), disks.map(function (d) {
      var p = d.used_pct || 0;
      return h("div", null, h("div", { class: "kv" }, h("span", { class: "mono", text: d.mount }), h("span", { text: known(d.used_pct, "%") + " · " + known(d.free_gb, "GB 남음") })),
        h("div", { class: "bar" + (p >= 90 ? " bad" : p >= 80 ? " warn" : "") }, h("i", { style: null, "data-w": String(p) })));
    })));
    var sys = [];
    if (host.updates) sys.push(["업데이트", known(host.updates.pending, "건") + (host.updates.security ? " (보안 " + host.updates.security + ")" : "")]);
    if (host.ups) sys.push(["UPS", (host.ups.status === "online" ? "전원" : host.ups.status === "on_battery" ? "배터리" : "상태 모름") + (host.ups.charge_pct == null ? "" : " · " + host.ups.charge_pct + "%")]);
    if (host.ssh_banned) sys.push(["SSH 차단", host.ssh_banned.length + "건"]);
    if (s.github) sys.push(["GitHub 토큰", s.github.token === "ok" ? "정상" : "거부됨"]);
    if (s.notify) sys.push(["외부 알림", s.notify.ok ? "정상" + (s.notify.last_sent_at ? " · " + ago(s.notify.last_sent_at) : "") : "실패"]);
    if (sys.length) cards.push(h("div", { class: "card" }, h("h3", { text: "서버" }), sys.map(function (r) { return h("div", { class: "kv" }, h("span", { text: r[0] }), h("span", { text: r[1] })); })));
    var bk = s.backups || {}, bkNames = Object.keys(bk);
    var ver = s.server_version || {};
    cards.push(h("div", { class: "card" }, h("h3", { text: bkNames.length ? "백업 · 버전" : "버전" }),
      bkNames.map(function (n) {
        return h("div", { class: "kv" }, h("span", { text: n }), h("span", { class: bk[n].last_result === "ok" ? "" : "sig bad", text: bk[n].last_ok_at ? ago(bk[n].last_ok_at) : "기록 없음" }));
      }),
      h("div", { class: "kv" }, h("span", { text: "Signet" }), h("span", { class: "mono", text: (ver.version || "?") + " · " + sha(ver.commit) })),
      h("div", { class: "kv" }, h("span", { text: "코드 서명" }), h("span", { text: ver.signed ? "확인됨" : ver.dirty ? "미커밋 변경 포함" : "확인 안 됨" }))));
    out.push(h("h2", { text: "서버 상태" }), h("div", { class: "grid" }, cards));
    return out;
  }

  // 아직 받지 못한 목록의 자리. 실패했으면 그렇게 적는다(빈 채로 두면 끝나지 않는 것처럼 보인다)
  function blank(what) {
    return h("div", { class: "panel" }, S.lost[what] ? h("div", { class: "empty" }, h("b", { text: "불러오지 못했습니다" }), "메뉴를 다시 누르면 다시 받습니다.")
      : [h("div", { class: "skeleton" }), h("div", { class: "skeleton" })]);
  }
  function deploysView() {
    var list = S.deploys;
    var head = [h("h1", { text: "배포 기록" }), h("p", { class: "sub", text: "최근 50건" })];
    if (!list) return head.concat(blank("deploys"));
    if (!list.length) return head.concat(h("div", { class: "panel" }, h("div", { class: "empty" }, h("b", { text: "배포 기록 없음" }))));
    var rows = [];
    list.forEach(function (d) {
      var dur = d.started_at && d.finished_at ? Math.round((Date.parse(d.finished_at) - Date.parse(d.started_at)) / 1000) : null;
      rows.push(h("tr", { class: "click", tabindex: "0", "aria-expanded": S.open === d.id ? "true" : "false",
        onclick: function () { toggle(d.id); }, onkeydown: function (e) { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(d.id); } } },
        h("td", { class: "nowrap" }, h("div", { text: ago(d.finished_at || d.started_at) }), h("div", { class: "line2", text: clock(d.finished_at || d.started_at) })),
        h("td", { "data-label": "스택" }, h("span", { class: "name", text: d.stack || "" }), d.manual ? h("span", { class: "tag", text: "수동" }) : null,
          d.rollback ? h("span", { class: "tag", text: "되돌림" }) : null),
        h("td", { "data-label": "커밋" }, h("span", { class: "mono", text: sha(d.commit) }), h("div", { class: "line2 subject", title: d.subject || "", text: d.subject || "" })),
        h("td", { "data-label": "서명자" }, d.signer || h("span", { class: "muted", text: "–" }),
          d.approved_by ? h("div", { class: "line2", text: "승인 " + d.approved_by }) : null),
        h("td", { "data-label": "결과" }, badge(RESULT, d.result), d.reason ? h("div", { class: "line2", text: (d.failed_step ? d.failed_step + " · " : "") + d.reason }) : null),
        h("td", { "data-label": "소요", class: "nowrap" }, dur === null ? "" : secs(dur))));
      if (S.open === d.id) {
        var det = S.detail[d.id], steps = d.steps || [];
        rows.push(h("tr", { class: "detail" }, h("td", { colspan: "6" },
          steps.length ? h("ol", { class: "steps" }, steps.map(function (st) {
            return h("li", { class: st.ok === false ? "fail" : "" }, h("span", { text: st.name || "" }), h("span", { text: st.ok === false ? "실패" : secs(st.seconds) }));
          })) : null,
          !det ? h("div", { class: "skeleton" }) :
            det.error ? h("p", { class: "muted", text: "로그를 불러올 수 없습니다." }) :
              h("pre", { class: "log", tabindex: "0", text: det.log || "로그 없음" }))));
      }
    });
    return head.concat(h("div", { class: "panel" }, h("table", { class: "stack" },
      h("thead", null, h("tr", null, [["시각", "d-time"], ["스택", "d-stack"], ["커밋", ""], ["서명자", "d-signer"], ["결과", "d-result"], ["소요", "d-dur"]].map(function (t) { return h("th", { class: t[1], text: t[0] }); }))),
      h("tbody", null, rows))));
  }
  function toggle(id) {
    S.open = S.open === id ? null : id;
    if (S.open && S.detail[id] && S.detail[id].error) S.detail[id] = null;      // 실패한 것은 다시 열 때 다시 받는다
    if (S.open && !S.detail[id]) loadDetail(id);
    try { history.replaceState(null, "", "#deploys" + (S.open ? "/" + encodeURIComponent(S.open) : "")); } catch (e) { /* 괜찮다 */ }
    draw();
  }

  function eventsView() {
    var head = h("div", { class: "head-row" },
      h("div", null, h("h1", { text: "알림" })),
      h("span", { class: "live" + (S.live ? "" : " off"), text: S.live ? "실시간" : "재연결 중" }));
    if (!S.cursor) return [head, h("div", { class: "panel" }, h("div", { class: "skeleton" }), h("div", { class: "skeleton" }))];     // 아직 한 번도 받지 못했다
    if (!S.events.length) return [head, h("div", { class: "panel" }, h("div", { class: "empty" }, h("b", { text: "알림 없음" })))];
    return [head, h("div", { class: "panel" }, h("ul", { class: "events" }, S.events.map(function (e) {
      return h("li", null, h("span", { class: "dot " + (e.severity || "info"), title: e.severity || "" }),
        h("time", { datetime: e.at || "", title: clock(e.at), text: ago(e.at) }),
        h("div", null, h("div", { class: "t", text: e.title || e.type || "" }), e.detail ? h("div", { class: "d", text: e.detail }) : null));
    })))];
  }

  function signersView() {
    var head = [h("h1", { text: "서명 키" })];
    var d = S.signers;
    if (!d) return head.concat(blank("signers"));
    var out = head.slice(), pend = d.pending || [], list = d.signers || [];
    function table(third, rows) {
      return h("div", { class: "panel" }, h("table", { class: "stack" },
        h("thead", null, h("tr", null, [["이름", "k-name"], ["지문", ""], [third, "k-type"]].map(function (t) { return h("th", { class: t[1], text: t[0] }); }))),
        h("tbody", null, rows)));
    }
    if (pend.length) {
      out.push(h("h2", { text: "승인 대기" }), h("p", { class: "sub", text: "승인과 거부는 앱에서 합니다." }), table("요청", pend.map(function (p) {
        return h("tr", null, h("td", null, h("span", { class: "name", text: p.principal || "" }), p.replaces ? h("span", { class: "tag warn", text: "이름 중복" }) : null),
          h("td", { "data-label": "지문" }, h("span", { class: "mono fp", text: p.fingerprint || "" })),
          h("td", { "data-label": "요청" }, h("span", { class: "muted", text: [p.account, ago(p.requested_at)].filter(Boolean).join(", ") })));
      })));
      out.push(h("h2", { text: "등록된 키" }));
    }
    out.push(list.length ? table("종류", list.map(function (k) {
      return h("tr", null, h("td", null, h("span", { class: "name", text: k.principal || "" })),
        h("td", { "data-label": "지문" }, h("span", { class: "mono fp", text: k.fingerprint || "" })),
        h("td", { "data-label": "종류" }, h("span", { class: "muted", text: k.key_type || "" })));
    })) : h("div", { class: "panel" }, h("div", { class: "empty" }, h("b", { text: "등록된 키 없음" }))));
    return out;
  }

  // 계정: 보기만 한다. 비밀번호, OTP, 그 밖의 관리는 앱에서 한다.
  function accountView() {
    var me = S.me, locked = me.otp_required && !me.otp;
    function line(k, v) { return h("div", { class: "kv" }, h("span", { class: "muted", text: k }), h("span", { text: v })); }
    return [h("h1", { text: "계정" }),
      locked ? h("div", { class: "notice bad", text: "이 서버는 OTP를 켜야 볼 수 있습니다. 앱에서 OTP를 설정한 뒤 다시 로그인하세요." }) : null,
      h("div", { class: "panel pad" },
        line("아이디", me.account), line("역할", ROLE[me.role] || me.role),
        line("OTP", me.otp_set ? "사용 중" : "설정 안 함"),
        line("보이는 저장소", me.repos ? (me.repos.length ? me.repos.join(", ") : "없음") : "전체")),
      h("p", { class: "sub", text: "비밀번호와 OTP는 앱에서 바꿉니다." })];
  }

  var TABS = [["overview", "개요"], ["deploys", "배포"], ["events", "알림"], ["signers", "서명 키"]];
  var ROLE = { admin: "관리", deployer: "배포", viewer: "조회" };
  function draw() {
    var keepY = window.scrollY, view;
    if (!S.me) { root.replaceChildren(loginView()); return; }
    var body = S.tab === "deploys" ? deploysView() : S.tab === "events" ? eventsView() : S.tab === "signers" ? signersView() :
      S.tab === "account" ? accountView() : overview();
    var locked = S.me.otp_required && !S.me.otp;      // OTP 필수인 서버에서 OTP 없이 들어온 계정: 계정 화면만
    if (locked) body = accountView();
    var tabs = locked ? [] : TABS;
    view = [
      h("header", { class: "top" }, h("div", { class: "top-in" },
        h("div", { class: "brand" }, "Signet", S.status && S.status.server_name ? h("small", { text: S.status.server_name }) : null),
        h("nav", { class: "tabs", role: "tablist" }, tabs.map(function (t) {
          return h("button", { class: "tab", role: "tab", "aria-selected": S.tab === t[0] ? "true" : "false", onclick: function () { go(t[0]); } },
            t[1], t[0] === "events" && S.unseen ? h("span", { class: "count", text: String(S.unseen) }) : null);
        })),
        h("div", { class: "who" }, h("button", { class: "me" + (S.tab === "account" ? " on" : ""), title: "계정", onclick: function () { go("account"); } },
            h("b", { text: S.me.account }), " · " + (ROLE[S.me.role] || S.me.role)),
          h("button", { class: "btn quiet", text: "로그아웃", onclick: function () {
            // 쿠키는 서버만 지울 수 있다. 서버가 받지 못했으면 로그인된 채이므로 그렇게 알린다
            var failed = function () { toast("로그아웃하지 못했습니다. 아직 로그인된 상태입니다. 잠시 뒤에 다시 하세요.", true); };
            api("POST", "/web/logout").then(function (r) { if (r.ok || r.status === 401) signedOut(); else failed(); }, failed);
          } })))),
      h("main", null, body), toastBox
    ];
    root.replaceChildren.apply(root, view);
    // 막대의 너비는 스타일 속성 대신 여기서 넣는다(화면의 보안 정책이 인라인 스타일을 막는다)
    root.querySelectorAll(".bar i").forEach(function (el) { el.style.width = Math.min(100, Number(el.getAttribute("data-w")) || 0) + "%"; });
    window.scrollTo(0, keepY);
  }
  function go(tab) {
    S.tab = tab; S.asking = null;
    if (tab === "events") S.unseen = 0;
    if (tab === "deploys") loadDeploys();
    if (tab === "signers") loadSigners();
    try { history.replaceState(null, "", "#" + tab); } catch (e) { /* 주소를 못 바꿔도 화면은 된다 */ }
    draw(); window.scrollTo(0, 0);
  }

  function boot() {
    api("GET", "/web/me").then(function (res) {
      if (!res.ok) { S.me = null; draw(); return; }
      S.me = res.data;
      var parts = (location.hash || "").slice(1).split("/"), want = parts[0];
      if (want === "account" || TABS.some(function (t) { return t[0] === want; })) S.tab = want;
      if (S.me.otp_required && !S.me.otp) { S.tab = "account"; draw(); return; }
      if (want === "deploys" && parts[1]) {          // 배포 하나를 가리키는 주소로 열었을 때
        try { S.open = decodeURIComponent(parts[1]); loadDetail(S.open); } catch (e) { S.open = null; }
      }
      draw(); loadStatus(); pollEvents(true);
      if (S.tab === "deploys") loadDeploys();
      if (S.tab === "signers") loadSigners();
    }).catch(function () { S.me = null; draw(); });
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden && S.me) loadStatus(); });
  boot();
})();
