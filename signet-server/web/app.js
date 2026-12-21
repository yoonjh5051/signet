/* signet 기본 웹 화면.
 *
 * 서버가 준 글자(커밋 제목, 사건 설명, 배포 로그, 스택 이름)는 저장소에 push 할 수 있는 사람이 정하는 값이다.
 * 그래서 화면에는 전부 글자 그대로(textContent)만 넣는다. 마크업으로 풀어 넣는 길을 쓰지 않는다.
 */
(function () {
  "use strict";

  var API = "/ops/v1";
  var root = document.getElementById("app");
  var S = { me: null, tab: "overview", status: null, deploys: null, events: [], signers: null, accounts: null, repos: null,
            open: null, detail: {}, cursor: "", live: false, asking: null, busy: {}, err: null, unseen: 0 };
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

  function api(method, path, body) {
    var opt = { method: method, credentials: "same-origin", cache: "no-store", headers: {} };
    if (method === "POST") {
      opt.headers["Content-Type"] = "application/json";
      opt.headers["X-Signet-Web"] = "1";
      opt.body = JSON.stringify(body || {});
    }
    return fetch(API + path, opt).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (r.status === 401 && path !== "/web/login") { signedOut(); }
        return { ok: r.ok, status: r.status, data: j, retry: r.headers.get("Retry-After") };
      });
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
    S.me = null; S.status = null; S.deploys = null; S.events = []; S.cursor = "";
    clearTimeout(timers.status); clearTimeout(timers.events);
    draw();
  }
  function loginView() {
    var needOtp = false, err = h("div", { class: "error", role: "alert" });
    var user = h("input", { name: "username", autocomplete: "username", autocapitalize: "none", spellcheck: "false", required: true });
    var pass = h("input", { name: "password", type: "password", autocomplete: "current-password", required: true });
    var otp = h("input", { name: "otp", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "7", placeholder: "6자리" });
    var otpField = h("label", { class: "field", hidden: true }, h("span", { text: "인증 코드" }), otp);
    var go = h("button", { class: "btn primary", type: "submit", text: "로그인" });
    var form = h("form", { onsubmit: function (e) {
      e.preventDefault();
      go.disabled = true; err.textContent = "";
      var body = { username: user.value.trim(), password: pass.value };
      if (needOtp && otp.value.trim()) body.otp = otp.value.trim();
      api("POST", "/web/login", body).then(function (res) {
        go.disabled = false;
        if (res.ok) return boot();
        if (res.data.error === "otp_required") {
          needOtp = true; otpField.hidden = false; otp.focus();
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
      otpField, err, go);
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
      else if (res.status === 503) { S.err = "상태를 불러오는 중입니다."; }
      if ((S.tab === "overview" || first) && !S.asking) draw();
    }).catch(function () { S.err = "서버에 연결할 수 없습니다."; if (S.tab === "overview") draw(); })
      .then(function () { timers.status = setTimeout(loadStatus, 30000); });
  }
  function loadDeploys() {
    api("GET", "/deploys?limit=50").then(function (res) {
      if (res.ok) { S.deploys = res.data.deploys || []; if (S.tab === "deploys") draw(); }
    });
  }
  function loadSigners() {
    api("GET", "/signers").then(function (res) {
      if (res.ok) { S.signers = res.data; if (S.tab === "signers") draw(); }
    });
  }
  function loadDetail(id) {
    api("GET", "/deploys/" + encodeURIComponent(id)).then(function (res) {
      S.detail[id] = res.ok ? res.data : { error: true };
      if (S.tab === "deploys" && S.open === id) draw();
    });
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
      var evs = res.data.events || [];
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
      if (S.tab === "settings") { if (evs.length && !first) loadAdmin(true); }   // 입력 중인 칸을 지우지 않는다
      else if (S.tab === "account") { /* 입력 중인 칸을 지우지 않는다 */ }
      else if (S.tab === "events" || evs.length) draw();
      // 바로 빈 응답이 오면(기다리는 자리가 찼을 때) 1초 쉰다
      timers.events = setTimeout(pollEvents, !evs.length && Date.now() - started < 1000 ? 1000 : 0);
    }).catch(function () {
      S.live = false;
      if (S.tab === "events") draw();
      timers.events = setTimeout(pollEvents, 8000);
    });
  }

  // ── 관리 ──
  function loadAdmin(quiet) {
    if (!S.me || !S.me.can.admin) return;
    api("GET", "/web/accounts").then(function (res) {
      if (res.ok) S.accounts = res.data;
      if ((S.tab === "settings" || S.tab === "account") && !(quiet && typing())) draw();
    });
    api("GET", "/repos").then(function (res) {
      var had = !!S.repos;
      if (res.ok) S.repos = res.data;
      if (res.ok && !had && S.tab === "settings" && !typing()) draw();
    });
  }
  function typing() {
    var el = document.activeElement;
    return !!el && (el.tagName === "INPUT" || el.tagName === "SELECT") && root.contains(el);
  }
  // 관리 요청은 접수만 된다. 결과는 사건으로 오고, 목록은 잠시 뒤에 다시 읽는다.
  function send(path, body, done) {
    S.asking = null;
    return api("POST", path, body).then(function (res) {
      if (res.ok) { toast(done); setTimeout(function () { loadAdmin(); loadStatus(); if (S.signers) loadSigners(); }, 2500); }
      else toast(word(res), true);
      draw();
      return res.ok;
    }).catch(function () { toast("서버에 연결할 수 없습니다.", true); });
  }

  // ── 스택에 하는 일 ──
  function act(path, name, body, done) {
    if (S.busy[name]) return;
    S.busy[name] = true; S.asking = null; draw();
    body = body || {}; body.name = name;
    api("POST", path, body).then(function (res) {
      S.busy[name] = false;
      if (res.ok) { toast(done); setTimeout(loadStatus, 2500); setTimeout(loadStatus, 8000); }
      else toast(word(res), true);
      draw();
    }).catch(function () { S.busy[name] = false; toast("서버에 연결할 수 없습니다.", true); draw(); });
  }

  // ── 그리기 ──
  var STATE = {
    idle: ["최신", "ok"], deploying: ["배포 중", "info run"], pending: ["대기", "info"], paused: ["일시정지", "warn"],
    failed: ["실패", "bad"], rejected: ["거부", "bad"], skipped: ["건너뜀", "warn"], waiting_repo: ["저장소 대기", "idle"],
    waiting_approval: ["승인 대기", "warn"]
  };
  var RESULT = { succeeded: ["성공", "ok"], failed: ["실패", "bad"], rejected: ["거부", "bad"], skipped: ["건너뜀", "warn"], observed: ["감지", "idle"] };
  function badge(map, key) {
    var m = map[key] || [key || "알 수 없음", "idle"];
    return h("span", { class: "badge " + m[1], text: m[0] });
  }

  function stackRow(st, can) {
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

    var actions = [], ap = st.approval;
    var mayApprove = ap && ap.state === "pending" && can.approve &&
      (ap.approvers ? ap.approvers.indexOf(S.me.account) >= 0 : S.me.role === "admin");
    if (mayApprove && !(S.asking && S.asking.name === name)) {
      actions.push(h("button", { class: "btn primary", disabled: !!S.busy[name], text: "승인", onclick: function () {
        act("/deploys/approve", name, { commit: ap.commit, action: "approve" }, name + " 승인 요청됨");
      } }));
      actions.push(h("button", { class: "btn", disabled: !!S.busy[name], text: "거부", onclick: function () {
        act("/deploys/approve", name, { commit: ap.commit, action: "reject" }, name + " 거부 요청됨");
      } }));
    }
    if (S.asking && S.asking.name === name) {
      var reason = h("input", { placeholder: "사유 (선택)", maxlength: "200", "aria-label": "일시정지 사유" });
      actions.push(h("span", { class: "inline" }, reason,
        h("button", { class: "btn danger", text: "일시정지", onclick: function () {
          act("/stacks/pause", name, { reason: reason.value }, name + " 일시정지 요청됨");
        } }),
        h("button", { class: "btn quiet", text: "취소", onclick: function () { S.asking = null; draw(); } })));
      setTimeout(function () { reason.focus(); }, 0);
    } else {
      if (can.redeploy && (st.state === "failed" || st.state === "skipped"))
        actions.push(h("button", { class: "btn", disabled: !!S.busy[name], text: "재배포", onclick: function () {
          act("/stacks/redeploy", name, null, name + " 재배포 요청됨");
        } }));
      if (can.pause && st.mode === "enforce" && st.paused)
        actions.push(h("button", { class: "btn", disabled: !!S.busy[name], text: "재개", onclick: function () {
          act("/stacks/resume", name, null, name + " 재개 요청됨");
        } }));
      else if (can.pause && st.mode === "enforce" && st.paused !== undefined)
        actions.push(h("button", { class: "btn quiet", disabled: !!S.busy[name], text: "일시정지", onclick: function () {
          S.asking = { name: name }; draw();
        } }));
    }

    return h("tr", null,
      h("td", null,
        h("div", { class: "name" }, url ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: name }) : name,
          st.group ? h("span", { class: "tag", text: st.group }) : null,
          st.mode !== "enforce" ? h("span", { class: "tag", text: "관찰" }) : null),
        h("div", { class: "line2 mono repo", text: (st.repo || "") + " @ " + (st.branch || "") })),
      h("td", { "data-label": "상태" }, badge(STATE, st.state), why ? h("div", { class: "line2", text: why }) : null),
      h("td", { "data-label": "끝 커밋" },
        h("div", null, h("span", { class: "mono", text: sha(st.github_tip) }), " ", sigEl),
        h("div", { class: "line2 subject", title: st.github_tip_subject || "", text: st.github_tip_subject || "" })),
      h("td", { "data-label": "CI", class: "nowrap" }, ciText ? h("span", { class: ci.state === "failed" ? "sig bad" : "", text: ciText }) : h("span", { class: "muted", text: "–" })),
      h("td", { "data-label": "배포본", class: "nowrap" },
        h("div", { class: "mono", text: sha(st.deployed_commit) }),
        h("div", { class: "line2", text: st.deployed_at ? ago(st.deployed_at) : "" })),
      h("td", { class: "actions" }, actions));
  }

  function overview() {
    var s = S.status;
    if (!s) return [S.err ? h("div", { class: "notice bad", text: S.err }) : null,
      h("div", { class: "panel" }, h("div", { class: "skeleton" }), h("div", { class: "skeleton" }), h("div", { class: "skeleton" }))];
    var stacks = s.stacks || [], host = s.host || {}, cont = s.containers || {};
    var can = (S.me && S.me.can) || {};
    var trouble = stacks.filter(function (x) { return x.state === "failed" || x.state === "rejected"; });
    var unhealthy = cont.unhealthy || [];
    var stale = (Date.now() - Date.parse(s.generated_at)) / 1000 > 180;
    var disks = host.disk || [], worst = disks.reduce(function (m, d) { return Math.max(m, d.used_pct || 0); }, 0);
    var certDays = host.cert_expires_at ? Math.floor((Date.parse(host.cert_expires_at) - Date.now()) / 86400000) : null;
    var synced = stacks.filter(function (x) { return x.in_sync; }).length;

    var issues = [];
    if (stale) issues.push("상태 갱신 지연 · 마지막 갱신 " + ago(s.generated_at));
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
      issues.length ? h("div", { class: "notice" + (trouble.length || unhealthy.length ? " bad" : "") },
        h("b", { text: "주의 " + issues.length + "건" }), h("ul", null, issues.map(function (t) { return h("li", { text: t }); }))) : null,
      h("dl", { class: "stats" },
        stat("최신 스택", synced + " / " + stacks.length, trouble.length ? "문제 " + trouble.length : "", "", true),
        stat("컨테이너", cont.running === undefined ? "–" : cont.running + " / " + cont.total, unhealthy.length ? "비정상 " + unhealthy.length : "", "", true),
        stat("디스크 사용", disks.length ? worst + "%" : "–", disks.length > 1 ? "최대" : "", worst >= 90 ? "bad" : worst >= 80 ? "warn" : ""),
        stat("인증서 만료", certDays === null ? "–" : certDays + "일", "", certDays !== null && certDays < 14 ? "bad" : certDays !== null && certDays < 30 ? "warn" : "")),
      h("h2", { text: "스택" })
    ];
    out.push(stacks.length ? h("div", { class: "panel" }, h("table", { class: "stack" },
      h("thead", null, h("tr", null, [["스택", "c-name"], ["상태", "c-state"], ["끝 커밋", ""], ["CI", "c-ci"], ["배포본", "c-dep"], ["", "c-act"]].map(function (t) { return h("th", { class: t[1], text: t[0] }); }))),
      h("tbody", null, stacks.map(function (x) { return stackRow(x, can); })))) :
      h("div", { class: "panel" }, h("div", { class: "empty" }, h("b", { text: "스택 없음" }), "sudo signet add-stack 으로 추가")));

    var cards = [];
    if (disks.length) cards.push(h("div", { class: "card" }, h("h3", { text: "디스크" }), disks.map(function (d) {
      var p = d.used_pct || 0;
      return h("div", null, h("div", { class: "kv" }, h("span", { class: "mono", text: d.mount }), h("span", { text: p + "% · " + d.free_gb + "GB 남음" })),
        h("div", { class: "bar" + (p >= 90 ? " bad" : p >= 80 ? " warn" : "") }, h("i", { style: null, "data-w": String(p) })));
    })));
    var sys = [];
    if (host.updates) sys.push(["업데이트", host.updates.pending + "건" + (host.updates.security ? " (보안 " + host.updates.security + ")" : "")]);
    if (host.ups) sys.push(["UPS", (host.ups.status === "online" ? "전원" : host.ups.status === "on_battery" ? "배터리" : host.ups.status) + " · " + host.ups.charge_pct + "%"]);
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

  function deploysView() {
    var list = S.deploys;
    var head = [h("h1", { text: "배포 기록" }), h("p", { class: "sub", text: "최근 50건" })];
    if (!list) return head.concat(h("div", { class: "panel" }, h("div", { class: "skeleton" }), h("div", { class: "skeleton" })));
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
          rollbackBar(d),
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
  // 성공했던 배포본으로 되돌리기. 서버가 되돌릴 수 있다고 알려 준 커밋에만 단추가 나온다.
  function rollbackBar(d) {
    var can = (S.me && S.me.can) || {}, stacks = (S.status && S.status.stacks) || [];
    var st = stacks.filter(function (x) { return x.name === d.stack; })[0];
    if (!can.rollback || !st || d.result !== "succeeded" || !(st.rollback_to || []).some(function (x) { return x.commit === d.commit; })) return null;
    if (S.asking && S.asking.rollback === d.id)
      return h("div", { class: "rollback" }, h("span", { text: d.stack + " 을(를) " + sha(d.commit) + " 로 되돌리고 일시정지합니다." }),
        h("button", { class: "btn danger", text: "되돌리기", onclick: function () {
          act("/stacks/rollback", d.stack, { commit: d.commit }, d.stack + " 되돌리기 요청됨");
        } }),
        h("button", { class: "btn quiet", text: "취소", onclick: function () { S.asking = null; draw(); } }));
    return h("div", { class: "rollback" }, h("button", { class: "btn", disabled: !!S.busy[d.stack], text: "이 버전으로 되돌리기", onclick: function () {
      S.asking = { rollback: d.id }; draw();
    } }));
  }
  function toggle(id) {
    S.open = S.open === id ? null : id;
    if (S.open && !S.detail[id]) loadDetail(id);
    try { history.replaceState(null, "", "#deploys" + (S.open ? "/" + encodeURIComponent(S.open) : "")); } catch (e) { /* 괜찮다 */ }
    draw();
  }

  function eventsView() {
    var head = h("div", { class: "head-row" },
      h("div", null, h("h1", { text: "알림" })),
      h("span", { class: "live" + (S.live ? "" : " off"), text: S.live ? "실시간" : "재연결 중" }));
    if (!S.events.length) return [head, h("div", { class: "panel" }, h("div", { class: "empty" }, h("b", { text: "알림 없음" })))];
    return [head, h("div", { class: "panel" }, h("ul", { class: "events" }, S.events.map(function (e) {
      return h("li", null, h("span", { class: "dot " + (e.severity || "info"), title: e.severity || "" }),
        h("time", { datetime: e.at || "", title: clock(e.at), text: ago(e.at) }),
        h("div", null, h("div", { class: "t", text: e.title || e.type || "" }), e.detail ? h("div", { class: "d", text: e.detail }) : null));
    })))];
  }

  function signersView() {
    var head = [h("h1", { text: "서명 키" })];
    var admin = S.me.can.admin;
    var d = S.signers;
    if (!d) return head.concat(h("div", { class: "panel" }, h("div", { class: "skeleton" })));
    var out = head.slice(), pend = d.pending || [], list = d.signers || [];
    if (pend.length) {
      out.push(h("h2", { text: "승인 대기" }), h("div", { class: "panel" }, h("table", { class: "stack" },
        h("thead", null, h("tr", null, [["이름", "k-name"], ["지문", ""], ["요청", "k-type"]].concat(admin ? [["", "k-act"]] : []).map(function (t) { return h("th", { class: t[1], text: t[0] }); }))),
        h("tbody", null, pend.map(function (p) {
          var key = "ap:" + p.fingerprint, acts;
          if (S.asking && S.asking.key === key && !S.me.otp) {
            // 키 승인은 OTP 를 켠 계정으로 로그인했을 때만 된다. OTP 는 서버에서 켠다.
            acts = h("span", { class: "inline" }, h("span", { class: "muted", text: S.me.otp_set ? "OTP로 다시 로그인 필요" : "OTP 설정 필요" }),
              S.me.otp_set ? null : h("button", { class: "btn", text: "설정", onclick: function () { S.asking = null; go("account"); } }),
              h("button", { class: "btn quiet", text: "닫기", onclick: function () { S.asking = null; draw(); } }));
          } else if (S.asking && S.asking.key === key) {
            acts = h("span", { class: "inline" }, p.replaces ? h("span", { class: "muted", text: "기존 " + p.principal + " 기기는 조회가 끊깁니다" }) : null,
              h("button", { class: "btn primary", text: "승인", onclick: function () {
                send("/web/signers/approve", { action: "approve", fingerprint: p.fingerprint }, p.principal + " 승인 요청됨");
              } }),
              h("button", { class: "btn quiet", text: "취소", onclick: function () { S.asking = null; draw(); } }));
          } else {
            acts = [h("button", { class: "btn primary", text: "승인", onclick: function () { S.asking = { key: key }; draw(); } }),
              confirmBtn("rj:" + p.fingerprint, "거부", "", function () {
                send("/web/signers/approve", { action: "reject", fingerprint: p.fingerprint }, p.principal + " 거부 요청됨");
              })];
          }
          return h("tr", null, h("td", null, h("span", { class: "name", text: p.principal || "" }), p.replaces ? h("span", { class: "tag warn", text: "이름 중복" }) : null),
            h("td", { "data-label": "지문" }, h("span", { class: "mono fp", text: p.fingerprint || "" })),
            h("td", { "data-label": "요청" }, h("span", { class: "muted", text: [p.account, p.ip, ago(p.requested_at)].filter(Boolean).join(" · ") })),
            admin ? h("td", { class: "actions" }, acts) : null);
        })))));
      out.push(h("h2", { text: "등록된 키" }));
    }
    out.push(list.length ? h("div", { class: "panel" }, h("table", { class: "stack" },
      h("thead", null, h("tr", null, [["이름", "k-name"], ["지문", ""], ["종류", "k-type"]].concat(admin ? [["", "k-act"]] : []).map(function (t) { return h("th", { class: t[1], text: t[0] }); }))),
      h("tbody", null, list.map(function (k) {
        return h("tr", null, h("td", null, h("span", { class: "name", text: k.principal || "" })),
          h("td", { "data-label": "지문" }, h("span", { class: "mono fp", text: k.fingerprint || "" })),
          h("td", { "data-label": "종류" }, h("span", { class: "muted", text: k.key_type || "" })),
          S.me.can.admin ? h("td", { class: "actions" }, confirmBtn("key:" + k.principal, "제거", "", function () {
            send("/web/signers/remove", { name: k.principal }, k.principal + " 제거 요청됨");
          })) : null);
      })))) : h("div", { class: "panel" }, h("div", { class: "empty" }, h("b", { text: "등록된 키 없음" }))));
    return out;
  }

  function input(attrs) { return h("input", attrs); }
  function row() { return h("div", { class: "form-row" }, Array.prototype.slice.call(arguments)); }
  function confirmBtn(key, label, text, fn) {
    if (S.asking && S.asking.key === key)
      return h("span", { class: "inline" }, h("span", { class: "muted", text: text }),
        h("button", { class: "btn danger", text: label, onclick: fn }),
        h("button", { class: "btn quiet", text: "취소", onclick: function () { S.asking = null; draw(); } }));
    return h("button", { class: "btn quiet", text: label, onclick: function () { S.asking = { key: key }; draw(); } });
  }

  // QR 코드: 서버가 준 0/1 줄들을 SVG 로 그린다. 어두운 화면에서도 흰 바탕에 그린다.
  function qrSvg(rows) {
    if (!Array.isArray(rows) || !rows.length) return null;
    var NS = "http://www.w3.org/2000/svg", n = rows.length, q = 4, d = "";
    rows.forEach(function (r, y) {
      for (var x = 0; x < n; x++) if (r.charAt(x) === "1") d += "M" + (x + q) + " " + (y + q) + "h1v1h-1z";
    });
    var svg = document.createElementNS(NS, "svg"), bg = document.createElementNS(NS, "rect"), p = document.createElementNS(NS, "path");
    svg.setAttribute("viewBox", "0 0 " + (n + 2 * q) + " " + (n + 2 * q));
    svg.setAttribute("class", "qr"); svg.setAttribute("role", "img"); svg.setAttribute("aria-label", "OTP QR 코드");
    svg.setAttribute("shape-rendering", "crispEdges");
    bg.setAttribute("width", "100%"); bg.setAttribute("height", "100%"); bg.setAttribute("fill", "#fff");
    p.setAttribute("d", d); p.setAttribute("fill", "#000");
    svg.appendChild(bg); svg.appendChild(p);
    return svg;
  }

  // 계정 화면: 내 비밀번호와 OTP. 상단의 계정 이름을 누르면 열린다.
  function accountView() {
    var me = S.me, out = [h("h1", { text: me.account })];
    if (me.otp_required && !me.otp) out.push(h("div", { class: "notice", text: me.otp_set ? "OTP로 다시 로그인하세요." : "이 서버는 OTP가 필수입니다. OTP를 설정한 뒤 다시 로그인하세요." }));

    // 내 비밀번호
    var cur = input({ type: "password", placeholder: "현재 비밀번호", autocomplete: "current-password" });
    var nw = input({ type: "password", placeholder: "새 비밀번호 (10자 이상)", autocomplete: "new-password" });
    out.push(h("h2", { text: "내 비밀번호" }), h("div", { class: "panel pad" }, row(cur, nw,
      h("button", { class: "btn", text: "변경", onclick: function () {
        send("/web/password", { current: cur.value, "new": nw.value }, "비밀번호 변경 요청됨");
      } }))));
    // OTP
    var os = S.otpSetup, otpBody;
    if (os) {
      var code = input({ inputmode: "numeric", maxlength: "6", placeholder: "6자리 코드", autocomplete: "one-time-code" });
      otpBody = [qrSvg(os.qr), h("div", { class: "kv" }, h("span", { text: "키" }), h("span", { class: "mono fp", text: os.secret })),
        h("p", { class: "hint" }, h("a", { href: os.uri, text: "인증 앱으로 열기" })),
        row(code, h("button", { class: "btn primary", text: "확인", onclick: function () {
          api("POST", "/web/otp", { op: "confirm", code: code.value.trim() }).then(function (res) {
            if (!res.ok) return toast(word(res), true);
            S.otpSetup = null; toast("OTP 설정됨. 다시 로그인하면 적용됩니다.");
            setTimeout(function () { api("GET", "/web/me").then(function (r) { if (r.ok) { S.me = r.data; draw(); } }); }, 3000);
            draw();
          }).catch(function () { toast("서버에 연결할 수 없습니다.", true); });
        } }), h("button", { class: "btn quiet", text: "취소", onclick: function () { S.otpSetup = null; draw(); } }))];
      setTimeout(function () { code.focus(); }, 0);
    } else {
      var opw = input({ type: "password", placeholder: "현재 비밀번호", autocomplete: "current-password" });
      otpBody = [h("div", { class: "kv" }, h("span", { text: "상태" }),
          h("span", { text: me.otp_set ? (me.otp ? "켜짐" : "켜짐 · 다시 로그인 필요") : "꺼짐" })),
        row(opw, h("button", { class: "btn" + (me.otp_set ? "" : " primary"), text: me.otp_set ? "OTP 다시 설정" : "OTP 설정", onclick: function () {
          api("POST", "/web/otp", { op: "begin", current: opw.value }).then(function (res) {
            if (!res.ok) return toast(word(res), true);
            S.otpSetup = res.data; draw();
          }).catch(function () { toast("서버에 연결할 수 없습니다.", true); });
        } }))];
    }
    out.push(h("h2", { text: "OTP" }), h("div", { class: "panel pad" }, otpBody));
    return out;
  }

  // 설정 탭: 사이트 설정(admin 만)
  function settingsView() {
    var out = [h("h1", { text: "설정" })], me = S.me, admin = me.can.admin;
    if (!admin) return out.concat(h("div", { class: "panel" }, h("div", { class: "empty" }, h("b", { text: "권한이 없습니다." }))));

    // 보안
    var st = me.settings || {};
    function toggle(key, label, on) {
      var cb = h("input", { type: "checkbox", "aria-label": label });
      cb.checked = !!on;
      cb.addEventListener("change", function () {
        api("POST", "/web/settings", { key: key, value: cb.checked }).then(function (res) {
          if (!res.ok) { cb.checked = !cb.checked; return toast(res.data && res.data.error === "otp_setup_required" ? "OTP로 로그인한 관리자만 끌 수 있습니다." : word(res), true); }
          toast("설정 변경 요청됨");
          setTimeout(function () { api("GET", "/web/me").then(function (r) { if (r.ok) { S.me = r.data; if (!typing()) draw(); } }); }, 3000);
        }).catch(function () { cb.checked = !cb.checked; toast("서버에 연결할 수 없습니다.", true); });
      });
      return h("label", { class: "check setting" }, cb, h("span", { text: label }));
    }
    out.push(h("h2", { text: "보안" }), h("div", { class: "panel pad" },
      toggle("signer_approval", "서명 키 등록 시 관리자 승인", st.signer_approval),
      toggle("require_otp", "OTP 필수", st.require_otp)));

    // 계정
    var acc = S.accounts;
    out.push(h("h2", { text: "계정" }));
    if (!acc) out.push(h("div", { class: "panel" }, h("div", { class: "skeleton" })));
    else {
      var nName = input({ placeholder: "아이디", autocapitalize: "none", spellcheck: "false", maxlength: "32" });
      var nPw = input({ type: "password", placeholder: "비밀번호 (10자 이상)", autocomplete: "new-password" });
      var nRole = h("select", { "aria-label": "역할" }, ["viewer", "deployer", "admin"].map(function (r) {
        return h("option", { value: r, text: ROLE[r] });
      }));
      out.push(h("div", { class: "panel" }, h("table", { class: "stack" },
        h("thead", null, h("tr", null, [["계정", ""], ["역할", "s-role"], ["저장소", "s-repos"], ["OTP", "s-otp"], ["", "s-act"]].map(function (t) { return h("th", { class: t[1], text: t[0] }); }))),
        h("tbody", null, acc.accounts.map(function (a) {
          var sel = h("select", { "aria-label": a.name + " 역할", disabled: a.me, onchange: function () {
            send("/web/accounts", { op: "role", name: a.name, role: sel.value }, a.name + " 역할 변경 요청됨");
          } }, ["viewer", "deployer", "admin"].map(function (r) { return h("option", { value: r, selected: r === a.role, text: ROLE[r] }); }));
          var resetKey = "pw:" + a.name, acts = [];
          if (S.asking && S.asking.key === resetKey) {
            var p = input({ type: "password", placeholder: "새 비밀번호", autocomplete: "new-password" });
            acts.push(h("span", { class: "inline" }, p,
              h("button", { class: "btn", text: "변경", onclick: function () {
                send("/web/accounts", { op: "passwd", name: a.name, password: p.value }, a.name + " 비밀번호 변경 요청됨");
              } }),
              h("button", { class: "btn quiet", text: "취소", onclick: function () { S.asking = null; draw(); } })));
            setTimeout(function () { p.focus(); }, 0);
          } else {
            if (!a.me) acts.push(h("button", { class: "btn quiet", text: "비밀번호 재설정", onclick: function () { S.asking = { key: resetKey }; draw(); } }));
            if (a.otp) acts.push(confirmBtn("otp:" + a.name, "OTP 끄기", "", function () {
              send("/web/accounts", { op: "clear_otp", name: a.name }, a.name + " OTP 끄기 요청됨");
            }));
            if (!a.me) acts.push(confirmBtn("rm:" + a.name, "삭제", "", function () {
              send("/web/accounts", { op: "remove", name: a.name }, a.name + " 삭제 요청됨");
            }));
          }
          // 저장소 범위: admin 은 늘 전체. 그 밖의 계정은 고른 저장소의 스택만 본다.
          var scopeKey = "rp:" + a.name, scope;
          if (a.role === "admin") scope = h("span", { class: "muted", text: "전체" });
          else scope = h("button", { class: "btn quiet", text: a.repos ? a.repos.length + "개" : "전체", onclick: function () {
            S.asking = S.asking && S.asking.key === scopeKey ? null : { key: scopeKey }; draw();
          } });
          var rows = [h("tr", null,
            h("td", null, h("span", { class: "name", text: a.name }), a.me ? h("span", { class: "tag", text: "나" }) : null),
            h("td", { "data-label": "역할" }, sel),
            h("td", { "data-label": "저장소" }, scope),
            h("td", { "data-label": "OTP" }, a.otp ? "켜짐" : h("span", { class: "muted", text: "꺼짐" })),
            h("td", { class: "actions" }, acts))];
          if (S.asking && S.asking.key === scopeKey && a.role !== "admin") {
            var all = {};
            ((S.status || {}).stacks || []).forEach(function (x) { if (x.repo) all[x.repo.toLowerCase()] = true; });
            (a.repos || []).forEach(function (r) { all[r] = true; });
            var boxes = Object.keys(all).sort().map(function (r) {
              var cb = h("input", { type: "checkbox", value: r });
              cb.checked = !a.repos || a.repos.indexOf(r) >= 0;
              return h("label", { class: "check" }, cb, h("span", { class: "mono", text: r }));
            });
            var picked = function () { return boxes.map(function (b) { return b.firstChild; }).filter(function (c) { return c.checked; }).map(function (c) { return c.value; }); };
            rows.push(h("tr", { class: "detail" }, h("td", { colspan: "5" }, h("div", { class: "checks" }, boxes),
              h("div", { class: "form-row" },
                h("button", { class: "btn", text: "선택한 저장소만", onclick: function () {
                  send("/web/accounts", { op: "repos", name: a.name, repos: picked() }, a.name + " 저장소 변경 요청됨");
                } }),
                h("button", { class: "btn", text: "전체 허용", onclick: function () {
                  send("/web/accounts", { op: "repos", name: a.name, repos: null }, a.name + " 저장소 변경 요청됨");
                } }),
                h("button", { class: "btn quiet", text: "취소", onclick: function () { S.asking = null; draw(); } })))));
          }
          return rows;
        }).reduce(function (m, r) { return m.concat(r); }, []))),
        h("div", { class: "pad line-top" }, row(nName, nPw, nRole,
          h("button", { class: "btn primary", text: "계정 추가", onclick: function () {
            send("/web/accounts", { op: "add", name: nName.value.trim(), password: nPw.value, role: nRole.value }, "계정 추가 요청됨");
          } })),
          h("p", { class: "hint", text: "조회: 보기만 · 배포: 재배포·일시정지·승인·키 등록 · 관리: 계정·스택·설정 (" + acc.accounts.length + "/" + acc.max + ")" }))));
    }

    // GitHub
    var s = S.status || {}, rs = s.remote_stacks || {}, gh = s.github;
    var tok = input({ type: "password", placeholder: "새 토큰 (github_pat_…)", autocomplete: "off", spellcheck: "false" });
    var own = input({ placeholder: "조직 또는 계정 이름", autocapitalize: "none", spellcheck: "false", maxlength: "39" });
    var added = rs.owners_added || [];
    out.push(h("h2", { text: "GitHub" }), h("div", { class: "panel pad" },
      h("div", { class: "kv" }, h("span", { text: "토큰" }), h("span", { class: gh && gh.token !== "ok" ? "sig bad" : "", text: !gh ? "없음" : gh.token === "ok" ? "정상" : "거부됨" })),
      h("div", { class: "kv" }, h("span", { text: "토큰 주인" }), h("span", { class: "mono", text: rs.owner || "–" })),
      gh && gh.token === "ok" ? h("div", { class: "kv" }, h("span", { text: "권한" }),
        h("span", { class: gh.excess && gh.excess.length ? "sig bad" : "", text: !gh.excess ? "확인 중" : gh.excess.length ? "과다: " + gh.excess.join(", ") : "읽기 전용" })) : null,
      gh && gh.token === "ok" && gh.excess ? h("div", { class: "kv" }, h("span", { text: "만료" }),
        h("span", { class: gh.expires ? "" : "muted", text: gh.expires ? String(gh.expires).slice(0, 10) : "없음" })) : null,
      h("div", { class: "split" },
        row(tok, h("button", { class: "btn", text: "토큰 교체", onclick: function () {
          send("/web/github", { op: "token", token: tok.value.trim() }, "토큰 교체 요청됨");
        } })),
        h("div", { class: "perm" }, h("b", { text: "Fine-grained 토큰에 줄 권한" }),
          h("ul", null, ["Metadata: Read-only", "Contents: Read-only", "Actions: Read-only"].map(function (t) { return h("li", { class: "mono", text: t }); })),
          h("span", { class: "muted", text: "쓰기 권한 없음 · 저장소는 필요한 것만 선택" }))),
      h("h3", { class: "sub-h", text: "스택으로 추가할 수 있는 저장소 소유자" }),
      (rs.owners || []).map(function (o) {
        var mine = added.indexOf(o) >= 0;
        return h("div", { class: "kv" }, h("span", { class: "mono", text: o }),
          mine ? confirmBtn("own:" + o, "삭제", "", function () { send("/web/github", { op: "owner_remove", owner: o }, o + " 삭제 요청됨"); })
               : h("span", { class: "muted", text: o === rs.owner ? "토큰 주인" : "서버 설정" }));
      }),
      row(own, h("button", { class: "btn", text: "소유자 추가", onclick: function () {
        send("/web/github", { op: "owner_add", owner: own.value.trim() }, "소유자 추가 요청됨");
      } }))));

    // 스택
    out.push(h("h2", { text: "스택" }));
    if (!rs.enabled) out.push(h("div", { class: "panel" }, h("div", { class: "empty" }, h("b", { text: "스택 추가가 꺼져 있습니다" }), "서버 설정의 [remote_stacks] deploy_root 가 필요합니다.")));
    else {
      var repos = (S.repos && S.repos.repos) || [];
      var rSel = h("select", { "aria-label": "저장소" }, h("option", { value: "", text: repos.length ? "저장소 선택" : "저장소 목록 없음" }),
        repos.map(function (r) { return h("option", { value: r.full_name, text: r.full_name }); }));
      var rBranch = input({ placeholder: "브랜치 (기본 main)", spellcheck: "false", maxlength: "100" });
      var rName = input({ placeholder: "스택 이름 (소문자·숫자·-)", autocapitalize: "none", spellcheck: "false", maxlength: "32" });
      rSel.addEventListener("change", function () {
        var hit = repos.filter(function (r) { return r.full_name === rSel.value; })[0];
        if (hit && !rBranch.value) rBranch.value = hit.default_branch || "";
        if (hit && !rName.value) rName.value = String(hit.name || "").toLowerCase().replace(/[^a-z0-9-]/g, "-").slice(0, 32);
      });
      var managed = (s.stacks || []).filter(function (x) { return x.managed; });
      out.push(h("div", { class: "panel pad" },
        row(rSel, rBranch, rName, h("button", { class: "btn primary", text: "스택 추가", onclick: function () {
          send("/stacks", { name: rName.value.trim(), repo: rSel.value, branch: rBranch.value.trim() || "main" }, "스택 추가 요청됨");
        } })),
        h("p", { class: "hint", text: "추가한 뒤 개요에 보이는 배포 키를 GitHub 저장소의 Deploy keys 에 등록하면 첫 배포가 시작됩니다." }),
        managed.map(function (x) {
          return h("div", { class: "kv" }, h("span", null, h("b", { text: x.name }), " ", h("span", { class: "mono muted", text: x.repo + " @ " + x.branch })),
            confirmBtn("st:" + x.name, "제외", "폴더와 컨테이너는 남습니다", function () { send("/stacks/remove", { name: x.name }, x.name + " 제외 요청됨"); }));
        })));
    }
    return out;
  }

  var TABS = [["overview", "개요"], ["deploys", "배포"], ["events", "알림"], ["signers", "서명 키"], ["settings", "설정"]];
  var ROLE = { admin: "관리", deployer: "배포", viewer: "조회" };
  function draw() {
    var keepY = window.scrollY, view;
    if (!S.me) { root.replaceChildren(loginView()); return; }
    var body = S.tab === "deploys" ? deploysView() : S.tab === "events" ? eventsView() : S.tab === "signers" ? signersView() :
      S.tab === "settings" ? settingsView() : S.tab === "account" ? accountView() : overview();
    var locked = S.me.otp_required && !S.me.otp;      // OTP 필수인 서버에서 OTP 없이 들어온 계정: 계정 화면만
    if (locked) body = accountView();
    var tabs = locked ? [] : TABS.filter(function (t) { return t[0] !== "settings" || S.me.can.admin; });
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
            api("POST", "/web/logout").then(signedOut, signedOut);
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
    if (tab === "settings") loadAdmin();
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
      if (S.tab === "settings") loadAdmin();
    }).catch(function () { S.me = null; draw(); });
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden && S.me) loadStatus(); });
  boot();
})();
