/* 平台管理员（最高权限）：平台概览、学校管理（含代管）、用户管理、模型与厂商、系统设置、操作日志 */
const bytes = n => n == null ? '—' : n < 1024 ** 2 ? (n / 1024).toFixed(0) + ' KB' : n < 1024 ** 3 ? (n / 1024 ** 2).toFixed(1) + ' MB' : (n / 1024 ** 3).toFixed(1) + ' GB';
const fmtTime = ts => ts ? new Date(ts * 1000).toLocaleString() : '—';
const dur = s => s < 3600 ? Math.round(s / 60) + ' 分钟' : s < 86400 ? (s / 3600).toFixed(1) + ' 小时' : (s / 86400).toFixed(1) + ' 天';

function enterSchool(s) {
  return guard(async () => {
    await api(`/api/platform/schools/${s.id}/enter`, { method: 'POST' });
    setAct({ id: s.id, name: s.name }); toast(`已进入 ${s.name} 的管理视图`); location.hash = '#/school';
  });
}

/* ---------------------------------------------------------------- 平台概览 */
async function renderPlatform() {
  const [d, st] = await Promise.all([api('/api/platform/overview'), api('/api/platform/status')]);
  const max = Math.max(1, ...d.trend.map(t => t.graded));
  main.innerHTML = `<div class="head"><h1>平台概览</h1><button class="btn alt" id="demo">${CFG.demo ? '演示学校已存在' : '生成演示学校'}</button></div>
    <div class="kpis" style="margin-bottom:14px">${[['学校', d.schools], ['学校管理员', d.users.admin || 0], ['教师', d.users.teacher || 0], ['学生档案', d.students], ['学生账号', d.users.student || 0], ['家长', d.users.parent || 0], ['考试', d.exams], ['已批改答卷', d.graded], ['7 天活跃账号', d.active_7d], ['30 天模型调用', d.calls_30d], ['30 天估算费用', d.cost_30d || '—']].map(([k, v]) => `<div class="kpi"><b>${v}</b><span>${k}</span></div>`).join('')}</div>
    <div id="demoinfo"></div>
    <div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(360px,1fr));margin-bottom:14px">
      <div class="card"><h3 style="font-size:16px;margin-bottom:10px">最近 14 天批改量</h3>
        <div class="spark">${d.trend.map(t => `<i style="height:${t.graded / max * 100}%" title="${new Date(t.day * 1000).toLocaleDateString()}：${t.graded} 份"></i>`).join('')}</div>
        <div class="row small muted" style="justify-content:space-between;margin-top:4px"><span>${new Date(d.trend[0].day * 1000).toLocaleDateString()}</span><span>今天</span></div></div>
      <div class="card"><h3 style="font-size:16px;margin-bottom:8px">系统状态</h3><table class="small">
        <tr><td class="muted">模型</td><td>${d.ai ? `<span class="pill ok">已接入</span> ${esc(st.model_source)}（${st.models} 个）` : '<span class="pill warn">离线模式</span> <a href="#/models">去配置</a>'}</td></tr>
        <tr><td class="muted">批改队列</td><td>${st.queue} 份等待 · ${st.workers} 个批改线程${st.submissions_failed ? ` · <span style="color:var(--red)">${st.submissions_failed} 份失败</span>` : ''}</td></tr>
        <tr><td class="muted">存储</td><td>数据库 ${bytes(st.db_bytes)} · 图片 ${bytes(st.files_bytes)} · 磁盘剩余 ${bytes(st.disk_free)} / ${bytes(st.disk_total)}</td></tr>
        <tr><td class="muted">在线会话</td><td>${st.sessions_active}</td></tr>
        <tr><td class="muted">运行</td><td>已运行 ${dur(st.uptime_s)} · Python ${esc(st.python)} · ${esc(st.os)}</td></tr>
        <tr><td class="muted">数据目录</td><td><code>${esc(st.data_dir)}</code></td></tr>
        <tr><td class="muted">密钥加密</td><td>${st.secret_from_env ? '使用环境变量 SECRET_KEY' : '使用数据目录里的 secret.key（备份时请一起备份）'}</td></tr></table></div></div>
    <div class="card" style="margin-bottom:14px"><h3 style="font-size:16px;margin-bottom:8px">各校近 30 天</h3>${d.school_rows.length ? `<table><tr><th>学校</th><th class="n">教师</th><th class="n">学生</th><th class="n">新建考试</th><th class="n">批改答卷</th><th class="n">模型调用</th><th>状态</th><th></th></tr>
      ${d.school_rows.map(s => `<tr><td><b>${esc(s.name)}</b></td><td class="n">${s.teachers}</td><td class="n">${s.students}</td><td class="n">${s.exams_30d}</td><td class="n">${s.graded_30d}</td><td class="n">${s.calls_30d}</td>
        <td>${s.status === 'active' ? '<span class="pill ok">正常</span>' : '<span class="pill red">已停用</span>'}</td><td class="n"><button class="btn sm" data-enter="${s.id}">进入管理</button></td></tr>`).join('')}</table>` : '<div class="muted">还没有学校</div>'}</div>
    <div class="card small"><b>开通一所学校的流程</b>：在“学校管理”里新建学校并设置学校管理员账号 → 学校管理员登录后创建班级，并把教师邀请码发给老师 → 老师注册后用班级邀请码加入班级 → 学生用班级邀请码注册 → 家长用孩子的绑定码绑定。平台管理员可以随时“进入管理”任何一所学校，查看和处理它的全部数据。</div>`;
  main.onclick = ev => { const id = +ev.target.dataset.enter; if (id) enterSchool(d.school_rows.find(s => s.id === id))(); };
  $('#demo').disabled = !!CFG.demo;
  $('#demo').onclick = guard(async () => {
    $('#demo').disabled = true; $('#demo').textContent = '生成中…';
    const r = await api('/api/platform/demo', { method: 'POST' });
    CFG.demo = true;
    $('#demoinfo').innerHTML = `<div class="card" style="margin-bottom:14px;background:var(--oksoft)"><b>演示学校已生成</b>，答卷正在后台批改（约 10 秒），批改完会自动发布。可以退出后用下面的账号登录体验各身份（密码都是 <b>${esc(r.password)}</b>）：
      <table style="margin-top:8px">${r.accounts.map(a => `<tr><td>${esc(a.who)}</td><td><code>${esc(a.login)}</code></td></tr>`).join('')}</table></div>`;
    $('#demo').textContent = '演示学校已存在';
  });
}

/* ---------------------------------------------------------------- 学校管理 */
async function renderSchools() {
  const list = await api('/api/platform/schools');
  main.innerHTML = `<div class="head"><h1>学校管理</h1><button class="btn red" id="new">＋ 开通学校</button></div>
    <div class="card" style="padding:6px 12px">${list.length ? `<table><tr><th>学校</th><th>教师邀请码</th><th>学校管理员</th><th class="n">班级</th><th class="n">教师</th><th class="n">学生</th><th class="n">考试</th><th>状态</th><th></th></tr>
    ${list.map(s => `<tr><td><b>${esc(s.name)}</b><div class="small muted">开通于 ${fmtDate(s.created_at)} · ${esc(s.edu_system_name || '')}：${esc((s.divisions || []).join('、') || '未开通学部')}</div></td>
      <td><span class="code sm">${esc(s.teacher_code)}</span> <button class="btn ghost sm" data-code="${s.id}">重置</button></td>
      <td class="small">${s.admins.map(a => `${esc(a.name)}（${esc(a.login)}）`).join('<br>') || '<span class="muted">无</span>'}</td>
      <td class="n">${s.classes}</td><td class="n">${s.teachers}</td><td class="n">${s.students}</td><td class="n">${s.exams}</td>
      <td>${s.status === 'active' ? '<span class="pill ok">正常</span>' : '<span class="pill red">已停用</span>'}</td>
      <td class="n" style="white-space:nowrap"><button class="btn sm" data-enter="${s.id}">进入管理</button> <button class="btn ghost sm" data-rename="${s.id}">改名</button> <button class="btn ghost sm" data-divs="${s.id}">学部</button> <button class="btn ghost sm" data-admin="${s.id}">加管理员</button> <button class="btn ghost sm" data-status="${s.id}">${s.status === 'active' ? '停用' : '启用'}</button></td></tr>`).join('')}</table>`
    : '<div class="empty"><b>还没有学校</b>点“开通学校”，同时创建学校管理员账号。</div>'}</div>
    <p class="small muted">“进入管理”后，左侧会出现该校的学校概览、班级、教师、考试等页面，权限与学校管理员相同，所有操作都会记入操作日志。停用学校后，该校所有账号立即无法登录，数据保留。</p>`;
  const adminFields = `<div class="grid2"><div><label class="f">管理员姓名</label><input type="text" name="admin_name" required></div>
    <div><label class="f">管理员登录名</label><input type="text" name="admin_login" required></div>
    <div><label class="f">初始密码（至少 6 位）</label><input type="text" name="admin_password" required minlength="6"></div></div>`;
  const STG = [['primary', '小学'], ['junior', '初中'], ['senior', '高中']];
  const divFields = (cur = ['primary', 'junior', 'senior'], es = '63') => `<div><label class="f">开设学部（学校只开一个学部时，界面会隐藏学部相关的筛选和岗位）</label>
      <div class="row" style="gap:14px">${STG.map(([k, n]) => `<label><input type="checkbox" name="stage_${k}" ${cur.includes(k) ? 'checked' : ''}> ${n}</label>`).join('')}</div></div>
    <div><label class="f">学制</label><select name="edu_system"><option value="63" ${es === '63' ? 'selected' : ''}>六三制（小学 6 年、初中 3 年）</option><option value="54" ${es === '54' ? 'selected' : ''}>五四制（小学 5 年、初中 4 年）</option></select></div>`;
  const stagesOf = f => STG.map(([k]) => k).filter(k => f.elements['stage_' + k].checked);
  $('#new').onclick = () => modal(`<h2>开通学校</h2><div><label class="f">学校名称</label><input type="text" name="name" required></div>${divFields()}${adminFields}`,
    async (d, f) => {
      const stages = stagesOf(f); if (!stages.length) { toast('至少开设一个学部', true); return false; }
      await api('/api/platform/schools', { method: 'POST', json: { name: d.name, admin_name: d.admin_name, admin_login: d.admin_login, admin_password: d.admin_password, edu_system: d.edu_system, stages } });
      toast('学校已开通'); renderSchools();
    });
  main.onclick = guard(async ev => {
    const t = ev.target, s = list.find(x => x.id === +(t.dataset.code || t.dataset.admin || t.dataset.status || t.dataset.enter || t.dataset.rename || t.dataset.divs)); if (!s) return;
    if (t.dataset.divs) {
      const o = await api(`/api/platform/schools/${s.id}/divisions`);
      return modal(`<h2>${esc(s.name)} · 学部与学制</h2>${divFields(o.divisions.map(x => x.stage), o.edu_system)}
        <p class="small muted" style="margin:0">关闭学部前需要先处理该学部的在读班级；改学制时，如果会让在读班级换到另一个学部（如六三制改五四制后六年级属于初中），系统会拒绝。</p>`,
        async (d, f) => {
          const stages = stagesOf(f); if (!stages.length) { toast('至少开设一个学部', true); return false; }
          await api(`/api/platform/schools/${s.id}/divisions`, { method: 'PUT', json: { stages, edu_system: d.edu_system } });
          toast('已保存'); ORG = null; renderSchools();
        });
    }
    if (t.dataset.enter) return enterSchool(s)();
    if (t.dataset.code && confirm('重置该校教师邀请码？')) { await api(`/api/platform/schools/${s.id}`, { method: 'PATCH', json: { reset_teacher_code: true } }); renderSchools(); }
    if (t.dataset.status && confirm(s.status === 'active' ? `停用 ${s.name}？该校所有账号将立即无法登录。` : `启用 ${s.name}？`)) { await api(`/api/platform/schools/${s.id}`, { method: 'PATCH', json: { status: s.status === 'active' ? 'disabled' : 'active' } }); renderSchools(); }
    if (t.dataset.rename) modal(`<h2>修改学校名称</h2><div><label class="f">学校名称</label><input type="text" name="name" value="${esc(s.name)}" required></div>`, async d => { await api(`/api/platform/schools/${s.id}`, { method: 'PATCH', json: d }); renderSchools(); });
    if (t.dataset.admin) modal(`<h2>为 ${esc(s.name)} 添加管理员</h2>${adminFields.replace(/admin_/g, '')}`, async d => { await api(`/api/platform/schools/${s.id}/admins`, { method: 'POST', json: d }); toast('已添加'); renderSchools(); });
  });
}

/* ---------------------------------------------------------------- 用户管理 */
let UQ = { q: '', role: '', school_id: '', status: '', page: 1 };
async function renderUsers() {
  const [schools, d] = await Promise.all([api('/api/platform/schools'), api('/api/platform/users?' + new URLSearchParams(UQ))]);
  const pages = Math.max(1, Math.ceil(d.total / d.size));
  main.innerHTML = `<div class="head"><h1>用户管理</h1><span class="small muted">全平台所有账号</span><button class="btn red" id="newsuper">＋ 新增平台管理员</button></div>
    <form class="card row" id="uf" style="margin-bottom:14px;gap:10px">
      <input type="text" name="q" placeholder="登录名 / 姓名 / 手机号" value="${esc(UQ.q)}" style="flex:1;min-width:180px">
      <select name="role"><option value="">全部身份</option>${Object.entries(ROLE_NAME).map(([k, v]) => `<option value="${k}" ${UQ.role === k ? 'selected' : ''}>${v}</option>`).join('')}</select>
      <select name="school_id"><option value="">全部学校</option>${schools.map(s => `<option value="${s.id}" ${+UQ.school_id === s.id ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}</select>
      <select name="status"><option value="">全部状态</option><option value="active" ${UQ.status === 'active' ? 'selected' : ''}>正常</option><option value="disabled" ${UQ.status === 'disabled' ? 'selected' : ''}>已停用</option></select>
      <button class="btn">筛选</button></form>
    <div class="card" style="padding:6px 12px">${d.rows.length ? `<table><tr><th>姓名</th><th>登录名</th><th>身份</th><th>学校 / 班级</th><th>最近登录</th><th>状态</th><th></th></tr>
      ${d.rows.map(u => `<tr><td><b>${esc(u.name)}</b>${u.phone ? `<div class="small muted">${esc(u.phone)}</div>` : ''}</td><td>${esc(u.login)}</td>
        <td><span class="pill ${u.role === 'super' ? 'red' : u.role === 'admin' ? 'ink' : ''}">${ROLE_NAME[u.role]}</span></td>
        <td class="small">${esc(u.school_name || (u.role === 'parent' ? `绑定 ${u.children} 个孩子` : '—'))}${u.class_name ? ' · ' + esc(u.class_name) : ''}</td>
        <td class="small muted">${fmtTime(u.last_login)}</td>
        <td>${u.status === 'active' ? '<span class="pill ok">正常</span>' : '<span class="pill red">已停用</span>'}</td>
        <td class="n" style="white-space:nowrap"><button class="btn ghost sm" data-edit="${u.id}">编辑</button> <button class="btn ghost sm" data-pw="${u.id}">重置密码</button> <button class="btn ghost sm" data-out="${u.id}">强制下线</button>${u.mfa ? ` <button class="btn ghost sm" data-mfa="${u.id}" title="手机丢失时使用，对方下次登录要重新绑定">重置二次验证</button>` : ''}
          ${u.id === ME.id ? '' : `<button class="btn ghost sm" data-st="${u.id}">${u.status === 'active' ? '停用' : '启用'}</button>`}</td></tr>`).join('')}</table>` : '<div class="empty">没有符合条件的账号</div>'}</div>
    <div class="row" style="justify-content:space-between;margin-top:10px"><span class="small muted">共 ${d.total} 个账号</span>
      <span class="row"><button class="btn ghost sm" id="prev" ${UQ.page <= 1 ? 'disabled' : ''}>上一页</button><span class="small">${UQ.page} / ${pages}</span><button class="btn ghost sm" id="next" ${UQ.page >= pages ? 'disabled' : ''}>下一页</button></span></div>`;
  $('#uf').onsubmit = e => { e.preventDefault(); UQ = { ...Object.fromEntries(new FormData(e.target)), page: 1 }; renderUsers(); };
  $('#prev').onclick = () => { UQ.page--; renderUsers(); };
  $('#next').onclick = () => { UQ.page++; renderUsers(); };
  $('#newsuper').onclick = () => modal(`<h2>新增平台管理员</h2><p class="small muted" style="margin:0">平台管理员拥有整个系统的最高权限，请只给可信的人。</p>
    <div class="grid2"><div><label class="f">姓名</label><input type="text" name="name" required></div><div><label class="f">登录名</label><input type="text" name="login" required></div>
    <div><label class="f">初始密码（至少 6 位）</label><input type="text" name="password" required minlength="6"></div><div><label class="f">手机号（选填）</label><input type="text" name="phone"></div></div>`,
    async v => { await api('/api/platform/supers', { method: 'POST', json: v }); toast('已创建'); renderUsers(); });
  main.onclick = guard(async ev => {
    const t = ev.target, u = d.rows.find(x => x.id === +(t.dataset.edit || t.dataset.pw || t.dataset.out || t.dataset.st || t.dataset.mfa)); if (!u) return;
    if (t.dataset.mfa && confirm(`重置 ${u.name}（${u.login}）的二次验证？对方会被强制下线，下次登录后需要重新绑定验证器。此操作会记入操作日志。`)) { await api(`/api/platform/users/${u.id}/2fa/reset`, { method: 'POST' }); toast('已重置'); renderUsers(); }
    if (t.dataset.st && confirm(`${u.status === 'active' ? '停用' : '启用'} ${u.name}（${u.login}）？${u.status === 'active' ? '停用后立即下线且无法登录。' : ''}`)) { await api(`/api/platform/users/${u.id}`, { method: 'PATCH', json: { status: u.status === 'active' ? 'disabled' : 'active' } }); renderUsers(); }
    if (t.dataset.out && confirm(`让 ${u.name} 在所有设备上退出登录？`)) { await api(`/api/platform/users/${u.id}`, { method: 'PATCH', json: { logout: true } }); toast('已强制下线'); }
    if (t.dataset.pw) modal(`<h2>重置 ${esc(u.name)} 的密码</h2><div><label class="f">新密码（至少 6 位）</label><input type="text" name="password" required minlength="6"></div><p class="small muted" style="margin:0">重置后对方在所有设备上需要重新登录。</p>`,
      async v => { await api(`/api/platform/users/${u.id}/password`, { method: 'POST', json: v }); toast('密码已重置，请告知本人'); });
    if (t.dataset.edit) modal(`<h2>编辑账号</h2><div class="small muted">${ROLE_NAME[u.role]} · ${esc(u.login)}</div><div class="grid2"><div><label class="f">姓名</label><input type="text" name="name" value="${esc(u.name)}" required></div>
      <div><label class="f">手机号</label><input type="text" name="phone" value="${esc(u.phone || '')}"></div></div>`, async v => { await api(`/api/platform/users/${u.id}`, { method: 'PATCH', json: v }); toast('已保存'); renderUsers(); });
  });
}

/* ---------------------------------------------------------------- 模型与厂商 */
let PROVIDERS_CACHE = null;
async function renderModels() {
  const [c, u, provs] = await Promise.all([api('/api/models/config'), api('/api/models/usage'), PROVIDERS_CACHE || api('/api/platform/providers')]);
  PROVIDERS_CACHE = provs;
  const P = Object.fromEntries(provs.map(p => [p.id, p]));
  const live = Object.fromEntries((c.describe.models || []).map(m => [m.name, m]));
  const routes = JSON.parse(JSON.stringify(c.routes));
  const fileNote = !c.stored ? `<div class="card small" style="margin-bottom:14px;background:#fff7e6">当前使用的是 <b>${esc(c.source)}</b>${c.file_exists ? `（文件：<code>${esc(c.file)}</code>）` : ''}。在这里添加第一个模型后，系统改为使用网页配置，models.json 和环境变量将不再生效。
      ${(c.describe.models || []).length ? '<button class="btn sm" id="import" style="margin-left:6px">把现有配置导入网页</button>' : ''}</div>` : '';
  main.innerHTML = `<div class="head"><h1>模型与厂商</h1><button class="btn red" id="add">＋ 添加模型</button><button class="btn alt" id="reload">重新加载</button></div>
    ${fileNote}
    <div class="card" style="margin-bottom:14px"><div class="row"><h3 style="font-size:16px;margin-right:auto">任务路由</h3><button class="btn sm" id="saveroutes" disabled>保存路由</button></div>
      <p class="small muted" style="margin:4px 0 10px">每个任务从上到下依次使用模型：第一个失败（超时、限流、出错）时自动切换到下一个；连续出错的模型会暂停一段时间。都没有时为离线模式。</p>
      <div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(280px,1fr))">${c.tasks.map(t => `<div><b>${esc(t.task === 'solve' ? '解题（生成标准答案和解析）' : t.task === 'grade' ? '批改（判分和批注）' : t.task)}</b>
        <div class="small muted" style="margin-bottom:6px">${esc(t.desc)}</div><div class="routecol" data-task="${t.task}"></div>
        <select data-addto="${t.task}" style="margin-top:6px"><option value="">＋ 加入模型…</option></select></div>`).join('')}</div></div>
    <div class="examcards" style="margin-bottom:14px">${c.models.length ? c.models.map(m => { const lv = live[m.name]; const p = P[m.provider] || {}; return `<div class="card" style="display:flex;flex-direction:column;gap:8px;${m.enabled ? '' : 'opacity:.6'}">
      <div class="row"><h3 style="font-size:18px;margin-right:auto">${esc(m.name)}</h3><span class="pill">${esc(p.label || m.provider)}</span>${m.vision ? '<span class="pill ok">看图</span>' : '<span class="pill warn">仅文本</span>'}${m.enabled ? '' : '<span class="pill">已停用</span>'}${lv?.paused ? `<span class="pill red" title="${esc(lv.paused)}">暂停中</span>` : ''}</div>
      ${m.note ? `<div class="small muted">${esc(m.note)}</div>` : ''}
      <table class="small"><tr><td class="muted" style="width:70px">模型</td><td>${esc(m.model || '—')}</td></tr><tr><td class="muted">地址</td><td style="word-break:break-all">${esc(m.base_url || p.default_base_url || '默认')}</td></tr>
        <tr><td class="muted">API Key</td><td>${m.has_key ? esc(m.api_key) + (m.key_is_env ? '（环境变量）' : '（已加密保存）') : (p.needs_key === false ? '不需要' : '<span style="color:var(--red)">未填写</span>')}</td></tr>
        <tr><td class="muted">用于</td><td>${c.tasks.filter(t => routes[t.task].includes(m.name)).map(t => `<span class="pill">${t.task === 'solve' ? '解题' : t.task === 'grade' ? '批改' : t.task}</span>`).join(' ') || '<span class="muted">未被任务使用</span>'}</td></tr></table>
      ${lv?.problems?.length ? `<div class="small" style="color:var(--red)">${lv.problems.map(esc).join('；')}</div>` : ''}
      <div class="row"><button class="btn sm" data-test="${esc(m.name)}">测试连接</button><button class="btn ghost sm" data-edit="${esc(m.name)}">编辑</button><button class="btn ghost sm" data-del="${esc(m.name)}">删除</button><span class="small muted" data-res="${esc(m.name)}"></span></div></div>`; }).join('')
      : `<div class="card empty" style="grid-column:1/-1"><b>还没有在网页上配置模型</b>点“添加模型”，选择厂商、填写模型名和 API Key 即可。至少需要一个能看图的模型来批改。</div>`}</div>
    <h3 style="font-size:17px;margin:4px 0 10px">最近 30 天用量</h3>${usageHTML(u)}`;

  // 路由编辑
  const drawRoutes = (dirty) => {
    $$('.routecol').forEach(col => {
      const t = col.dataset.task;
      col.innerHTML = routes[t].length ? routes[t].map((n, i) => `<div class="chip"><span class="muted small">${i + 1}</span><b>${esc(n)}</b>
        <button type="button" class="btn ghost sm" data-up="${t}:${i}" ${i ? '' : 'disabled'}>↑</button><button type="button" class="btn ghost sm" data-down="${t}:${i}" ${i < routes[t].length - 1 ? '' : 'disabled'}>↓</button><button type="button" class="btn ghost sm" data-rm="${t}:${i}">移除</button></div>`).join('') : '<span class="small muted">未配置（离线模式）</span>';
      const sel = $(`[data-addto="${t}"]`);
      sel.innerHTML = '<option value="">＋ 加入模型…</option>' + c.models.filter(m => !routes[t].includes(m.name)).map(m => `<option>${esc(m.name)}</option>`).join('');
    });
    if (dirty) $('#saveroutes').disabled = false;
  };
  drawRoutes(false);
  $$('[data-addto]').forEach(sel => sel.onchange = () => { if (sel.value) { routes[sel.dataset.addto].push(sel.value); drawRoutes(true); } });
  $('#saveroutes').onclick = guard(async () => { await api('/api/models/config/routes', { method: 'PUT', json: routes }); toast('路由已保存'); CFG = await fetch('/api/config').then(x => x.json()); renderModels(); });
  $('#add').onclick = () => modelForm(null, provs, c.models.map(m => m.name));
  const imp = $('#import'); if (imp) imp.onclick = guard(async () => { if (!confirm('把 models.json / 环境变量里的模型导入网页配置？导入后以网页配置为准。')) return; const r = await api('/api/models/config/import', { method: 'POST' }); toast(`已导入 ${r.models} 个模型`); renderModels(); });
  $('#reload').onclick = guard(async () => { const r = await api('/api/models/reload', { method: 'POST' }); toast(`已加载 ${r.models} 个模型`); CFG = await fetch('/api/config').then(x => x.json()); renderModels(); });
  main.onclick = guard(async ev => {
    const t = ev.target;
    const mv = t.dataset.up || t.dataset.down || t.dataset.rm;
    if (mv) {
      const [task, i] = mv.split(':'); const a = routes[task], k = +i;
      if (t.dataset.up) [a[k - 1], a[k]] = [a[k], a[k - 1]];
      else if (t.dataset.down) [a[k + 1], a[k]] = [a[k], a[k + 1]];
      else a.splice(k, 1);
      return drawRoutes(true);
    }
    if (t.dataset.edit) return modelForm(c.models.find(m => m.name === t.dataset.edit), provs, []);
    if (t.dataset.del && confirm(`删除模型 ${t.dataset.del}？使用它的任务会自动移除它。`)) { await api(`/api/models/config/models/${encodeURIComponent(t.dataset.del)}`, { method: 'DELETE' }); toast('已删除'); CFG = await fetch('/api/config').then(x => x.json()); return renderModels(); }
    const n = t.dataset.test; if (!n) return;
    const out = $(`[data-res="${CSS.escape(n)}"]`); t.disabled = true; out.textContent = '测试中…';
    try { out.innerHTML = testResult(await api('/api/models/test', { method: 'POST', json: { name: n } })); } finally { t.disabled = false; }
  });
}

function testResult(r) {
  return r.ok ? `<span style="color:var(--ok)">✓ 连接正常，${(r.latency_ms / 1000).toFixed(1)}s</span>${r.answer ? `，回答 ${esc(r.answer)}${r.answer === r.expected ? '（正确）' : `（应为 ${esc(r.expected)}）`}` : ''}` : `<span style="color:var(--red)">✗ ${esc(r.error)}</span>`;
}

function modelForm(m, provs, taken) {
  const isNew = !m;
  m = m || { provider: 'qwen', vision: true, enabled: true, json_mode: false };
  const groups = [...new Set(provs.map(p => p.group))];
  const f = modal(`<h2>${isNew ? '添加模型' : '编辑模型 ' + esc(m.name)}</h2>
    <div class="mrow">
      <div class="full"><label class="f">模型厂商</label><select name="provider">${groups.map(g => `<optgroup label="${esc(g)}">${provs.filter(p => p.group === g).map(p => `<option value="${p.id}" ${p.id === m.provider ? 'selected' : ''}>${esc(p.label)}</option>`).join('')}</optgroup>`).join('')}</select>
        <div class="small muted" id="phelp" style="margin-top:4px"></div></div>
      <div><label class="f">名称（系统内使用，如 qwen-vl）</label><input type="text" name="name" value="${esc(m.name || '')}" ${isNew ? 'required pattern="[A-Za-z0-9_.\\-]{1,40}"' : 'disabled'}></div>
      <div><label class="f">模型名</label><input type="text" name="model" value="${esc(m.model || '')}" list="msug"><datalist id="msug"></datalist></div>
      <div class="full"><label class="f">API Key</label><input type="password" name="api_key" autocomplete="off" placeholder="${m.has_key ? '已保存：' + esc(m.api_key) + '，留空表示不修改' : '粘贴 API Key，或写 ${环境变量名}'}">
        <div class="small muted" id="keyhelp" style="margin-top:4px">保存时加密存储，页面上只显示前后 4 位。也可以填 <code>\${DASHSCOPE_API_KEY}</code> 这样的环境变量引用。</div>
        ${m.has_key ? '<label class="small"><input type="checkbox" name="clear_key"> 清除已保存的 Key</label>' : ''}</div>
      <div class="full"><label class="f">接口地址（留空使用默认）</label><input type="text" name="base_url" value="${esc(m.base_url || '')}" id="baseurl"></div>
      <div><label class="f">模型所在地区</label><select name="region"><option value="">按厂商带出</option><option value="domestic" ${m.region === 'domestic' ? 'selected' : ''}>国内</option><option value="overseas" ${m.region === 'overseas' ? 'selected' : ''}>境外</option><option value="local" ${m.region === 'local' ? 'selected' : ''}>本地部署</option></select>
        <div class="small muted" style="margin-top:4px">学校设置“不使用境外模型”后，不会调用标为境外的模型。用 OpenAI 兼容接口接国内服务时请改为“国内”。</div></div>
      <div><label class="small"><input type="checkbox" name="vision" ${m.vision ? 'checked' : ''}> 能看图（批改必须）</label></div>
      <div><label class="small"><input type="checkbox" name="enabled" ${m.enabled !== false ? 'checked' : ''}> 启用</label></div>
      <div class="full"><label class="f">备注（选填）</label><input type="text" name="note" value="${esc(m.note || '')}" placeholder="如：主力批改模型 / 备用"></div>
    </div>
    <details><summary class="small" style="cursor:pointer">高级设置</summary><div class="mrow" style="margin-top:8px">
      <div><label class="f">超时（秒）</label><input type="number" name="timeout" value="${m.timeout ?? ''}" placeholder="120"></div>
      <div><label class="f">最大输出 token</label><input type="number" name="max_tokens" value="${m.max_tokens ?? ''}" placeholder="4096"></div>
      <div><label class="f">temperature</label><input type="number" step="0.1" name="temperature" value="${m.temperature ?? ''}" placeholder="0"></div>
      <div><label class="small" style="display:block;margin-top:24px"><input type="checkbox" name="json_mode" ${m.json_mode ? 'checked' : ''}> 强制 JSON 输出（接口支持时）</label></div>
      <div><label class="f">输入价格（元 / 百万 token）</label><input type="number" step="0.01" name="price_in" value="${m.price_in ?? ''}"></div>
      <div><label class="f">输出价格（元 / 百万 token）</label><input type="number" step="0.01" name="price_out" value="${m.price_out ?? ''}"></div>
      <div data-extra="api_version"><label class="f">API 版本（Azure）</label><input type="text" name="api_version" value="${esc(m.api_version || '')}" placeholder="2024-10-21"></div>
      <div data-extra="response_path"><label class="f">响应文本字段路径（自定义网关）</label><input type="text" name="response_path" value="${esc(m.response_path || '')}" placeholder="data.text"></div>
    </div></details>
    <div class="row"><button type="button" class="btn alt sm" id="drafttest">先测试一下</button><span class="small" id="draftres"></span></div>`,
    async (d, form) => {
      const payload = collect(form);
      if (isNew && taken.includes(payload.name)) throw new Error('已有同名模型');
      await api(`/api/models/config/models/${encodeURIComponent(isNew ? payload.name : m.name)}`, { method: 'PUT', json: payload });
      toast('已保存'); CFG = await fetch('/api/config').then(x => x.json()); renderModels();
    }, { wide: true });
  const form = $('form', f);
  function collect(form) {
    const d = Object.fromEntries(new FormData(form));
    ['vision', 'enabled', 'json_mode', 'clear_key'].forEach(k => d[k] = !!form.elements[k]?.checked);
    if (!isNew) d.name = m.name;
    return d;
  }
  const sync = () => {
    const p = provs.find(x => x.id === form.provider.value) || {};
    $('#phelp', f).textContent = [p.help, p.vision_hint].filter(Boolean).join(' ');
    $('#baseurl', f).placeholder = p.default_base_url || '';
    $('#msug', f).innerHTML = (p.models || []).map(x => `<option value="${esc(x)}">`).join('');
    form.model.placeholder = (p.models || [])[0] || '';
    $('#keyhelp', f).innerHTML = p.needs_key === false ? '本地部署通常不需要 API Key，可以留空。' : `保存时加密存储，页面上只显示前后 4 位。也可以填 <code>\${${esc(p.key_env || 'API_KEY')}}</code> 这样的环境变量引用。`;
    $$('[data-extra]', f).forEach(el => el.style.display = (p.extra || []).includes(el.dataset.extra) ? '' : 'none');
    if (isNew && form.provider.dataset.touched !== '1') form.vision.checked = p.vision_default !== false;
  };
  form.provider.onchange = () => { sync(); };
  form.vision.onchange = () => { form.provider.dataset.touched = '1'; };
  sync();
  $('#drafttest', f).onclick = guard(async () => {
    const out = $('#draftres', f); out.textContent = '测试中…';
    const d = collect(form); if (!d.name) d.name = 'draft';
    out.innerHTML = testResult(await api('/api/models/test', { method: 'POST', json: { draft: d } }));
  });
}

/* ---------------------------------------------------------------- 系统设置 */
async function renderSystem() {
  const s = await api('/api/platform/system');
  main.innerHTML = `<div class="head"><h1>系统设置</h1></div>
    <form class="card" id="sf" style="max-width:720px;display:flex;flex-direction:column;gap:14px">
      <div><label class="f">站点名称</label><input type="text" name="site_name" value="${esc(s.site_name)}" required maxlength="40"><div class="small muted">显示在浏览器标题和登录页。</div></div>
      <div><label class="f">登录页公告（选填）</label><textarea name="notice" rows="2" placeholder="如：系统将于周六 22:00 维护 1 小时">${esc(s.notice)}</textarea></div>
      <div><b>自助注册</b><div class="small muted" style="margin-bottom:6px">关闭后，对应身份只能由管理员创建或导入；已有账号不受影响。</div>
        <label style="display:block"><input type="checkbox" name="allow_register_teacher" ${s.allow_register_teacher ? 'checked' : ''}> 允许教师用学校邀请码注册</label>
        <label style="display:block"><input type="checkbox" name="allow_register_student" ${s.allow_register_student ? 'checked' : ''}> 允许学生用班级邀请码注册</label>
        <label style="display:block"><input type="checkbox" name="allow_register_parent" ${s.allow_register_parent ? 'checked' : ''}> 允许家长自助注册</label></div>
      <div><b>登录安全</b><div class="small muted" style="margin-bottom:6px">默认关闭浏览器即退出登录，防止公用电脑上别人打开网站就进入上一个人的账号。</div>
        <label style="display:block"><input type="checkbox" name="allow_remember" ${s.allow_remember ? 'checked' : ''}> 登录页显示“保持登录”选项（供用户在自己的电脑上勾选）</label>
        <div class="row" style="gap:16px;margin-top:6px;align-items:flex-start">
          <div style="max-width:220px"><label class="f">闲置自动退出（分钟）</label><input type="number" name="idle_minutes" min="0" max="1440" value="${s.idle_minutes}"><div class="small muted">未勾选“保持登录”时生效，0 表示不限。</div></div>
          <div style="max-width:220px"><label class="f">“保持登录”有效期（天）</label><input type="number" name="session_days" min="1" max="90" value="${s.session_days}"><div class="small muted">对之后的新登录生效。</div></div></div></div>
      <button class="btn red" style="align-self:flex-start">保存设置</button></form>`;
  const bk = document.createElement('div'); bk.className = 'card'; bk.style.cssText = 'max-width:720px;margin-top:14px'; main.appendChild(bk); drawBackupCard(bk, true);
  $('#sf').onsubmit = guard(async e => {
    e.preventDefault(); const f = e.target, d = Object.fromEntries(new FormData(f));
    ['allow_register_teacher', 'allow_register_student', 'allow_register_parent', 'allow_remember'].forEach(k => d[k] = f.elements[k].checked);
    await api('/api/platform/system', { method: 'PUT', json: d }); CFG = await fetch('/api/config').then(x => x.json()); document.title = CFG.site_name; toast('已保存');
  });
}

/* ---------------------------------------------------------------- 操作日志 */
let AQ = { q: '', action: '', school_id: '', failed: '', page: 1 };
async function renderAudit() {
  const [schools, d] = await Promise.all([api('/api/platform/schools'), api('/api/platform/audit?' + new URLSearchParams(AQ))]);
  const pages = Math.max(1, Math.ceil(d.total / d.size));
  main.innerHTML = `<div class="head"><h1>操作日志</h1><span class="small muted">登录、账号变更、学校与模型配置等关键操作</span></div>
    <form class="card row" id="af" style="margin-bottom:14px;gap:10px">
      <input type="text" name="q" placeholder="操作人 / 对象 / 详情 / IP" value="${esc(AQ.q)}" style="flex:1;min-width:180px">
      <select name="action"><option value="">全部操作</option>${Object.entries(d.actions).map(([k, v]) => `<option value="${k}" ${AQ.action === k ? 'selected' : ''}>${v}</option>`).join('')}</select>
      <select name="school_id"><option value="">全部学校</option>${schools.map(s => `<option value="${s.id}" ${+AQ.school_id === s.id ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}</select>
      <label class="small"><input type="checkbox" name="failed" value="1" ${AQ.failed ? 'checked' : ''}> 只看失败</label>
      <button class="btn">筛选</button></form>
    <div class="card" style="padding:6px 12px">${d.rows.length ? `<table class="small"><tr><th>时间</th><th>操作人</th><th>操作</th><th>对象</th><th>详情</th><th>学校</th><th>IP</th></tr>
      ${d.rows.map(r => `<tr${r.ok ? '' : ' style="background:#fdf1ee"'}><td class="muted" style="white-space:nowrap">${fmtTime(r.ts)}</td><td>${esc(r.user_name || '—')}${r.role ? `<div class="muted">${esc(ROLE_NAME[r.role] || r.role)}</div>` : ''}</td>
        <td><span class="pill ${r.ok ? '' : 'red'}">${esc(r.action_name)}</span></td><td>${esc(r.target)}</td><td>${esc(r.detail)}</td><td>${esc(r.school_name || '')}</td><td class="muted">${esc(r.ip || '')}</td></tr>`).join('')}</table>` : '<div class="empty">没有记录</div>'}</div>
    <div class="row" style="justify-content:space-between;margin-top:10px"><span class="small muted">共 ${d.total} 条</span>
      <span class="row"><button class="btn ghost sm" id="prev" ${AQ.page <= 1 ? 'disabled' : ''}>上一页</button><span class="small">${AQ.page} / ${pages}</span><button class="btn ghost sm" id="next" ${AQ.page >= pages ? 'disabled' : ''}>下一页</button></span></div>`;
  $('#af').onsubmit = e => { e.preventDefault(); const fd = Object.fromEntries(new FormData(e.target)); AQ = { q: fd.q || '', action: fd.action || '', school_id: fd.school_id || '', failed: fd.failed || '', page: 1 }; renderAudit(); };
  $('#prev').onclick = () => { AQ.page--; renderAudit(); };
  $('#next').onclick = () => { AQ.page++; renderAudit(); };
}

register('platform', ['super'], () => renderPlatform());
register('schools', ['super'], () => renderSchools());
register('users', ['super'], () => renderUsers());
register('models', ['super'], () => renderModels());
register('system', ['super'], () => renderSystem());
register('audit', ['super'], () => renderAudit());
