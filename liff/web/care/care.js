/* 安心藥管家：看護與家屬頁面 /liff/care/<page>?p=<長者>
 * 看護：today、history、medicines、photo、report、calendar、patients
 * 家屬：family（今日狀況）、history、medicines、calendar、summary、settings，畫面在 family.js
 * 三種身份共用：sos（緊急求助）。119 按鈕一開頁面就畫出來，不等名單載入。
 * 長者從群組卡片點進來時，除了 SOS，轉到原本的長者頁面。
 * 每個 API 都帶 ID token，後端會再檢查這個人有沒有這位長者的權限。 */
(() => {
  'use strict';
  const app = document.getElementById('app');
  const LIFF_ID = app.dataset.liffId;
  const TEXT = window.CARE_TEXT;
  const ORDER = ['en', 'id', 'vi', 'zh'];
  const LOCALE = {en: 'en', id: 'id', vi: 'vi', zh: 'zh-TW'};
  const SLOT = {breakfast: 's0', lunch: 's1', dinner: 's2', bedtime: 's3'};
  const ISSUES = [['refuse_service', 'refuse', 'r0'], ['body_discomfort', 'unwell', 'r1'], ['vomiting', 'vomit', 'r2'], ['missing_medication', 'search', 'r3']];
  const COLORS = ['#5b4694', '#0f6f66', '#8a4b12', '#8a2f5b', '#2f5f8a'];
  const FAMILY_COLORS = ['#1a7d4a', '#0f6f8a', '#8a4b12', '#5b4694', '#8a2f5b'];
  const FAMILY_PAGES = ['family', 'history', 'medicines', 'calendar', 'summary', 'settings', 'patients', 'sos'];
  const PAGES = {
    today: ['today', 'pill'], history: ['today', 'pill'], medicines: ['meds', 'meds'], photo: ['photo', 'camera'],
    report: ['report', 'warn'], calendar: ['cal', 'calendar'], patients: ['choose', 'family'], sos: ['sos', 'siren'],
    family: [null, 'pill'], summary: [null, 'doc'], settings: [null, 'family'],
  };
  // 行程名稱存中文，家屬看得懂；看護頁面顯示成看護的語言。
  const TITLES = {'回診': 'e0', '領藥': 'e1'};
  let lang = 'en', me = null, pid = null, page = 'today', back = null;
  let data = null, view = {}, seq = 0;

  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const t = (key, values = {}) => TEXT[key][ORDER.indexOf(lang)].replace(/\{(\w+)\}/g, (_, x) => values[x] ?? '');
  const DRAWN = {
    bars: '<rect x="5" y="25" width="9" height="17" rx="2" fill="#1b66c4"/><rect x="19" y="14" width="9" height="28" rx="2" fill="#1f8f56"/><rect x="33" y="6" width="9" height="36" rx="2" fill="#ffb400"/>',
    doc: '<path d="M9 3h20l10 10v32H9z" fill="#eaf2fb" stroke="#1b66c4" stroke-width="2.5"/><path d="M29 3v10h10" fill="#bcd6f3" stroke="#1b66c4" stroke-width="2.5"/><path d="M24 18v14M17 25h14" stroke="#d8334a" stroke-width="5"/><path d="M16 38h16" stroke="#1b66c4" stroke-width="2.5"/>',
  };
  const img = name => DRAWN[name] ? `<svg class="ic" viewBox="0 0 48 48" aria-hidden="true">${DRAWN[name]}</svg>` : `<img src="${(window.CARE_ICONS || {})[name] || `/liff/care-static/icons/${name}.jpg`}" alt="">`;
  const svg = (size, d) => `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round">${d}</svg>`;
  const I = {
    ok: '<path d="M5 13l4.5 4.5L19 7"/>', x: '<path d="M6 6l12 12M18 6L6 18"/>', swap: '<path d="M4 8h14l-4-4M20 16H6l4 4"/>',
    next: '<path d="M9 5l7 7-7 7"/>', plus: '<path d="M12 5v14M5 12h14"/>',
    phone: '<path d="M6 3h3l2 5-2.5 1.8a12 12 0 0 0 5.7 5.7L16 13l5 2v3a3 3 0 0 1-3 3A15 15 0 0 1 3 6a3 3 0 0 1 3-3z"/>',
  };
  const patient = () => me.patients.find(x => x.id === pid);
  const isFamily = () => me.role === 'family';
  const color = i => (isFamily() ? FAMILY_COLORS : COLORS)[i % COLORS.length];
  const pad = n => String(n).padStart(2, '0');
  const slotName = s => SLOT[s] ? t(SLOT[s]) : t('e2');
  const day = iso => { const [y, m, d] = iso.slice(0, 10).split('-').map(Number); return new Date(y, m - 1, d); };
  const fmt = (date, options) => new Intl.DateTimeFormat(LOCALE[lang], options).format(date);

  function toast(text) {
    const el = document.getElementById('toast');
    el.textContent = text; el.classList.add('on');
    clearTimeout(toast.timer); toast.timer = setTimeout(() => el.classList.remove('on'), 3200);
  }
  const wantsSos = () => /\/sos\/?$/.test(location.pathname);
  function fail(message) {
    app.innerHTML = `<div class="fail"><p>${esc(message)}</p><button class="pri" data-a="reload">${esc(t('reload'))}</button>${wantsSos() ? dial119() : ''}</div>`;
  }
  async function api(method, path, body, needPatient = true, extra = {}) {
    const token = liff.getIDToken();
    if (!token) { liff.login({redirectUri: location.href}); throw new Error(t('failed')); }
    const form = body instanceof FormData;
    const query = new URLSearchParams({...(needPatient && pid ? {p: pid} : {}), ...extra}).toString();
    const response = await fetch('/liff/api/care/' + path + (query ? '?' + query : ''), {
      method, headers: Object.assign({Authorization: 'Bearer ' + token}, body && !form ? {'Content-Type': 'application/json'} : {}),
      body: form ? body : body ? JSON.stringify(body) : undefined,
    });
    let result = {};
    try { result = await response.json(); } catch (_) { /* 非 JSON */ }
    if (response.status === 401) { liff.logout(); liff.login({redirectUri: location.href}); }
    // 後端錯誤是中文；看護用其他語言時顯示通用說明。
    if (!response.ok) throw new Error(lang === 'zh' && result.error ? result.error : t('failed'));
    return result;
  }
  const inPrivateChat = () => { try { return liff.isInClient() && liff.getContext().type === 'utou'; } catch (_) { return false; } };

  /* ---------- 頁面 ---------- */
  // 外籍看護看不懂中文藥名：學名放前面，藥袋上的中文放第二行方便核對。
  const med = m => `<div class="med"><span><b>${esc(isFamily() ? m.name : m.generic || m.name)}</b><small>${esc([!isFamily() && m.generic ? m.name : '', m.instructions].filter(Boolean).join('・'))}</small></span><em>${esc(m.dose)}</em></div>`;
  const tabs = on => `<div class="tabs"><button data-a="go" data-v="today" aria-pressed="${!on}">${t('today')}</button><button data-a="go" data-v="history" aria-pressed="${on}">${t('hist')}</button></div>`;
  const status = s => ({
    given: [`${t('given')} ${s.taken_at || ''}`, 'g'], refused: [t('notgiven'), 'd'], past: [t('norec'), 'd'], now: [t('now'), 'o'], next: [s.time || '', 'n'],
  })[s.state];
  const account = by => isFamily() ? `${by.role === 'caregiver' ? '看護' : by.role === 'family' ? '家屬' : '長者'} ${by.name} 的帳號` : by.name;

  function todayRows(list, expandable = true) {
    return list.map(s => {
      const [text, cls] = status(s), open = expandable && view.open === s.slot;
      const who = isFamily() && s.by ? `<br><small style="font-weight:400;color:var(--mut)">${esc(account(s.by))}</small>` : '';
      const more = open ? `<div class="more">${s.items.map(med).join('')}${
        s.state === 'past' || s.state === 'refused' ? `<button class="sec" data-a="give" data-v="${s.slot}">${t('late2')}</button><span class="by">${t('lateh')}</span>` : ''}${
        s.state === 'given' ? undoBox(s) : ''}</div>` : '';
      return `<div><button class="row" data-a="open" data-v="${s.slot}" aria-expanded="${open}" ${expandable ? '' : 'disabled'}>${img(SLOT[s.slot] ? s.slot : 'pill')}<b>${esc(slotName(s.slot))}</b><span class="${cls}">${esc(text)}${who}</span></button>${more}</div>`;
    }).join('');
  }
  function undoBox(s) {
    if (view.undo === s.slot) return `<div class="warnb"><span>${t('sureu')}</span><button class="red" data-a="unset" data-v="${s.slot}">${t('yesu')}</button><button class="sec" data-a="undo" data-v="">${t('cancel')}</button></div>`;
    return `<button class="undo" data-a="undo" data-v="${s.slot}">${t('nott')}</button>`;
  }
  const DRAW = {
    today() {
      const list = data.slots;
      const due = list.find(s => s.state === 'now');
      const done = !due && view.just ? list.find(s => s.slot === view.just && s.state === 'given') : null;
      const next = list.find(s => s.state === 'next');
      let hero;
      if (due) hero = `<div class="hero"><div class="hh">${img(SLOT[due.slot] ? due.slot : 'pill')}<div><span>${t('now')}</span><strong>${esc(slotName(due.slot))} ${esc(due.time || '')}</strong></div></div>
        ${due.items.map(med).join('')}<button class="give" data-a="give" data-v="${due.slot}">${svg(28, I.ok)}${t('given')}</button><button class="sec" data-a="cant" data-v="${due.slot}">${t('cant')}</button></div>`;
      else if (done) hero = `<div class="hero ok"><div class="circ" style="color:#fff">${svg(44, I.ok)}</div><h3>${esc(t('okslot', {s: slotName(done.slot)}))}</h3>
        <span>${esc(done.by ? t('byw', {t: done.taken_at, w: done.by.name}) : done.taken_at || '')}</span><span>${t('again2')}</span><span class="by">${t('stop')}</span>${undoBox(done)}</div>`;
      else hero = `<div class="hero none"><h3 style="color:var(--ink)">${t('nothing')}</h3><span>${esc(next ? t('next', {s: slotName(next.slot), t: next.time || ''}) : list.length ? t('donetoday') : t('nomed'))}</span></div>`;
      const rows = todayRows(list.filter(s => s !== due && s !== done));
      return tabs(false) + hero + (rows ? `<div class="list">${rows}</div>` : '') + `<p class="hint">${t('seen')}</p>`;
    },
    history() {
      return tabs(true) + `<div class="lbl">${t('d7')}</div><div class="list">` + data.days.map(d => {
        const bad = d.slots.filter(s => s.state === 'none'), late = d.slots.filter(s => s.state === 'late');
        const text = !d.slots.length ? [t('nodata'), 'n'] : bad.length ? [bad.map(s => t('norecn', {s: slotName(s.slot)})).join(', '), 'd']
          : late.length ? [late.map(s => t('lates', {s: slotName(s.slot), n: s.minutes})).join(', '), 'o'] : [t('allg'), 'g'];
        return `<div class="day"><time>${esc(fmt(day(d.date), {weekday: 'short', day: 'numeric', month: 'short'}))}</time><span class="${text[1]}">${esc(text[0])}</span></div>`;
      }).join('') + `</div><p class="hint">${t('notmiss')}</p>`;
    },
    medicines() {
      return data.current.map(m => {
        const low = m.days_left != null && m.days_left <= 7;
        return `<div class="card"><div><b>${esc(m.generic || m.name)}</b><small>${t('bagname')}: ${esc(m.name)}${m.dosage ? ' ' + esc(m.dosage) : ''}</small></div>
          ${m.instructions ? `<span>${esc(m.instructions)}</span>` : ''}<div class="left ${low ? 'low' : ''}"><span>${t('left')}</span><strong class="${low ? 'o' : 'g'}">${
          m.days_left != null ? esc(t('days', {n: Math.max(0, m.days_left)})) : m.remaining != null ? esc(`${m.remaining} ${m.unit}`) : t('unknown')}</strong></div>
          ${isFamily() || m.upcoming ? '' : `<button class="sec" data-a="ask" data-v="${esc(m.id)}">${t('ask')}</button>`}</div>`;
      }).join('') || `<div class="hero none"><h3 style="color:var(--ink)">${t('nomed')}</h3></div>`;
    },
    photo() {
      const inputs = '<input type="file" id="cam" accept="image/*" capture="environment" hidden><input type="file" id="lib" accept="image/*" hidden>';
      if (!inPrivateChat()) return `<div class="card cam">${img('camera')}<b>${t('private')}</b></div>`;
      if (view.photo) return `<div class="card cam"><img class="preview" style="width:100%;height:auto" src="${view.url}" alt=""><b>${t('isclear')}</b>
        <button class="pri" data-a="upload" ${view.sending ? 'disabled' : ''}>${t(view.sending ? 'uploading' : 'send')}</button><button class="sec" data-a="retake" ${view.sending ? 'disabled' : ''}>${t('again')}</button></div>`;
      return `<div class="card cam">${img('camera')}<b style="font-size:22px">${t('take')}</b><button class="pri" data-a="pick" data-v="cam">${t('cam')}</button><button class="sec" data-a="pick" data-v="lib">${t('album')}</button></div>
        <div class="card" style="gap:5px;font-size:17px"><strong>${t('tip')}</strong><span>1. ${t('t1')}</span><span>2. ${t('t2')}</span><span>3. ${t('t3')}</span></div><p class="hint">${t('tochat')}</p>${inputs}`;
    },
    report() {
      if (view.sent) {
        const r = view.sent;
        return `<div class="hero ok"><div class="circ" style="color:#fff">${svg(44, I.ok)}</div><h3>${t('rsent')}</h3><span>${esc(r.at)}</span></div><p class="hint">${t('urgent')}</p><button class="red" data-a="go" data-v="sos">${t('sos')}</button>`;
      }
      return `<div style="font-size:18px;padding:0 4px;font-weight:500">${esc(view.slot ? t('why', {s: slotName(view.slot)}) : t('what'))}</div>
        <div class="tiles">${ISSUES.map(([k, ic, tx]) => `<button data-a="issue" data-v="${k}" aria-pressed="${view.on.includes(k)}">${img(ic)}${t(tx)}</button>`).join('')}</div>
        <label class="w">${t('write')}<textarea data-f="text" rows="2" maxlength="300">${esc(view.text)}</textarea></label>
        <div class="fam">${img('family')}<span>${t('once')}</span></div><button class="red" id="send" data-a="send" ${view.on.length || view.text.trim() ? '' : 'disabled'}>${t('sendr')}</button>`;
    },
    calendar() {
      if (view.form) return form();
      const list = data.events, first = list.find(e => e.days_left >= 0);
      const title = e => TITLES[e.title] ? t(TITLES[e.title]) : e.title;
      return (first ? `<div class="soon"><b>${esc(first.days_left > 1 ? t('in', {n: first.days_left}) : t(first.days_left ? 'tmr' : 'dtoday'))}</b><span>${esc(title(first))}, ${esc(first.starts_at.slice(11))}</span></div>` : '') +
        `<button class="pri" data-a="add">${svg(22, I.plus)}${t('add')}</button><div class="lbl">${t(list.length ? 'up' : 'none')}</div>` + list.map(e => {
          const d = day(e.starts_at);
          return `<div class="ev evb"><div class="evt"><div class="dt">${esc(fmt(d, {month: 'short'}))}<b>${d.getDate()}</b>${esc(fmt(d, {weekday: 'short'}))}</div><span><strong>${esc(title(e))}</strong>${esc(e.starts_at.slice(11))}${e.location ? ', ' + esc(e.location) : ''}</span></div>
            ${e.changed ? `<span class="by">${esc(t('lastby', {w: account(e.changed), t: e.changed.at}))}</span>` : ''}
            ${view.del === e.id ? `<div class="warnb"><span>${t('sure')}</span><button class="red" data-a="remove" data-v="${esc(e.id)}">${t('yes')}</button><button class="sec" data-a="del" data-v="">${t('no')}</button></div>`
              : `<div class="btns"><button class="pri" data-a="edit" data-v="${esc(e.id)}">${t('edit')}</button><button class="sec dl" data-a="del" data-v="${esc(e.id)}">${t('del')}</button></div>`}</div>`;
        }).join('') + (isFamily() ? `<div class="card"><div class="perm" style="margin:0"><span>允許長者修改行事曆</span><button class="sw" role="switch" data-a="allow" aria-checked="${data.elder_calendar}" aria-label="允許長者修改行事曆"></button></div><small>有看護時，長者預設只能看。</small></div>`
          + `<div class="card"><div class="perm" style="margin:0"><span>回診提醒</span><button class="sw" role="switch" data-a="followup" aria-checked="${!!data.followup}" aria-label="回診提醒"></button></div><small>回診前 3 天上午 9 點，用 LINE 通知長者和您。名稱有「回診」、「看診」或「門診」的行程才會提醒。</small></div>`
          : `<p class="hint">${t('famadd')}</p>`);
    },
    // 第一項通知全部，接著每一位家人，最後是 119。
    sos() {
      const people = data.people, sent = view.sent;
      const role = x => x.role === 'caregiver' ? t('rolec') : x.role === 'family' ? t('rolef') : x.relationship || t('rolee');
      const call = x => x.phone ? `<a class="pri" href="tel:${esc(x.phone)}">${svg(22, I.phone)}${esc(t('call', {c: x.name}))}</a>` : '';
      const result = sent ? `<div class="hero ${sent.sent ? 'ok' : ''}" role="status"><h3>${esc(t(sent.sent ? 'sosok' : 'sosbad'))}</h3>
        <span>${esc(sent.failed && sent.sent ? t('sospart', {n: sent.sent, f: sent.failed}) : sent.sent ? t('sosn', {n: sent.sent}) : t('soscall'))}</span></div>` : '';
      const button = (id, text) => view.sure === id
        ? `<div class="warnb"><span>${esc(t('sossure', {c: text}))}</span><button class="red" data-a="sosyes" data-v="${esc(id)}">${t('sosyes')}</button><button class="sec" data-a="sosask" data-v="">${t('cancel')}</button></div>` : '';
      const all = people.some(x => x.line)
        ? button('all', t('sosall')) || `<button class="red" data-a="sosask" data-v="all">${t('sosall')}</button>` : `<div class="card">${t('sosnone')}</div>`;
      return result + all + people.map(x => `<div class="card"><div class="fr"><span><b>${esc(x.name)}</b><small>${esc(role(x))}</small></span>${
        x.line && view.sure !== x.id ? `<button class="sec mini" data-a="sosask" data-v="${esc(x.id)}">${t('sosone')}</button>` : ''}</div>${button(x.id, x.name)}${call(x)}</div>`).join('') + dial119();
    },
    patients() {
      if (isFamily()) return me.patients.map((p, i) => `<button class="pt" data-a="patient" data-v="${esc(p.id)}"><i style="background:${color(i)}">${i + 1}</i><span><b>${esc(p.name)}</b></span>${svg(24, I.next)}</button>`).join('')
        || '<div class="card"><b>還沒有長者</b><span>請先新增長者，才看得到服藥和其他紀錄。</span><button class="pri" data-a="go" data-v="settings">新增長者</button></div>';
      return me.patients.map((p, i) => {
        const due = p.slots.find(s => s.state === 'now'), miss = p.slots.find(s => s.state === 'past'), next = p.slots.find(s => s.state === 'next');
        const [cls, text, color] = due ? ['due', `${slotName(due.slot)}: ${t('now')}`, 'o'] : miss ? ['', t('norecn', {s: slotName(miss.slot)}), 'd']
          : next ? ['', t('next', {s: slotName(next.slot), t: next.time || ''}), 'n'] : ['ok', t(p.slots.length ? 'donetoday' : 'nomed'), 'g'];
        return `<button class="pt ${cls}" data-a="patient" data-v="${esc(p.id)}"><i style="background:${COLORS[i % COLORS.length]}">${i + 1}</i><span class="${color}"><b>${esc(p.name)}</b>${esc(text)}</span>${svg(24, I.next)}</button>`;
      }).join('') || `<div class="hero none"><h3 style="color:var(--ink)">${t('nopat')}</h3></div>`;
    },
  };
  // 只開啟手機的撥號畫面，由本人按下撥出。
  const dial119 = () => `<a class="red dial" href="tel:119">${svg(26, I.phone)}119</a><p class="hint">${t('dial')}</p>`;
  function form() {
    const f = view.form;
    return `<div class="lbl">${t(f.id ? 'edit' : 'add')}</div><div class="card" style="gap:14px"><strong>${t('kind')}</strong>
      <div class="chip">${['回診', '領藥', ''].map((v, i) => `<button data-a="kind" data-v="${v}" aria-pressed="${f.kind === v}">${t('e' + i)}</button>`).join('')}</div>
      ${f.kind ? '' : `<label class="w">${t('name')}<input class="i" type="text" maxlength="40" data-f="title" value="${esc(f.title)}"></label>`}
      <label class="w">${t('date')}<input class="i" type="date" data-f="date" min="${data.min.slice(0, 10)}" value="${esc(f.date)}"></label>
      <label class="w">${t('time')}<input class="i" type="time" data-f="time" value="${esc(f.time)}"></label>
      <label class="w">${t('place')}<input class="i" type="text" maxlength="100" data-f="location" value="${esc(f.location)}"></label></div>
      ${view.err ? `<p class="err" role="alert">${t('bad')}</p>` : ''}<button class="give" data-a="save">${t('save')}</button><button class="sec" data-a="cancel">${t('cancel')}</button>${isFamily() ? '' : `<p class="hint">${t('famadd')}</p>`}`;
  }

  function draw() {
    const urgent = page === 'patients' && back === 'sos';
    document.documentElement.lang = LOCALE[lang];
    const [title, icon] = isFamily() ? family.PAGE[page] : [t(PAGES[page][0]), PAGES[page][1]], p = patient();
    document.documentElement.classList.toggle('is-family', isFamily());
    document.title = title;
    const n = me.patients.indexOf(p), tone = color(Math.max(0, n));
    const who = p && page !== 'patients' ? `<div class="who" style="background:${tone}"><i style="color:${tone}">${n + 1}</i><b>${esc(p.name)}</b>${me.patients.length > 1 ? `<button data-a="go" data-v="patients">${svg(18, I.swap)}${t('ch')}</button>` : ''}</div>` : '';
    app.innerHTML = `<div class="lt">${img(icon)}<h2>${esc(title)}</h2></div>${who}<div class="body">${(isFamily() && family.DRAW[page] || DRAW[page])()}${urgent ? dial119() : ''}</div><div class="foot"><button data-a="close">${t('tomenu')}</button></div>`;
  }

  /* ---------- 載入 ---------- */
  const LOAD = {today: 'today', history: 'history', medicines: 'medicines', calendar: 'calendar', family: 'family', summary: 'summary', settings: 'settings', sos: 'sos'};
  const family = window.CARE_FAMILY({
    esc, img, api, toast, go, patient, account: by => account(by), draw: () => draw(),
    get data() { return data; }, set data(value) { data = value; },
    get view() { return view; }, set view(value) { view = value; },
    get page() { return page; },
    setPatients(list) { me.patients = list; if (!patient()) pid = list.length ? list[0].id : null; },
  });
  async function go(next, state = {}) {
    if (page !== 'patients') back = page;
    const mine = ++seq;
    if (me.role === 'elderly') next = 'sos'; // 長者在這裡只用 SOS，其他頁面在 /liff/
    if (isFamily() ? !FAMILY_PAGES.includes(next) : ['family', 'summary', 'settings'].includes(next)) next = isFamily() ? 'family' : 'today';
    // 家屬還沒有長者時，只能先到「家庭與設定」新增。
    if (!patient() && !(isFamily() && next === 'settings' && !me.patients.length)) next = 'patients';
    try {
      if (next === 'patients' && me.role === 'caregiver') me = await api('GET', 'me', null, false);
      const old = view; view = state; // 天數寫在網址裡，要先用新的狀態
      const extra = isFamily() && family.LOAD[next] ? family.LOAD[next]() : {}; view = old;
      const loaded = LOAD[next] ? await api('GET', LOAD[next], null, true, extra) : null;
      if (mine !== seq) return; // 換患者或換頁後，舊的回應不能蓋掉新畫面
      data = loaded; page = next;
      view = Object.assign(next === 'report' ? {on: [], text: ''} : {}, state);
      draw(); window.scrollTo(0, 0);
    } catch (error) { if (mine === seq) { data ? toast(error.message) : fail(error.message); } }
  }
  async function shrink(file) {
    try {
      const bmp = await createImageBitmap(file, {imageOrientation: 'from-image'});
      const k = Math.min(1, 2000 / Math.max(bmp.width, bmp.height)), c = document.createElement('canvas');
      c.width = Math.round(bmp.width * k); c.height = Math.round(bmp.height * k);
      c.getContext('2d').drawImage(bmp, 0, 0, c.width, c.height);
      return await new Promise(r => c.toBlob(r, 'image/jpeg', 0.88)) || file;
    } catch (_) { return file; }
  }

  /* ---------- 操作 ---------- */
  const ACT = {
    go: v => go(v), reload: () => location.reload(), close: () => liff.closeWindow(),
    open(v) { view.open = view.open === v ? null : v; view.undo = null; draw(); },
    undo(v) { view.undo = v || null; draw(); },
    async give(v) {
      const r = await api('POST', `today/${v}/given`);
      data = r.today; view = {just: v, open: null}; draw(); window.scrollTo(0, 0);
      if (!r.recorded) toast(t('already'));
    },
    async unset(v) { data = (await api('POST', `today/${v}/unset`)).today; view = {}; draw(); },
    cant: v => go('report', {slot: v}),
    async ask(v) {
      if (!inPrivateChat()) throw new Error(t('askchat'));
      const r = await api('POST', `medicines/${encodeURIComponent(v)}/ask`, {lang});
      try { await liff.sendMessages([{type: 'text', text: r.receipt.text}]); } catch (_) { throw new Error(t('failed')); }
      liff.closeWindow();
    },
    issue(v) { view.on = view.on.includes(v) ? view.on.filter(x => x !== v) : [...view.on, v]; draw(); },
    async send() {
      view.sent = await api('POST', 'report', {issues: view.on, text: view.text, slot: view.slot || null});
      draw(); window.scrollTo(0, 0);
    },
    async patient(v) {
      const target = back && back !== 'patients' ? back : isFamily() ? 'family' : 'today';
      pid = v;
      // SOS 用伺服器記住的患者，所以要等它存好再進下一頁。
      if (me.role === 'caregiver') await api('POST', 'select', {});
      await go(target);
    },
    pick: v => document.getElementById(v).click(),
    retake() { view = {}; draw(); },
    async upload() {
      view.sending = true; draw();
      try {
        const body = new FormData();
        body.append('photo', await shrink(view.photo), 'photo.jpg');
        const r = await api('POST', 'photo', body);
        await liff.sendMessages([{type: 'text', text: r.receipt.text}]);
        liff.closeWindow();
      } catch (_) { view.sending = false; draw(); throw new Error(t('failed')); }
    },
    add() { const d = day(data.min); d.setDate(d.getDate() + 1); view = {form: {id: null, kind: '回診', title: '', date: `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`, time: '09:00', location: ''}}; draw(); window.scrollTo(0, 0); },
    edit(v) {
      const e = data.events.find(x => x.id === v), known = TITLES[e.title];
      view = {form: {id: e.id, kind: known ? e.title : '', title: known ? '' : e.title, date: e.starts_at.slice(0, 10), time: e.starts_at.slice(11), location: e.location}};
      draw(); window.scrollTo(0, 0);
    },
    kind(v) { view.form.kind = v; draw(); },
    cancel() { view = {}; draw(); },
    async save() {
      const f = view.form, title = (f.kind || f.title).trim(), starts_at = `${f.date}T${f.time}`;
      const old = data.events.find(x => x.id === f.id);
      if (!title || !f.date || !f.time || (starts_at < data.min && !(old && old.starts_at === starts_at))) { view.err = true; draw(); return; }
      data = await api(f.id ? 'PATCH' : 'POST', f.id ? `calendar/${encodeURIComponent(f.id)}` : 'calendar', {title, location: f.location, starts_at});
      view = {}; draw(); toast(t('saved'));
    },
    del(v) { view.del = v || null; draw(); },
    async remove(v) { data = await api('DELETE', `calendar/${encodeURIComponent(v)}`); view = {}; draw(); toast(isFamily() ? t('saved') : t('deleted')); },
    feed(v) { view.all = v === 'all'; draw(); },
    async restore(v) { data.feed = (await api('POST', `calendar/${encodeURIComponent(v)}/restore`)).feed; draw(); toast('已復原行程'); },
    async followup() { data.followup = (await api('POST', 'followup', {enabled: !data.followup})).followup; draw(); toast(data.followup ? '已開啟回診提醒' : '已關閉回診提醒'); },
    sosask(v) { view = {sure: v || null, sent: view.sent}; draw(); },
    async sosyes(v) {
      try { view = {sent: await api('POST', 'sos', {to: v})}; } catch (_) { view = {sent: {sent: 0, failed: 1}}; }
      draw(); window.scrollTo(0, 0);
    },
    async allow() { const r = await api('POST', 'elder-calendar', {allowed: !data.elder_calendar}); Object.assign(data, r); draw(); },
  };
  app.addEventListener('click', async event => {
    const button = event.target.closest('[data-a]');
    if (!button || button.disabled || button.getAttribute('aria-busy') === 'true') return;
    button.setAttribute('aria-busy', 'true'); // 送出期間不能連按兩次
    const y = window.scrollY, before = view;
    try { await (isFamily() && family.ACT[button.dataset.a] || ACT[button.dataset.a])(button.dataset.v); if (view === before) window.scrollTo(0, y); }
    catch (error) { toast(error.message); }
    if (button.isConnected) button.removeAttribute('aria-busy');
    const ask = app.querySelector('.warnb'); if (ask) ask.scrollIntoView({block: 'center'});
  });
  app.addEventListener('input', event => {
    const field = event.target.dataset.f;
    if (!field) return;
    if (view.form) view.form[field] = event.target.value;
    else if (isFamily()) view[field] = event.target.value;
    else { view[field] = event.target.value; const b = document.getElementById('send'); if (b) b.disabled = !(view.on.length || view.text.trim()); }
  });
  app.addEventListener('change', event => {
    const file = event.target.type === 'file' && event.target.files[0];
    if (!file) return;
    if (view.url) URL.revokeObjectURL(view.url);
    view = {photo: file, url: URL.createObjectURL(file)}; draw();
  });
  // 手機放著再打開時，別人可能已經登記過，重新讀取再顯示。
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && me && ['today', 'family'].includes(page) && data && !view.undo && !view.fix) go(page, {all: view.all});
  });

  async function start() {
    // 名單還沒載入、沒有網路或登入失敗時，119 都按得到。
    if (wantsSos()) {
      const code = (navigator.language || '').toLowerCase().split('-')[0];
      lang = ORDER.includes(code) ? code : 'en';
      app.innerHTML = `<div class="fail"><p>載入中 Loading...</p>${dial119()}</div>`;
    }
    if (!LIFF_ID || LIFF_ID === '__LIFF_ID__') return fail('LIFF is not ready.');
    try { await liff.init({liffId: LIFF_ID, withLoginOnExternalBrowser: true}); } catch (_) { return fail(t('failed')); }
    if (!liff.isLoggedIn()) { liff.login({redirectUri: location.href}); return; }
    const params = new URLSearchParams(location.search);
    if (params.has('liff.state')) return;
    const wanted = location.pathname.replace(/\/+$/, '').split('/').pop();
    try { me = await api('GET', 'me', null, false); } catch (error) { return fail(error.message); }
    if (me.role === 'elderly' && wanted !== 'sos') { location.replace('/liff/' + ({calendar: 'calendar', report: 'sick', medicines: 'mine'}[wanted] || 'today')); return; }
    const phone = (liff.getLanguage() || navigator.language || 'en').toLowerCase().split('-')[0];
    lang = me.languages.includes(phone) ? phone : me.languages[0];
    const asked = params.get('p');
    // 網址指定的長者優先；沒指定時，看護用上次選的，只有一位就直接用，否則先選。
    pid = [asked, me.selected].find(id => me.patients.some(x => x.id === id)) || (me.patients.length === 1 ? me.patients[0].id : null);
    page = PAGES[wanted] ? wanted : 'today';
    if (isFamily() && !FAMILY_PAGES.includes(page)) page = 'family';
    if (me.role === 'caregiver' && pid && pid !== me.selected) await api('POST', 'select', {}).catch(() => {});
    back = page === 'patients' ? 'today' : page;
    await go(page);
  }
  start();
})();
