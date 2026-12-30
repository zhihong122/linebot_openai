/* 家屬頁面：今日狀況、服藥紀錄、藥物、看診摘要、家庭與設定。只有中文。
 * 行事曆和看護共用 care.js 的畫面。C 是 care.js 提供的共用函式和目前狀態。 */
window.CARE_FAMILY = C => {
  'use strict';
  const {esc, img, api, draw, toast} = C;
  const SLOT = {breakfast: '早餐', lunch: '午餐', dinner: '晚餐', bedtime: '睡前'};
  const slotName = s => SLOT[s] || '其他';
  const STATE = {given: ['已服藥', 'g'], refused: ['無法給藥', 'd'], past: ['沒有紀錄', 'd'], now: ['服藥時間', 'o'], next: ['還沒到', 'n']};
  const btn = (cls, action, value, text, more = '') => `<button class="${cls}" data-a="${action}" data-v="${esc(value)}" ${more}>${text}</button>`;
  const tab = (action, items) => `<div class="tabs">${items.map(([v, text, on]) => btn('', action, v, text, `aria-pressed="${!!on}"`)).join('')}</div>`;
  const dayTabs = () => tab('days', [['', '最近 7 天', !C.view.d30], ['30', '最近 30 天', C.view.d30]]);
  const bar = (n, all) => `<div class="pct"><i style="width:${all ? Math.round(n / all * 100) : 0}%"></i></div>`;
  const ask = (text, yes, no) => `<div class="warnb"><span>${text}</span>${yes}${no}</div>`;
  const field = (label, key, value, more = '') => `<label class="w">${label}<input class="i" data-f="${key}" value="${esc(value)}" ${more}></label>`;
  const days = () => C.view.d30 ? {days: 30} : {days: 7};
  const WD = '日一二三四五六';
  const NAME_CHECK = {retake: '姓名核對時選擇重拍，沒有保存內容', not_patient: '不是這位長者的藥袋，沒有保存內容', expired: '沒有核對姓名，已逾時，沒有保存內容'};
  const md = iso => { const [y, m, d] = iso.split('-').map(Number); return `${m}/${d}（${WD[new Date(y, m - 1, d).getDay()]}）`; };

  const PAGE = {
    family: ['今日狀況', 'pill'], history: ['服藥紀錄', 'bars'], medicines: ['藥物', 'meds'],
    calendar: ['行事曆', 'calendar'], sos: ['緊急求助', 'siren'], summary: ['看診摘要', 'doc'], settings: ['家庭與設定', 'family'], patients: ['選擇長者', 'family'],
  };

  /* ---------- 今日狀況 ---------- */
  function slotCard(s) {
    const [text, cls] = STATE[s.state], given = s.state === 'given';
    const fix = s.state === 'next' ? '' : C.view.fix === s.slot
      ? ask(given ? `確定${slotName(s.slot)}還沒服藥？這筆紀錄會改回來，提醒會繼續。` : `確定${slotName(s.slot)}的藥已經吃了？`,
        btn('give sm', given ? 'fixoff' : 'fixon', s.slot, given ? '改成還沒服藥' : '登記已服藥'), btn('sec', 'fix', '', '取消'))
      : btn('sec', 'fix', s.slot, s.state === 'now' ? '登記已服藥' : '更正紀錄');
    return `<div class="card ${s.state === 'now' ? 'due' : given ? 'done' : ''}"><div class="fr">${img(SLOT[s.slot] ? s.slot : 'pill')}<span><b>${esc(slotName(s.slot))} ${esc(s.time || '')}</b>
      <small>${esc(s.items.map(x => `${x.name} ${x.dose}`).join('、'))}</small></span><strong class="${cls}">${text}${s.taken_at ? `<br>${esc(s.taken_at)}` : ''}</strong></div>
      ${s.by ? `<small>由${esc(C.account(s.by))}登記</small>` : ''}${fix}</div>`;
  }
  const DRAW = {
    family() {
      const d = C.data, list = C.view.all ? d.feed : d.feed.filter(x => x.important);
      return `<div class="lbl">今天服藥</div>${d.today.slots.map(slotCard).join('') || '<div class="card">今天沒有要吃的藥。</div>'}
        <div class="lbl">不舒服與異常（最近 7 天）</div>${d.reports.map(r => `<div class="card al"><div class="fr"><span><b>${esc(r.type)}</b></span><small>${esc(r.at)}</small></div>${r.text ? `<span>${esc(r.text)}</span>` : ''}<small>回報：${esc(r.by)}</small></div>`).join('') || '<div class="card">沒有回報。</div>'}
        <div class="lbl">紀錄</div>${tab('feed', [['', '重要紀錄', !C.view.all], ['all', '全部紀錄', C.view.all]])}
        ${list.map(x => `<article class="lg ${x.alert ? 'al' : ''}"><header><b>${esc(x.title)}</b><span>${esc(x.at)}</span></header><span class="ac">${esc(x.account)}</span>
          ${x.item ? `<span>${esc(x.item)}</span>` : ''}${x.before ? `<span>改前：<s>${esc(x.before)}</s></span>` : ''}${x.after ? `<span>${x.before ? '改後' : '內容'}：${esc(x.after)}</span>` : ''}
          ${x.restore ? btn('', 'restore', x.restore, '復原這個行程') : ''}</article>`).join('') || '<p class="hint">目前沒有紀錄。</p>'}
        <p class="hint">紀錄不能修改或刪除。系統認的是帳號，不能確認當時是誰拿著手機。</p>`;
    },

    /* ---------- 服藥紀錄 ---------- */
    history() {
      const all = C.data.days.flatMap(d => d.slots), ok = all.filter(s => s.state !== 'none').length;
      const head = `${dayTabs()}<div class="card"><b>有登記 ${ok}／應服 ${all.length} 次</b>${bar(ok, all.length)}<small>不含今天。沒有紀錄不等於漏服。</small></div>`;
      if (C.view.d30) {
        const cells = C.data.days.slice().reverse().map(d => {
          const miss = d.slots.filter(s => s.state === 'none').length, date = d.date.split('-');
          const text = !d.slots.length ? '沒有資料' : miss ? `少 ${miss} 次` : '全部有登記';
          return `<i class="${!d.slots.length ? 'e' : miss > 1 ? 'z' : miss ? 'm' : ''}" role="img" aria-label="${md(d.date)}：${text}" title="${md(d.date)}：${text}">${Number(date[2])}</i>`;
        }).join('');
        const bad = C.data.days.filter(d => d.slots.some(s => s.state === 'none'));
        return head + `<div class="card"><div class="sq">${cells}</div><p class="key"><span><i></i>全部有登記</span><span><i class="m"></i>少 1 次</span><span><i class="z"></i>少 2 次以上</span><span><i class="e"></i>沒有資料</span></p></div>
          ${bad.length ? `<div class="lbl">沒有紀錄的日子</div><div class="list">${bad.map(dayRow).join('')}</div>` : ''}`;
      }
      return head + `<div class="list">${C.data.days.map(dayRow).join('')}</div>`;
    },

    /* ---------- 藥物 ---------- */
    medicines() {
      const v = C.view, head = tab('bagtab', [['', '使用中的藥', !v.bags], ['1', '藥袋紀錄', v.bags]]);
      if (v.bags) return head + (v.bags.map(b => `<div class="card"><b>${esc(b.at)}</b><span>${
        b.names.length ? esc(b.names.join('、')) : NAME_CHECK[b.name_check && b.name_check.status] || (b.state === 'waiting' ? '辨識中，或等上傳者核對姓名' : b.state === 'failed' ? '辨識失敗，請重拍' : '沒有辨識到藥名')}</span>${
        b.name_check && b.name_check.status === 'confirmed' ? `<small>藥袋上讀到「${esc(b.name_check.printed)}」，由${esc(b.name_check.by)}確認是本人的</small>` : ''}<small>上傳：${esc(b.by)}</small></div>`).join('') || '<div class="card">還沒有藥袋紀錄。</div>');
      const left = m => m.days_left == null ? 999 : m.days_left;
      return head + (C.data.current.slice().sort((a, b) => left(a) - left(b)).map(m => {
        const low = !m.upcoming && left(m) <= 7;
        return `<div class="card ${low ? 'due' : ''}"><div><b>${esc(m.name)}</b><small>${esc([m.generic !== m.name ? m.generic : '', m.dosage].filter(Boolean).join(' '))}</small></div>
          ${m.instructions ? `<span>${esc(m.instructions)}</span>` : ''}<div class="fr"><span>${m.remaining != null ? `剩餘 ${esc(m.remaining)} ${esc(m.unit)}` : '沒有剩餘數量'}</span>
          <strong class="${low ? 'o' : 'g'}">${m.upcoming ? '還沒開始' : m.days_left != null ? `約 ${Math.max(0, m.days_left)} 天${low ? '，快用完' : ''}` : ''}</strong></div>
          ${m.upcoming ? '' : v.qty === m.id ? `${field(`實際剩餘數量（${esc(m.unit)}）`, 'amount', v.amount, 'type="text" inputmode="decimal" maxlength="7"')}
            <div class="btns">${btn('pri', 'qtysave', m.id, '儲存')}${btn('sec', 'qty', '', '取消')}</div>` : btn('sec', 'qty', m.id, '修正剩餘數量')}</div>`;
      }).join('') || '<div class="card">沒有使用中的藥。</div>') + '<p class="hint">天數依處方療程計算，剩餘數量依服藥登記計算。</p>';
    },

    /* ---------- 看診摘要 ---------- */
    summary() {
      const d = C.data, link = C.view.link;
      const mark = {given: '✓', late: '晚', missed: '漏', skipped: '略', none: '–', '': ''};
      const cls = {given: 'g1', late: 'l1', missed: 'z1', none: 'z1', skipped: 's1', '': 'e1'};
      const grid = d.days === 7 && d.grid.rows.length ? `<table class="mx"><tr><th></th>${d.grid.days.map(x => `<th>${x}</th>`).join('')}</tr>${d.grid.rows.map(r =>
        `<tr><th>${r.name}</th>${r.cells.map(c => `<td class="${cls[c]}">${mark[c]}</td>`).join('')}</tr>`).join('')}</table><small>✓ 有登記　晚：超過 30 分鐘　–：沒有紀錄（不等於漏服）</small>` : '<small>沒有紀錄不等於漏服。</small>';
      return `${dayTabs()}<div class="card"><b>心率與事件</b>${d.chart}<p class="lgd"><span style="color:#b03024">━ 心率</span><span style="color:#2a62b0">│ 服藥登記</span><span style="color:#a84300">▼ 不舒服</span><span style="color:#5b4694">■ 無法給藥</span></p></div>
        <div class="card"><b>服藥登記 ${d.registered}／${d.expected} 次</b>${bar(d.registered, d.expected)}${grid}</div>
        <div class="card"><b>回報</b>${d.reports.map(r => `<div class="fr"><span><strong style="color:${r.refused ? '#5b4694' : '#a84300'}">${r.refused ? '■' : '▼'} ${esc(r.type)}</strong><small>${esc(r.by)}</small></span><small>${esc(r.at)}</small></div>`).join('') || '<span>這段期間沒有回報。</span>'}${
          d.reports_total > d.reports.length ? `<small>共 ${d.reports_total} 筆，全部在完整報告裡。</small>` : ''}</div>
        ${btn('give', 'pdf', '', '下載 PDF')}${btn('pri', 'full', '', '看完整報告')}
        ${link ? `<div class="card done"><b>看診連結</b><span class="url">${esc(link.url)}</span><small>${link.hours} 小時內有效。拿到連結的人都看得到，請只給醫師或看護。</small>${btn('pri', 'copy', '', '複製連結')}</div>` : btn('sec', 'link', '', '產生看診連結')}
        <p class="hint">會用手機的瀏覽器開啟。穿戴裝置不是醫療器材，數值只供參考。</p>`;
    },

    /* ---------- 家庭與設定 ---------- */
    settings() {
      const d = C.data, v = C.view, p = C.patient();
      const remove = (kind, id, text, warn) => v.rm === kind + id ? '' : btn('sec mini', 'rm', kind + id, text, `aria-label="${esc(warn)}"`);
      const sure = (kind, id, text, yes) => v.rm === kind + id ? ask(text, btn('red', 'rmyes', `${kind}/${id}`, yes), btn('sec', 'rm', '', '取消')) : '';
      const add = (kind, text) => !d.admin ? '' : v.add === kind ? addForm(kind) : btn('pri', 'addform', kind, text);
      const contact = n => {
        const c = d.contacts.find(x => x.priority === n);
        if (v.contact === n) return `<div class="card">${field('姓名', 'name', v.name, 'maxlength="40"')}${field('關係', 'relationship', v.relationship, 'maxlength="20" placeholder="例如：女兒"')}${field('電話', 'phone', v.phone, 'type="tel" maxlength="20"')}
          <div class="btns">${btn('pri', 'contactsave', n, '儲存')}${btn('sec', 'contact', '', '取消')}</div></div>`;
        return `<div class="card"><div class="fr"><span><b>${n}. ${c ? esc(c.name) : '還沒設定'}</b>${c ? `<small>${esc([c.relationship, c.phone].filter(Boolean).join('，'))}</small>` : ''}</span>${btn('sec mini', 'contact', n, c ? '修改' : '設定')}</div></div>`;
      };
      return `${waiting(d)}<div class="lbl">長者</div><div class="card">${d.elders.map(e => `<div class="fr"><b>${esc(e.name)}</b>${v.rename === e.patient ? '' : btn('sec mini', 'rename', e.patient, '改姓名', `aria-label="修改 ${esc(e.name)} 的姓名"`)}${remove('elder', e.id, '移除', `移除 ${e.name}`)}</div>${
          v.rename === e.patient ? `${field('藥袋上的姓名', 'elder_name', v.elder_name, 'maxlength="40"')}<div class="btns">${btn('pri', 'renamesave', e.patient, '儲存')}${btn('sec', 'rename', '', '取消')}</div>`
            : e.check ? '<small>目前用的是 LINE 名稱。請按「改姓名」填藥袋上的姓名，不然每次上傳藥袋都要核對。</small>' : ''}${sure('elder', e.id, `確定移除${esc(e.name)}？看護指派也會一起解除。`, '確定移除')}`).join('') || '<span>還沒有長者。</span>'}${add('elder', '邀請長者')}</div>
        ${p ? `<div class="lbl">照顧${esc(p.name)}的看護</div><div class="card">${d.caregivers.map(c => c.assigned
          ? `<div class="fr"><b>${esc(c.name)}</b>${remove('caregiver', c.id, '解除', `解除 ${c.name}`)}</div>${sure('caregiver', c.id, `確定解除${esc(c.name)}？解除後就看不到${esc(p.name)}的資料。`, '確定解除')}`
          : `<div class="fr"><span><b>${esc(c.name)}</b><small>沒有照顧這位長者</small></span>${btn('sec mini', 'assign', c.id, '指派')}</div>`).join('') || '<span>目前沒有看護。</span>'}${add('caregiver', '邀請看護')}<small>指派或解除時，看護會收到一則 LINE 訊息。</small></div>` : ''}
        <div class="lbl">家屬</div><div class="card">${d.members.map(m => `<div class="fr"><b>${esc(m.name)}${m.me ? '（您）' : ''}</b>${d.admin && !m.me ? remove('family', m.id, '移除', `移除 ${m.name}`) : ''}</div>${sure('family', m.id, `確定移除${esc(m.name)}？`, '確定移除')}`).join('')}${add('family', '邀請家屬')}<small>每一位家屬都看得到長者的資料，也都會收到通知。${d.admin ? '' : '邀請和移除成員由家庭管理員處理。'}</small></div>
        ${p ? `<div class="lbl">緊急聯絡人</div>${contact(1)}${contact(2)}<p class="hint">SOS 頁面會列出他們，有電話的可以直接撥打。</p>` : ''}
        <div class="lbl">家庭群組</div><div class="card"><div class="fr"><b>LINE 群組</b><strong class="${d.group ? 'g' : 'n'}">${d.group ? '已綁定' : '還沒綁定'}</strong></div>
          ${v.group != null ? `${field('群組 ID', 'group', v.group, 'maxlength="64" autocapitalize="off"')}<div class="btns">${btn('pri', 'groupsave', '', '綁定')}${btn('sec', 'group', '', '取消')}</div>` : btn('sec', 'group', '1', d.group ? '改綁其他群組' : '綁定群組')}
          <small>先把 Bot 加入群組，群組裡會顯示群組 ID。綁定後，不舒服和異常回報只傳到群組，不再私訊每位家屬，請確認家屬都在群組裡。SOS 會同時傳到群組和每個人。</small></div>
        <div class="lbl">什麼時候會收到 LINE 訊息</div><div class="card"><span>1. 超過服藥時間 30 分鐘還沒登記</span><span>2. 不舒服、無法給藥等回報（有群組時只傳群組）</span><span>3. SOS</span><span>4. 停用藥物</span><span>5. 回診前 3 天（在行事曆開啟）</span><small>其他變動只留紀錄，在「今日狀況」看得到。</small></div>`;
    },
  };
  function dayRow(d) {
    const none = d.slots.filter(s => s.state === 'none').map(s => slotName(s.slot) + '沒有紀錄');
    const late = d.slots.filter(s => s.state === 'late').map(s => `${slotName(s.slot)}晚 ${s.minutes} 分`);
    const [text, cls] = !d.slots.length ? ['沒有資料', 'n'] : none.length ? [[...none, ...late].join('、'), 'd'] : late.length ? [late.join('、'), 'o'] : ['全部有登記', 'g'];
    return `<div class="day"><time>${md(d.date)}</time><span class="${cls}">${text}</span></div>`;
  }
  function addForm(kind) {
    const v = C.view, label = {elder: '長者', caregiver: '看護', family: '家屬'}[kind];
    if (v.found) return ask(`找到：${esc(v.found)}。要邀請他成為${label}嗎？對方按同意才會加入。`, btn('give sm', 'addyes', kind, '送出邀請'), btn('sec', 'addform', '', '取消'));
    return `${field(`${label}的 LINE User ID`, 'line_id', v.line_id, 'maxlength="64" autocapitalize="off" autocomplete="off" spellcheck="false"')}
      ${kind === 'elder' ? field('藥袋上的姓名', 'elder_name', v.elder_name, 'maxlength="40" autocomplete="off"') : ''}
      <small>請對方先關注這個 Bot，聊天室會顯示 LINE User ID，請他複製給您。</small>
      <div class="btns">${btn('pri', 'addfind', kind, '下一步')}${btn('sec', 'addform', '', '取消')}</div>`;
  }

  /* ---------- 操作 ---------- */
  const show = view => { C.view = view; draw(); };
  // 還沒回覆的邀請。對方按同意之前，名單上不會有這個人。
  const waiting = d => d.invites.length ? `<div class="lbl">等待對方同意</div><div class="card">${d.invites.map(x => `<div class="fr"><span><b>${esc(x.name)}</b><small>${esc(x.role)}</small></span>${d.admin ? btn('sec mini', 'uninvite', x.id, '取消', `aria-label="取消邀請 ${esc(x.name)}"`) : ''}</div>`).join('')}<small>邀請 7 天內有效。</small></div>` : '';
  const settings = r => {
    if (r.patients) C.setPatients(r.patients);
    C.data = r; show({});
  };
  const open = url => { if (liff.isInClient()) liff.openWindow({url, external: true}); else location.href = url; };
  const link = async () => C.view.link || (C.view.link = await api('POST', 'summary/link', {}, true, days()));
  const correct = async (slot, action) => {
    await api('POST', `today/${slot}/${action}`, {});
    C.data = await api('GET', 'family'); show({all: C.view.all}); toast('已更正');
  };
  const ACT = {
    fix(v) { C.view.fix = v || null; draw(); },
    fixon: v => correct(v, 'given'),
    fixoff: v => correct(v, 'unset'),
    days: v => C.go(C.page, {d30: v === '30'}),
    async bagtab(v) { show(v ? {bags: (await api('GET', 'bags')).bags} : {}); },
    qty(v) { const m = C.data.current.find(x => x.id === v); show(m ? {qty: v, amount: m.remaining ?? ''} : {}); },
    async qtysave(v) {
      if (!/^\d+(\.\d+)?$/.test(String(C.view.amount).trim())) throw new Error('請輸入數字，例如 27');
      C.data = await api('POST', `medicines/${encodeURIComponent(v)}/quantity`, {quantity: C.view.amount}); show({}); toast('已儲存');
    },
    async pdf() { open((await link()).pdf); draw(); },
    async full() { open((await link()).url); draw(); },
    async link() { await link(); draw(); },
    async copy() {
      try { await navigator.clipboard.writeText(C.view.link.url); toast('已複製'); }
      catch (_) { throw new Error('沒有複製成功，請長按上面的連結複製。'); }
    },
    rm(v) { show(v ? {rm: v} : {}); },
    async rmyes(v) { settings(await api('DELETE', 'settings/' + v)); toast('已完成'); },
    addform(v) { show(v ? {add: v, line_id: '', elder_name: ''} : {}); },
    async addfind(v) { C.view.found = (await api('POST', 'settings/add/' + v, {line_id: C.view.line_id, elder_name: C.view.elder_name})).found; draw(); },
    async addyes(v) { settings(await api('POST', 'settings/add/' + v, {line_id: C.view.line_id, elder_name: C.view.elder_name, confirm: true})); toast('邀請已送出'); },
    async uninvite(v) { settings(await api('DELETE', 'settings/invite/' + v)); toast('已取消邀請'); },
    rename(v) { const e = C.data.elders.find(x => x.patient === v); show(e ? {rename: v, elder_name: e.check ? '' : e.name} : {}); },
    async renamesave(v) {
      C.setPatients((await api('POST', 'settings/elder-name', {name: C.view.elder_name}, false, {p: v})).patients);
      await C.go('settings'); toast('已儲存');
    },
    async assign(v) { settings(await api('POST', 'settings/assign/' + v, {})); toast('已指派'); },
    contact(v) {
      const n = Number(v), c = C.data.contacts.find(x => x.priority === n) || {};
      show(n ? {contact: n, name: c.name || '', relationship: c.relationship || '', phone: c.phone || ''} : {});
    },
    async contactsave(v) {
      const {name, relationship, phone} = C.view;
      Object.assign(C.data, await api('POST', 'settings/contact/' + v, {name, relationship, phone})); show({}); toast('已儲存');
    },
    group(v) { show(v ? {group: ''} : {}); },
    async groupsave() { settings(await api('POST', 'settings/group', {group_id: C.view.group})); toast('已綁定'); },
  };
  return {PAGE, DRAW, ACT, LOAD: {history: days, summary: days}};
};
