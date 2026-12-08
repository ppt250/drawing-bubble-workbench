/* 钉钉登录层：在 app.js / local-overrides.js 之后加载。
   未配置钉钉凭据时整套逻辑不生效，页面保持「打开就能用」的演示形态。 */
(function () {
  "use strict";

  var SID_KEY = "drawingBubbleSid";

  // OAuth 回跳把票放在 hash 里；读走后立刻从地址栏抹掉。
  var m = /(?:^#|&)_sid=([a-zA-Z0-9]+)/.exec(window.location.hash || "");
  if (m) {
    try { window.localStorage.setItem(SID_KEY, m[1]); } catch (e) {}
    try {
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
    } catch (e) {}
  }

  function sid() {
    try { return window.localStorage.getItem(SID_KEY) || ""; } catch (e) { return ""; }
  }
  function saveSid(v) {
    try { window.localStorage.setItem(SID_KEY, v); } catch (e) {}
  }
  function clearSid() {
    try { window.localStorage.removeItem(SID_KEY); } catch (e) {}
  }

  // 钉钉内置浏览器的 cookie 不可靠：所有 /api 请求额外带一个会话头。
  var originalFetch = window.fetch;
  window.fetch = function (input, init) {
    var url = typeof input === "string" ? input : (input && input.url) || "";
    var s = sid();
    if (s && url.indexOf("/api/") !== -1) {
      init = init || {};
      var headers = new Headers(init.headers || (typeof input === "object" && input.headers) || {});
      if (!headers.has("X-Session-Id")) headers.set("X-Session-Id", s);
      init.headers = headers;
      if (url.indexOf("/api/auth/logout") !== -1) clearSid();
    }
    return originalFetch.call(this, input, init);
  };

  function isDingTalk() {
    return /DingTalk|dingtalk/i.test(navigator.userAgent || "");
  }

  function showGate(status) {
    if (document.getElementById("db-dingtalk-gate")) return;
    var gate = document.createElement("div");
    gate.id = "db-dingtalk-gate";
    gate.style.cssText = [
      "position:fixed", "inset:0", "z-index:99999", "display:flex",
      "align-items:center", "justify-content:center",
      "background:rgba(246,247,249,.96)", "backdrop-filter:blur(12px)",
      "font:15px/1.7 'Microsoft YaHei',-apple-system,sans-serif", "color:#1c2a3a"
    ].join(";");
    var card = document.createElement("div");
    card.style.cssText = [
      "width:min(420px,90vw)", "padding:38px 34px", "border-radius:20px",
      "background:#fff", "box-shadow:0 18px 60px rgba(22,50,79,.12)",
      "text-align:center"
    ].join(";");
    var title = document.createElement("div");
    title.textContent = "图纸 AI 气泡标注工作台";
    title.style.cssText = "font-size:21px;font-weight:700;letter-spacing:-.4px;color:#16324f";
    var sub = document.createElement("div");
    sub.textContent = "请用企业钉钉账号登录，识别记录会绑定到你的账号";
    sub.style.cssText = "margin:10px 0 26px;font-size:13px;color:#8a95a3";
    var btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "用钉钉登录";
    btn.style.cssText = [
      "width:100%", "padding:13px", "border:0", "border-radius:12px",
      "background:#2f6fed", "color:#fff", "font-size:15px", "font-weight:600",
      "cursor:pointer"
    ].join(";");
    var tip = document.createElement("div");
    tip.style.cssText = "margin-top:16px;min-height:20px;font-size:12px;color:#e8493a";
    card.appendChild(title);
    card.appendChild(sub);
    card.appendChild(btn);
    card.appendChild(tip);
    gate.appendChild(card);
    document.body.appendChild(gate);

    function fail(msg) {
      tip.textContent = msg;
      btn.disabled = false;
      btn.textContent = "用钉钉登录";
    }

    function exchange(code) {
      return fetch("/api/auth/dingtalk/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: code })
      }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
        .then(function (res) {
          if (!res.ok || !res.body.sid) throw new Error(res.body.error || "登录失败");
          saveSid(res.body.sid);
          window.location.reload();
        });
    }

    // 钉钉容器里 SDK 版本不统一：有内置 dd、有 2.10.3 的 requestAuthCode、
    // 也有新版的 getAuthCode。逐个 CDN 尝试，并把三种调用形态都兼容掉。
    var JSAPI_SOURCES = [
      "https://g.alicdn.com/dingding/dingtalk-jsapi/2.10.3/dingtalk.open.js",
      "https://g.alicdn.com/dingding/open-develop/1.9.1/dingtalk.js"
    ];
    function ddReady() {
      var d = window.dd;
      if (!d) return null;
      if (typeof d.getAuthCode === "function") return d;
      if (typeof d.requestAuthCode === "function") return d;
      if (d.runtime && d.runtime.permission &&
          typeof d.runtime.permission.requestAuthCode === "function") return d;
      return null;
    }
    function loadJsApi() {
      return new Promise(function (resolve, reject) {
        var d = ddReady();
        if (d) return resolve(d);
        var i = 0;
        function next() {
          if (i >= JSAPI_SOURCES.length) {
            return reject(new Error("钉钉 JSAPI 资源加载失败，请检查网络或改用电脑端扫码登录"));
          }
          var s = document.createElement("script");
          s.src = JSAPI_SOURCES[i++];
          s.onload = function () {
            var found = ddReady();
            if (found) return resolve(found);
            // 部分 SDK 异步挂载 dd，稍等再判一次
            setTimeout(function () { if (ddReady()) resolve(ddReady()); else next(); }, 400);
          };
          s.onerror = function () { next(); };
          document.head.appendChild(s);
        }
        next();
      });
    }

    function requestCode(dd, status) {
      return new Promise(function (resolve, reject) {
        var done = false;
        var timer = setTimeout(function () {
          if (done) return;
          done = true;
          reject(new Error("获取免登码超时，请确认是从钉钉工作台入口打开、且应用首页地址就是这个域名"));
        }, 12000);
        function finish(res) {
          if (done) return;
          var code = res && (res.code || res.authCode || (res.result && res.result.code));
          if (!code) return;
          done = true; clearTimeout(timer); resolve(code);
        }
        function fail(err) {
          if (done) return;
          done = true; clearTimeout(timer);
          reject(new Error("获取免登码失败：" +
            ((err && (err.errorMessage || err.message)) || "未知原因")));
        }
        // 新版企业内部网页应用免登需要 clientId，旧版三段式不需要，一并传
        var opt = { corpId: status.corpid, clientId: status.client_id || "",
                    onSuccess: finish, onFail: fail, success: finish, fail: fail };
        var picked = null;
        if (typeof dd.getAuthCode === "function") picked = dd.getAuthCode(opt);
        else if (typeof dd.requestAuthCode === "function") picked = dd.requestAuthCode(opt);
        else if (dd.runtime && dd.runtime.permission) picked = dd.runtime.permission.requestAuthCode(opt);
        if (picked && typeof picked.then === "function") picked.then(finish, fail);
      });
    }

    btn.addEventListener("click", function () {
      btn.disabled = true;
      btn.textContent = "正在登录…";
      tip.textContent = "";
      if (!isDingTalk() || !status.corpid) {
        // 电脑浏览器 / 拿不到 corpid：走扫码授权
        window.location.href = "/api/auth/dingtalk/oauth/start" + window.location.search;
        return;
      }
      loadJsApi().then(function (dd) {
        return requestCode(dd, status);
      }).then(function (code) {
        return exchange(code);
      }).catch(function (e) {
        fail(e.message || "免登失败");
        btn.onclick = function () {
          window.location.href = "/api/auth/dingtalk/oauth/start" + window.location.search;
        };
        btn.disabled = false;
        btn.textContent = "改用扫码登录";
      });
    });
  }

  fetch("/api/auth/status").then(function (r) { return r.json(); }).then(function (st) {
    // 给 local-overrides.js 的「未登录」回退判断用
    window.dbAuthMode = (st && st.mode) || "demo";
    if (st && st.mode === "dingtalk" && !st.authenticated) showGate(st);
  }).catch(function () {});
})();
