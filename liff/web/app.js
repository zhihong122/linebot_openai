/* 安心藥管家：長者端 LIFF 頁面
 * 頁面：/liff/today（今日用藥：現在要吃的藥＋我吃了）、/liff/capture（拍藥袋）、/liff/mine（我的藥物，含問藥；/liff/ask 同頁）、
 *       /liff/sick（不舒服回報）、/liff/calendar（行事曆）
 * 每頁用主選單同一張圖示；有多個部分時，頂端是編號目錄，每個部分有色帶標題列。
 * 所有 API 都帶 ID token，後端驗證後才知道是誰；前端不傳 userId 或 patient_id。
 */
(() => {
  'use strict';
  const app = document.getElementById('app');
  const LIFF_ID = app.dataset.liffId;
  // 同一個視窗再開一次頁面時（示範檔、重新整理），舊頁面的計時器不能再畫到畫面上。
  const GEN = (window.__liffGen = (window.__liffGen || 0) + 1);
  const alive = () => window.__liffGen === GEN;
  // 關頁面前要先送出的東西（例如「我吃了」還在可改回時間內的聊天室紀錄）。
  let beforeClose = null;
  async function closePage() {
    if (beforeClose) { const f = beforeClose; beforeClose = null; await f(); }
    liff.closeWindow();
  }
  /* ---------- 語言 ----------
   * 順序：使用者手動選過的 → LINE App 語言（SDK 取不到時會改用手機瀏覽器語言）→ 中文。
   * 不是中文、也不在 LANGS 裡的語言（例如菲律賓文）顯示英文。翻譯表在 i18n.js。
   * 送回後端的值（症狀、停用原因）和聊天室紀錄一律維持中文，家屬才看得懂。 */
  const LANGS = [['zh', '中文'], ['en', 'English'], ['id', 'Bahasa Indonesia'], ['vi', 'Tiếng Việt']];
  const LANG_KEY = 'liff_lang';
  function detectLang() {
    let v = '';
    try { v = localStorage.getItem(LANG_KEY) || ''; } catch (_) { /* 無法使用儲存空間 */ }
    if (LANGS.some(l => l[0] === v)) return v;
    v = '';
    try { v = liff.getAppLanguage() || ''; } catch (_) { /* 舊版 SDK */ }
    v = (v || navigator.language || 'zh').toLowerCase().split(/[-_]/)[0];
    if (v === 'in') v = 'id'; // 印尼文的舊代碼
    return LANGS.some(l => l[0] === v) ? v : 'en';
  }
  let lang = detectLang();
  const zh = () => lang === 'zh';
  const has = k => Object.prototype.hasOwnProperty.call(window.LIFF_I18N || {}, k);
  // t('中文原文', {變數})：填入 HTML 的變數由呼叫端先 esc()。
  const t = (k, v) => {
    const i = LANGS.findIndex(l => l[0] === lang) - 1;
    const text = i >= 0 && has(k) ? window.LIFF_I18N[k][i] : k;
    return v ? text.replace(/\{(\w+)\}/g, (m, n) => (n in v ? v[n] : m)) : text;
  };
  // 句子裡帶餐別：餐別改小寫，再把句首改大寫。
  const tSlot = (k, name) => {
    const x = t(k, {slot: zh() ? name : t(name).toLowerCase()});
    return x.charAt(0).toUpperCase() + x.slice(1);
  };
  // 後端傳來的訊息：有翻譯就翻；沒有就顯示通用說明並附上原文。
  const tMsg = m => {
    m = String(m ?? '');
    if (zh() || !m || has(m)) return t(m);
    const at = m.match(/^排程最近執行：(.+)。$/);
    if (at) return t('排程最近執行：{at}。', {at: at[1]});
    return /[\u4e00-\u9fff]/.test(m) ? `${t('系統暫時無法完成，請稍後再試。')} (${m})` : m;
  };
  // 藥袋資料保留原文，後面附翻譯，方便和藥袋核對。只翻「數字＋單位」和固定的飯前飯後，其他不猜。
  const tUnit = u => (zh() || !has(u) ? u : `${u} (${t(u)})`);
  const doseHelp = d => {
    if (zh()) return '';
    const m = String(d ?? '').trim().match(/^(\d+(?:\.\d+)?)\s*(顆|粒|錠|包|毫升|份)$/);
    return m ? `${m[1]} ${t(m[2])}` : d === '未標示' ? t(d) : '';
  };
  const relation = x => (zh() || !has(x) ? x : `${x} (${t(x)})`);
  const langSelect = () => `<label class="lang"><i class="ti ti-language" aria-hidden="true"></i><select id="lang" aria-label="Language / 語言">${LANGS.map(([c, n]) => `<option value="${c}" ${c === lang ? 'selected' : ''}>${n}</option>`).join('')}</select></label>`;
  async function setLang(next) {
    if (beforeClose) { const f = beforeClose; beforeClose = null; await f(); }
    lang = next;
    try { localStorage.setItem(LANG_KEY, next); } catch (_) { /* 這次有效，下次重新偵測 */ }
    openPage();
  }
  const UNDO_MS = 6000;
  const WD = '日一二三四五六';
  const REASONS = ['服用後不舒服', '醫師指示停用', '暫時沒有服用'];
  const SYMPTOMS = [['頭暈', 'ds_0'], ['頭痛', 'ds_1'], ['想吐', 'ds_2'], ['睡不好', 'ds_3']];
  const SLOT_ICON = {breakfast: 'rp_0', lunch: 'td_1', dinner: 'td_2', bedtime: 'td_3', other: 'td_4'};
  const PAGE = {
    today: ['今日用藥', 'main_0', '#1f6f8b'],
    capture: ['拍藥袋', 'mymed_3', '#384eb4'],
    mine: ['我的藥物', 'main_1', '#2a63c4'],
    sick: ['不舒服回報', 'main_3', '#0f7f6e'],
    calendar: ['行事曆', 'main_4', '#1f5fa8'],
  };

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const ICON = n => (window.LIFF_ICONS && window.LIFF_ICONS[n]) || `/liff/static/icons/${n}.jpg`;
  const img = (n, cls = '') => `<img src="${ICON(n)}" alt="" class="${cls}">`;
  const $ = s => app.querySelector(s);
  const $$ = s => app.querySelectorAll(s);
  const pad = n => String(n).padStart(2, '0');
  const toast = text => {
    const box = document.getElementById('toast');
    box.textContent = tMsg(text); box.classList.add('on');
    clearTimeout(toast.timer); toast.timer = setTimeout(() => box.classList.remove('on'), 2200);
  };
  const busy = (button, on) => { if (button) button.disabled = on; };
  const fail = message => { app.innerHTML = `<div class="pad"><p class="err">${esc(tMsg(message))}</p><button class="sec" id="retry">${t('重新載入')}</button></div>`; $('#retry').onclick = () => location.reload(); };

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
    if (await sendReceipt(receipt)) { closePage(); return; }
    toast(fallback || '請回到聊天室繼續');
  }

  /* ---------- 共用版面：頁首、目錄、區塊 ---------- */
  let spyOff = null;
  // style：'tiles'＝今日用藥、我的藥物（頁首＋格子目錄）；'chips'＝其他頁（沒有頁首，目錄是三格大按鈕）
  function layout(page, sub, nav, body, style = 'tiles') {
    if (!alive()) return;
    const [name, icon, color] = PAGE[page];
    document.documentElement.style.setProperty('--fc', color);
    document.documentElement.lang = zh() ? 'zh-Hant' : lang;
    document.title = t(name);
    const badge = n => n.st === 'now' ? `<span class="badge">${t('現在')}</span>` : n.st === 'done' ? '<span class="badge ok">✓</span>' : '';
    let navHtml = '';
    if (nav.length && style === 'chips') {
      // 其他頁的目錄：一排最多三格，每格「編號＋圖示＋名稱」，多的換行，不藏後面的。
      navHtml = `<nav class="nav big" style="grid-template-columns:repeat(${Math.min(nav.length, 3)},1fr)" aria-label="${t('這一頁的部分')}">${nav.map((n, i) =>
        `<button data-j="${i}" class="${n.st || ''}"><span class="no">${i + 1}</span>${img(n.ic)}<span class="lb">${t(n.t)}</span>${badge(n)}</button>`).join('')}</nav>`;
    } else if (nav.length) {
      navHtml = `<nav class="nav" style="grid-template-columns:repeat(${nav.length},1fr)" aria-label="${t('這一頁的部分')}">${nav.map((n, i) =>
        `<button data-j="${i}" class="${n.st || ''} ${nav.length <= 2 ? 'wide' : ''}">${img(n.ic)}<span class="no">${i + 1}</span>${t(n.t)}${badge(n)}</button>`).join('')}</nav>`;
    }
    const head = style === 'chips' ? `<div class="langbar">${langSelect()}</div>` : `<header class="top">${img(icon)}<div><b>${t(name)}</b><small>${esc(sub)}</small></div>${langSelect()}</header>`;
    // 每頁最下面固定「回到主選單」：關掉頁面，回到聊天室和主選單。
    const foot = `<div class="lf"><button class="home" id="home"><i class="ti ti-layout-grid" aria-hidden="true"></i> ${t('回到主選單')}</button></div>`;
    app.innerHTML = `${head}${navHtml}${body}${foot}`;
    const home = $('#home'); if (home) home.onclick = () => { busy(home, true); closePage(); };
    const pick = $('#lang'); if (pick) pick.onchange = () => setLang(pick.value);
    $$('.nav [data-j]').forEach(b => b.onclick = () => document.getElementById('sx' + b.dataset.j).scrollIntoView({behavior: 'smooth', block: 'start'}));
    if (spyOff) spyOff();
    if (nav.length) {
      const spy = () => {
        if (!alive()) { window.removeEventListener('scroll', spy); return; }
        let active = 0;
        nav.forEach((_, i) => { const x = document.getElementById('sx' + i); if (x && x.getBoundingClientRect().top < 140) active = i; });
        $$('.nav [data-j]').forEach((b, i) => b.classList.toggle('on', i === active));
      };
      window.addEventListener('scroll', spy, {passive: true});
      spyOff = () => window.removeEventListener('scroll', spy);
      spy();
    } else spyOff = null;
  }
  const section = (i, s, body, note) => `<section class="sx${body ? '' : ' emp'}" id="sx${i}">
    <div class="sxh"><span class="num">${i + 1}</span>${img(s.ic)}<div><b>${t(s.t)}</b>${note ? `<small>${note}</small>` : ''}</div></div>
    ${body ? `<div class="sxb">${body}</div>` : ''}</section>`;
  const keepScroll = draw => { const y = window.scrollY; draw(); window.scrollTo(0, y); };

  /* ---------- 1 今日用藥：一次只看「現在要吃的藥」 ----------
   * 長者打開只看到一張大卡片：現在要吃哪一餐、吃哪幾顆、一顆大按鈕「我吃了」。
   * 其他時段縮成下面幾行狀態，點了才展開。 */
  function pageToday() {
    let data = null, undo = null, openSlot = null, askUnset = null;
    const mins = t => { const [h, m] = t.split(':').map(Number); return h * 60 + m; };
    const nowMin = () => { const d = new Date(); return d.getHours() * 60 + d.getMinutes(); };
    const drugs = s => `<ul class="dl">${s.items.map(x => `<li class="${x.status === 'taken' ? 'y' : ''}"><b>${esc(x.name)}</b><span>${esc(x.dose)}${doseHelp(x.dose) ? `<small>${esc(doseHelp(x.dose))}</small>` : ''}${x.relation ? `<small>${esc(relation(x.relation))}</small>` : ''}</span></li>`).join('')}</ul>`;
    // 只能改自己登記的；看護登記的要請看護或家屬改，避免以為沒吃又吃一次。
    const unsetBox = s => !s.can_unset ? (s.items.some(x => x.by_caregiver) ? `<p class="keep">${t('這是看護登記的，請不要再吃一次。有錯請告訴看護或家屬。')}</p>` : s.items.some(x => x.by_family) ? `<p class="keep">${t('這是家屬登記的，請不要再吃一次。有錯請告訴家屬。')}</p>` : '')
      : askUnset === s.slot ? `<div class="warn"><b>${t('確定還沒吃嗎？家屬看得到這次修改。')}</b><div class="two"><button class="sec" data-ask-unset="">${t('取消')}</button><button class="go red sm" data-unset="${esc(s.slot)}">${t('對，還沒吃')}</button></div></div>`
      : `<button class="sec" data-ask-unset="${esc(s.slot)}">${t('其實還沒吃')}</button>`;
    const draw = () => {
      const slots = data.slots.filter(s => s.items.length);
      const justDone = undo && slots.find(s => s.slot === undo.slot);
      const next = slots.find(s => !s.taken);
      const hero = justDone || next;
      let heroHtml;
      if (!slots.length) heroHtml = `<section class="hero none"><b class="ht">${t('今天沒有要吃的藥')}</b></section>`;
      else if (!hero) heroHtml = `<section class="hero done">${img('td_4')}<b class="ht">${t('今天的藥都吃完了')}</b><p>✓ ${t('做得很好')}</p></section>`;
      else if (hero.taken) {
        const at = hero.items.map(x => x.taken_at).filter(Boolean).sort().pop();
        heroHtml = `<section class="hero done">${img(SLOT_ICON[hero.slot])}<b class="ht">${esc(tSlot('{slot}的藥吃好了', hero.name))}</b><p>✓ ${t('{time} 已記錄', {time: esc(at || '')})}</p>
          ${undo ? `<button class="undo big" id="undo">${t('按錯了，還沒吃')}</button>` : ''}</section>`;
      } else {
        const late = hero.time && nowMin() > mins(hero.time) + 30;
        const soon = !hero.time || nowMin() >= mins(hero.time) - 60;
        const lead = late ? t('還沒吃') : soon ? t('現在要吃') : t('下一次吃');
        heroHtml = `<section class="hero todo"><div class="hh">${img(SLOT_ICON[hero.slot])}<div><small>${lead}</small><b class="ht">${esc(tSlot('{slot}的藥', hero.name))}</b>${hero.time ? `<span class="htime">${esc(hero.time)}${late ? `・${t('已經過了時間')}` : ''}</span>` : ''}</div></div>
          ${drugs(hero)}<button class="eat" data-take="${esc(hero.slot)}">✓ ${t('我吃了')}</button></section>`;
      }
      const rest = data.slots.filter(s => s !== hero).map(s => {
        const at = s.items.map(x => x.taken_at).filter(Boolean).sort().pop();
        const st = !s.items.length ? `<em class="n0">${t('沒有藥')}</em>` : s.taken ? `<em class="ok1">✓ ${t('已吃 {time}', {time: esc(at || '')})}${s.items.some(x => x.by_caregiver) ? `<small>${t('看護登記')}</small>` : s.items.some(x => x.by_family) ? `<small>${t('家屬登記')}</small>` : ''}</em>` : `<em class="w">${t('{time} 還沒吃', {time: esc(s.time || '')})}</em>`;
        const open = openSlot === s.slot && s.items.length;
        return `<li class="${!s.items.length ? 'off' : ''}"><button class="row" data-open="${esc(s.slot)}" ${s.items.length ? '' : 'disabled'} aria-expanded="${!!open}">${img(SLOT_ICON[s.slot])}<b>${esc(t(s.name))}</b>${st}</button>
          ${open ? `<div class="more">${drugs(s)}${s.taken ? unsetBox(s) : `<button class="go" data-take="${esc(s.slot)}">${esc(tSlot('{slot}的藥我吃了', s.name))}</button>`}</div>` : ''}</li>`;
      }).join('');
      layout('today', `${data.patient_name}・${data.date}`, [], `${heroHtml}<section class="others"><h3>${t('今天其他時間')}</h3><ul>${rest}</ul></section>`);
      $$('[data-take]').forEach(b => b.onclick = () => take(b, b.dataset.take));
      $$('[data-open]').forEach(b => b.onclick = () => { openSlot = openSlot === b.dataset.open ? null : b.dataset.open; askUnset = null; keepScroll(draw); });
      $$('[data-ask-unset]').forEach(b => b.onclick = () => { askUnset = b.dataset.askUnset || null; keepScroll(draw); });
      $$('[data-unset]').forEach(b => b.onclick = () => unset(b, b.dataset.unset));
      const u = $('#undo'); if (u) u.onclick = () => revert(u);
    };
    const take = async (button, slot) => {
      if (undo) await flush();
      busy(button, true);
      try {
        const r = await api('POST', `today/${slot}/taken`);
        data = r.today; openSlot = null;
        const mine = {slot, ids: r.undo.schedule_ids, at: r.undo.taken_at, receipt: r.receipt};
        mine.timer = setTimeout(() => { if (undo === mine) flush(); }, UNDO_MS);
        undo = mine; beforeClose = flush;
        window.scrollTo(0, 0); draw();
      } catch (e) { toast(e.message); busy(button, false); }
    };
    const unset = async (button, slot) => {
      if (undo) await flush();
      busy(button, true);
      try {
        const r = await api('POST', `today/${slot}/unset`);
        data = r.today; openSlot = null; askUnset = null; toast('已改回還沒吃');
        window.scrollTo(0, 0); draw();
      } catch (e) { toast(e.message); busy(button, false); }
    };
    const flush = async () => {
      const done = undo; undo = null; beforeClose = null;
      if (!done) return;
      clearTimeout(done.timer);
      if (data && alive()) keepScroll(draw);
      await sendReceipt(done.receipt);
    };
    const revert = async button => {
      const mine = undo; if (!mine) return;
      clearTimeout(mine.timer); undo = null; beforeClose = null; busy(button, true);
      try {
        const r = await api('POST', `today/${mine.slot}/undo`, {schedule_ids: mine.ids, taken_at: mine.at, receipt_id: mine.receipt && mine.receipt.id});
        data = r.today; toast('已改回還沒吃');
      } catch (e) { toast(e.message); }
      keepScroll(draw);
    };
    document.addEventListener('visibilitychange', () => { if (alive() && document.hidden && undo) flush(); });
    api('GET', 'today').then(r => { data = r; draw(); }).catch(e => fail(e.message));
  }

  /* ---------- 2 我的藥物（含問藥・拍藥袋）：我的藥／用藥管理 ---------- */
  function pageMine() {
    const nav = [{t: '我的藥・問藥', ic: 'mymed_0'}, {t: '用藥管理', ic: 'mymed_4'}];
    let meds = null, rem = null, today = null, stopId = null, reason = null, offConfirm = false, showStop = false;
    const md = s => { const [, m, d] = s.split('-'); return zh() ? `${+m}/${+d}` : new Date(2000, m - 1, +d).toLocaleDateString(lang, {day: 'numeric', month: 'short'}); };
    const card = d => {
      const low = d.days_left != null && d.days_left <= 7;
      const until = d.expected_end ? (d.days_left < 0 ? t('應該已經吃完了') : t(low ? '大約 {date} 吃完，記得回診拿藥' : '大約 {date} 吃完', {date: md(d.expected_end)})) : t('還不知道什麼時候吃完');
      return `<div class="drugc"><div class="dtop"><b>${esc(d.name)}</b>${low ? `<span class="lowt">${t('快吃完了')}</span>` : ''}${d.upcoming ? `<span class="lowt">${t('尚未開始')}</span>` : ''}</div>
        ${d.generic || d.dosage ? `<small class="en">${esc(d.generic)}${d.generic && d.dosage ? '・' : ''}${esc(d.dosage)}</small>` : ''}
        <div class="kv">${d.indication ? `<span>${t('治什麼')}</span><b>${esc(d.indication)} <small>${t('（仿單）')}</small></b>` : ''}<span>${t('怎麼吃')}</span><b>${d.instructions ? esc(d.instructions) + (zh() ? '' : ` <small>${t('（藥袋上的中文原文，看不懂請問家屬或藥師）')}</small>`) : t('請看藥袋')}</b></div>
        <div class="left ${low ? 'low' : ''}"><div class="lt2"><span>${t('還剩')}</span><b class="${low ? 'low' : ''}">${d.remaining != null ? `${esc(d.remaining)} ${esc(tUnit(d.unit))}` : t('不知道')}</b>${d.total != null ? `<small>${t('／共 {total}', {total: `${esc(d.total)} ${esc(zh() ? d.unit : t(d.unit))}`})}</small>` : ''}</div>
          ${d.percent != null ? `<div class="meter"><div style="width:${d.percent}%"></div></div>` : ''}<small>${until}</small></div>
        ${d.dispense_date ? `<small class="meta">${t('開藥日期 {date}', {date: esc(d.dispense_date)})}</small>` : ''}
        ${d.upcoming ? '' : `<button class="go sm askbtn" data-ask="${esc(d.id)}"><i class="ti ti-message-question" aria-hidden="true"></i>${t('問這顆藥')}</button>`}</div>`;
    };
    const manage = () => {
      const h = (ic, title) => `<div class="h2">${img(ic)}<b>${t(title)}</b></div>`;
      const times = today ? today.slots.filter(s => s.items.length).map(s => `<div class="sr"><b>${esc(t(s.name))}</b><span>${esc(s.time || '')}</span>${s.taken ? `<em class="y">${t('已服')}</em>` : `<em class="n">${t('尚未回報')}</em>`}</div>`).join('') : '';
      let remind;
      if (!rem || !rem.available) remind = `<div class="hint">${esc(tMsg(rem ? rem.message : '暫時無法讀取提醒設定'))}</div>`;
      else if (!rem.enabled) remind = `<div class="hint">${t('你目前不會收到服藥提醒。')}</div><button class="go sm" id="remOn">${t('開啟我的提醒')}</button>`;
      else if (offConfirm) remind = `<div class="warn">${t('關閉後只停止你自己的提醒。未回報滿 30 分鐘，家屬和看護仍會收到通知。')}<div class="two"><button class="sec" id="offNo">${t('取消')}</button><button class="go red sm" id="offYes">${t('確認關閉')}</button></div></div>`;
      else remind = `<div class="hint">${t('滿 30 分鐘未回報會提醒你。')}${rem.worker ? '<br>' + esc(tMsg(rem.worker)) : ''}</div><button class="sec" id="remOff">${t('關閉我的提醒')}</button>`;
      const current = meds.current.filter(d => !d.upcoming);
      const stop = current.map(d => stopId === d.id
        ? `<div class="warn"><b>${t('{name}：為什麼要停用？', {name: esc(d.name)})}</b><div class="chips">${REASONS.map(r => `<button data-reason="${esc(r)}" aria-pressed="${reason === r}">${t(r)}</button>`).join('')}</div>
            <div class="note">${t('停藥前仍建議先詢問醫師或藥師。原始藥單與服藥紀錄會保留。')}</div><div class="note err" id="stopErr"></div>
            <div class="two"><button class="sec" data-cancel="1">${t('取消')}</button><button class="go red sm" data-confirm="${esc(d.id)}">${t('確認停用')}</button></div></div>`
        : `<div class="tg">${esc(d.name)}<button class="sec auto" data-stop="${esc(d.id)}">${t('停用')}</button></div>`).join('') || `<div class="hint">${t('目前沒有可停用的藥物。')}</div>`;
      // 平常收起來，按了才列出藥物，避免誤按停用。
      const stopBox = showStop
        ? `<div class="hint">${t('醫師叫你停藥，或吃了不舒服想先停，才需要用。停用後會通知家屬。')}</div>${stop}<button class="sec" id="stopFold">${t('收起來')} ▴</button>`
        : `<button class="sec" id="stopFold">${t('要停用某一顆藥')} ▾</button>`;
      // 家屬和看護一律通知，長者端只顯示、不能改。
      const notified = rem && rem.available && rem.notified && rem.notified.length
        ? `<div class="hint">${t('未回報 30 分鐘會通知：')}<b>${rem.notified.map(esc).join(zh() ? '、' : ', ')}</b></div>` : '';
      return h('mm_0', '服藥時間') + (times || `<div class="hint">${t('今天沒有服藥排程。')}</div>`) + `<div class="note">${t('未回報不代表漏服。')}</div>` +
        '<hr>' + h(rem && rem.enabled ? 'mm_1' : 'mm_2', rem && rem.enabled ? '我的服藥提醒：開啟中' : '我的服藥提醒：已關閉') + remind +
        notified + '<hr>' + h('mm_3', '停用藥物') + stopBox;
    };
    const draw = () => {
      const on = meds.current;
      const list = on.map(card).join('') || `<div class="empty">${t('目前沒有使用中的藥物')}</div>`;
      const off = meds.stopped.length ? `<div class="h2" style="margin-top:4px"><b style="color:#777">${t('已經不吃的藥')}</b></div>` +
        meds.stopped.map(d => `<div class="offrow"><b>${esc(d.name)}</b>${d.dispense_date ? `・${zh() ? `${esc(d.dispense_date)} 開藥` : t('開藥日期 {date}', {date: esc(d.dispense_date)})}` : ''}</div>`).join('') : '';
      const lowN = on.filter(d => d.days_left != null && d.days_left <= 7).length;
      layout('mine', meds.patient_name, nav,
        section(0, nav[0], list + off, [t('使用中 {n} 種', {n: on.length}), lowN ? t('{n} 種快吃完了', {n: lowN}) : '', t('按「問這顆藥」直接問')].filter(Boolean).join('・')) +
        section(1, nav[1], manage(), t('服藥時間、提醒、停用藥物')));
      bind();
    };
    const bind = () => {
      $$('[data-ask]').forEach(b => b.onclick = async () => {
        busy(b, true);
        try { const r = await api('POST', `medications/${encodeURIComponent(b.dataset.ask)}/ask`); await backToChat(r.receipt, '請回到聊天室，直接打字問'); }
        catch (e) { toast(e.message); } busy(b, false);
      });
      $$('[data-stop]').forEach(b => b.onclick = () => { stopId = b.dataset.stop; reason = null; keepScroll(draw); });
      $$('[data-reason]').forEach(b => b.onclick = () => { reason = b.dataset.reason; keepScroll(draw); });
      $$('[data-cancel]').forEach(b => b.onclick = () => { stopId = null; keepScroll(draw); });
      $$('[data-confirm]').forEach(b => b.onclick = async () => {
        if (!reason) { $('#stopErr').textContent = t('請先選停用原因'); return; }
        busy(b, true);
        try { const r = await api('POST', `medications/${encodeURIComponent(b.dataset.confirm)}/stop`, {reason}); meds = r.medications; stopId = null; sendReceipt(r.receipt); toast('已停用，並通知家屬'); }
        catch (e) { toast(e.message); }
        keepScroll(draw);
      });
      const fold = $('#stopFold'); if (fold) fold.onclick = () => { showStop = !showStop; stopId = null; keepScroll(draw); };
      const on = $('#remOn'); if (on) on.onclick = () => setRem({enabled: true});
      const off = $('#remOff'); if (off) off.onclick = () => { offConfirm = true; keepScroll(draw); };
      if ($('#offNo')) { $('#offNo').onclick = () => { offConfirm = false; keepScroll(draw); }; $('#offYes').onclick = () => { offConfirm = false; setRem({enabled: false}); }; }
    };
    const setRem = async change => {
      try { const r = await api('POST', 'reminders', change); rem = r.reminders; if (r.receipt) sendReceipt(r.receipt); toast('已更新提醒設定'); }
      catch (e) { toast(e.message); }
      keepScroll(draw);
    };
    Promise.all([api('GET', 'medications'), api('GET', 'reminders').catch(() => null), api('GET', 'today').catch(() => null)])
      .then(([m, r, t]) => { meds = m; rem = r && r.reminders; today = t; draw(); })
      .catch(e => fail(e.message));
  }

  /* ---------- 拍藥袋：選相機或相簿，在頁面上傳，辨識結果照原本流程送到聊天室 ---------- */
  async function shrink(file) {
    // 手機照片常有好幾 MB：縮到長邊 2000px 的 JPEG，上傳較快，也順便處理 HEIC 與旋轉。
    try {
      const bmp = await createImageBitmap(file, {imageOrientation: 'from-image'});
      const k = Math.min(1, 2000 / Math.max(bmp.width, bmp.height));
      const c = document.createElement('canvas');
      c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
      c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
      const blob = await new Promise(r => c.toBlob(r, 'image/jpeg', 0.88));
      return blob || file;
    } catch (_) { return file; }
  }
  function pageCapture() {
    let photo = null, url = null, sending = false;
    const draw = () => {
      const body = photo
        ? `<p class="ask">${t('這張可以嗎？藥名、劑量、用法要看得清楚。')}</p>
           <div class="pad"><img class="preview" src="${url}" alt="${t('剛選的照片')}">
           <div class="two"><button class="sec" id="again">${t('重新選')}</button><button class="go" id="send" ${sending ? 'disabled' : ''}>${sending ? t('上傳中…') : t('送出辨識')}</button></div>
           <p class="note">${t('送出後會回到聊天室，辨識完成會在聊天室告訴你結果。')}</p></div>`
        : `<p class="ask">${t('拍藥袋或處方箋，系統會讀出藥名、比對政府的藥品仿單。')}</p>
           <div class="tiles"><button class="tile" id="camBtn">${img('mymed_3')}<b>${t('打開相機')}</b></button>
             <button class="tile" id="libBtn"><i class="ti ti-photo big-i" aria-hidden="true"></i><b>${t('從相簿選')}</b></button></div>
           <div class="pad"><div class="tipbox"><b>${t('拍的時候')}</b><ul><li>${t('藥名、劑量、用法都要入鏡')}</li><li>${t('放平、對準，不要反光')}</li><li>${t('一次拍一個藥袋')}</li></ul></div></div>`;
      layout('capture', '', [], body + '<input type="file" id="cam" accept="image/*" capture="environment" hidden><input type="file" id="lib" accept="image/*" hidden>', 'chips');
      const pick = e => { const f = e.target.files && e.target.files[0]; if (!f) return; photo = f; if (url) URL.revokeObjectURL(url); url = URL.createObjectURL(f); draw(); };
      $('#cam').onchange = pick; $('#lib').onchange = pick;
      if ($('#camBtn')) { $('#camBtn').onclick = () => $('#cam').click(); $('#libBtn').onclick = () => $('#lib').click(); }
      if ($('#again')) $('#again').onclick = () => { photo = null; draw(); };
      if ($('#send')) $('#send').onclick = send;
    };
    const send = async () => {
      if (!canChat()) { toast('請從 LINE 主選單打開這一頁'); return; }
      sending = true; draw();
      try {
        const form = new FormData();
        form.append('photo', await shrink(photo), 'photo.jpg');
        const response = await fetch('/liff/api/elder/capture/upload', {method: 'POST', headers: {Authorization: 'Bearer ' + liff.getIDToken()}, body: form});
        let data = {}; try { data = await response.json(); } catch (_) { /* 非 JSON */ }
        if (!response.ok) throw new Error(data.error || '上傳失敗，請再試一次');
        if (await sendReceipt(data.receipt)) { closePage(); return; }
        throw new Error('請回到聊天室重新傳送照片');
      } catch (e) { toast(e.message); sending = false; draw(); }
    };
    draw();
  }

  /* ---------- 4 不舒服回報：只有一件事，不分區 ---------- */
  function pageSick() {
    const chosen = new Set();
    let other = false, otherText = '';
    const draw = () => {
      const n = chosen.size + (other ? 1 : 0);
      layout('sick', '', [], `<p class="ask">${t('哪裡不舒服？可以選很多個，最後按送出。')}</p>
        <div class="tiles">${SYMPTOMS.map(([s, ic]) => `<button class="tile" data-sym="${esc(s)}" aria-pressed="${chosen.has(s)}">${img(ic)}<b>${t(s)}</b></button>`).join('')}
          <button class="tile" id="other" aria-pressed="${other}">${img('ds_4')}<b>${t('其他問題')}</b></button></div>
        <div class="pad">${other ? `<div class="fm"><input id="otherText" maxlength="100" placeholder="${t('例如：胸悶、皮膚癢')}" aria-label="${t('其他不舒服')}" autocomplete="off" value="${esc(otherText)}"></div>` : ''}
          <div class="note err" id="hint"></div><button class="go" id="send">${n ? t('送出（{n} 項）', {n}) : t('送出')}</button>
          <p class="note">${t('胸痛、呼吸困難、意識不清等緊急狀況，請直接撥打 119 或使用圖文選單的「緊急求助」。')}</p></div>`, 'chips');
      const field = $('#otherText'); if (field) field.oninput = () => { otherText = field.value; };
      $$('[data-sym]').forEach(b => b.onclick = () => { const s = b.dataset.sym; chosen.has(s) ? chosen.delete(s) : chosen.add(s); keepScroll(draw); });
      $('#other').onclick = () => { other = !other; keepScroll(draw); if (other) $('#otherText').focus(); };
      $('#send').onclick = async e => {
        const text = other ? otherText.trim() : '';
        if (!chosen.size && !text) { $('#hint').textContent = t(other ? '請寫下不舒服的狀況' : '請先選一項'); return; }
        busy(e.currentTarget, true);
        try {
          const r = await api('POST', 'discomfort', {symptoms: [...chosen], other: text});
          if (await sendReceipt(r.receipt)) { closePage(); return; }
          $('.tiles').remove(); $('.ask').remove();
          $('.pad').innerHTML = `<div class="done-screen">${img('main_3')}<h2>${t('已記錄')}</h2><p class="hint">${t(r.sent ? '已傳訊息通知家屬。' : '這次沒有通知到家屬，請直接打電話告訴他們。')}</p></div>`;
        } catch (err) { toast(err.message); busy(e.currentTarget, false); }
      };
    };
    draw();
  }

  /* ---------- 日期時間選擇（大按鈕） ---------- */
  const parseDT = v => { const [d, t] = v.split('T'); const [y, m, dd] = d.split('-').map(Number); const [h, mi] = t.split(':').map(Number); return {y, m, d: dd, h, mi, vy: y, vm: m, tab: 'd'}; };
  const dtVal = p => `${p.y}-${pad(p.m)}-${pad(p.d)}T${pad(p.h)}:${pad(p.mi)}`;
  const dayStr = p => `${p.y}-${pad(p.m)}-${pad(p.d)}`;
  const wdName = n => (zh() ? WD[n] : new Date(2023, 0, 1 + n).toLocaleDateString(lang, {weekday: 'short'})); // 2023-01-01 是星期日
  const fmtTime = p => (zh() ? `${p.h < 12 ? '上午' : '下午'} ${p.h % 12 || 12}:${pad(p.mi)}` : lang === 'en' ? `${p.h % 12 || 12}:${pad(p.mi)} ${p.h < 12 ? 'AM' : 'PM'}` : `${pad(p.h)}:${pad(p.mi)}`);
  const fmtDT = v => {
    const p = parseDT(v), x = new Date(p.y, p.m - 1, p.d);
    return zh() ? `${p.m}月${p.d}日（${WD[x.getDay()]}）${fmtTime(p)}` : `${x.toLocaleDateString(lang, {weekday: 'short', day: 'numeric', month: 'short'})}, ${fmtTime(p)}`;
  };
  function sheet(html, bind) {
    const o = document.createElement('div'); o.className = 'dp';
    const render = () => { o.innerHTML = `<div class="dpb" role="dialog">${html()}</div>`; bind(o, render, () => o.remove()); };
    o.onclick = e => { if (e.target === o) o.remove(); };
    render(); document.body.append(o); requestAnimationFrame(() => o.classList.add('on'));
  }
  function pickDT(value, minDay, ok) {
    const p = parseDT(value);
    const quick = [['今天', 0], ['明天', 1], ['後天', 2], ['下星期', 7]].map(([l, n]) => { const x = new Date(minDay + 'T00:00'); x.setDate(x.getDate() + n); return [t(l), `${x.getFullYear()}-${pad(x.getMonth() + 1)}-${pad(x.getDate())}`]; });
    const grid = () => {
      const first = new Date(p.vy, p.vm - 1, 1).getDay(), n = new Date(p.vy, p.vm, 0).getDate();
      let c = '<span></span>'.repeat(first);
      for (let d = 1; d <= n; d++) { const ds = `${p.vy}-${pad(p.vm)}-${pad(d)}`; c += `<button data-day="${ds}" class="${ds === minDay ? 'td' : ''} ${ds === dayStr(p) ? 'sel' : ''}" ${ds < minDay ? 'disabled' : ''} aria-label="${zh() ? `${p.vm}月${d}日` : ds}">${d}</button>`; }
      return `<div class="mh"><button data-mv="-1" aria-label="${t('上個月')}">‹</button><b>${zh() ? `${p.vy}年${p.vm}月` : new Date(p.vy, p.vm - 1, 1).toLocaleDateString(lang, {month: 'long', year: 'numeric'})}</b><button data-mv="1" aria-label="${t('下個月')}">›</button></div><div class="wk">${[...WD].map((_, n) => `<span>${wdName(n)}</span>`).join('')}</div><div class="mg">${c}</div>`;
    };
    sheet(() => `<div class="dph"><b>${t('選擇日期和時間')}</b><button data-x aria-label="${t('關閉')}">✕</button></div>
      <div class="tabs"><button data-tab="d" class="${p.tab === 'd' ? 'on' : ''}">${t('① 選日子')}</button><button data-tab="t" class="${p.tab === 't' ? 'on' : ''}">${t('② 選時間')}</button></div>
      ${p.tab === 'd' ? `<div class="qd">${quick.map(([l, ds]) => `<button data-day="${ds}" class="${ds === dayStr(p) ? 'on' : ''}">${l}</button>`).join('')}</div>${grid()}`
        : `<div class="clk"><div class="ap">${['上午', '下午'].map((l, i) => `<button data-ap="${i}" class="${(p.h >= 12) === !!i ? 'on' : ''}">${t(l)}</button>`).join('')}</div>
          <div class="dig"><div class="cc"><button data-hu="1" aria-label="${t('多一小時')}">▲</button><b>${p.h % 12 || 12}</b><button data-hu="-1" aria-label="${t('少一小時')}">▼</button><small>${t('點')}</small></div><span class="colon">:</span>
          <div class="cc"><button data-mu="5" aria-label="${t('多五分鐘')}">▲</button><b>${pad(p.mi)}</b><button data-mu="-5" aria-label="${t('少五分鐘')}">▼</button><small>${t('分')}</small></div></div></div>`}
      <div class="pres">${t('選好的時間：')}<b>${fmtDT(dtVal(p))}</b></div>
      <div class="two"><button class="sec" data-x>${t('取消')}</button><button class="go sm" data-ok>${t('確定')}</button></div>`,
    (o, render, close) => {
      o.querySelectorAll('[data-x]').forEach(b => b.onclick = close);
      o.querySelectorAll('[data-tab]').forEach(b => b.onclick = () => { p.tab = b.dataset.tab; render(); });
      o.querySelectorAll('[data-mv]').forEach(b => b.onclick = () => { p.vm += +b.dataset.mv; if (p.vm > 12) { p.vm = 1; p.vy++; } if (p.vm < 1) { p.vm = 12; p.vy--; } render(); });
      o.querySelectorAll('[data-day]').forEach(b => b.onclick = () => { const [y, m, d] = b.dataset.day.split('-').map(Number); Object.assign(p, {y, m, d, vy: y, vm: m, tab: 't'}); render(); });
      o.querySelectorAll('[data-ap]').forEach(b => b.onclick = () => { if ((p.h >= 12) !== !!+b.dataset.ap) p.h = (p.h + 12) % 24; render(); });
      o.querySelectorAll('[data-hu]').forEach(b => b.onclick = () => { const pm = p.h >= 12; let h = (p.h % 12 || 12) + +b.dataset.hu; if (h > 12) h = 1; if (h < 1) h = 12; p.h = (h % 12) + (pm ? 12 : 0); render(); });
      o.querySelectorAll('[data-mu]').forEach(b => b.onclick = () => { p.mi = ((p.mi + +b.dataset.mu) % 60 + 60) % 60; p.mi -= p.mi % 5; render(); });
      o.querySelector('[data-ok]').onclick = () => { close(); ok(dtVal(p)); };
    });
  }

  /* ---------- 5 行事曆：我的行程／回診提醒／看診資料 ---------- */
  function pageCalendar() {
    const nav = [{t: '我的行程', ic: 'main_4'}, {t: '回診提醒', ic: 'cal_3'}, {t: '看診資料', ic: 'cal_4'}];
    let data = null;
    const edit = e => {
      const minDay = data.min.slice(0, 10);
      const st = {title: e ? e.title : '', location: e ? e.location : '', dt: e ? e.starts_at : `${minDay}T09:00`, confirm: false, err: ''};
      if (!e) { const x = new Date(minDay + 'T09:00'); x.setDate(x.getDate() + 1); st.dt = `${x.getFullYear()}-${pad(x.getMonth() + 1)}-${pad(x.getDate())}T09:00`; }
      sheet(() => `<div class="dph"><b>${t(e ? '修改行程' : '新增行程')}</b><button data-x aria-label="${t('關閉')}">✕</button></div>
        <div class="fm"><label>${t('行程名稱')}<input id="edTitle" maxlength="40" placeholder="${t('例如：回診、領藥')}" value="${esc(st.title)}"></label>
          <label>${t('地點（可不填）')}<input id="edPlace" maxlength="100" value="${esc(st.location)}"></label>
          <div><b style="font-weight:500">${t('日期時間')}</b></div><button class="dtf" data-f><i class="ti ti-calendar" aria-hidden="true"></i><span>${fmtDT(st.dt)}</span><small>${t('點這裡選日子和時間')}</small></button></div>
        <div class="note err">${esc(t(st.err))}</div>
        ${e && st.confirm ? `<div class="warn">${t('確定刪除「{title}」？', {title: esc(e.title)})}<div class="two"><button class="sec" data-nc>${t('不要刪')}</button><button class="go red sm" data-dl>${t('確認刪除')}</button></div></div>` : ''}
        <div class="two"><button class="sec" data-x>${t('取消')}</button><button class="go sm" data-ok>${t(e ? '儲存' : '新增')}</button></div>
        ${e && !st.confirm ? `<button class="del" data-del>${t('刪除這個行程')}</button>` : ''}`,
      (o, render, close) => {
        const ti = o.querySelector('#edTitle'), pl = o.querySelector('#edPlace');
        if (ti) ti.oninput = () => { st.title = ti.value; };
        if (pl) pl.oninput = () => { st.location = pl.value; };
        o.querySelectorAll('[data-x]').forEach(b => b.onclick = close);
        o.querySelector('[data-f]').onclick = () => pickDT(st.dt, minDay, v => { st.dt = v; render(); });
        const d = o.querySelector('[data-del]'); if (d) d.onclick = () => { st.confirm = true; render(); };
        const nc = o.querySelector('[data-nc]'); if (nc) nc.onclick = () => { st.confirm = false; render(); };
        const dl = o.querySelector('[data-dl]'); if (dl) dl.onclick = () => { close(); change('DELETE', `calendar/${encodeURIComponent(e.id)}`); };
        o.querySelector('[data-ok]').onclick = () => {
          st.title = st.title.trim();
          if (!st.title) { st.err = '請先填行程名稱'; render(); return; }
          close();
          if (e) {
            const diff = {};
            if (st.title !== e.title) diff.title = st.title;
            if (st.location.trim() !== (e.location || '')) diff.location = st.location.trim();
            if (st.dt !== e.starts_at) diff.starts_at = st.dt;
            if (!Object.keys(diff).length) { toast('沒有修改'); return; }
            change('PATCH', `calendar/${encodeURIComponent(e.id)}`, diff);
          }
          else change('POST', 'calendar', {title: st.title, location: st.location.trim(), starts_at: st.dt});
        };
      });
    };
    const change = async (method, path, body) => {
      try {
        const r = await api(method, path, body); data = r.calendar; sendReceipt(r.receipt);
        toast(method === 'DELETE' ? '已刪除行程' : method === 'POST' ? '已加入行程' : '已修改行程');
      } catch (e) { toast(e.message); }
      keepScroll(draw);
    };
    const draw = () => {
      const ev = data.events;
      const fu = ev.filter(e => e.follow_up && e.days_left >= 0);
      const cards = ev.map(e => {
        const x = new Date(e.starts_at.slice(0, 10) + 'T00:00');
        return `<div class="evc"><div class="dt"><small>${zh() ? `${x.getMonth() + 1}月` : x.toLocaleDateString(lang, {month: 'short'})}</small><b>${x.getDate()}</b><small>${zh() ? '週' : ''}${wdName(x.getDay())}</small></div>
          <div class="evi"><b>${esc(t(e.title))}</b><small>${fmtTime(parseDT(e.starts_at))}・${t(e.follow_up ? '原訂回診' : '自行新增')}</small>${e.location ? `<small>${esc(e.location)}</small>` : ''}</div>
          ${data.locked ? '' : `<button class="sec auto" data-edit="${esc(e.id)}">${t('修改')}</button>`}</div>`;
      }).join('');
      layout('calendar', data.patient_name, nav,
        section(0, nav[0], (data.locked ? '' : `<button class="go" id="add">＋ ${t('新增行程')}</button>`) + (cards || `<div class="empty">${t(data.locked ? '目前沒有行程' : '目前沒有行程，按上面「新增行程」')}</div>`), t(data.locked ? '{n} 個行程・由看護和家屬安排' : '{n} 個行程・點「修改」可以改時間或刪除', {n: ev.length})) +
        section(1, nav[1], fu.map(e => `<div class="remind"><b>${e.days_left === 0 ? t('今天') : t('{n} 天後', {n: e.days_left})}</b><div>${esc(t(e.title))}<br>${fmtDT(e.starts_at)}<br>${esc(e.location || t('地點未填寫'))}</div></div>`).join('') || `<div class="empty">${t('目前沒有回診單建立的回診提醒')}</div>`, t('回診前一天會在聊天室提醒')) +
        section(2, nav[2], `<div class="hint">${t('近 7 天的服藥、不舒服回報、心率、血氧。看診時打開給醫師看。')}</div><button class="go" id="visit">${t('打開看診資料')}</button>`, t('給醫師看')), 'chips');
      if ($('#add')) $('#add').onclick = () => edit(null);
      $$('[data-edit]').forEach(b => b.onclick = () => edit(data.events.find(e => e.id === b.dataset.edit)));
      $('#visit').onclick = async e => {
        busy(e.currentTarget, true);
        try { const r = await api('POST', 'visit-report'); liff.openWindow({url: r.url, external: false}); }
        catch (err) { toast(err.message); } busy(e.currentTarget, false);
      };
    };
    api('GET', 'calendar').then(r => { data = r; draw(); }).catch(e => fail(e.message));
  }

  // 問藥已合併進我的藥物；舊的 /ask 網址也開我的藥物。拍藥袋是 /capture。
  const PAGES = {today: pageToday, ask: pageMine, capture: pageCapture, mine: pageMine, sick: pageSick, calendar: pageCalendar};

  async function start() {
    if (!LIFF_ID || LIFF_ID === '__LIFF_ID__') return fail('LIFF 尚未設定，請聯絡管理員。');
    try { await liff.init({liffId: LIFF_ID, withLoginOnExternalBrowser: true}); }
    catch (e) { return fail('無法開啟頁面，請從 LINE 圖文選單重新進入。'); }
    if (!liff.isLoggedIn()) { liff.login({redirectUri: location.href}); return; }
    // 從 liff.line.me/<id>/<page> 進來時先落在 /liff/?liff.state=…，SDK 會自己轉到正確頁面，這裡不要先畫今日用藥。
    if (new URLSearchParams(location.search).has('liff.state')) return;
    openPage();
  }
  function openPage() {
    const page = location.pathname.replace(/\/+$/, '').split('/').pop();
    window.scrollTo(0, 0);
    (PAGES[page] || pageToday)();
  }
  start();
})();
