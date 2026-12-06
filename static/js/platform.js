/* 平台管理员：平台概览、学校管理、模型设置 */
async function renderPlatform() {
  const d = await api('/api/platform/overview');
  main.innerHTML = `<div class="head"><h1>平台概览</h1><button class="btn alt" id="demo">${CFG.demo ? '演示学校已存在' : '生成演示学校'}</button></div>
    <div class="kpis" style="margin-bottom:14px">${[['学校', d.schools], ['学校管理员', d.users.admin || 0], ['教师', d.users.teacher || 0], ['学生档案', d.students], ['学生账号', d.users.student || 0], ['家长', d.users.parent || 0], ['考试', d.exams], ['已批改答卷', d.graded], ['30 天模型调用', d.calls_30d], ['30 天估算费用', d.cost_30d || '—']].map(([k, v]) => `<div class="kpi"><b>${v}</b><span>${k}</span></div>`).join('')}</div>
    <div id="demoinfo"></div>
    <div class="card small"><b>开通一所学校的流程</b>：在“学校管理”里新建学校并设置学校管理员账号 → 把账号交给学校 → 学校管理员登录后创建班级，并把教师邀请码发给老师 → 老师注册后用班级邀请码加入班级 → 学生用班级邀请码注册 → 家长用孩子的绑定码绑定。</div>`;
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

async function renderSchools() {
  const list = await api('/api/platform/schools');
  main.innerHTML = `<div class="head"><h1>学校管理</h1><button class="btn red" id="new">＋ 开通学校</button></div>
    <div class="card" style="padding:6px 12px">${list.length ? `<table><tr><th>学校</th><th>教师邀请码</th><th>学校管理员</th><th class="n">班级</th><th class="n">教师</th><th class="n">学生</th><th class="n">考试</th><th>状态</th><th></th></tr>
    ${list.map(s => `<tr><td><b>${esc(s.name)}</b><div class="small muted">开通于 ${fmtDate(s.created_at)}</div></td>
      <td><span class="code sm">${esc(s.teacher_code)}</span> <button class="btn ghost sm" data-code="${s.id}">重置</button></td>
      <td class="small">${s.admins.map(a => `${esc(a.name)}（${esc(a.login)}）`).join('<br>')}</td>
      <td class="n">${s.classes}</td><td class="n">${s.teachers}</td><td class="n">${s.students}</td><td class="n">${s.exams}</td>
      <td>${s.status === 'active' ? '<span class="pill ok">正常</span>' : '<span class="pill red">已停用</span>'}</td>
      <td class="n"><button class="btn ghost sm" data-admin="${s.id}">加管理员</button> <button class="btn ghost sm" data-status="${s.id}">${s.status === 'active' ? '停用' : '启用'}</button></td></tr>`).join('')}</table>`
    : '<div class="empty"><b>还没有学校</b>点“开通学校”，同时创建学校管理员账号。</div>'}</div>
    <p class="small muted">停用学校后，该校所有账号都无法登录，数据保留。</p>`;
  const adminFields = `<div class="grid2"><div><label class="f">管理员姓名</label><input type="text" name="admin_name" required></div>
    <div><label class="f">管理员登录名</label><input type="text" name="admin_login" required></div>
    <div><label class="f">初始密码（至少 6 位）</label><input type="text" name="admin_password" required minlength="6"></div></div>`;
  $('#new').onclick = () => modal(`<h2>开通学校</h2><div><label class="f">学校名称</label><input type="text" name="name" required></div>${adminFields}`,
    async d => { await api('/api/platform/schools', { method: 'POST', json: d }); toast('学校已开通'); renderSchools(); });
  main.onclick = guard(async ev => {
    const t = ev.target, s = list.find(x => x.id === +(t.dataset.code || t.dataset.admin || t.dataset.status)); if (!s) return;
    if (t.dataset.code && confirm('重置该校教师邀请码？')) { await api(`/api/platform/schools/${s.id}`, { method: 'PATCH', json: { reset_teacher_code: true } }); renderSchools(); }
    if (t.dataset.status && confirm(s.status === 'active' ? `停用 ${s.name}？该校所有账号将无法登录。` : `启用 ${s.name}？`)) { await api(`/api/platform/schools/${s.id}`, { method: 'PATCH', json: { status: s.status === 'active' ? 'disabled' : 'active' } }); renderSchools(); }
    if (t.dataset.admin) modal(`<h2>为 ${esc(s.name)} 添加管理员</h2>${adminFields.replace(/admin_/g, '')}`, async d => { await api(`/api/platform/schools/${s.id}/admins`, { method: 'POST', json: d }); toast('已添加'); renderSchools(); });
  });
}

async function renderModels() {
  const [d, u] = await Promise.all([api('/api/models'), api('/api/models/usage')]);
  const PROV = { openai: 'OpenAI 兼容', qwen: '通义千问', dashscope: '通义千问', doubao: '豆包', ark: '豆包', zhipu: '智谱', glm: '智谱', moonshot: 'Kimi', kimi: 'Kimi', deepseek: 'DeepSeek', siliconflow: '硅基流动', ollama: 'Ollama 本地', vllm: '本地模型', local: '本地模型', azure: 'Azure OpenAI', anthropic: 'Claude', claude: 'Claude', gemini: 'Gemini', google: 'Gemini', http: '自定义网关', custom: '自定义网关' };
  main.innerHTML = `<div class="head"><h1>模型设置</h1><button class="btn alt" id="reload">重新加载配置</button></div>
    <div class="card small" style="margin-bottom:14px">配置来源：<b>${esc(d.source || '—')}</b>。模型在服务器的 <code>models.json</code> 里配置（参考 <code>models.example.json</code> 和 docs/接入新模型.md），密钥写成 <code>\${环境变量名}</code>。修改后点“重新加载配置”即可生效。全平台所有学校共用这里的配置。</div>
    <div class="card" style="margin-bottom:14px"><h3 style="font-size:16px;margin-bottom:8px">任务路由</h3>
      <p class="small muted" style="margin-top:0">每个任务按顺序使用模型：第一个失败时自动切换到下一个；连续出错的模型会被暂停一段时间。</p>
      <table>${d.routes.map(r => `<tr><td style="width:90px"><b>${esc(r.task)}</b></td><td class="small muted" style="width:260px">${esc(r.desc)}</td>
        <td>${r.models.length ? r.models.map((m, i) => `<span class="pill ${i ? '' : 'ink'}">${esc(m)}</span>`).join(' → ') : '<span class="pill warn">未配置（离线模式）</span>'}</td></tr>`).join('')}</table></div>
    <div class="examcards" style="margin-bottom:14px">${d.models.length ? d.models.map(m => `<div class="card" style="display:flex;flex-direction:column;gap:8px">
      <div class="row"><h3 style="font-size:18px;margin-right:auto">${esc(m.name)}</h3><span class="pill">${esc(PROV[m.provider] || m.provider)}</span>${m.vision ? '<span class="pill ok">看图</span>' : '<span class="pill warn">仅文本</span>'}${m.paused ? `<span class="pill red" title="${esc(m.paused)}">暂停中</span>` : ''}</div>
      <table class="small"><tr><td class="muted" style="width:70px">模型</td><td>${esc(m.model || '—')}</td></tr><tr><td class="muted">地址</td><td style="word-break:break-all">${esc(m.base_url || '默认')}</td></tr>
        <tr><td class="muted">密钥</td><td>${esc(m.api_key)}</td></tr><tr><td class="muted">用于</td><td>${m.tasks.map(t => `<span class="pill">${esc(t)}</span>`).join(' ') || '<span class="muted">未被任何任务使用</span>'}</td></tr></table>
      ${m.problems.length ? `<div class="small" style="color:var(--red)">${m.problems.map(esc).join('；')}</div>` : ''}
      <div class="row"><button class="btn sm" data-test="${esc(m.name)}">测试连接</button><span class="small muted" data-res="${esc(m.name)}"></span></div></div>`).join('')
      : `<div class="card empty" style="grid-column:1/-1"><b>还没有配置模型</b>当前为离线模式。复制 models.example.json 为 models.json，填写一个支持看图的模型后点“重新加载配置”。</div>`}</div>
    <h3 style="font-size:17px;margin:4px 0 10px">最近 30 天用量</h3>${usageHTML(u)}`;
  $('#reload').onclick = guard(async () => { const r = await api('/api/models/reload', { method: 'POST' }); toast(`已加载 ${r.models} 个模型`); CFG = await fetch('/api/config').then(x => x.json()); renderModels(); });
  main.onclick = guard(async ev => {
    const n = ev.target.dataset.test; if (!n) return;
    const out = $(`[data-res="${CSS.escape(n)}"]`); ev.target.disabled = true; out.textContent = '测试中…';
    const r = await api('/api/models/test', { method: 'POST', json: { name: n } });
    ev.target.disabled = false;
    out.innerHTML = r.ok ? `<span style="color:var(--ok)">✓ 连接正常，${(r.latency_ms / 1000).toFixed(1)}s</span>${r.answer ? `，回答 ${esc(r.answer)}${r.answer === r.expected ? '（正确）' : `（应为 ${r.expected}）`}` : ''}` : `<span style="color:var(--red)">✗ ${esc(r.error)}</span>`;
  });
}

register('platform', ['super'], () => renderPlatform());
register('schools', ['super'], () => renderSchools());
register('models', ['super'], () => renderModels());
