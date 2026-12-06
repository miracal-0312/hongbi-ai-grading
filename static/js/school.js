/* 学校管理员：学校概览、班级管理、教师管理、模型用量 */
async function renderSchool() {
  const d = await api('/api/school/overview');
  main.innerHTML = `<div class="head"><h1>${esc(d.school.name)}</h1></div>
    <div class="kpis" style="margin-bottom:14px">${[['班级', d.classes.length], ['教师', d.teachers], ['学生', d.students], ['已注册学生', d.student_accounts], ['已绑定家长', d.parents], ['考试', d.exam_count], ['全校平均得分率', pct(d.avg_rate)]].map(([k, v]) => `<div class="kpi"><b>${v}</b><span>${k}</span></div>`).join('')}</div>
    <div class="card" style="margin-bottom:14px"><div class="row"><div style="flex:1;min-width:240px"><b>教师邀请码</b><div class="small muted">发给本校教师注册用。码泄露时点“重置”，旧码立即失效（已注册的教师不受影响）。</div></div>
      <span class="code">${esc(d.school.teacher_code)}</span>${copyBtn(d.school.teacher_code)}<button class="btn ghost sm" id="reset">重置</button></div></div>
    <div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(360px,1fr))">
      <div class="card"><h3 style="font-size:16px;margin-bottom:8px">各班成绩</h3>${d.classes.length ? `<table><tr><th>班级</th><th class="n">学生</th><th>平均得分率</th><th></th></tr>
        ${d.classes.map(c => `<tr><td>${esc(c.name)}</td><td class="n">${c.students}</td><td style="width:40%">${c.rate == null ? '<span class="muted small">暂无</span>' : `<div class="row" style="flex-wrap:nowrap"><div class="bar ${c.rate >= .8 ? 'ok' : ''}" style="flex:1"><i style="width:${c.rate * 100}%"></i></div><span class="small">${pct(c.rate)}</span></div>`}</td>
        <td class="n"><a class="btn ghost sm" href="#/class/${c.id}">查看</a></td></tr>`).join('')}</table>` : '<div class="muted">还没有班级，去“班级管理”创建</div>'}</div>
      <div class="card"><h3 style="font-size:16px;margin-bottom:8px">近期考试</h3>${d.recent_exams.length ? `<table><tr><th>考试</th><th>教师</th><th class="n">已批改</th><th class="n">得分率</th></tr>
        ${d.recent_exams.map(e => `<tr><td><a href="#/exam/${e.id}/stats">${esc(e.title)}</a></td><td>${esc(e.teacher || '')}</td><td class="n">${e.graded}</td><td class="n">${pct(e.rate)}</td></tr>`).join('')}</table>` : '<div class="muted">暂无</div>'}</div></div>`;
  $('#reset').onclick = guard(async () => { if (!confirm('重置教师邀请码？')) return; await api('/api/school/teacher-code/reset', { method: 'POST' }); toast('已重置'); renderSchool(); });
}

async function renderClasses() {
  const list = await api('/api/school/classes');
  main.innerHTML = `<div class="head"><h1>班级管理</h1><button class="btn red" id="new">＋ 新建班级</button></div>
    <div class="card" style="padding:6px 12px">${list.length ? `<table><tr><th>班级</th><th>年级</th><th>班级邀请码</th><th>任课教师</th><th class="n">学生</th><th class="n">已注册</th><th></th></tr>
    ${list.map(c => `<tr><td><b>${esc(c.name)}</b></td><td>${esc(c.grade)}</td><td><span class="code sm">${esc(c.invite_code)}</span> ${copyBtn(c.invite_code)} <button class="btn ghost sm" data-reset="${c.id}">重置</button></td>
      <td class="small">${c.teachers.map(t => `${esc(t.name)}${t.subject ? `（${esc(t.subject)}）` : ''}`).join('、') || '<span class="muted">未分配</span>'}</td>
      <td class="n">${c.students}</td><td class="n">${c.registered}</td>
      <td class="n"><a class="btn sm" href="#/class/${c.id}">学生与家长</a> <button class="btn ghost sm" data-edit="${c.id}">改名</button> <button class="btn ghost sm" data-del="${c.id}">删除</button></td></tr>`).join('')}</table>`
    : '<div class="empty"><b>还没有班级</b>创建班级后，把班级邀请码发给班主任和学生。</div>'}</div>
    <p class="small muted">班级邀请码用于学生注册和教师加入班级。家长不使用班级码，而是用每个学生自己的家长绑定码，避免看到其他学生的成绩。</p>`;
  $('#new').onclick = () => modal(`<h2>新建班级</h2><div class="grid2"><div><label class="f">班级名称</label><input type="text" name="name" required placeholder="如 高三（2）班"></div>
    <div><label class="f">年级</label><input type="text" name="grade" placeholder="如 高三"></div></div>`, async d => { await api('/api/school/classes', { method: 'POST', json: d }); toast('已创建'); renderClasses(); });
  main.onclick = guard(async ev => {
    const t = ev.target, c = list.find(x => x.id === +(t.dataset.reset || t.dataset.edit || t.dataset.del));
    if (!c) return;
    if (t.dataset.reset && confirm(`重置 ${c.name} 的班级邀请码？`)) { await api(`/api/school/classes/${c.id}`, { method: 'PATCH', json: { reset_code: true } }); toast('已重置'); renderClasses(); }
    if (t.dataset.edit) modal(`<h2>修改班级</h2><div class="grid2"><div><label class="f">名称</label><input type="text" name="name" value="${esc(c.name)}"></div><div><label class="f">年级</label><input type="text" name="grade" value="${esc(c.grade)}"></div></div>`,
      async d => { await api(`/api/school/classes/${c.id}`, { method: 'PATCH', json: d }); renderClasses(); });
    if (t.dataset.del && confirm(`删除 ${c.name}？学生档案和成绩会保留，但不再属于任何班级。`)) { await api(`/api/school/classes/${c.id}`, { method: 'DELETE' }); toast('已删除'); renderClasses(); }
  });
}

async function renderAdminClass(id) {
  await renderClass(id);   // 复用教师端班级页（学生名单、绑定码、导入）
  const rows = await api(`/api/school/classes/${id}/students`);
  const withParents = rows.filter(r => r.parent_list.length);
  if (!withParents.length) return;
  const box = document.createElement('div'); box.className = 'card'; box.style.marginTop = '14px';
  box.innerHTML = `<h3 style="font-size:16px;margin-bottom:8px">家长绑定情况</h3><table><tr><th>学生</th><th>家长</th><th>关系</th><th>手机</th><th></th></tr>
    ${withParents.flatMap(r => r.parent_list.map(p => `<tr><td>${esc(r.name)}</td><td>${esc(p.name)}</td><td>${esc(p.relation)}</td><td>${esc(p.phone || '')}</td>
      <td class="n"><button class="btn ghost sm" data-unlink="${r.id}:${p.id}">解除绑定</button></td></tr>`)).join('')}</table>`;
  main.appendChild(box);
  box.onclick = guard(async ev => {
    const v = ev.target.dataset.unlink; if (!v || !confirm('解除这名家长与学生的绑定？')) return;
    const [student_id, parent_id] = v.split(':').map(Number);
    await api('/api/school/parent-links/delete', { method: 'POST', json: { student_id, parent_id } }); toast('已解除'); renderAdminClass(id);
  });
}

async function renderTeachers() {
  const [list, classes] = await Promise.all([api('/api/school/teachers'), api('/api/school/classes')]);
  main.innerHTML = `<div class="head"><h1>教师管理</h1><span class="small muted">教师用“学校概览”页的教师邀请码自助注册</span></div>
    <div class="card" style="padding:6px 12px">${list.length ? `<table><tr><th>姓名</th><th>登录名</th><th>身份</th><th>任教班级</th><th class="n">考试</th><th>状态</th><th></th></tr>
    ${list.map(t => `<tr><td><b>${esc(t.name)}</b><div class="small muted">${esc(t.phone || '')}</div></td><td>${esc(t.login)}</td><td>${t.role === 'admin' ? '<span class="pill ink">管理员</span>' : '教师'}</td>
      <td class="small">${t.classes.map(c => `${esc(c.name)}${c.subject ? `·${esc(c.subject)}` : ''}`).join('、') || '<span class="muted">未分配</span>'}</td>
      <td class="n">${t.exams}</td><td>${t.status === 'active' ? '<span class="pill ok">正常</span>' : '<span class="pill red">已停用</span>'}</td>
      <td class="n">${t.role === 'teacher' ? `<button class="btn sm" data-assign="${t.id}">分配班级</button> <button class="btn ghost sm" data-pw="${t.id}">重置密码</button> <button class="btn ghost sm" data-status="${t.id}">${t.status === 'active' ? '停用' : '启用'}</button>` : ''}</td></tr>`).join('')}</table>` : '<div class="empty">还没有教师</div>'}</div>`;
  main.onclick = guard(async ev => {
    const t = ev.target, tid = +(t.dataset.assign || t.dataset.pw || t.dataset.status); const u = list.find(x => x.id === tid); if (!u) return;
    if (t.dataset.status) { await api(`/api/school/teachers/${tid}`, { method: 'PATCH', json: { status: u.status === 'active' ? 'disabled' : 'active' } }); renderTeachers(); }
    if (t.dataset.pw) modal(`<h2>重置 ${esc(u.name)} 的密码</h2><div><label class="f">新密码（至少 6 位）</label><input type="text" name="password" required minlength="6"></div>`,
      async d => { await api(`/api/school/users/${tid}/password`, { method: 'POST', json: d }); toast('密码已重置，请告知教师'); });
    if (t.dataset.assign) {
      const cur = Object.fromEntries(u.classes.map(c => [c.id, c.subject]));
      modal(`<h2>${esc(u.name)} 的任教班级</h2><div style="display:flex;flex-direction:column;gap:8px">${classes.map(c => `<div class="row" style="flex-wrap:nowrap">
        <label style="flex:1"><input type="checkbox" name="c${c.id}" ${c.id in cur ? 'checked' : ''}> ${esc(c.name)}</label>
        <input type="text" name="s${c.id}" placeholder="学科" value="${esc(cur[c.id] || '')}" style="width:120px"></div>`).join('') || '<span class="muted">还没有班级</span>'}</div>`,
        async d => { await api(`/api/school/teachers/${tid}`, { method: 'PATCH', json: { classes: classes.filter(c => d['c' + c.id]).map(c => ({ class_id: c.id, subject: d['s' + c.id] || '' })) } }); toast('已保存'); renderTeachers(); });
    }
  });
}

async function renderUsage() {
  const u = await api('/api/models/usage');
  main.innerHTML = `<div class="head"><h1>模型用量</h1><span class="small muted">本校最近 30 天的 AI 调用情况。模型由平台管理员统一配置。</span></div>${usageHTML(u)}`;
}

function usageHTML(u) {
  return `<div class="card" style="margin-bottom:14px">${u.rows.length ? `<table><tr><th>模型</th><th>任务</th><th class="n">调用</th><th class="n">成功率</th><th class="n">平均耗时</th><th class="n">输入 token</th><th class="n">输出 token</th><th class="n">估算费用</th></tr>
    ${u.rows.map(r => `<tr><td>${esc(r.model_name)}</td><td>${esc(r.task)}</td><td class="n">${r.calls}</td><td class="n">${pct(r.ok_calls / r.calls)}</td><td class="n">${(r.avg_ms / 1000).toFixed(1)}s</td><td class="n">${r.tin || 0}</td><td class="n">${r.tout || 0}</td><td class="n">${r.cost ? r.cost.toFixed(2) : '—'}</td></tr>`).join('')}</table>` : '<div class="muted small">还没有调用记录（离线模式不调用模型）</div>'}
    ${(u.by_school || []).length ? `<h3 style="font-size:15px;margin:14px 0 6px">按学校</h3><table>${u.by_school.map(r => `<tr><td>${esc(r.school)}</td><td class="n">${r.calls} 次</td><td class="n">${r.cost ? r.cost.toFixed(2) : '—'}</td></tr>`).join('')}</table>` : ''}
    ${u.errors.length ? `<h3 style="font-size:15px;margin:14px 0 6px">最近的错误</h3><table class="small">${u.errors.map(e => `<tr><td class="muted" style="white-space:nowrap">${new Date(e.ts * 1000).toLocaleString()}</td><td>${esc(e.model_name)}</td><td>${esc(e.task)}</td><td>${esc(e.error)}</td></tr>`).join('')}</table>` : ''}</div>`;
}

register('school', ['admin'], () => renderSchool());
register('classes', ['admin'], () => renderClasses());
register('teachers', ['admin'], () => renderTeachers());
register('usage', ['admin'], () => renderUsage());
// 管理员打开班级时，在教师端班级页基础上加“家长绑定情况”
const _classRoute = ROUTES['class'];
register('class', ['teacher', 'admin'], p => ME.role === 'admin' ? renderAdminClass(+p[0]) : _classRoute.render(p), 'myclasses');
