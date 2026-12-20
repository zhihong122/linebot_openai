(function () {
  var liffId = document.body.getAttribute("data-liff-id");
  var chk = document.getElementById("chk");
  var agree = document.getElementById("agree");
  var msg = document.getElementById("msg");
  var ask = document.getElementById("ask");
  var done = document.getElementById("done");

  function say(text) { msg.textContent = text; }

  function show(consented) {
    ask.classList.toggle("hidden", consented);
    done.classList.toggle("hidden", !consented);
  }

  function call(action) {
    return fetch("/liff/api/email-consent", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: action, idToken: liff.getIDToken() })
    }).then(function (r) {
      return r.json().then(function (body) { return { ok: r.ok, status: r.status, body: body }; });
    });
  }

  function closeSoon() {
    setTimeout(function () { if (liff.isInClient()) liff.closeWindow(); }, 1500);
  }

  chk.addEventListener("change", function () { agree.disabled = !chk.checked; });

  if (!liffId || typeof liff === "undefined") {
    say("頁面尚未設定完成，請稍後再試。");
    return;
  }

  liff.init({ liffId: liffId }).then(function () {
    if (!liff.isLoggedIn()) { liff.login({ redirectUri: location.href }); return; }
    return call("status").then(function (res) { if (res.ok) show(res.body.consented); });
  }).catch(function () { say("LINE 初始化失敗，請從 LINE 重新開啟本頁。"); });

  agree.addEventListener("click", function () {
    agree.disabled = true;
    call("agree").then(function (res) {
      if (res.ok) { show(true); say("已完成設定，謝謝您！"); closeSoon(); return; }
      if (res.status === 409) say("未取得電子郵件權限，請在 LINE 授權畫面允許提供電子郵件。");
      else say("儲存失敗，請稍後再試。");
      agree.disabled = !chk.checked;
    }).catch(function () { say("連線失敗，請稍後再試。"); agree.disabled = !chk.checked; });
  });

  document.getElementById("decline").addEventListener("click", function () {
    say("您已選擇不提供電子郵件，其他功能仍可正常使用。");
    closeSoon();
  });

  document.getElementById("withdraw").addEventListener("click", function () {
    call("withdraw").then(function (res) {
      if (res.ok) { show(false); chk.checked = false; agree.disabled = true; say("已撤回同意並刪除您的電子郵件。"); }
      else say("撤回失敗，請稍後再試。");
    }).catch(function () { say("連線失敗，請稍後再試。"); });
  });
})();
