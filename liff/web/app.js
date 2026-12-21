/* 安心藥管家：長者端 LIFF 頁面
 * 頁面：/liff/today（今日用藥＋我已服藥）、/liff/mine（我的藥物＋服藥提醒）、
 *       /liff/sick（不舒服回報）、/liff/calendar（行事曆＋看診資料）
 * 所有 API 都帶 ID token，後端驗證後才知道是誰；前端不傳 userId 或 patient_id。
 */
(() => {
  'use strict';
  const app = document.getElementById('app');
  const LIFF_ID = app.dataset.liffId;
  const SLOT_ICON = {breakfast: ['sun', '#e09a1a'], lunch: ['sun-high', '#e0512f'], dinner: ['moon', '#2f6fd0'], bedtime: ['bed', '#6b55c9'], other: ['clock', '#666']};
  // 依劑型顯示圖示；判斷不出劑型時用灰色藥丸，不猜。
  const KIND = {
    tablet: ['pill', '#fdece6', '#c4522a', '錠劑'],
    capsule: ['capsule-horizontal', '#e6effb', '#3d7fc4', '膠囊'],
    liquid: ['medicine-syrup', '#e8f5ec', '#2f8a4f', '口服液'],
    topical: ['droplet', '#f0ebfb', '#7a62c9', '外用'],
    injection: ['vaccine', '#fff3df', '#b06d00', '注射'],
    unknown: ['pill', '#f1f3f5', '#777', '劑型未標示'],
  };
    const SYMPTOMS = [['頭暈', 'spiral', '#7a62c9'], ['頭痛', 'brain', '#c4522a'], ['想吐', 'mood-sick', '#2f8a4f'], ['睡不好', 'zzz', '#3d7fc4']];
  const REASONS = ['服用後不舒服', '醫師指示停用', '暫時沒有服用'];
  const WD = '日一二三四五六';
  const UNDO_MS = 5000;

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const $ = s => app.querySelector(s);
  const $$ = s => app.querySelectorAll(s);
  const toast = text => {
    const t = document.getElementById('toast');
    t.textContent = text; t.classList.add('on');
    clearTimeout(toast.timer); toast.timer = setTimeout(() => t.classList.remove('on'), 2200);
  };
  const fail = message => { app.innerHTML = `<div class="cd"><p class="err">${esc(message)}</p><button class="go ghost" id="retry">重新載入</button></div>`; $('#retry').onclick = () => location.reload(); };

  async function api(method, path, body) {
    const token = liff.getIDToken();
    if (!token) { liff.login({redirectUri: location.href}); throw new Error('請重新登入'); }
    const response = await fetch('/liff/api/elder/' + path, {
      method,
      headers: Object.assign({Authorization: 'Bearer ' + token}, body ? {'Content-Type': 'application/json'} : {}),
      body: body ? JSON.stringify(body) : undefined,
    });
    let data = {};
    try { data = await response.json(); } catch (_) { /* 非 JSON */ }
    if (response.status === 401) { liff.logout(); liff.login({redirectUri: location.href}); }
    if (!response.ok) throw new Error(data.error || '系統暫時無法完成，請稍後再試。');
    return data;
  }

  // 用使用者身分在聊天室送出觸發文字，機器人收到後用 reply 回傳同格式紀錄（不用推播額度）。
  function canChat() {
    try { return liff.isInClient() && liff.getContext() && liff.getContext().type === 'utou'; } catch (_) { return false; }
  }
  async function sendReceipt(receipt) {
    if (!receipt || !canChat()) return false;
    try { await liff.sendMessages([{type: 'text', text: receipt.text}]); return true; } catch (_) { return false; }
  }
  async function backToChat(receipt, fallback) {
    if (await sendReceipt(receipt)) { liff.closeWindow(); return; }
    toast(fallback || '請回到聊天室繼續');
  }
  const busy = (button, on) => { if (button) { button.disabled = on; } };

  const fmtDate = s => { const [d, t] = s.split('T'); const x = new Date(d + 'T00:00'); return {m: x.getMonth() + 1, d: x.getDate(), w: '週' + WD[x.getDay()], t}; };

  /* ---------------- 今日用藥 ---------------- */
  function pageToday() {
    let data = null;
    let undo = null;
    const draw = () => {
      const current = data.slots.find(s => s.items.length && !s.taken);
      const cards = data.slots.map(s => {
        const [icon, color] = SLOT_ICON[s.slot];
        const state = !s.items.length ? '' : s.taken ? 'done' : 'todo';
        const takenAt = s.items.map(i => i.taken_at).filter(Boolean).sort().pop();
        let foot;
        if (!s.items.length) foot = `<div class="wait">今天沒有${esc(s.name)}藥</div>`;
        else if (s.taken) foot = `<div class="ok"><i class="ti ti-check" aria-hidden="true"></i>已吃 ${esc(takenAt || '')}${undo && undo.slot === s.slot ? '<button class="undo" id="undo">復原</button>' : ''}</div>`;
        else foot = `<button class="go" data-take="${esc(s.slot)}">我吃了</button>`;
        return `<section class="cd slotcard ${state} ${s === current ? 'now' : ''}">
          <div class="slot"><i class="ti ti-${icon}" style="color:${color}" aria-hidden="true"></i>${esc(s.name)}<small>${esc(s.time || '')}</small></div>
          ${s.items.length ? `<div class="tagline">${s.taken ? '已服藥' : '尚未回報'}</div><div class="li">${s.items.map(i => `<div>${esc(i.name)}　${esc(i.dose)}${i.relation ? '　' + esc(i.relation) : ''}${i.instructions ? `<br><small>${esc(i.instructions)}</small>` : ''}</div>`).join('')}</div>` : ''}
          ${foot}</section>`;
      }).join('');
      const taken = data.slots.flatMap(s => s.items.filter(i => i.taken_at).map(i => [i.name, s.name, i.taken_at]));
      app.innerHTML = `<h1>今日用藥</h1><p class="sub">${esc(data.patient_name)}　${esc(data.date)}</p>${cards}
        <section class="cd"><h2>今日紀錄</h2>${taken.map(([n, s, t]) => `<div class="row"><span>${esc(n)}</span><span>${esc(s)} ${esc(t)}</span></div>`).join('') || '<div class="wait">今天尚未登記</div>'}</section>`;
      $$('[data-take]').forEach(b => b.onclick = () => take(b, b.dataset.take));
      const u = $('#undo'); if (u) u.onclick = () => revert(u);
    };
    const take = async (button, slot) => {
      if (undo) await flush();
      busy(button, true);
      try {
        const r = await api('POST', `today/${slot}/taken`);
        data = r.today;
        const mine = {slot, ids: r.undo.schedule_ids, at: r.undo.taken_at, receipt: r.receipt};
        mine.timer = setTimeout(() => { if (undo === mine) flush(); }, UNDO_MS);
        undo = mine;
        draw();
      } catch (e) { toast(e.message); busy(button, false); }
    };
    const flush = async () => {
      const done = undo; undo = null;
      if (!done) return;
      clearTimeout(done.timer);
      if (data) draw();
      if (!await sendReceipt(done.receipt) && !canChat()) toast('已記錄服藥');
    };
    const revert = async button => {
      const mine = undo; if (!mine) return;
      clearTimeout(mine.timer); undo = null; busy(button, true);
      try {
        const r = await api('POST', `today/${mine.slot}/undo`, {schedule_ids: mine.ids, taken_at: mine.at, receipt_id: mine.receipt && mine.receipt.id});
        data = r.today; toast('已復原');
      } catch (e) { toast(e.message); }
      draw();
    };
    document.addEventListener('visibilitychange', () => { if (document.hidden && undo) flush(); });
    api('GET', 'today').then(r => { data = r; draw(); }).catch(e => fail(e.message));
  }

  /* ---------------- 我的藥物 ---------------- */
  function pageMine() {
    let meds = null, rem = null, today = null;
    let stopId = null, reason = null, offConfirm = false;
    let tab = 'meds', showStopped = false;
    const md = s => { const [, m, d] = s.split('-'); return `${+m}/${+d}`; };
    let openId = null;
    const drugRow = d => {
      const [icon, bg, fg, label] = KIND[d.kind] || KIND.unknown;
      const low = d.days_left != null && d.days_left <= 7;
      const open = openId === d.id;
      const left = d.remaining != null ? `${esc(d.remaining)}<small>${esc(d.unit)}</small>` : '<small>未知</small>';
      const stopBox = stopId === d.id ? `<div class="warnbox"><b>為什麼要停用？</b><div class="chips">${REASONS.map(r => `<button data-reason="${esc(r)}" aria-pressed="${reason === r}">${esc(r)}</button>`).join('')}</div>
          <div class="note">停藥前仍建議先詢問醫師或藥師。原始藥單與服藥紀錄會保留。</div><div class="note err" id="stopErr"></div>
          <div class="two"><button class="sec" data-cancel="1">取消</button><button class="go red" data-confirm="${esc(d.id)}" style="padding:10px;font-size:16px">確認停用</button></div></div>`
        : `<div class="acts"><button class="go soft" data-ask="${esc(d.id)}"><i class="ti ti-message-question" aria-hidden="true"></i>問這顆藥</button><button class="link" data-stop="${esc(d.id)}">停用</button></div>`;
      const detail = open ? `<div class="detail">
          ${d.generic || d.dosage ? `<div class="kv"><span>成分</span><span>${esc(d.generic)}${d.generic && d.dosage ? '　' : ''}${esc(d.dosage)}</span></div>` : ''}
          ${d.expected_end ? `<div class="kv"><span>大約吃到</span><span class="${low ? 'lowtxt' : ''}">${esc(d.expected_end)}</span></div>` : ''}
          ${d.total != null && d.remaining != null ? `<div class="kv"><span>這次領藥</span><span>${esc(d.total)} ${esc(d.unit)}</span></div>` : ''}
          ${d.dispense_date ? `<div class="kv"><span>開藥日期</span><span>${esc(d.dispense_date)}</span></div>` : ''}
          ${d.upcoming ? '' : stopBox}</div>` : '';
      return `<li class="drow ${open ? 'open' : ''}">
        <button class="dhead" data-open="${esc(d.id)}" aria-expanded="${open}">
          <span class="pl" style="background:${bg};color:${fg}" title="${label}"><i class="ti ti-${icon}" aria-label="${label}"></i></span>
          <span class="dmain"><b>${esc(d.name)}</b><span>${esc(d.instructions || '用法請看藥袋')}</span>
            ${low ? `<em class="lowtag">快吃完了</em>` : ''}${d.upcoming ? '<em class="bd">尚未開始</em>' : ''}</span>
          <span class="dleft ${low ? 'lowtxt' : ''}"><small>剩</small>${left}</span>
          <i class="ti ti-chevron-${open ? 'up' : 'down'} chev" aria-hidden="true"></i>
        </button>${detail}</li>`;
    };
    const remindCard = () => {
      if (!rem) return '';
      if (!rem.available) return `<section class="cd"><h2>服藥提醒</h2><div class="note">${esc(rem.message)}</div></section>`;
      return `<section class="cd"><div class="tg">服藥提醒<button class="sw" id="remSw" aria-label="服藥提醒" aria-pressed="${rem.enabled}"></button></div>
        ${offConfirm ? `<div class="warnbox">關閉後，本人及照護人員都不再收到服藥通知。原有排程與紀錄會保留。<div class="two"><button class="sec" id="offNo">取消</button><button class="go red" id="offYes" style="padding:10px;font-size:16px">確認關閉</button></div></div>` : ''}
        <div class="note" style="margin-top:6px">${rem.enabled ? '滿 30 分鐘未回報會再提醒一次。' : '目前不會收到服藥提醒。'}${rem.worker ? '<br>' + esc(rem.worker) : ''}</div></section>
        <section class="cd"><h2>未回報通知對象</h2><div class="note" style="margin-bottom:6px">未回報滿 60 分鐘後，打開的人會收到您的姓名和服藥時段。</div>
        ${rem.enabled ? (rem.contacts.map(c => `<div class="tg" style="padding:7px 0">${esc(c.name)}<button class="sw" data-contact="${esc(c.key)}" aria-label="通知 ${esc(c.name)}" aria-pressed="${c.allowed}"></button></div>`).join('') || '<div class="wait">目前沒有可通知的家屬或看護</div>') : '<div class="wait">開啟服藥提醒後才能選擇</div>'}</section>`;
    };
    const timesCard = () => {
      if (!today) return '';
      const rows = today.slots.filter(s => s.items.length).map(s => `<div class="row"><span>${esc(s.name)}　${esc(s.time || '')}</span><span>${s.taken ? '已服' : '尚未回報'}</span></div>`).join('');
      return `<section class="cd"><h2>服藥時間</h2>${rows || '<div class="wait">今天沒有服藥排程</div>'}<div class="note">未回報不代表漏服。</div></section>`;
    };
    const draw = () => {
      const tabs = `<div class="tabs" role="tablist">
          <button role="tab" data-tab="meds" aria-selected="${tab === 'meds'}"><i class="ti ti-pill" aria-hidden="true"></i>我的藥</button>
          <button role="tab" data-tab="remind" aria-selected="${tab === 'remind'}"><i class="ti ti-bell" aria-hidden="true"></i>提醒設定</button></div>`;
      const lowCount = meds.current.filter(d => d.days_left != null && d.days_left <= 7).length;
      const meds_html = `<h3 class="sh">正在吃 ${meds.current.length} 種藥${lowCount ? `<span class="lowtxt">・${lowCount} 種快吃完了</span>` : ''}</h3>
        ${meds.current.length ? `<ul class="dlist">${meds.current.map(drugRow).join('')}</ul><p class="note" style="margin:-4px 4px 0">點藥名可以看詳細、問藥或停用</p>` : '<section class="cd"><div class="wait">目前沒有使用中的藥物</div></section>'}
        <h3 class="sh">新的藥</h3>
        <button class="go" id="capture"><i class="ti ti-camera" aria-hidden="true"></i>拍攝藥袋</button>
        ${meds.stopped.length ? `<button class="fold" id="fold" aria-expanded="${showStopped}">已停用的藥（${meds.stopped.length}）<i class="ti ti-chevron-${showStopped ? 'up' : 'down'}" aria-hidden="true"></i></button>
          ${showStopped ? `<section class="cd muted">${meds.stopped.map(d => `<div class="row"><span>${esc(d.name)}</span><span class="note">${d.dispense_date ? esc(d.dispense_date) + ' 開藥' : ''}</span></div>`).join('')}</section>` : ''}` : ''}`;
      app.innerHTML = `<h1>我的藥物</h1><p class="sub">${esc(meds.patient_name)}</p>${tabs}
        ${tab === 'meds' ? meds_html : remindCard() + timesCard()}`;
      $$('[data-tab]').forEach(b => b.onclick = () => { tab = b.dataset.tab; stopId = null; offConfirm = false; draw(); });
      const f = $('#fold'); if (f) f.onclick = () => { showStopped = !showStopped; draw(); };
      $$('[data-open]').forEach(b => b.onclick = () => { openId = openId === b.dataset.open ? null : b.dataset.open; stopId = null; draw(); });
      bind();
    };
    const bind = () => {
      $$('[data-ask]').forEach(b => b.onclick = async () => {
        busy(b, true);
        try { const r = await api('POST', `medications/${encodeURIComponent(b.dataset.ask)}/ask`); await backToChat(r.receipt, '請回到聊天室，從「我的藥物」選擇要問的藥'); }
        catch (e) { toast(e.message); } busy(b, false);
      });
      $$('[data-stop]').forEach(b => b.onclick = () => { stopId = b.dataset.stop; reason = null; draw(); });
      $$('[data-reason]').forEach(b => b.onclick = () => { reason = b.dataset.reason; draw(); });
      $$('[data-cancel]').forEach(b => b.onclick = () => { stopId = null; draw(); });
      $$('[data-confirm]').forEach(b => b.onclick = async () => {
        if (!reason) { $('#stopErr').textContent = '請先選停用原因'; return; }
        busy(b, true);
        try { const r = await api('POST', `medications/${encodeURIComponent(b.dataset.confirm)}/stop`, {reason}); meds = r.medications; stopId = null; await sendReceipt(r.receipt); toast('已停用，並通知家屬'); }
        catch (e) { toast(e.message); }
        draw();
      });
      if ($('#capture')) $('#capture').onclick = async e => {
        busy(e.currentTarget, true);
        try { const r = await api('POST', 'capture'); await backToChat(r.receipt, '請回到聊天室，直接傳送藥袋照片'); }
        catch (err) { toast(err.message); } busy(e.currentTarget, false);
      };
      const sw = $('#remSw');
      if (sw) sw.onclick = () => { if (rem.enabled) { offConfirm = true; draw(); } else setRem({enabled: true}); };
      if ($('#offNo')) { $('#offNo').onclick = () => { offConfirm = false; draw(); }; $('#offYes').onclick = () => { offConfirm = false; setRem({enabled: false}); }; }
      $$('[data-contact]').forEach(b => b.onclick = () => setRem({contact: b.dataset.contact, allow: b.getAttribute('aria-pressed') !== 'true'}));
    };
    const setRem = async change => {
      try { const r = await api('POST', 'reminders', change); rem = r.reminders; if (r.receipt) sendReceipt(r.receipt); }
      catch (e) { toast(e.message); }
      draw();
    };
    Promise.all([api('GET', 'medications'), api('GET', 'reminders').catch(() => null), api('GET', 'today').catch(() => null)])
      .then(([m, r, t]) => { meds = m; rem = r && r.reminders; today = t; draw(); })
      .catch(e => fail(e.message));
  }

  /* ---------------- 不舒服回報 ---------------- */
  function pageSick() {
    const chosen = new Set();
    app.innerHTML = `<h1>哪裡不舒服？</h1><p class="sub">可以複選，也可以只寫其他</p>
      <div class="sym">${SYMPTOMS.map(([s, icon, color]) => `<button data-sym="${esc(s)}" aria-pressed="false"><i class="ti ti-${icon}" style="color:${color}" aria-hidden="true"></i>${esc(s)}</button>`).join('')}</div>
      <div class="fm"><label for="other">其他狀況</label><input id="other" maxlength="100" placeholder="例如：胸悶、皮膚癢" autocomplete="off"></div>
      <div class="note err" id="hint"></div><button class="go" id="send">送出</button>
      <p class="note">胸痛、呼吸困難、意識不清等緊急狀況，請直接撥打 119 或使用圖文選單的「緊急求助」。</p>`;
    $$('[data-sym]').forEach(b => b.onclick = () => {
      const on = b.getAttribute('aria-pressed') !== 'true';
      b.setAttribute('aria-pressed', on); on ? chosen.add(b.dataset.sym) : chosen.delete(b.dataset.sym);
      $('#hint').textContent = '';
    });
    $('#send').onclick = async e => {
      const other = $('#other').value.trim();
      if (!chosen.size && !other) { $('#hint').textContent = '請先選一項，或寫下其他狀況'; return; }
      busy(e.currentTarget, true);
      try {
        const r = await api('POST', 'discomfort', {symptoms: [...chosen], other});
        if (await sendReceipt(r.receipt)) { liff.closeWindow(); return; }
        app.innerHTML = '<div class="cd done-screen"><i class="ti ti-circle-check" aria-hidden="true"></i><h2>已記錄</h2><p class="note">家屬端可在「不舒服紀錄」中查看。</p></div>';
      } catch (err) { toast(err.message); busy(e.currentTarget, false); }
    };
  }

  /* ---------------- 行事曆 ---------------- */
  function pageCalendar() {
    let data = null, edit = null, del = null;
    const draw = () => {
      const list = data.events.map(e => {
        const x = fmtDate(e.starts_at);
        const tools = edit === e.id
          ? `<div class="fm" style="margin-top:10px"><input type="datetime-local" id="newDt" value="${esc(e.starts_at)}" min="${esc(data.min)}" aria-label="新的日期時間"><div class="two"><button class="sec" data-close="1">取消</button><button class="go" data-save="${esc(e.id)}" style="padding:10px;font-size:16px">儲存</button></div></div>`
          : del === e.id
            ? `<div class="warnbox">確定刪除「${esc(e.title)}」？<div class="two"><button class="sec" data-close="1">取消</button><button class="go red" data-remove="${esc(e.id)}" style="padding:10px;font-size:16px">確認刪除</button></div></div>`
            : `<div class="two"><button class="sec" data-edit="${esc(e.id)}">改時間</button><button class="sec" data-del="${esc(e.id)}">刪除</button></div>`;
        const countdown = e.follow_up && e.days_left >= 0 ? `<div class="tagline note">${e.days_left === 0 ? '今天回診' : `距離回診 ${e.days_left} 天`}</div>` : '';
        return `<section class="cd"><div class="ev"><div class="dt"><small>${x.m}月</small><b>${x.d}</b><small>${x.w}</small></div>
          <div><div class="evt">${esc(e.title)}${e.follow_up ? '<span class="bd">回診</span>' : ''}</div><div class="note">${esc(x.t)}　${esc(e.location || '地點未填寫')}</div>${countdown}</div></div>${tools}</section>`;
      }).join('') || '<section class="cd"><div class="wait">目前沒有行程</div></section>';
      app.innerHTML = `<h1>行事曆</h1><p class="sub">${esc(data.patient_name)}</p>${list}
        <section class="cd fm"><h2 style="margin:0">新增行程</h2>
          <input id="title" maxlength="40" placeholder="行程名稱，例如：回診、領藥" aria-label="行程名稱" autocomplete="off">
          <input id="place" maxlength="100" placeholder="地點（可不填）" aria-label="地點" autocomplete="off">
          <input type="datetime-local" id="when" min="${esc(data.min)}" aria-label="日期時間">
          <div class="note err" id="addErr"></div><button class="go" id="add">新增</button></section>
        <button class="go ghost" id="visit"><i class="ti ti-report-medical" aria-hidden="true"></i>看診資料（給醫師看）</button>`;
      $$('[data-edit]').forEach(b => b.onclick = () => { edit = b.dataset.edit; del = null; draw(); });
      $$('[data-del]').forEach(b => b.onclick = () => { del = b.dataset.del; edit = null; draw(); });
      $$('[data-close]').forEach(b => b.onclick = () => { edit = del = null; draw(); });
      $$('[data-save]').forEach(b => b.onclick = () => change(b, 'PATCH', b.dataset.save, {starts_at: $('#newDt').value}));
      $$('[data-remove]').forEach(b => b.onclick = () => change(b, 'DELETE', b.dataset.remove));
      $('#add').onclick = async e => {
        const title = $('#title').value.trim(), when = $('#when').value;
        if (!title || !when) { $('#addErr').textContent = '請填行程名稱和日期時間'; return; }
        busy(e.currentTarget, true);
        try { const r = await api('POST', 'calendar', {title, location: $('#place').value.trim(), starts_at: when}); data = r.calendar; sendReceipt(r.receipt); toast('行程新增完成'); }
        catch (err) { toast(err.message); }
        draw();
      };
      $('#visit').onclick = async e => {
        busy(e.currentTarget, true);
        try { const r = await api('POST', 'visit-report'); liff.openWindow({url: r.url, external: false}); }
        catch (err) { toast(err.message); } busy(e.currentTarget, false);
      };
    };
    const change = async (button, method, id, body) => {
      busy(button, true);
      try { const r = await api(method, `calendar/${encodeURIComponent(id)}`, body); data = r.calendar; edit = del = null; sendReceipt(r.receipt); toast(method === 'DELETE' ? '已刪除' : '已修改'); }
      catch (e) { toast(e.message); }
      draw();
    };
    api('GET', 'calendar').then(r => { data = r; draw(); }).catch(e => fail(e.message));
  }

  const PAGES = {today: pageToday, mine: pageMine, sick: pageSick, calendar: pageCalendar};

  async function start() {
    if (!LIFF_ID || LIFF_ID === '__LIFF_ID__') return fail('LIFF 尚未設定，請聯絡管理員。');
    try { await liff.init({liffId: LIFF_ID, withLoginOnExternalBrowser: true}); }
    catch (e) { return fail('無法開啟頁面，請從 LINE 圖文選單重新進入。'); }
    if (!liff.isLoggedIn()) { liff.login({redirectUri: location.href}); return; }
    const page = location.pathname.replace(/\/+$/, '').split('/').pop();
    (PAGES[page] || pageToday)();
  }
  start();
})();
