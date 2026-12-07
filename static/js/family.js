/* 学生端与家长端（共用：学情档案、试卷与解析、错题本、家长签字与绑定管理） */

function scoreBadge(e, pol) {
  const mode = pol?.score_display || 'exact';
  const g = e.grade_level || '';
  if (mode === 'grade' && g) return `<b style="color:var(--red)">${esc(g)} 等</b>`;
  // v1.1 T7：赋分考试同时显示原始分和赋分（只显示等级的策略下，后台不下发赋分分数）
  const asg = e.assigned != null ? ` <span class="small" title="赋分：在全体参考学生中按等级比例换算">赋分 <b>${fmt(e.assigned)}</b>${e.assigned_level ? ' · ' + esc(e.assigned_level) : ''}</span>` : '';
  const raw = e.assigned != null ? '原始分 ' : '';
  if (mode === 'both' && g) return `${raw}<b>${fmt(e.total)}</b> / ${fmt(e.max_total)} <span class="pill">${esc(g)}等</span>${asg}`;
  return `${raw}<b>${fmt(e.total)}</b> / ${fmt(e.max_total)}${asg}`;
}
function rankText(rk) {
  if (!rk || rk.hidden) return '';
  if (rk.percentile) return rk.label ? `位次 ${esc(rk.label)}` : '';
  return `本班第 ${rk.rank ?? '—'} / ${rk.of ?? '—'} 名`;
}

function latestSummaryHTML(p, link, isParent) {
  const s = p.latest_summary;
  if (!s) return '';
  const pol = p.policy || {};
  const diffTxt = s.vs_avg == null ? '' : (s.vs_avg >= 0
    ? `<span class="pill ok">高于班均 +${fmt(s.vs_avg)} 分</span>`
    : `<span class="pill warn">低于班均 ${fmt(s.vs_avg)} 分</span>`);
  let deltaTxt = '';
  if (s.prev_delta) {
    const d = s.prev_delta;
    const up = d.rate_delta >= 0;
    const tag = d.same_subject ? `较上次${esc(s.subject)}（${esc(d.prev_title)}）` : `较上次（${esc(d.prev_title)}）`;
    deltaTxt = `<span class="pill ${up ? 'ok' : 'red'}">${tag}${up ? '进步 +' : '变化 '}${fmt(d.rate_delta)}%</span>`;
  }
  const ackPill = s.parent_ack_at
    ? `<span class="pill ok">家长已阅（${esc(s.parent_ack_by)}）</span>`
    : (isParent ? '<span class="pill warn">待家长签字确认</span>' : '');
  const metaParts = [s.class_avg != null ? `本班均分 ${fmt(s.class_avg)}` : '', rankText(s.rank)].filter(Boolean).join(' · ');
  return `<div class="summary-box">
    <div class="row" style="margin-bottom:8px">
      <b>最近一次考试摘要</b>
      <span class="pill">${esc(s.subject || '综合')}</span>
      <span class="small muted">${esc(s.title)} · ${fmtDate(s.created_at)}</span>
      <a class="btn red sm" style="margin-left:auto" href="${link(s.submission_id)}">${isParent && !s.parent_ack_at ? '查看试卷并签字' : '查看试卷解析'}</a>
    </div>
    <div class="row" style="gap:10px;align-items:baseline">
      ${pol.score_display === 'grade' && s.grade_level
        ? `<b style="font:700 28px/1 'Noto Serif SC',serif;color:var(--red)">${esc(s.grade_level)} 等</b>`
        : `<b style="font:700 28px/1 'Noto Serif SC',serif;color:var(--red)">${fmt(s.total)}</b><span class="muted">/ ${fmt(s.max_total)}</span>${pol.score_display === 'both' && s.grade_level ? `<span class="pill">${esc(s.grade_level)}等</span>` : ''}`}
      ${metaParts ? `<span class="small muted">${metaParts}</span>` : ''}
      ${diffTxt} ${deltaTxt} ${ackPill}
    </div>
    ${s.weak_kps?.length ? `<div class="small" style="margin-top:8px">本次主要丢分点：${s.weak_kps.map(k => `<span class="pill red">${esc(k)}</span>`).join(' ')}</div>` : ''}
  </div>`;
}

/* 学情档案：按学科筛选趋势（对比本班平均）、知识点掌握、错误类型、错题。教师、学生、家长共用 */
function profileHTML(p, link, opt = {}) {
  const showWrong = opt.showWrong !== false;
  const subFilter = opt.subject || '';
  const subjects = p.subjects || [...new Set((p.exams || []).map(e => e.subject).filter(Boolean))];
  const ex = subFilter ? (p.exams || []).filter(e => e.subject === subFilter) : (p.exams || []);
  const wrong = subFilter ? (p.wrong || []).filter(w => w.subject === subFilter) : (p.wrong || []);
  const subBar = subjects.length > 1 ? `<div class="row" data-prof-subj style="margin-bottom:12px;gap:6px">
    <span class="small muted">按学科看趋势：</span>
    <button type="button" class="btn ${!subFilter ? '' : 'ghost'} sm" data-psub="">全部学科</button>
    ${subjects.map(s => `<button type="button" class="btn ${subFilter === s ? '' : 'ghost'} sm" data-psub="${esc(s)}">${esc(s)}</button>`).join('')}
  </div>` : '';
  const trend = ex.length ? `<div class="trend">${ex.map(e => {
    const r = e.max_total ? e.total / e.max_total : 0, a = e.max_total && e.class_avg != null ? e.class_avg / e.max_total : null;
    return `<div class="col" title="${esc(e.title)}"><i style="height:${r * 100}%"><span>${fmt(e.total)}</span></i>${a != null ? `<i class="avg" style="height:${a * 100}%" title="本班平均 ${fmt(e.class_avg)}"></i>` : ''}</div>`;
  }).join('')}</div><div class="trendl">${ex.map(e => `<span title="${esc(e.title)}">${esc(e.title)}</span>`).join('')}</div>
    <div class="small muted" style="margin-top:6px"><span style="display:inline-block;width:10px;height:10px;background:var(--red);border-radius:2px"></span> 本人得分　<span style="display:inline-block;width:10px;height:10px;background:#c9cdd1;border-radius:2px"></span> 本班平均</div>` : '<div class="muted">还没有成绩</div>';
  return `${opt.showLatestSummary ? latestSummaryHTML(p, link, !!opt.isParent) : ''}${subBar}
    <div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr));margin-bottom:14px">
    <div class="card"><h3 style="font-size:16px;margin-bottom:6px">成绩趋势${subFilter ? ` · ${esc(subFilter)}` : ''}</h3>${trend}
      ${ex.length ? `<div class="tbl-wrap"><table style="margin-top:10px">${ex.slice().reverse().map(e => `<tr><td>${esc(e.title)}${e.unread && opt.showUnread ? ' <span class="pill red">未读</span>' : ''}${e.parent_ack_at ? ' <span class="pill ok">已阅</span>' : ''}<div class="small muted">${esc(e.subject || '')}${e.subject ? ' · ' : ''}${fmtDate(e.created_at)}</div></td><td class="n">${scoreBadge(e, p.policy)}</td>
        <td class="n small muted">${e.class_avg != null ? `本班均分 ${fmt(e.class_avg)}<br>` : ''}${rankText(e.rank)}</td><td class="n"><a class="btn ghost sm" href="${link(e.submission_id)}">试卷</a></td></tr>`).join('')}</table></div>` : ''}</div>
    <div class="card"><h3 style="font-size:16px;margin-bottom:8px">知识点掌握（得分率，低在前）</h3>${p.knowledge?.length ? `<table>${p.knowledge.map(k => `<tr><td>${esc(k.name)}${k.wrong ? ` <span class="small muted">错 ${k.wrong} 次</span>` : ''}</td><td style="width:42%"><div class="bar ${k.rate >= .8 ? 'ok' : ''}"><i style="width:${k.rate * 100}%"></i></div></td><td class="n">${pct(k.rate)}</td></tr>`).join('')}</table>
      ${p.weak?.length ? `<p class="small" style="margin:10px 0 0">需要加强：${p.weak.map(k => `<span class="pill red">${esc(k.name)}</span>`).join(' ')}</p>` : ''}` : '<div class="muted">暂无</div>'}
      ${p.error_types?.length ? `<h3 style="font-size:15px;margin:14px 0 6px">错误类型</h3><div class="row">${p.error_types.map(([k, n]) => `<span class="pill">${esc(k)} ×${n}</span>`).join('')}</div>` : ''}</div></div>
    ${showWrong ? `<div class="card"><h3 style="font-size:16px;margin-bottom:8px">错题（${wrong.length}）</h3>${wrongTable(wrong, link)}</div>` : ''}`;
}
function bindProfileSubj(root, p, link, opt) {
  const bar = $('[data-prof-subj]', root);
  if (!bar) return;
  bar.onclick = ev => {
    const s = ev.target.dataset.psub;
    if (s == null) return;
    const nextOpt = { ...opt, subject: s };
    root.innerHTML = profileHTML(p, link, nextOpt);
    bindProfileSubj(root, p, link, nextOpt);
  };
}
function wrongTable(wrong, link, opt = {}) {
  const canMaster = !!opt.canMaster;
  return wrong.length ? `<div class="tbl-wrap"><table><tr><th>试卷 / 题干</th><th>题号</th><th>知识点</th><th>错误类型</th><th class="n">得分</th><th>状态</th><th></th></tr>${wrong.slice().reverse().map(w => `<tr>
    <td class="small"><div><b>${esc(w.exam)}</b>${w.subject ? ` <span class="pill">${esc(w.subject)}</span>` : ''}</div>${w.stem ? `<div class="muted" style="margin-top:2px">${esc(w.stem)}</div>` : ''}</td>
    <td>${esc(w.qno)}</td>
    <td class="small">${esc(w.knowledge || '')}</td>
    <td class="small">${esc(w.error_type || '')}</td>
    <td class="n">${fmt(w.score)}/${fmt(w.max_score)}</td>
    <td>${w.mastered ? '<span class="pill ok">已掌握</span>' : '<span class="pill warn">待复习</span>'}</td>
    <td class="n" style="white-space:nowrap">${canMaster && w.item_id ? `<button type="button" class="btn ghost sm" data-master="${w.item_id}" data-val="${w.mastered ? 0 : 1}">${w.mastered ? '标为待复习' : '已掌握'}</button> ` : ''}<a class="btn ghost sm" href="${link(w.submission_id, w.qno)}">看解析</a></td></tr>`).join('')}</table></div>` : '<div class="muted">没有错题，继续保持！</div>';
}

/* 试卷与解析：批红卷面（可缩放） + 逐题（联动高亮、分步得分、仅看错题、家长已阅签字） */
async function renderPaper(sid, focus, back, who) {
  const p = await api(`/api/submissions/${sid}`);
  const s = p.submission, qmap = Object.fromEntries(p.questions.map(q => [q.qno, q]));
  const rmap = {}; (p.regions || []).forEach(r => { if (r.qno && !rmap[r.qno]) rmap[r.qno] = r; });
  const marks = p.items.flatMap(i => i.marks || []);
  const wrongCnt = p.items.filter(i => !i.correct).length;
  const isParent = who === '孩子';
  const ackBlock = isParent ? `<div class="ack-box ${s.parent_ack_at ? 'done' : ''}" id="ackbox">
    ${s.parent_ack_at
      ? `<div class="row"><b>家长已阅签字</b><span class="pill ok">${esc(s.parent_ack_by)}</span><span class="small muted">${fmtDate(s.parent_ack_at)}</span></div>
         ${s.parent_ack_note ? `<div class="small" style="margin-top:4px">留言：${esc(s.parent_ack_note)}</div>` : ''}
         <div class="small muted" style="margin-top:6px"><a href="javascript:void 0" id="editack">修改签字留言</a></div>`
      : `<div style="margin-bottom:8px"><b>家长已阅确认</b> <span class="small muted">签字后老师可在后台看到您已查阅这份试卷</span></div>
         <div class="row"><input type="text" id="acknote" placeholder="可选留言，如：已陪孩子订正错题" style="flex:1;min-width:160px"><button type="button" class="btn red sm" id="ackbtn">已阅并签字</button></div>`}
  </div>` : '';
  const canAppeal = p.policy?.allow_regrade_request !== false;
  const appealByItem = Object.fromEntries((p.appeals || []).map(a => [a.item_id, a]));
  main.innerHTML = `<div class="head"><a class="btn ghost sm" href="${esc(back)}">← 返回</a><h1>${esc(p.exam.title)}</h1>${p.student && who !== '我' ? `<span class="pill">${esc(p.student.name)}</span>` : ''}
      <button class="btn alt sm" id="pdf">下载批改后的试卷</button></div>
    <div class="split wide"><div id="sheets">${sheetsHTML(s.pages, marks, '')}</div>
    <div class="side"><div class="card row" style="margin-bottom:12px;flex-wrap:nowrap;gap:16px"><div class="stamp"><div><b>${fmt(s.total)}</b><span>/ ${fmt(s.max_total)}</span></div></div>
      <div style="flex:1"><b>${p.items.filter(i => i.correct).length} / ${p.items.length}</b> 道题完全正确
        <div class="small muted">点击任意题目可展开解析并高亮左侧卷面位置。</div>
        ${wrongCnt ? `<label class="small" style="display:inline-flex;align-items:center;gap:6px;margin-top:6px;cursor:pointer"><input type="checkbox" id="onlywrong"> 仅看错题 / 未满分（${wrongCnt}）</label>` : ''}</div></div>
    ${ackBlock}
    <div id="qcards">${p.items.map(it => {
      const q = qmap[it.qno] || {}, rub = q.rubric || [], steps = it.step_scores || [], scom = it.step_comments || [];
      const ap = appealByItem[it.id];
      return `<details class="q" data-q="${esc(it.qno)}" data-ok="${it.correct ? 1 : 0}" ${focus === it.qno ? 'open' : ''}>
      <summary><b>第 ${esc(it.qno)} 题</b><span class="pill">${QTYPE[q.qtype] || ''}</span>${it.correct ? '<span class="pill ok">正确</span>' : it.score > 0 ? '<span class="pill warn">部分正确</span>' : '<span class="pill red">错误</span>'}
        <span style="margin-left:auto;font-weight:700;color:var(--red)">${fmt(it.score)}</span><span class="small muted">/ ${fmt(it.max_score)}</span></summary>
      <div class="body">${q.stem ? `<div class="small">${esc(q.stem)}</div>` : ''}
        <div class="cmp"><div><b>正确答案</b>${esc(q.answer || '—')}</div><div class="${it.correct ? '' : 'bad'}"><b>${who}的答案</b>${esc(it.student_answer || '（未作答）')}</div></div>
        ${rub.length && steps.length ? `<div><h4>分步得分明细</h4><div class="small" style="display:flex;flex-direction:column;gap:4px">${rub.map((r, j) => {
          const got = steps[j], full = r.score;
          const okStep = got != null && +got >= +full;
          return `<div class="row" style="justify-content:space-between;background:#f7f5f0;padding:4px 8px;border-radius:6px"><span>${esc(r.point || `步骤 ${j + 1}`)}${scom[j] ? ` <span class="muted">（${esc(scom[j])}）</span>` : ''}</span><b style="color:${okStep ? 'var(--ok)' : 'var(--red)'}">${fmt(got)} / ${fmt(full)}</b></div>`;
        }).join('')}</div></div>` : ''}
        ${it.feedback ? `<div><h4>老师评语</h4><div>${esc(it.feedback)}</div></div>` : ''}
        ${(q.solution || []).length ? `<div><h4>标准解答</h4>${hwCard(q.solution)}</div>` : ''}
        ${q.thinking ? `<div><h4>解题思路</h4><div>${esc(q.thinking)}</div></div>` : ''}
        ${q.pitfalls ? `<div><h4>易错点</h4><div>${esc(q.pitfalls)}</div></div>` : ''}
        ${q.knowledge ? `<div class="row">${q.knowledge.split(/[、，,]/).filter(Boolean).map(k => `<span class="pill">${esc(k)}</span>`).join('')}</div>` : ''}
        ${ap ? `<div class="paper small" style="padding:8px"><b>复核申诉（${ap.status === 'pending' ? '待老师处理' : ap.status === 'approved' ? '已采纳' : '维持原判'}）：</b>${esc(ap.reason)}${ap.reply ? `<div class="muted" style="margin-top:4px">老师回复：${esc(ap.reply)}</div>` : ''}</div>`
          : (canAppeal ? `<div class="row"><button type="button" class="btn ghost sm" data-appeal="${it.id}" data-qno="${esc(it.qno)}">对判分有疑问 · 申请复核</button></div>` : '')}
      </div></details>`;
    }).join('')}</div></div></div>`;
  attachMarks($('#sheets'), marks);
  const hlQ = qno => {
    const r = rmap[qno];
    if (r && r.bbox) highlight($('#sheets'), r.page_no, r.bbox);
    else {
      const it = p.items.find(x => x.qno === qno);
      const m = it?.marks?.[0];
      if (m) { const sh = $(`.sheet[data-page="${m.page_no}"]`, $('#sheets')); if (sh) sh.scrollIntoView({ block: 'center', behavior: 'smooth' }); }
    }
  };
  $$('#qcards details.q').forEach(el => {
    el.addEventListener('toggle', () => { if (el.open) hlQ(el.dataset.q); });
    $('summary', el).addEventListener('click', () => { if (!el.open) setTimeout(() => hlQ(el.dataset.q), 20); });
  });
  const ow = $('#onlywrong');
  if (ow) ow.onchange = () => {
    $$('#qcards details.q').forEach(el => { el.hidden = ow.checked && el.dataset.ok === '1'; });
  };
  const submitAck = async note => {
    await api(`/api/parent/submissions/${sid}/ack`, { method: 'POST', json: { note: note || '' } });
    toast('已签字确认');
    renderPaper(sid, focus, back, who);
  };
  const ackbtn = $('#ackbtn');
  if (ackbtn) ackbtn.onclick = guard(() => submitAck($('#acknote')?.value));
  const editack = $('#editack');
  if (editack) editack.onclick = () => modal(`<h2>修改家长签字留言</h2><textarea name="note" rows="3" placeholder="如：已陪孩子订正错题">${esc(s.parent_ack_note || '')}</textarea>`, async d => submitAck(d.note));
  $('#pdf').onclick = () => download(`/api/submissions/${sid}/marked.pdf`, `${p.exam.title}.pdf`);
  $('#qcards').onclick = guard(async ev => {
    const btn = ev.target.closest('[data-appeal]'); if (!btn) return;
    modal(`<h2>申请复核 · 第 ${esc(btn.dataset.qno)} 题</h2>
      <p class="small muted" style="margin:0">提交后将直接推送给任课教师，老师核实后会给出回复或修改分数。</p>
      <div><label class="f">疑问说明</label><textarea name="reason" rows="3" required placeholder="请说明哪一步认为判分有误"></textarea></div>`,
      async d => {
        await api(`/api/submissions/${sid}/appeals`, { method: 'POST', json: { item_id: +btn.dataset.appeal, reason: d.reason } });
        toast('复核申请已提交'); renderPaper(sid, btn.dataset.qno, back, who);
      });
  });
  if (focus) {
    const el = $(`details[data-q="${CSS.escape(focus)}"]`);
    if (el) { el.scrollIntoView({ block: 'start' }); hlQ(focus); }
  }
}

/* ---------------------------------------------------------------- 学生端 */
async function renderStudentHome() {
  const p = await api('/api/student/home');
  const link = sid => `#/paper/${sid}`;
  main.innerHTML = `<div class="head"><h1>我的试卷</h1>${p.unread_count ? `<span class="pill red">${p.unread_count} 份新成绩未读</span>` : ''}<span class="small muted">只显示老师已经发布的成绩</span></div>
    ${p.exams.length ? `<div class="examcards" style="margin-bottom:14px">${p.exams.slice().reverse().map(e => `<a class="examcard" href="${link(e.submission_id)}">
      <div class="row"><span class="pill">${esc(e.subject || '')}</span>${e.unread ? '<span class="pill red">新成绩</span>' : ''}${e.parent_ack_at ? '<span class="pill ok">家长已阅</span>' : ''}<span class="small muted" style="margin-left:auto">${fmtDate(e.created_at)}</span></div><h3>${esc(e.title)}</h3>
      <div class="row" style="align-items:baseline">${scoreBadge(e, p.policy)}
      <span class="small muted" style="margin-left:auto">${[e.class_avg != null ? `本班平均 ${fmt(e.class_avg)}` : '', rankText(e.rank)].filter(Boolean).join(' · ')}</span></div></a>`).join('')}</div>` : '<div class="card empty" style="margin-bottom:14px"><b>还没有发布的试卷</b>老师批改并发布后会显示在这里。</div>'}
    <div id="stuprof"></div>`;
  if (p.exams.length) {
    const box = $('#stuprof');
    const opt = { showWrong: false, showLatestSummary: true, showUnread: true };
    box.innerHTML = profileHTML(p, link, opt);
    bindProfileSubj(box, p, link, opt);
  }
}

const WF = { subject: '', state: 'todo', q: '' };
async function renderWrong() {
  const p = await api('/api/student/home');
  const all = p.wrong || [];
  const subjs = [...new Set(all.map(w => w.subject).filter(Boolean))];
  const todoCnt = all.filter(w => !w.mastered).length;
  const doneCnt = all.length - todoCnt;
  const draw = () => {
    const list = all.filter(w => {
      if (WF.subject && w.subject !== WF.subject) return false;
      if (WF.state === 'todo' && w.mastered) return false;
      if (WF.state === 'done' && !w.mastered) return false;
      if (WF.q && !((w.exam || '') + (w.knowledge || '') + (w.stem || '') + (w.error_type || '')).includes(WF.q)) return false;
      return true;
    });
    main.innerHTML = `<div class="head"><h1>错题本</h1>
      <span class="pill warn">待复习 ${todoCnt}</span><span class="pill ok">已掌握 ${doneCnt}</span>
      <span class="small muted">点“看解析”查看标准解答、解题思路和易错点</span></div>
      <div class="row" style="margin-bottom:12px;gap:8px">
        <div class="row" id="wst" style="gap:4px">
          <button type="button" class="btn ${WF.state === 'todo' ? '' : 'ghost'} sm" data-s="todo">待复习 (${todoCnt})</button>
          <button type="button" class="btn ${WF.state === 'done' ? '' : 'ghost'} sm" data-s="done">已掌握 (${doneCnt})</button>
          <button type="button" class="btn ${WF.state === 'all' ? '' : 'ghost'} sm" data-s="all">全部 (${all.length})</button>
        </div>
        ${subjs.length > 1 ? `<select id="wsubj"><option value="">全部学科</option>${subjs.map(s => `<option value="${esc(s)}" ${WF.subject === s ? 'selected' : ''}>${esc(s)}</option>`).join('')}</select>` : ''}
        <input type="text" id="wq" placeholder="搜知识点、试卷、题干…" value="${esc(WF.q)}" style="width:200px">
        ${list.length ? '<button type="button" class="btn alt sm" id="wpdf1" style="margin-left:auto">打印空白重做版 PDF</button><button type="button" class="btn ghost sm" id="wpdf2">打印含解析版 PDF</button>' : ''}
      </div>
      <div class="card" id="wlist">${wrongTable(list, (sid, q) => `#/paper/${sid}/${encodeURIComponent(q || '')}`, { canMaster: true })}</div>`;
    $('#wst').onclick = ev => { const s = ev.target.dataset.s; if (!s) return; WF.state = s; draw(); };
    const ws = $('#wsubj'); if (ws) ws.onchange = () => { WF.subject = ws.value; draw(); };
    const wpdf1 = $('#wpdf1'); if (wpdf1) wpdf1.onclick = () => download(`/api/student/wrong.pdf?mode=practice&state=${encodeURIComponent(WF.state)}&subject=${encodeURIComponent(WF.subject)}`, '错题本_空白重做版.pdf');
    const wpdf2 = $('#wpdf2'); if (wpdf2) wpdf2.onclick = () => download(`/api/student/wrong.pdf?mode=answer&state=${encodeURIComponent(WF.state)}&subject=${encodeURIComponent(WF.subject)}`, '错题本_含解析版.pdf');
    $('#wq').oninput = ev => { WF.q = ev.target.value.trim(); draw(); const el = $('#wq'); el.focus(); el.setSelectionRange(el.value.length, el.value.length); };
    $('#wlist').onclick = guard(async ev => {
      const btn = ev.target.closest('[data-master]');
      if (!btn) return;
      const itemId = +btn.dataset.master, val = btn.dataset.val === '1';
      await api(`/api/student/wrong/${itemId}/mastery`, { method: 'POST', json: { mastered: val } });
      toast(val ? '已标记为掌握' : '已移回待复习');
      renderWrong();
    });
  };
  draw();
}

async function renderBind() {
  const p = await api('/api/student/home');
  main.innerHTML = `<div class="head"><h1>家长绑定</h1></div>
    <div class="card" style="max-width:680px;display:flex;flex-direction:column;gap:12px">
      <div>把下面的<b>家长绑定码</b>告诉爸爸妈妈。他们在登录页注册“家长”账号后，输入这个码，就能看到你的成绩和试卷解析。</div>
      <div class="row"><span class="code" style="font-size:30px">${esc(p.bind_code)}</span>${copyBtn(p.bind_code)}<button type="button" class="btn ghost sm" id="rstcode">重置绑定码</button></div>
      <div class="small muted">这个码只属于你，不要发到班级群里。如果怀疑泄露，可以随时点“重置绑定码”，旧码会立即失效（不影响已绑定家长）。</div>
      <div><b>已绑定的家长（${p.parents.length} / ${p.max_parents || 6}）</b>：
        ${p.parents.length ? `<table style="margin-top:8px"><tr><th>家长</th><th>关系</th><th>手机</th><th>绑定时间</th></tr>
          ${p.parents.map(x => `<tr><td>${esc(x.name)}</td><td>${esc(x.relation)}</td><td class="small muted">${esc(x.phone || '—')}</td><td class="small muted">${fmtDate(x.created_at)}</td></tr>`).join('')}</table>`
          : '<span class="muted">还没有</span>'}</div></div>`;
  $('#rstcode').onclick = guard(async () => {
    if (!confirm('重置后旧绑定码将立即失效（已绑定的家长不受影响），确定重置吗？')) return;
    await api('/api/student/bind-code/reset', { method: 'POST' });
    toast('家长绑定码已重置');
    renderBind();
  });
}

/* ---------------------------------------------------------------- 家长端 */
let KIDS = [];
async function renderKids(params) {
  KIDS = await api('/api/parent/children');
  if (!KIDS.length) {
    main.innerHTML = `<div class="head"><h1>孩子的成绩</h1></div><div class="card empty"><b>还没有绑定孩子</b>向孩子或老师要“家长绑定码”，然后到“绑定孩子”页输入。<p><a class="btn red" href="#/bindkid">去绑定</a></p></div>`;
    return;
  }
  const cur = KIDS.find(k => k.id === +params[0]) || KIDS[0];
  const p = await api(`/api/students/${cur.id}/profile`);
  const link = (sid, q) => `#/kpaper/${cur.id}/${sid}${q ? '/' + encodeURIComponent(q) : ''}`;
  main.innerHTML = `<div class="head"><h1>孩子的成绩</h1></div>
    <div class="childbar">${KIDS.map(k => `<a href="#/kids/${k.id}" class="${k.id === cur.id ? 'on' : ''}">
      <span>${esc(k.name)}</span>
      <span class="small muted">${esc(k.class_name || '')}${k.latest ? ` · 最近 ${fmt(k.latest.total)}/${fmt(k.latest.max_total)}` : ''}</span>
      ${k.unacked ? `<span class="pill warn">${k.unacked}待签</span>` : ''}
    </a>`).join('')}<a href="#/bindkid" class="small muted">＋ 绑定其他孩子</a></div>
    <div class="card small muted" style="margin-bottom:14px">${esc(cur.school_name || '')} · ${esc(cur.class_name || '')} · 学号 ${esc(cur.student_no)} · 您是${esc(cur.relation)}　只显示老师已发布的成绩</div>
    <div id="kidprof"></div>`;
  const box = $('#kidprof');
  const opt = { showWrong: true, showLatestSummary: true, isParent: true };
  box.innerHTML = profileHTML(p, link, opt);
  bindProfileSubj(box, p, link, opt);
}

async function renderBindKid() {
  const kids = await api('/api/parent/children');
  main.innerHTML = `<div class="head"><h1>绑定孩子</h1></div>
    <div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr))">
    <form class="card" id="bf" style="display:flex;flex-direction:column;gap:12px"><h3 style="font-size:17px">输入家长绑定码</h3>
      <p class="small muted" style="margin:0">绑定码在孩子学生端的“家长绑定”页，也可以向班主任索取。一个账号可以绑定多个孩子。</p>
      <div><label class="f">家长绑定码</label><input type="text" name="code" required style="text-transform:uppercase;letter-spacing:.1em"></div>
      <div><label class="f">与孩子的关系</label><select name="relation"><option>母亲</option><option>父亲</option><option>其他监护人</option></select></div>
      <button class="btn red" style="align-self:flex-start">绑定</button></form>
    <div class="card"><h3 style="font-size:17px;margin-bottom:8px">已绑定的孩子</h3>${kids.length ? `<div class="tbl-wrap"><table>${kids.map(k => `<tr><td><b>${esc(k.name)}</b><div class="small muted">${esc(k.school_name || '')} ${esc(k.class_name || '')}</div></td><td>${esc(k.relation)}${k.is_primary ? ' <span class="pill ok" title="班主任的重要通知优先发给主联系人">主联系人</span>' : ''}</td>
      <td class="n" style="white-space:nowrap"><a class="btn ghost sm" href="#/kids/${k.id}">查看</a>${k.is_primary ? '' : ` <button type="button" class="btn ghost sm" data-prim="${k.id}">设为主联系人</button>`} <button type="button" class="btn ghost sm" data-rel="${k.id}" data-cur="${esc(k.relation)}">改关系</button> <button type="button" class="btn ghost sm" data-unbind="${k.id}">解除</button></td></tr>`).join('')}</table></div>` : '<div class="muted">还没有</div>'}</div></div>`;
  $('#bf').onsubmit = guard(async e => { e.preventDefault(); const r = await api('/api/parent/bind', { method: 'POST', json: Object.fromEntries(new FormData(e.target)) }); toast(`已绑定 ${r.student.name}`); location.hash = `#/kids/${r.student.id}`; });
  main.onclick = guard(async ev => {
    if (ev.target.dataset.prim) {
      await api(`/api/parent/children/${ev.target.dataset.prim}`, { method: 'PATCH', json: { is_primary: true } }); toast('您已是这个孩子的主联系人'); return renderBindKid();
    }
    const rid = ev.target.dataset.rel;
    if (rid) {
      const cur = ev.target.dataset.cur || '家长';
      return modal(`<h2>修改与孩子的关系</h2><div><label class="f">关系</label><select name="relation">${['母亲', '父亲', '爷爷', '奶奶', '外公', '外婆', '其他监护人'].map(x => `<option ${x === cur ? 'selected' : ''}>${x}</option>`).join('')}</select></div>`,
        async d => { await api(`/api/parent/children/${rid}`, { method: 'PATCH', json: d }); toast('关系已修改'); renderBindKid(); });
    }
    const id = ev.target.dataset.unbind; if (!id || !confirm('解除绑定后将看不到这个孩子的成绩，确定吗？')) return;
    await api(`/api/parent/children/${id}`, { method: 'DELETE' }); toast('已解除'); renderBindKid();
  });
}

register('home', ['student'], () => renderStudentHome());
register('wrong', ['student'], () => renderWrong());
register('bind', ['student'], () => renderBind());
register('paper', ['student'], p => renderPaper(+p[0], p[1] ? decodeURIComponent(p[1]) : '', '#/home', '我'), 'home');
register('kids', ['parent'], p => renderKids(p));
register('bindkid', ['parent'], () => renderBindKid());
register('kpaper', ['parent'], p => renderPaper(+p[1], p[2] ? decodeURIComponent(p[2]) : '', `#/kids/${+p[0] || 0}`, '孩子'), 'kids');
