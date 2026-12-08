/* 本地改造层：登录流程置空 + 识别方案固定为 DeepSeek。
   在原站 app.js 之后执行；整份文件停用即可回滚。 */
(function () {
  "use strict";

  // 复刻版移除了微信登录。原站脚本判定「未登录」时会调它，
  // 以前直接 return false，导致点上传毫无反应；现在改走钉钉登录。
  window.startWechatLogin = function () {
    if (window.dbAuthMode === "demo") {
      var fi = document.getElementById("file-input");
      if (fi) fi.click();
      return true;
    }
    window.location.href = "/api/auth/dingtalk/oauth/start" + window.location.search;
    return true;
  };
  window.showAuthGate = window.showAuthGate || function () {};

  // 兜底：确保登录弹窗始终不可见
  var gate = document.getElementById("auth-gate");
  if (gate) {
    gate.hidden = true;
    gate.style.display = "none";
  }

  // 识别方案统一到 DeepSeek-OCR（可在下拉中切到 OCR 2 / VL2）
  ["recognition-route", "ocr-provider"].forEach(function (id) {
    var select = document.getElementById(id);
    if (select && select.querySelector('option[value="deepseek-ocr"]')) {
      select.value = "deepseek-ocr";
    }
  });

  // 【2026-11-17 修】这里原来把主题钉死成浅色：
  //   document.body.classList.add("theme-light") + MutationObserver 补挂，
  // 于是 app.js 的 applyTheme 刚切到深色就被这段代码加回来，主题按钮永远没反应。
  // 默认浅色改由 index.html 的首屏脚本 + app.js 的 currentTheme 默认值负责，
  // 这里不再干预，让用户的选择能留下来。
})();
