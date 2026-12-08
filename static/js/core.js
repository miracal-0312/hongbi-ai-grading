/* 核心：登录态（仅使用 HttpOnly Cookie）、接口调用、按身份生成导航与路由、账号设置 */
try { localStorage.removeItem('hb_auth'); } catch { }
let ME = null, CFG = null, timer = null;
window.UNREAD_NOTIFS = 0;
/* 平台管理员“代管”的学校：设置后以该校管理员身份调用学校管理员接口（请求头 X-School） */
let ACT = null;
try { ACT = JSON.parse(sessionStorage.getItem('hb_act') || 'null'); } catch { }
const ROLE = () => (ME && ME.role === 'super' && ACT) ? 'admin' : ME?.role;   // 页面上用于判断视角的身份
function setAct(s) { ACT = s; try { s ? sessionStorage.setItem('hb_act', JSON.stringify(s)) : sessionStorage.removeItem('hb_act'); } catch { } }
const main = $('#main');
const ROLE_NAME = { super: '平台管理员', admin: '学校管理员', teacher: '教师', student: '学生', parent: '家长' };
const STAFF_ROLE_NAME = { principal: '校长', division_head: '学部负责人', grade_head: '年级负责人', subject_lead: '备课组长' };
let DIVISIONS = ['小学', '初中', '高中'];   // 本校已开通的学部，进入学校页面时按 /api/school/org 刷新
let ORG = null, ORG_SCHOOL = null;          // 本校学制、学部与年级选项
async function loadOrg(force) {
  const key = ACT ? 'act' + ACT.id : 'me';
  if (!ORG || force || ORG_SCHOOL !== key) {
    ORG = await api('/api/school/org'); ORG_SCHOOL = key;
    DIVISIONS = ORG.divisions.map(d => d.name);
  }
  return ORG;
}
/* 学生档案字段（v1.1 T4 / T16）：证件号只给班主任及以上显示后 4 位，完整号码需点“查看”并写操作日志 */
const ID_TYPE_TXT = { id_card: '居民身份证', passport: '护照', hk_mo_tw: '港澳台居民证件', other: '其他证件' };
const CATEGORY_TXT = { regular: '普通', guest: '借读', repeat: '复读', art_sport: '艺体' };
const BIND_TXT = { code: '绑定码', register: '注册时绑定', staff: '老师代绑' };
function studentProfileFields(st = {}, opts = {}) {
  const has = !!st.id_masked;
  return `<div class="grid2"><div><label class="f">证件类型</label><select name="id_type">${Object.entries(ID_TYPE_TXT).map(([k, v]) => `<option value="${k}" ${(st.id_type || 'id_card') === k ? 'selected' : ''}>${v}</option>`).join('')}</select></div>
    <div><label class="f">证件号${has ? `（当前 ${esc(st.id_masked)}，不修改请留空）` : '（选填）'}</label><input type="text" name="id_no" maxlength="30" autocomplete="off" placeholder="${has ? '输入新号码以更换' : '用于识别同一学生，系统加密保存'}"></div></div>
    ${has ? '<label class="small"><input type="checkbox" name="clear_id_no"> 清空已登记的证件号</label>' : ''}
    <div class="grid2"><div><label class="f">学生类别</label><select name="category">${Object.entries(CATEGORY_TXT).map(([k, v]) => `<option value="${k}" ${(st.category || 'regular') === k ? 'selected' : ''}>${v}</option>`).join('')}</select></div>
    <div><label class="f">届别（预计毕业年份${opts.isNew ? '，留空按年级推算' : '，留级 / 复读时调整'}）</label><input type="number" name="cohort" min="2000" max="2100" value="${st.cohort || ''}"></div></div>`;
}
function profileJson(v, f) {   // 只提交真正填写 / 变化的档案字段
  const out = { category: v.category, cohort: v.cohort ? +v.cohort : 0 };
  if ((v.id_no || '').trim()) { out.id_no = v.id_no.trim(); out.id_type = v.id_type; }
  if (f && f.elements.clear_id_no?.checked) out.clear_id_no = true;
  return out;
}
async function revealIdNo(url) {
  if (!confirm('查看完整证件号会记入操作日志。继续？')) return;
  const r = await api(url);
  const mm = modal(`<h2>完整证件号</h2><p class="small muted" style="margin:0">${esc(r.id_type_name)}。请勿截图外传，查看记录已写入操作日志。</p>
    <div class="code" style="font-size:20px;letter-spacing:1px;margin:10px 0">${esc(r.id_no)}</div>`, async () => { });
  $('.modal button.red', mm).remove(); $('.modal [data-x]', mm).textContent = '关闭';
}

/* 考号名单（v1.1 T6）：每行 考号,学号[,考场[,座位]]；整份替换，有错的行时整份不导入 */
async function candidatesModal(getUrl, postUrl, title, canEdit, note) {
  const d = await api(getUrl);
  const rows = d.rows || [];
  const src = d.source === 'group' ? '<div class="small" style="background:var(--warnsoft);border-radius:8px;padding:6px 10px">当前使用的是所属统考批次的考号名单（各科共用）。在这里导入会为本场考试单独建一份，优先使用。</div>' : '';
  const long = d.sheet_digits && rows.some(r => r.exam_no.length > d.sheet_digits);
  const mm = modal(`<h2>${esc(title)} · 考号名单</h2>
    <p class="small muted" style="margin:0">答题卡涂的号码、二维码里的号码会先在考号名单里找学生，找不到再当学号找。成绩一律归到学生档案。${note || ''}</p>${src}
    ${long ? `<div class="small" style="color:var(--red)">有考号超过答题卡上的 ${d.sheet_digits} 位涂卡格，学生无法涂全，请改用二维码或重新生成答题卡。</div>` : ''}
    ${rows.length ? `<div class="tbl-wrap" style="max-height:240px;overflow:auto"><table class="small"><tr><th>考号</th><th>学号</th><th>姓名</th><th>班级</th><th>考场</th><th>座位</th></tr>
      ${rows.map(r => `<tr><td><span class="code sm">${esc(r.exam_no)}</span></td><td>${esc(r.student_no)}</td><td>${esc(r.name)}</td><td>${esc(r.class_name || '')}</td><td>${esc(r.room || '')}</td><td>${esc(r.seat || '')}</td></tr>`).join('')}</table></div>
      <div class="small muted">共 ${rows.length} 人</div>` : '<div class="small muted">还没有考号名单，识别时按学号查找学生。</div>'}
    ${canEdit ? `<div><label class="f">导入考号名单（每行 考号,学号[,考场[,座位]]，可以从 Excel 复制；会整份替换现有名单）</label>
      <textarea name="text" rows="6" placeholder="260101,2024001,第1考场,01&#10;260102,2024002,第1考场,02"></textarea></div>
      <div id="canderr" class="small" style="color:var(--red)"></div>` : ''}`,
    canEdit ? async (v, f) => {
      const r = await api(postUrl, { method: 'POST', json: { text: v.text } });
      if (r.error_count) {
        $('#canderr', f).innerHTML = `有 ${r.error_count} 行有问题，整份没有导入：<br>` + r.errors.map(x => `第 ${x.line} 行（${esc(x.text)}）：${esc(x.reason)}`).join('<br>');
        return false;
      }
      toast(`已导入 ${r.imported} 个考号`);
    } : async () => { });
  if (!canEdit) { $('button.red', mm)?.remove(); const x = $('[data-x]', mm); if (x) x.textContent = '关闭'; }
  else if (rows.length && d.source !== 'group') {
    const btn = document.createElement('button'); btn.type = 'button'; btn.className = 'btn ghost sm'; btn.textContent = '清空名单'; btn.style.color = 'var(--red)';
    btn.onclick = guard(async () => { if (!confirm('清空考号名单？之后按学号识别学生。')) return; await api(postUrl, { method: 'DELETE' }); mm.remove(); toast('已清空'); });
    btn.style.marginRight = 'auto';
    $('[data-x]', mm).parentElement.prepend(btn);
  }
}

/* 单学部学校不显示学部筛选、学部标签和学部负责人岗位（v1.1 T3） */
const MULTI_DIV = () => !ORG || !ORG.capabilities || ORG.capabilities.multi_division;
const divPill = d => d && MULTI_DIV() ? `<span class="pill">${esc(d)}</span> ` : '';
/* 年级下拉选项（按学部分组）；divs 限定可选学部，keep 为认不出的旧年级文字 */
function gradeOptions(sel, divs, keep) {
  if (!ORG) return '';
  const groups = ORG.divisions.filter(d => !divs || divs.includes(d.name)).map(d => `<optgroup label="${esc(d.name)}">${ORG.grades.filter(g => g.division_id === d.id)
    .map(g => `<option value="${g.grade_no}" ${+sel === g.grade_no ? 'selected' : ''}>${esc(g.name)}</option>`).join('')}</optgroup>`).join('');
  return `<option value="">— 不设年级 —</option>${keep ? `<option value="keep" selected>保持原样：${esc(keep)}</option>` : ''}${groups}`;
}
const HAS_SCHOOL = () => !!(ME && (ME.has_school_panel || (ME.role === 'super' && ACT)));
const CAN_TEACH = () => !!(ME && ME.can_teach && !(ME.role === 'super' && ACT));
const CAN_MANAGE_SCHOOL = () => !!(ME && (ME.can_manage_school || (ME.role === 'super' && ACT)));
const CAN_MANAGE_CLASSES = () => !!(ME && (ME.can_manage_classes || (ME.role === 'super' && ACT)));

let TAB_LOCKED = false;

function toLogin(reason = '') {
  TAB_LOCKED = true;
  clearTimeout(timer);
  try { localStorage.removeItem('hb_auth'); } catch { }
  location.href = reason ? (`/login?reason=${encodeURIComponent(reason)}`) : '/login';
}

/* 本机有人打开登录页或登录了别的账号：锁定这个旧页面，防止别人在这里继续以原账号操作 */
function _lockTab(text) {
  if (TAB_LOCKED) return;
  TAB_LOCKED = true;
  ME = null;
  LEAVE_GUARD = null;
  clearTimeout(timer);
  const nav = document.getElementById('nav');
  if (nav) nav.innerHTML = `<div class="brand"><b>红笔阅卷</b></div>`;
  main.innerHTML = `<div style="max-width:460px;margin:80px auto"><div class="card" style="display:flex;flex-direction:column;gap:12px">
    <h2 style="margin:0">当前页面已退出</h2>
    <p class="small muted" style="margin:0">${esc(text)}</p>
    <div class="row"><a class="btn red" href="/login">重新登录</a></div>
  </div></div>`;
}

function _initSessionGuard() {
  const handle = msg => {
    if (!msg || TAB_LOCKED || !ME) return;
    // 登录页被打开（服务端已注销本浏览器的会话）或有人登录：旧页面锁定
    if (msg.type === 'takeover') _lockTab('本机有人打开了登录页或登录了其他账号，之前的登录已退出。');
    // 另一个标签页以不同账号进入系统：同一浏览器只能有一个登录身份
    else if (msg.type === 'user' && msg.uid && msg.uid !== ME.id) _lockTab('本机已登录了另一个账号，这个页面已停止使用。');
  };
  try { const bc = new BroadcastChannel('hb_session_guard'); bc.onmessage = ev => handle(ev.data); } catch { }
  addEventListener('storage', ev => {
    if (ev.key === 'hb_tab_guard' && ev.newValue) { try { handle(JSON.parse(ev.newValue)); } catch { } }
    if (ev.key === 'hb_last_active' && ev.newValue) LAST_ACTIVE = Math.max(LAST_ACTIVE, +ev.newValue || 0);
  });
  const msg = { type: 'user', uid: ME.id, ts: Date.now() };
  try { localStorage.setItem('hb_tab_guard', JSON.stringify(msg)); } catch { }
  try { const bc = new BroadcastChannel('hb_session_guard'); bc.postMessage(msg); bc.close(); } catch { }
}

/* 闲置自动退出（未勾选“保持登录”时）：任一标签页有操作都算；到点前 1 分钟提醒。服务端同样按最后操作时间判定。 */
let LAST_ACTIVE = Date.now(), _idleTimer = null, _idleWarn = null;
function _markActive() {
  const now = Date.now();
  if (now - LAST_ACTIVE < 5000) return;
  LAST_ACTIVE = now;
  try { localStorage.setItem('hb_last_active', String(now)); } catch { }
  if (_idleWarn) { _idleWarn.remove(); _idleWarn = null; }
}
function _initIdleLogout() {
  const mins = ME && !ME.remember ? (ME.idle_minutes || 0) : 0;
  if (!mins) return;
  ['click', 'keydown', 'mousemove', 'touchstart', 'scroll', 'wheel'].forEach(ev => addEventListener(ev, _markActive, { passive: true, capture: true }));
  const limit = mins * 60000;
  clearInterval(_idleTimer);
  _idleTimer = setInterval(async () => {
    if (TAB_LOCKED) return clearInterval(_idleTimer);
    const left = limit - (Date.now() - LAST_ACTIVE);
    if (left <= 0) {
      clearInterval(_idleTimer);
      try { await fetch('/api/auth/logout', { method: 'POST', credentials: 'same-origin', headers: { 'X-Requested-With': 'fetch' } }); } catch { }
      return toLogin('idle');
    }
    if (left <= 60000 && !_idleWarn) {
      _idleWarn = document.createElement('div');
      _idleWarn.style.cssText = 'position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:9999;background:#fff;border:1px solid #e8c78a;box-shadow:0 6px 24px rgba(0,0,0,.15);border-radius:12px;padding:12px 16px;display:flex;gap:12px;align-items:center';
      _idleWarn.innerHTML = `<span>长时间没有操作，<b>1 分钟后</b>将自动退出登录。</span><button class="btn sm">继续使用</button>`;
      _idleWarn.querySelector('button').onclick = () => { LAST_ACTIVE = 0; _markActive(); api('/api/auth/me').catch(() => { }); };
      document.body.appendChild(_idleWarn);
    }
  }, 15000);
}

let IN_POLL = false;   // 后台轮询发出的请求不算用户操作，不会推迟闲置退出
async function api(path, opt = {}) {
  if (TAB_LOCKED) throw new Error('当前页面已退出，请重新登录');
  const headers = Object.assign({ 'X-Requested-With': 'fetch' }, opt.headers || {});
  if (IN_POLL || opt.background) headers['X-Background'] = '1';
  if (ME && ME.role === 'super' && ACT && !headers['X-School']) headers['X-School'] = String(ACT.id);
  if (opt.json !== undefined) { headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(opt.json); }
  const res = await fetch(path, { method: opt.method || 'GET', credentials: 'same-origin', headers, body: opt.body });
  if (res.status === 401) { toLogin(); throw new Error('登录已过期，请重新登录'); }
  if (opt.raw) { if (!res.ok) throw new Error('下载失败'); return res; }
  let data = {}; try { data = await res.json(); } catch { }
  if (res.status === 403 && data.code === 'must_change_password') { forceChangePassword(); throw new Error(data.detail); }
  if (res.status === 403 && data.code === 'mfa_setup_required') { forceMfaSetup(); throw new Error(data.detail); }
  if (!res.ok) throw new Error(data.detail || ('请求失败 ' + res.status));
  return data;
}

/* 管理员重置过密码、或批量导入的账号：必须先改密码才能继续使用 */
/* 二次验证（v1.1 T17）：绑定流程，平台管理员和校长首次登录时强制 */
async function mfaSetupFlow(box, done) {
  const s = await api('/api/account/2fa/setup', { method: 'POST', json: {} });
  box.innerHTML = `<div class="row" style="gap:16px;align-items:flex-start;flex-wrap:wrap"><img src="data:image/png;base64,${s.qr}" alt="二维码" style="width:180px;height:180px;border:1px solid var(--line);border-radius:8px">
    <div style="flex:1;min-width:220px" class="small"><ol style="margin:0;padding-left:18px;line-height:1.8"><li>手机安装验证器 App（如 Microsoft Authenticator、Google Authenticator、腾讯身份验证器）。</li>
      <li>用 App 扫描左边的二维码；不能扫码时手动输入密钥：<code style="word-break:break-all">${esc(s.secret)}</code></li><li>输入 App 显示的 6 位动态码。</li></ol>
      <form id="mfaok" class="row" style="margin-top:10px;gap:6px"><input name="code" inputmode="numeric" autocomplete="one-time-code" placeholder="6 位动态码" style="width:140px" required><button class="btn red">确认绑定</button></form></div></div>`;
  $('#mfaok', box).onsubmit = guard(async e => {
    e.preventDefault();
    const r = await api('/api/account/2fa/confirm', { method: 'POST', json: { code: e.target.code.value } });
    showRecovery(r.recovery_codes, done);
  });
}
function showRecovery(codes, done) {
  const m = modal(`<h2>请保存恢复码</h2><p class="small muted" style="margin:0">手机丢失或换机时，可以用下面任意一个恢复码代替动态码登录，每个只能用一次。请抄写或打印后妥善保管，关闭后不再显示。</p>
    <div class="paper" style="padding:12px;display:grid;grid-template-columns:repeat(2,1fr);gap:6px;font-family:monospace;font-size:15px">${codes.map(c => `<span>${esc(c)}</span>`).join('')}</div>
    <div class="row">${copyBtn(codes.join('\n'))}<span class="small muted">复制全部</span></div>`, () => { done && done(); });
  $('[data-x]', m).remove();
}
/* 个人数据下载包（v1.1 T10） */
async function drawPackCard(el) {
  const [jobs, kids] = await Promise.all([api('/api/exports'), ME.role === 'parent' ? api('/api/parent/children').catch(() => []) : Promise.resolve([])]);
  const kidList = Array.isArray(kids) ? kids : (kids.children || []);
  const st = { pending: '排队中', running: '生成中', done: '可以下载', error: '失败', expired: '已过期' };
  el.innerHTML = `<h3 style="font-size:17px">个人数据下载包</h3>
    <p class="small muted">打包下载${ME.role === 'parent' ? '孩子' : '自己'}已发布的批改试卷 PDF（带查看人水印）、成绩单和错题本。生成后会收到通知，${7} 天内可以下载。毕业满一年后账号会归档，请提前下载保存。</p>
    <div class="row" style="gap:6px">${ME.role === 'parent' ? `<select id="packkid">${kidList.map(k => `<option value="${k.id}">${esc(k.name)}</option>`).join('')}</select>` : ''}<button class="btn sm" id="packgo">生成下载包</button></div>
    ${jobs.length ? `<table class="small" style="margin-top:10px"><tr><th>学生</th><th>申请时间</th><th>状态</th><th></th></tr>${jobs.map(j => `<tr><td>${esc(j.student_name || '')}</td><td>${fmtDate(j.created_at)}</td><td>${st[j.status] || j.status}${j.status === 'error' ? `<div class="muted">${esc(j.error)}</div>` : ''}</td>
      <td class="n">${j.status === 'done' ? `<a class="btn ghost sm" href="/api/exports/${j.id}/download?token=${encodeURIComponent(j.token)}">下载（${(j.size / 1048576).toFixed(1)} MB）</a>` : ''}</td></tr>`).join('')}</table>` : ''}`;
  $('#packgo', el).onclick = guard(async () => {
    const kid = $('#packkid', el);
    if (ME.role === 'parent' && !kid?.value) throw new Error('还没有绑定孩子');
    await api('/api/exports', { method: 'POST', json: kid ? { student_id: +kid.value } : {} }); toast('已开始生成，完成后会通知你'); drawPackCard(el);
  });
}

async function drawMfaCard(el) {
  const s = await api('/api/account/2fa');
  el.innerHTML = `<h3 style="font-size:17px">二次验证 ${s.enabled ? '<span class="pill ok">已开启</span>' : '<span class="pill">未开启</span>'}</h3>
    <p class="small muted">${s.required ? '你的账号（平台管理员或校长）必须开启二次验证。' : '开启后，登录时除了密码还要输入手机验证器 App 里的 6 位动态码。'}
      ${s.enabled ? `剩余恢复码 ${s.recovery_left} 个。` : ''}</p>
    <div id="mfabody" class="row" style="gap:6px">${s.enabled
      ? `<button class="btn ghost sm" data-m="rebind">更换手机</button><button class="btn ghost sm" data-m="recovery">重新生成恢复码</button>${s.required ? '' : '<button class="btn ghost sm" data-m="off" style="color:var(--red)">关闭二次验证</button>'}`
      : '<button class="btn red sm" data-m="on">开启二次验证</button>'}</div>`;
  const askCode = (title, fn) => modal(`<h2>${title}</h2><label class="f">当前的 6 位动态码</label><input name="code" inputmode="numeric" autocomplete="one-time-code" required>`, v => fn(v.code));
  $('#mfabody', el).onclick = guard(async ev => {
    const m = ev.target.dataset.m; if (!m) return;
    if (m === 'on') return mfaSetupFlow($('#mfabody', el), () => drawMfaCard(el));
    if (m === 'recovery') return askCode('重新生成恢复码', async code => { const r = await api('/api/account/2fa/recovery', { method: 'POST', json: { code } }); showRecovery(r.recovery_codes, () => drawMfaCard(el)); });
    if (m === 'off') return askCode('关闭二次验证', async code => { await api('/api/account/2fa/disable', { method: 'POST', json: { code } }); toast('已关闭'); drawMfaCard(el); });
    if (m === 'rebind') return askCode('更换手机', async code => {
      const s2 = await api('/api/account/2fa/setup', { method: 'POST', json: { code } }); const box = $('#mfabody', el);
      box.innerHTML = `<img src="data:image/png;base64,${s2.qr}" style="width:160px"><form id="mfaok" class="row" style="gap:6px"><input name="code" placeholder="新手机上的动态码" required style="width:150px"><button class="btn red sm">确认</button></form>`;
      $('#mfaok', box).onsubmit = guard(async e => { e.preventDefault(); const r = await api('/api/account/2fa/confirm', { method: 'POST', json: { code: e.target.code.value } }); showRecovery(r.recovery_codes, () => drawMfaCard(el)); });
    });
  });
}

function forceMfaSetup() {
  if (document.getElementById('forcemfa')) return;
  const nav = document.getElementById('nav'); if (nav) nav.innerHTML = `<div class="brand"><b>红笔阅卷</b></div>`;
  main.innerHTML = `<div style="max-width:640px;margin:50px auto"><div class="card" id="forcemfa" style="display:flex;flex-direction:column;gap:12px">
    <h2 style="margin:0">请先开启二次验证</h2><p class="small muted" style="margin:0">平台管理员和校长账号权限很大，必须开启验证器 App 动态码。之后每次登录除了密码，还要输入手机上的 6 位动态码。</p>
    <div id="mfabox"></div><a href="javascript:void 0" id="fmlogout" class="small">退出登录</a></div></div>`;
  $('#fmlogout').onclick = async () => { try { await api('/api/auth/logout', { method: 'POST' }); } catch { } toLogin(); };
  mfaSetupFlow($('#mfabox'), async () => { ME = await api('/api/auth/me'); toast('二次验证已开启'); location.hash = '#/' + defaultPage(); route(); }).catch(e => toast(e.message, true));
}

function forceChangePassword() {
  if (document.getElementById('forcepw')) return;
  const nav = document.getElementById('nav'); if (nav) nav.innerHTML = `<div class="brand"><b>红笔阅卷</b></div>`;
  main.innerHTML = `<div style="max-width:440px;margin:60px auto"><form class="card" id="forcepw" style="display:flex;flex-direction:column;gap:12px">
    <h2 style="margin:0">请先修改初始密码</h2>
    <p class="small muted" style="margin:0">你的密码是管理员设置的初始密码或刚被重置过。为了账号安全，请设置一个只有你自己知道的新密码。</p>
    <div><label class="f">当前密码（管理员给你的密码）</label><input type="password" name="old" required autocomplete="current-password"></div>
    <div><label class="f">新密码（至少 6 位）</label><input type="password" name="new" required minlength="6" autocomplete="new-password"></div>
    <div><label class="f">再输入一次新密码</label><input type="password" name="new2" required minlength="6" autocomplete="new-password"></div>
    <div class="row"><button class="btn red">修改并继续</button><a href="javascript:void 0" id="fplogout" class="small">退出登录</a></div></form></div>`;
  $('#fplogout').onclick = async () => { try { await api('/api/auth/logout', { method: 'POST' }); } catch { } toLogin(); };
  $('#forcepw').onsubmit = guard(async e => {
    e.preventDefault(); const d = Object.fromEntries(new FormData(e.target));
    if (d.new !== d.new2) throw new Error('两次输入的新密码不一致');
    await api('/api/auth/password', { method: 'POST', json: { old: d.old, new: d.new } });   // 新会话由服务端写入 HttpOnly Cookie
    ME = await api('/api/auth/me'); toast('密码已修改'); location.hash = '#/' + defaultPage(); route();
  });
}
async function download(path, filename) {
  try {
    const res = await api(path, { raw: true });
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement('a'); a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
  } catch (e) { toast(e.message, true); }
}
const guard = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };
const fmtDate = ts => ts ? new Date(ts * 1000).toLocaleDateString() : '';
function copyBtn(text) { return `<button class="btn ghost sm" type="button" data-copy="${esc(text)}">复制</button>`; }
document.addEventListener('click', async ev => {
  const t = ev.target.closest('[data-copy]'); if (!t) return;
  try { await navigator.clipboard.writeText(t.dataset.copy); toast('已复制'); } catch { toast('复制失败，请手动复制', true); }
});
function modal(html, onsubmit, opt = {}) {
  const m = document.createElement('div'); m.className = 'modal';
  m.innerHTML = `<form class="card ${opt.wide ? 'wide' : ''}" style="display:flex;flex-direction:column;gap:12px">${html}
    <div class="row" style="justify-content:flex-end"><button type="button" class="btn alt" data-x>取消</button><button class="btn red">确定</button></div></form>`;
  document.body.appendChild(m);
  const f = $('form', m);
  $('[data-x]', m).onclick = () => m.remove();
  m.onclick = e => { if (e.target === m) m.remove(); };
  f.onsubmit = guard(async e => { e.preventDefault(); if (await onsubmit(Object.fromEntries(new FormData(f)), f) !== false) m.remove(); });   // 返回 false 时保持弹窗
  return m;
}

/* ---------------------------------------------------------------- 导航与路由 */
const NAV = {
  super: [['platform', '平台概览'], ['schools', '学校管理'], ['users', '用户管理'], ['models', '模型与厂商'], ['system', '系统设置'], ['audit', '操作日志']],
  admin: [['school', '学校概览'], ['classes', '班级管理'], ['students', '学生与家长'], ['teachers', '教师管理'], ['exams', '全校考试'], ['usage', '模型用量'], ['saudit', '操作日志']],
  teacher: [['exams', '我的考试'], ['grading', '阅卷任务'], ['groups', '统考联考'], ['myclasses', '我的班级'], ['appeals', '复核申诉']],
  student: [['home', '我的试卷'], ['wrong', '错题本'], ['appeals', '复核申诉'], ['bind', '家长绑定']],
  parent: [['kids', '孩子的成绩'], ['appeals', '复核申诉'], ['bindkid', '绑定孩子']],
};
const DEFAULT = { super: 'platform', admin: 'school', teacher: 'exams', student: 'home', parent: 'kids' };

function schoolNavItems() {
  if (CAN_MANAGE_SCHOOL()) {
    return [['school', '学校概览'], ['terms', '学期与策略'], ['subjects', '学科设置'], ['classes', '班级管理'], ['students', '学生与家长'], ['teachers', '教师与负责人'], ['groups', '统考联考'], ['exams', '全校考试'], ['grading', '阅卷安排'], ['appeals', '复核申诉'], ['usage', '模型用量'], ['saudit', '操作日志']];
  }
  if (CAN_MANAGE_CLASSES()) {
    return [['school', '学部概览'], ['classes', '班级管理'], ['students', '学生与家长'], ['teachers', '教师与负责人'], ['groups', '统考联考'], ['exams', '学部考试'], ['grading', '阅卷安排'], ['appeals', '复核申诉'], ['usage', '本学部模型用量'], ['saudit', '本学部操作日志']];
  }
  if (ME?.admin_level === 'grade_head') {
    return [['school', '年级概览'], ['classes', '本年级班级'], ['students', '本年级学生'], ['groups', '统考联考'], ['exams', '年级考试'], ['grading', '阅卷安排']];
  }
  if (ME?.admin_level === 'subject_lead') {
    return [['school', '学科概览'], ['groups', '统考联考'], ['exams', '学科考试'], ['grading', '阅卷安排']];
  }
  return NAV.admin;
}

function defaultPage() {
  if (ME?.role === 'teacher' && ME.has_school_panel) return 'school';
  return DEFAULT[ME?.role] || 'account';
}

/* 查看人水印（v1.1 T22）：学生、家长端页面半透明平铺姓名与日期 */
function applyWatermark() {
  let el = document.getElementById('wm');
  if (!ME || !['student', 'parent'].includes(ME.role)) { if (el) el.remove(); return; }
  const d = new Date(), txt = `${ME.name || ME.login || ''} ${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="260" height="150"><text x="130" y="80" text-anchor="middle" transform="rotate(-24 130 75)" font-size="15" font-family="sans-serif" fill="rgba(90,90,90,.13)">${txt.replace(/[<&>]/g, '')}</text></svg>`;
  if (!el) { el = document.createElement('div'); el.id = 'wm'; document.body.appendChild(el); }
  el.style.cssText = `position:fixed;inset:0;pointer-events:none;z-index:9999;background-image:url("data:image/svg+xml;utf8,${encodeURIComponent(svg)}")`;
}

function drawNav(active) {
  applyWatermark();
  let links = '';
  if (ME.role === 'super') {
    links = `<div class="sect">${ROLE_NAME.super}</div>${NAV.super.map(([k, t]) => `<a href="#/${k}" class="${k === active ? 'on' : ''}">${t}</a>`).join('')}`;
    if (ACT) {
      links += `<div class="sect act">代管学校<b>${esc(ACT.name)}</b></div>
        ${schoolNavItems().filter(([k]) => k !== 'usage' && k !== 'saudit').map(([k, t]) => `<a href="#/${k}" class="${k === active ? 'on' : ''}">${t}</a>`).join('')}
        <a href="javascript:void 0" id="leaveact" class="small">↩ 退出代管</a>`;
    }
  } else if (ME.role === 'admin' || ME.role === 'teacher') {
    if (ME.has_school_panel) {
      const sItems = schoolNavItems();
      links += `<div class="sect">${esc(ME.role_name || ROLE_NAME[ME.role])}</div>${sItems.map(([k, t]) => `<a href="#/${k}" class="${k === active ? 'on' : ''}">${t}</a>`).join('')}`;
      if (ME.can_teach) {
        links += `<div class="sect">教学工作</div>
          <a href="#/myclasses" class="${active === 'myclasses' ? 'on' : ''}">我的班级</a>
          ${sItems.some(([k]) => k === 'exams') ? '' : `<a href="#/exams" class="${active === 'exams' ? 'on' : ''}">我的考试</a>`}`;
      }
    } else {
      links = `<div class="sect">${ROLE_NAME[ME.role]}</div>${NAV[ME.role].map(([k, t]) => `<a href="#/${k}" class="${k === active ? 'on' : ''}">${t}</a>`).join('')}`;
    }
  } else {
    links = `<div class="sect">${ROLE_NAME[ME.role]}</div>${NAV[ME.role].map(([k, t]) => `<a href="#/${k}" class="${k === active ? 'on' : ''}">${t}</a>`).join('')}`;
  }
  $('#nav').innerHTML = `<div class="brand"><svg width="22" height="22" viewBox="0 0 26 26" aria-hidden="true"><path d="M4 22 L6 15 L18 3 L23 8 L11 20 Z" fill="#cf361d"/><path d="M4 22 L6 15 L11 20 Z" fill="#fff"/></svg>红笔阅卷</div>
    ${links}
    <a href="#/notices" class="${active === 'notices' ? 'on' : ''}">消息通知${window.UNREAD_NOTIFS ? ` <span class="pill red" style="padding:0 6px;font-size:11px">${window.UNREAD_NOTIFS}</span>` : ''}</a>
    <a href="#/account" class="${active === 'account' ? 'on' : ''}">账号设置</a>
    <div class="foot">${ME.role === 'teacher' || ME.role === 'admin' ? (CFG?.ai ? `批改模型：<b>${esc((CFG.models.grade || []).join(' → '))}</b>` : '<b>离线模式</b>：未配置大模型') : ''}</div>
    <div class="who"><b>${esc(ME.name)}</b>${esc(ME.school_name || ROLE_NAME[ME.role])}${ME.class_name ? ' · ' + esc(ME.class_name) : ''}</div>`;
}

/* 页面有未保存的修改时，离开前提示。页面在 render 里设置 LEAVE_GUARD = () => 是否有未保存修改 */
let LEAVE_GUARD = null, CUR_HASH = location.hash;
addEventListener('beforeunload', e => { if (LEAVE_GUARD && LEAVE_GUARD()) { e.preventDefault(); e.returnValue = ''; } });
/* 后台轮询：只在数据变化时调用 onChange，不整页重绘；stop(d) 为真时停止 */
function poll(fetcher, sig, onChange, stop, ms = 2500) {
  let last = null;
  const myRoute = location.hash;
  const tick = async () => {
    if (location.hash !== myRoute) return;
    let d;
    try { IN_POLL = true; const p = fetcher(); IN_POLL = false; d = await p; } catch { IN_POLL = false; timer = setTimeout(tick, ms * 2); return; }
    if (location.hash !== myRoute) return;
    const s = JSON.stringify(sig(d));
    if (last !== null && s !== last) await onChange(d);
    last = s;
    if (!stop(d)) timer = setTimeout(tick, ms);
  };
  timer = setTimeout(tick, ms);
}

const ROUTES = {};  // 各身份模块注册：ROUTES[name] = { roles: [...], render: async (params) => {} }
function register(name, roles, render, navKey) { ROUTES[name] = { roles, render, navKey: navKey || name }; }

async function route() {
  if (LEAVE_GUARD && location.hash !== CUR_HASH && LEAVE_GUARD()) {
    if (!confirm('当前页面有未保存的修改，离开后会丢失。确定离开吗？')) { history.replaceState(null, '', CUR_HASH || '#/'); return; }
  }
  LEAVE_GUARD = null; CUR_HASH = location.hash;
  clearTimeout(timer);
  main.onclick = null;
  const parts = (location.hash.replace(/^#\/?/, '').split('?')[0] || defaultPage()).split('/');
  const r = ROUTES[parts[0]];
  const allowed = r && (r.roles.includes(ME.role) || (HAS_SCHOOL() && r.roles.includes('admin')) || (CAN_TEACH() && r.roles.includes('teacher')));
  if (!allowed) { location.hash = '#/' + defaultPage(); return; }
  drawNav(typeof r.navKey === 'function' ? r.navKey(HAS_SCHOOL() ? 'admin' : ROLE()) : r.navKey);
  const la = $('#leaveact'); if (la) la.onclick = () => { setAct(null); location.hash = '#/schools'; route(); };
  if (!ORG_SCHOOL || ORG_SCHOOL !== (ACT ? 'act' + ACT.id : 'me')) {
    if (HAS_SCHOOL() || CAN_TEACH()) await loadOrg().catch(() => { });
  }
  try { await r.render(parts.slice(1)); } catch (e) { main.innerHTML = `<div class="empty"><b>出错了</b>${esc(e.message)}</div>`; }
  if (ME.role === 'super' && ACT && !r.roles.includes('super')) {
    const bar = document.createElement('div'); bar.className = 'actbar';
    bar.innerHTML = `<span>你正在以平台管理员身份代管 <b>${esc(ACT.name)}</b>，拥有该校管理员的全部权限，操作会记入操作日志。</span><button class="btn ghost sm" style="margin-left:auto">退出代管</button>`;
    $('button', bar).onclick = () => { setAct(null); location.hash = '#/schools'; };
    main.prepend(bar);
  }
  if (ME.login_alert) {
    const a = ME.login_alert, ab = document.createElement('div'); ab.className = 'actbar';
    ab.style.cssText = 'background:#fdf1dc;border-color:#e8c78a;color:#7a4b00';
    ab.innerHTML = `<span><b>安全提醒</b>：你的账号于 ${esc(new Date(a.at * 1000).toLocaleString())} 从新的 IP（<code>${esc(a.ip)}</code>）登录，之前常用的是 <code>${esc(a.prev_ip)}</code>。
      如果不是你本人，请立即<a href="#/account" style="text-decoration:underline;font-weight:700">修改密码</a>（修改后所有其他设备会被强制下线）。</span>
      <button class="btn ghost sm" style="margin-left:auto">是我本人，关闭提醒</button>`;
    $('button', ab).onclick = guard(async () => { await api('/api/auth/login-alert/dismiss', { method: 'POST' }); ME.login_alert = null; ab.remove(); });
    main.prepend(ab);
  }
}
addEventListener('hashchange', () => ME && route());

async function boot() {
  try {
    [ME, CFG] = await Promise.all([api('/api/auth/me'), fetch('/api/config', { credentials: 'same-origin' }).then(r => r.json())]);
    const nf = await api('/api/notifications').catch(() => ({ unread: 0 }));
    window.UNREAD_NOTIFS = nf.unread || 0;
  } catch { return; }
  _initSessionGuard();
  _initIdleLogout();
  if (ME.role !== 'super') setAct(null);
  if (CFG.site_name) document.title = CFG.site_name;
  if (ME.must_change_password) return forceChangePassword();
  if (ME.mfa_setup_required) return forceMfaSetup();
  route();
}

/* ---------------------------------------------------------------- 账号设置（所有身份） */
register('account', ['super', 'admin', 'teacher', 'student', 'parent'], async () => {
  main.innerHTML = `<div class="head"><h1>账号设置</h1><button class="btn alt" id="logout">退出登录</button></div>
    <div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(320px,1fr))">
      <form class="card" id="prof" style="display:flex;flex-direction:column;gap:10px"><h3 style="font-size:17px">个人信息</h3>
        <div class="small muted">身份：${ROLE_NAME[ME.role]}${ME.school_name ? ' · ' + esc(ME.school_name) : ''}　登录名：${esc(ME.login)}</div>
        <div><label class="f">姓名</label><input type="text" name="name" value="${esc(ME.name)}" ${ME.role === 'student' ? 'disabled title="学生姓名以班级名单为准"' : ''}></div>
        <div><label class="f">手机号</label><input type="text" name="phone" value="${esc(ME.phone || '')}"></div>
        <button class="btn" style="align-self:flex-start">保存</button></form>
      <form class="card" id="pw" style="display:flex;flex-direction:column;gap:10px"><h3 style="font-size:17px">修改密码</h3>
        <div><label class="f">原密码</label><input type="password" name="old" required autocomplete="current-password"></div>
        <div><label class="f">新密码（至少 6 位）</label><input type="password" name="new" required autocomplete="new-password"></div>
        <p class="small muted" style="margin:0">修改后，其他设备上的登录会失效。</p>
        <button class="btn red" style="align-self:flex-start">修改密码</button></form>
      ${['super', 'admin', 'teacher'].includes(ME.role) ? '<div class="card" id="mfacard"></div>' : ''}
      ${['student', 'parent'].includes(ME.role) ? '<div class="card" id="packcard"></div>' : ''}</div>`;
  const mc = $('#mfacard'); if (mc) drawMfaCard(mc);
  const pc = $('#packcard'); if (pc) drawPackCard(pc);
  $('#logout').onclick = async () => { try { await api('/api/auth/logout', { method: 'POST' }); } catch { } toLogin(); };
  $('#prof').onsubmit = guard(async e => { e.preventDefault(); ME = await api('/api/auth/profile', { method: 'PATCH', json: Object.fromEntries(new FormData(e.target)) }); toast('已保存'); drawNav('account'); });
  $('#pw').onsubmit = guard(async e => {
    e.preventDefault(); await api('/api/auth/password', { method: 'POST', json: Object.fromEntries(new FormData(e.target)) });
    e.target.reset(); toast('密码已修改');
  });
});

/* ---------------------------------------------------------------- 数据备份（v1.1 T11）：平台管理员设置；平台管理员和单校部署的校长可以立即备份、恢复 */
const bkTime = ts => ts ? new Date(ts * 1000).toLocaleString() : '—';
const BK_KIND = { manual: '手动', scheduled: '定时', pre_restore: '恢复前自动' };
async function drawBackupCard(el, canConfigure) {
  let d; try { d = await api('/api/backup'); } catch { el.remove(); return; }
  const s = canConfigure ? await api('/api/platform/backup/settings') : null;
  const fmtSize = n => n > 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.round((n || 0) / 1024) + ' KB';
  el.innerHTML = `<h3 style="font-size:17px">数据备份 ${d.settings.enabled ? `<span class="pill ok">定时备份已开启</span>` : '<span class="pill">定时备份未开启</span>'}</h3>
    <p class="small muted">每次备份数据库快照和新增的图片（图片按内容去重，只传新增的），全部用备份密码加密后存到设置的位置。换服务器时用同一个备份密码即可恢复。</p>
    ${s ? `<form id="bkf" class="grid2" style="gap:10px;margin-bottom:10px">
      <div><label class="small"><input type="checkbox" name="enabled" ${s.enabled ? 'checked' : ''}> 开启定时备份</label></div>
      <div class="row" style="gap:6px"><select name="frequency">${[['hourly', '每小时'], ['daily', '每天'], ['weekly', '每周']].map(([k, t]) => `<option value="${k}" ${s.frequency === k ? 'selected' : ''}>${t}</option>`).join('')}</select>
        <input type="number" name="hour" min="0" max="23" value="${s.hour}" style="width:70px" title="每天几点"> 点 · 保留 <input type="number" name="keep" min="1" max="365" value="${s.keep}" style="width:70px"> 份</div>
      <div><label class="f">存储位置</label><select name="target">${[['local', '本地路径（另一块硬盘或挂载的网络盘）'], ['s3', 'S3 兼容对象存储（OSS / COS / MinIO 等）'], ['webdav', 'WebDAV（坚果云、群晖、Nextcloud 等）']].map(([k, t]) => `<option value="${k}" ${s.target === k ? 'selected' : ''}>${t}</option>`).join('')}</select></div>
      <div><label class="f">备份密码${s.has_backup_password ? '（已设置，留空不修改）' : ''}</label><input type="password" name="backup_password" autocomplete="new-password" placeholder="恢复时需要，请另外妥善保管"></div>
      <div data-t="local" class="full"><label class="f">本地路径</label><input name="local_path" value="${esc(s.local_path)}" placeholder="/mnt/backup/hongbi"></div>
      <div data-t="s3"><label class="f">接口地址</label><input name="s3_endpoint" value="${esc(s.s3_endpoint)}" placeholder="https://oss-cn-hangzhou.aliyuncs.com"></div>
      <div data-t="s3"><label class="f">区域</label><input name="s3_region" value="${esc(s.s3_region)}"></div>
      <div data-t="s3"><label class="f">存储桶</label><input name="s3_bucket" value="${esc(s.s3_bucket)}"></div>
      <div data-t="s3"><label class="f">目录前缀</label><input name="s3_prefix" value="${esc(s.s3_prefix)}"></div>
      <div data-t="s3"><label class="f">Access Key</label><input name="s3_access_key" value="${esc(s.s3_access_key)}"></div>
      <div data-t="s3"><label class="f">Secret Key${s.has_secret_key ? '（已保存，留空不修改）' : ''}</label><input type="password" name="secret_key" autocomplete="off"></div>
      <div data-t="webdav" class="full"><label class="f">WebDAV 地址</label><input name="webdav_url" value="${esc(s.webdav_url)}" placeholder="https://dav.jianguoyun.com/dav/hongbi"></div>
      <div data-t="webdav"><label class="f">用户名</label><input name="webdav_user" value="${esc(s.webdav_user)}"></div>
      <div data-t="webdav"><label class="f">密码${s.has_password ? '（已保存，留空不修改）' : ''}</label><input type="password" name="password" autocomplete="off"></div>
      <div class="full row" style="gap:6px"><button class="btn">保存设置</button><button type="button" class="btn ghost" id="bktest">测试存储位置</button><span class="small muted">密钥和密码加密保存。</span></div></form>` : ''}
    <div class="row" style="gap:6px;margin-bottom:8px"><button class="btn red sm" id="bkrun" ${d.configured ? '' : 'disabled title="请先由平台管理员设置存储位置和备份密码"'}>立即备份</button><button class="btn ghost sm" id="bksnap" ${d.configured ? '' : 'disabled'}>从备份恢复…</button></div>
    ${d.history.length ? `<div class="tbl-wrap"><table class="small"><tr><th>时间</th><th>方式</th><th>状态</th><th class="n">图片（新增）</th><th class="n">数据库</th><th>位置 / 原因</th></tr>
      ${d.history.map(b => `<tr><td>${bkTime(b.started_at)}</td><td>${BK_KIND[b.kind] || esc(b.kind)}</td><td>${b.status === 'done' ? '<span class="pill ok">成功</span>' : b.status === 'error' ? '<span class="pill red">失败</span>' : '<span class="pill">进行中</span>'}</td>
        <td class="n">${b.files_total || ''}${b.files_new ? `（+${b.files_new}）` : ''}</td><td class="n">${b.db_size ? fmtSize(b.db_size) : ''}</td><td class="muted">${esc(b.status === 'error' ? b.error : b.target || '')}</td></tr>`).join('')}</table></div>` : '<div class="small muted">还没有备份记录</div>'}`;
  const f = $('#bkf', el);
  if (f) {
    const sync = () => $$('[data-t]', f).forEach(x => x.style.display = x.dataset.t === f.target.value ? '' : 'none');
    f.target.onchange = sync; sync();
    f.onsubmit = guard(async e => { e.preventDefault(); const v = Object.fromEntries(new FormData(f)); v.enabled = f.enabled.checked; await api('/api/platform/backup/settings', { method: 'PUT', json: v }); toast('备份设置已保存'); drawBackupCard(el, canConfigure); });
    $('#bktest', el).onclick = guard(async () => { const r = await api('/api/platform/backup/test', { method: 'POST', json: {} }); toast('测试通过：' + r.target); });
  }
  $('#bkrun', el).onclick = guard(async () => { toast('正在备份…'); const r = await api('/api/backup/run', { method: 'POST', json: {} }); toast(`备份完成：图片 ${r.files_total} 个，新增 ${r.files_new} 个`); drawBackupCard(el, canConfigure); });
  $('#bksnap', el).onclick = guard(async () => {
    const list = await api('/api/backup/snapshots');
    if (!list.length) return toast('存储位置上还没有备份', true);
    modal(`<h2>从备份恢复</h2><p class="small" style="margin:0;color:var(--red)">恢复会把全部数据退回到所选时间点，之后产生的成绩、答卷等都会丢失。恢复前系统会先自动备份一次当前数据。</p>
      <label class="f">选择备份</label><select name="stamp">${list.map(x => `<option value="${esc(x.stamp)}">${bkTime(x.created_at)} · ${BK_KIND[x.kind] || x.kind} · 图片 ${x.files} 个</option>`).join('')}</select>
      <label class="f">请输入“确认恢复”</label><input name="confirm" required>`,
      async v => { toast('正在恢复，请不要关闭页面…'); const r = await api('/api/backup/restore', { method: 'POST', json: v }); alert(`恢复完成。恢复前的数据已备份（${r.pre_backup}）。${r.note || ''}\n页面将重新加载。`); location.reload(); });
  });
}
