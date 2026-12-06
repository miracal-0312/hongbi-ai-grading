/* 学生端与家长端（共用：学情档案、试卷与解析） */

/* 学情档案：成绩趋势（对比班级平均）、知识点掌握、错误类型、错题。教师、学生、家长共用 */
function profileHTML(p, link) {
  const ex = p.exams || [];
  const trend = ex.length ? `<div class="trend">${ex.map(e => {
    const r = e.max_total ? e.total / e.max_total : 0, a = e.max_total && e.class_avg != null ? e.class_avg / e.max_total : null;
    return `<div class="col" title="${esc(e.title)}"><i style="height:${r * 100}%"><span>${fmt(e.total)}</span></i>${a != null ? `<i class="avg" style="height:${a * 100}%" title="班级平均 ${fmt(e.class_avg)}"></i>` : ''}</div>`;
  }).join('')}</div><div class="trendl">${ex.map(e => `<span title="${esc(e.title)}">${esc(e.title)}</span>`).join('')}</div>
    <div class="small muted" style="margin-top:6px"><span style="display:inline-block;width:10px;height:10px;background:var(--red);border-radius:2px"></span> 本人得分　<span style="display:inline-block;width:10px;height:10px;background:#c9cdd1;border-radius:2px"></span> 班级平均</div>` : '<div class="muted">还没有成绩</div>';
  return `<div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(340px,1fr));margin-bottom:14px">
    <div class="card"><h3 style="font-size:16px;margin-bottom:6px">成绩趋势</h3>${trend}
      ${ex.length ? `<table style="margin-top:10px">${ex.slice().reverse().map(e => `<tr><td>${esc(e.title)}<div class="small muted">${fmtDate(e.created_at)}</div></td><td class="n"><b>${fmt(e.total)}</b> / ${fmt(e.max_total)}</td>
        <td class="n small muted">班级平均 ${fmt(e.class_avg)}<br>第 ${e.rank?.rank ?? '—'} / ${e.rank?.of ?? '—'} 名</td><td class="n"><a class="btn ghost sm" href="${link(e.submission_id)}">试卷</a></td></tr>`).join('')}</table>` : ''}</div>
    <div class="card"><h3 style="font-size:16px;margin-bottom:8px">知识点掌握（得分率，低在前）</h3>${p.knowledge?.length ? `<table>${p.knowledge.map(k => `<tr><td>${esc(k.name)}${k.wrong ? ` <span class="small muted">错 ${k.wrong} 次</span>` : ''}</td><td style="width:42%"><div class="bar ${k.rate >= .8 ? 'ok' : ''}"><i style="width:${k.rate * 100}%"></i></div></td><td class="n">${pct(k.rate)}</td></tr>`).join('')}</table>
      ${p.weak?.length ? `<p class="small" style="margin:10px 0 0">需要加强：${p.weak.map(k => `<span class="pill red">${esc(k.name)}</span>`).join(' ')}</p>` : ''}` : '<div class="muted">暂无</div>'}
      ${p.error_types?.length ? `<h3 style="font-size:15px;margin:14px 0 6px">错误类型</h3><div class="row">${p.error_types.map(([k, n]) => `<span class="pill">${esc(k)} ×${n}</span>`).join('')}</div>` : ''}</div></div>
    <div class="card"><h3 style="font-size:16px;margin-bottom:8px">错题（${p.wrong?.length || 0}）</h3>${wrongTable(p.wrong || [], link)}</div>`;
}
function wrongTable(wrong, link) {
  return wrong.length ? `<table><tr><th>试卷</th><th>题号</th><th>知识点</th><th>错误类型</th><th class="n">得分</th><th></th></tr>${wrong.slice().reverse().map(w => `<tr><td class="small">${esc(w.exam)}</td><td>${esc(w.qno)}</td><td class="small">${esc(w.knowledge || '')}</td><td class="small">${esc(w.error_type || '')}</td><td class="n">${fmt(w.score)}/${fmt(w.max_score)}</td><td class="n"><a class="btn ghost sm" href="${link(w.submission_id, w.qno)}">看解析</a></td></tr>`).join('')}</table>` : '<div class="muted">没有错题，继续保持！</div>';
}

/* 试卷与解析：批红卷面 + 逐题（得分、我的答案、评语、标准解答、思路、易错点） */
async function renderPaper(sid, focus, back, who) {
  const p = await api(`/api/submissions/${sid}`);
  const s = p.submission, qmap = Object.fromEntries(p.questions.map(q => [q.qno, q]));
  const marks = p.items.flatMap(i => i.marks || []);
  main.innerHTML = `<div class="head"><a class="btn ghost sm" href="${back}">← 返回</a><h1>${esc(p.exam.title)}</h1>${p.student && who !== '我' ? `<span class="pill">${esc(p.student.name)}</span>` : ''}
      <button class="btn alt sm" id="pdf">下载批改后的试卷</button></div>
    <div class="split" style="grid-template-columns:minmax(0,1fr) 440px"><div id="sheets">${sheetsHTML(s.pages, marks, '')}</div>
    <div class="side"><div class="card row" style="margin-bottom:12px;flex-wrap:nowrap;gap:16px"><div class="stamp"><div><b>${fmt(s.total)}</b><span>/ ${fmt(s.max_total)}</span></div></div>
      <div><b>${p.items.filter(i => i.correct).length} / ${p.items.length}</b> 道题完全正确<div class="small muted">点开每道题，查看标准解答、解题思路和易错点。</div></div></div>
    ${p.items.map(it => { const q = qmap[it.qno] || {}; return `<details class="q" data-q="${esc(it.qno)}" ${focus === it.qno ? 'open' : ''}>
      <summary><b>第 ${esc(it.qno)} 题</b><span class="pill">${QTYPE[q.qtype] || ''}</span>${it.correct ? '<span class="pill ok">正确</span>' : it.score > 0 ? '<span class="pill warn">部分正确</span>' : '<span class="pill red">错误</span>'}
        <span style="margin-left:auto;font-weight:700;color:var(--red)">${fmt(it.score)}</span><span class="small muted">/ ${fmt(it.max_score)}</span></summary>
      <div class="body">${q.stem ? `<div class="small">${esc(q.stem)}</div>` : ''}
        <div class="cmp"><div><b>正确答案</b>${esc(q.answer || '—')}</div><div class="${it.correct ? '' : 'bad'}"><b>${who}的答案</b>${esc(it.student_answer || '（未作答）')}</div></div>
        ${it.feedback ? `<div><h4>老师评语</h4><div>${esc(it.feedback)}</div></div>` : ''}
        ${(q.solution || []).length ? `<div><h4>标准解答</h4>${hwCard(q.solution)}</div>` : ''}
        ${q.thinking ? `<div><h4>解题思路</h4><div>${esc(q.thinking)}</div></div>` : ''}
        ${q.pitfalls ? `<div><h4>易错点</h4><div>${esc(q.pitfalls)}</div></div>` : ''}
        ${q.knowledge ? `<div class="row">${q.knowledge.split(/[、，,]/).filter(Boolean).map(k => `<span class="pill">${esc(k)}</span>`).join('')}</div>` : ''}
      </div></details>`; }).join('')}</div></div>`;
  attachMarks($('#sheets'), marks);
  $('#pdf').onclick = () => download(withToken(`/api/submissions/${sid}/marked.pdf`), `${p.exam.title}.pdf`);
  if (focus) { const el = $(`details[data-q="${CSS.escape(focus)}"]`); el && el.scrollIntoView({ block: 'start' }); }
}

/* ---------------------------------------------------------------- 学生端 */
async function renderStudentHome() {
  const p = await api('/api/student/home');
  main.innerHTML = `<div class="head"><h1>我的试卷</h1><span class="small muted">只显示老师已经发布的成绩</span></div>
    ${p.exams.length ? `<div class="examcards" style="margin-bottom:14px">${p.exams.slice().reverse().map(e => `<a class="examcard" href="#/paper/${e.submission_id}">
      <div class="row"><span class="pill">${esc(e.subject || '')}</span><span class="small muted">${fmtDate(e.created_at)}</span></div><h3>${esc(e.title)}</h3>
      <div class="row" style="align-items:baseline"><b style="font:700 32px/1 'Noto Serif SC',serif;color:var(--red)">${fmt(e.total)}</b><span class="muted">/ ${fmt(e.max_total)}</span>
      <span class="small muted" style="margin-left:auto">班级平均 ${fmt(e.class_avg)} · 第 ${e.rank.rank}/${e.rank.of} 名</span></div></a>`).join('')}</div>` : '<div class="card empty" style="margin-bottom:14px"><b>还没有发布的试卷</b>老师批改并发布后会显示在这里。</div>'}
    ${p.exams.length ? profileHTML({ ...p, wrong: [] }, sid => `#/paper/${sid}`).replace(/<div class="card"><h3 style="font-size:16px;margin-bottom:8px">错题（0）<\/h3>[\s\S]*$/, '') : ''}`;
}
async function renderWrong() {
  const p = await api('/api/student/home');
  main.innerHTML = `<div class="head"><h1>错题本</h1><span class="small muted">点“看解析”查看标准解答、解题思路和易错点</span></div>
    <div class="card">${wrongTable(p.wrong, (sid, q) => `#/paper/${sid}/${encodeURIComponent(q || '')}`)}</div>`;
}
async function renderBind() {
  const p = await api('/api/student/home');
  main.innerHTML = `<div class="head"><h1>家长绑定</h1></div>
    <div class="card" style="max-width:640px;display:flex;flex-direction:column;gap:12px">
      <div>把下面的<b>家长绑定码</b>告诉爸爸妈妈。他们在登录页注册“家长”账号后，输入这个码，就能看到你的成绩和试卷解析。</div>
      <div class="row"><span class="code" style="font-size:30px">${esc(p.bind_code)}</span>${copyBtn(p.bind_code)}</div>
      <div class="small muted">这个码只属于你，不要发到班级群里。如果不小心泄露，请让老师帮你重置。</div>
      <div><b>已绑定的家长</b>：${p.parents.length ? p.parents.map(x => `<span class="pill">${esc(x.name)}（${esc(x.relation)}）</span>`).join(' ') : '<span class="muted">还没有</span>'}</div></div>`;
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
  main.innerHTML = `<div class="head"><h1>孩子的成绩</h1></div>
    <div class="childbar">${KIDS.map(k => `<a href="#/kids/${k.id}" class="${k.id === cur.id ? 'on' : ''}">${esc(k.name)}<span class="small muted">${esc(k.class_name || '')}</span></a>`).join('')}<a href="#/bindkid" class="small muted">＋ 绑定其他孩子</a></div>
    <div class="card small muted" style="margin-bottom:14px">${esc(cur.school_name || '')} · ${esc(cur.class_name || '')} · 学号 ${esc(cur.student_no)} · 您是${esc(cur.relation)}　只显示老师已发布的成绩</div>
    ${profileHTML(p, (sid, q) => `#/kpaper/${cur.id}/${sid}${q ? '/' + encodeURIComponent(q) : ''}`)}`;
}
async function renderBindKid() {
  const kids = await api('/api/parent/children');
  main.innerHTML = `<div class="head"><h1>绑定孩子</h1></div>
    <div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(320px,1fr))">
    <form class="card" id="bf" style="display:flex;flex-direction:column;gap:12px"><h3 style="font-size:17px">输入家长绑定码</h3>
      <p class="small muted" style="margin:0">绑定码在孩子学生端的“家长绑定”页，也可以向班主任索取。一个账号可以绑定多个孩子。</p>
      <div><label class="f">家长绑定码</label><input type="text" name="code" required style="text-transform:uppercase;letter-spacing:.1em"></div>
      <div><label class="f">与孩子的关系</label><select name="relation"><option>母亲</option><option>父亲</option><option>其他监护人</option></select></div>
      <button class="btn red" style="align-self:flex-start">绑定</button></form>
    <div class="card"><h3 style="font-size:17px;margin-bottom:8px">已绑定的孩子</h3>${kids.length ? `<table>${kids.map(k => `<tr><td><b>${esc(k.name)}</b><div class="small muted">${esc(k.school_name || '')} ${esc(k.class_name || '')}</div></td><td>${esc(k.relation)}</td>
      <td class="n"><a class="btn ghost sm" href="#/kids/${k.id}">查看</a> <button class="btn ghost sm" data-unbind="${k.id}">解除</button></td></tr>`).join('')}</table>` : '<div class="muted">还没有</div>'}</div></div>`;
  $('#bf').onsubmit = guard(async e => { e.preventDefault(); const r = await api('/api/parent/bind', { method: 'POST', json: Object.fromEntries(new FormData(e.target)) }); toast(`已绑定 ${r.student.name}`); location.hash = `#/kids/${r.student.id}`; });
  main.onclick = guard(async ev => { const id = ev.target.dataset.unbind; if (!id || !confirm('解除绑定后将看不到这个孩子的成绩，确定吗？')) return; await api(`/api/parent/children/${id}`, { method: 'DELETE' }); toast('已解除'); renderBindKid(); });
}

register('home', ['student'], () => renderStudentHome());
register('wrong', ['student'], () => renderWrong());
register('bind', ['student'], () => renderBind());
register('paper', ['student'], p => renderPaper(+p[0], p[1] ? decodeURIComponent(p[1]) : '', '#/home', '我'), 'home');
register('kids', ['parent'], p => renderKids(p));
register('bindkid', ['parent'], () => renderBindKid());
register('kpaper', ['parent'], p => renderPaper(+p[1], p[2] ? decodeURIComponent(p[2]) : '', `#/kids/${p[0]}`, '孩子'), 'kids');
