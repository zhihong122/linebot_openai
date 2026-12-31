/* 手機行事曆測試頁：向後端要一條短效連結，再用外部瀏覽器打開。 */
(() => {
  'use strict';
  const id = document.getElementById('app').dataset.liffId;
  const button = document.getElementById('add'), result = document.getElementById('result');
  const show = text => { result.textContent = text; };

  async function add() {
    button.disabled = true;
    show('準備中…');
    try {
      const response = await fetch('/liff/api/phone-calendar/test', {
        method: 'POST', headers: {Authorization: `Bearer ${liff.getIDToken() || ''}`},
      });
      const data = await response.json().catch(() => ({}));
      if (response.status === 401) { liff.logout(); liff.login({redirectUri: location.href}); return; }
      if (!response.ok) throw new Error(data.error);
      liff.openWindow({url: location.origin + data.path, external: true});
      result.innerHTML = '<b></b><ol><li>在瀏覽器裡把提醒加入行事曆</li><li>鎖上手機，等通知</li><li>測完可以在行事曆刪除</li></ol>';
      result.querySelector('b').textContent = `提醒時間：${data.at}`;
    } catch (error) {
      show(error.message || '沒有成功，請再試一次。');
    }
    button.disabled = false;
  }

  (async () => {
    try { await liff.init({liffId: id, withLoginOnExternalBrowser: true}); } catch (_) { return show('無法開啟，請從 LINE 重新進入。'); }
    if (!liff.isLoggedIn()) { liff.login({redirectUri: location.href}); return; }
    button.disabled = false;
    button.onclick = add;
  })();
})();
