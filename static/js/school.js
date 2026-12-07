/* 学校管理员：学校概览、班级管理、学生与家长、教师管理、模型用量、操作日志 */
const fmtT = ts => ts ? new Date(ts * 1000).toLocaleString() : '—';
const rateBar = r => r == null ? '<span class="muted small">暂无</span>' : `<div class="row" style="flex-wrap:nowrap"><div class="bar ${r >= .8 ? 'ok' : ''}" style="flex:1"><i style="width:${r * 100}%"></i></div><span class="small">${pct(r)}</span></div>`;

function formatStaffRoles(roles) {
  if (!roles || !roles.length) return '';
  return roles.map(r => {
    const label = STAFF_ROLE_NAME[r.role_type] || r.role_type;
    const scope = [r.division, r.grade, r.subject].filter(Boolean).join('·');
    const cls = r.role_type === 'principal' ? 'ink' : r.role_type === 'division_head' ? 'red' : 'warn';
    return `<span class="pill ${cls}">${esc(label)}${scope ? ' · ' + esc(scope) : ''}</span>`;
  }).join(' ');
}

/* 阅卷改造（v1.1 T9）：升级前 AI 主观题分数的处理 + AI 参考分偏差，校长可见 */
const QTYPE_S = { choice: '单选', multi: '多选', fill: '填空', solve: '解答' };
async function renderScoringCard() {
  const el = $('#scoringcard'); if (!el) return;
  const r = await api('/api/school/scoring'), L = r.legacy, D = r.deviation;
  const ovs = r.models.filter(m => m.region === 'overseas').map(m => m.name), none = r.no_overseas_ai && !(r.usable.grade || []).length;
  el.innerHTML = `<div class="card" style="margin-bottom:14px"><h3 style="font-size:16px;margin-bottom:4px">AI 与阅卷</h3>
    <div class="small muted" style="margin-bottom:8px">本校规则：AI 不给主观题打分，正式分数由老师打；开启双评的考试，AI 只给参考分。</div>
    <div class="paper small" style="padding:10px 12px;margin-bottom:10px"><label><input type="checkbox" id="noovs" ${r.no_overseas_ai ? 'checked' : ''}> <b>不使用境外模型</b></label>
      <span class="muted">打开后，本校的批改、解题不会调用标为“境外”的模型${ovs.length ? `（当前平台的境外模型：${ovs.map(esc).join('、')}）` : ''}；只剩境外模型时按 AI 不可用处理（主观题照常由老师打分，客观题按离线方式判分）。</span>
      ${none ? '<div style="color:var(--red);margin-top:4px">当前没有可用的国内或本地批改模型，本校处于离线批改状态。</div>' : ''}</div>
    ${L.ai_legacy || L.ai_pending ? `<div class="paper small" style="padding:10px 12px;margin-bottom:10px">
      <b>升级前的 AI 主观题分数</b>：已发布的 ${L.ai_legacy} 道题保持原样（标记为“升级前分数”）；未发布、未复核的 ${L.ai_pending} 道题等待老师确认。
      ${L.ai_pending ? `<div class="row" style="margin-top:6px">老师可以在复核页逐题“确认这个分数”，也可以全部清空，让老师重新打分（AI 分数保留为参考分）。<button class="btn ghost sm" id="clearpend" style="color:var(--red)">清空 ${L.ai_pending} 道待确认的 AI 分数</button></div>` : ''}</div>` : ''}
    ${D.overall.n ? `<b class="small">AI 参考分偏差（老师已打分的 ${D.overall.n} 道主观题）</b>
      <div class="tbl-wrap"><table class="small"><tr><th>学科</th><th>题型</th><th class="n">题数</th><th class="n">完全一致</th><th class="n">±1 分以内</th><th class="n">平均绝对偏差</th><th class="n">平均偏差（AI−老师）</th></tr>
      ${D.by_subject_type.map(x => `<tr><td>${esc(x.subject)}</td><td>${QTYPE_S[x.qtype] || esc(x.qtype)}</td><td class="n">${x.n}</td><td class="n">${pct(x.agree_rate)}</td><td class="n">${pct(x.within_1)}</td><td class="n">${fmt(x.mean_abs)}</td><td class="n">${x.bias > 0 ? '+' : ''}${fmt(x.bias)}</td></tr>`).join('')}</table></div>` : ''}</div>`;
  $('#noovs').onchange = guard(async ev => { await api('/api/school/ai-settings', { method: 'PUT', json: { no_overseas_ai: ev.target.checked } }); toast(ev.target.checked ? '已设置：不使用境外模型' : '已允许使用境外模型'); renderScoringCard(); });
  const b = $('#clearpend'); if (b) b.onclick = guard(async () => {
    if (!confirm(`清空 ${L.ai_pending} 道未发布主观题的升级前 AI 分数？这些题会变成“待老师打分”，AI 分数保留为参考分。`)) return;
    const x = await api('/api/school/scoring/clear-pending', { method: 'POST' }); toast(`已清空 ${x.cleared} 道题，等待老师打分`); renderScoringCard();
  });
}

/* ---------------------------------------------------------------- 学校概览 */
let OVF = { term_id: '', days: '', division: '', grade: '', subject: '' };
async function renderSchool() {
  const d = await api('/api/school/overview?' + new URLSearchParams(OVF));
  const t = d.todo;
  const canMgr = !!d.can_manage_classes;
  const todos = [
    [t.unassigned, `${t.unassigned} 名学生未分班`, '#/students?class=none'],
    [t.orphan_exams, `${t.orphan_exams} 场考试待接手（出卷老师已离职或调离），需要指定负责老师`, '#/exams'],
    [canMgr ? t.classes_without_head : 0, `${t.classes_without_head} 个班级没有在职班主任`, '#/classes'],
    [canMgr ? t.classes_without_teacher : 0, `${t.classes_without_teacher} 个班级还没有任课教师`, '#/classes'],
    [t.to_review, `${t.to_review} 份答卷待教师复核`, '#/exams'],
    [t.failed, `${t.failed} 份答卷批改失败`, '#/exams'],
  ].filter(x => x[0]);
  main.innerHTML = `<div class="head"><h1>${esc(d.school.name)}</h1><span class="pill ink">${esc(STAFF_ROLE_NAME[d.scope_level] || '学校管理')}</span>${CAN_TEACH() ? '<span class="pill ok">兼任教师</span>' : ''}</div>
    <div class="kpis" style="margin-bottom:14px">${[['班级', d.classes.length], ['教师', d.teachers], ['学生', d.students], ['已注册学生', d.student_accounts], ['已绑定家长', d.parents], ['考试', d.exam_count]].map(([k, v]) => `<div class="kpi"><b>${v}</b><span>${k}</span></div>`).join('')}</div>
    ${todos.length ? `<div class="card" style="margin-bottom:14px;background:#fff7e6"><b>待处理</b><div class="row" style="margin-top:6px">${todos.map(([, txt, href]) => `<a class="pill warn" href="${href}" style="text-decoration:none">${txt} →</a>`).join('')}</div></div>` : ''}
    ${d.can_manage_school ? `<div class="card" style="margin-bottom:14px"><div class="row"><div style="flex:1;min-width:240px"><b>教师邀请码</b><div class="small muted">发给本校教师自助注册用；也可以在“教师与负责人”里直接创建账号。码泄露时点“重置”，旧码立即失效。</div></div>
      <span class="code">${esc(d.school.teacher_code)}</span>${copyBtn(d.school.teacher_code)}<button class="btn ghost sm" id="reset">重置</button></div></div>` : ''}
    <form class="card row" id="ovf" style="margin-bottom:14px;gap:10px"><b style="margin-right:4px">成绩统计</b>
      ${(d.terms || []).length ? `<select name="term_id"><option value="">全部学期</option>${d.terms.map(t => `<option value="${t.id}" ${String(OVF.term_id) === String(t.id) ? 'selected' : ''}>${esc(t.name)}${t.is_current ? '（当前）' : ''}</option>`).join('')}</select>` : ''}
      <select name="days"><option value="">全部时间</option>${[[30, '近 30 天'], [90, '近 90 天'], [180, '近半年'], [365, '近一年']].map(([v, l]) => `<option value="${v}" ${+OVF.days === v ? 'selected' : ''}>${l}</option>`).join('')}</select>
      ${d.divisions.length > 1 ? `<select name="division"><option value="">全部学部</option>${d.divisions.map(g => `<option ${OVF.division === g ? 'selected' : ''}>${esc(g)}</option>`).join('')}</select>` : ''}
      <select name="grade"><option value="">全部年级</option>${d.grades.map(g => `<option ${OVF.grade === g ? 'selected' : ''}>${esc(g)}</option>`).join('')}</select>
      <select name="subject"><option value="">全部学科</option>${d.subjects.map(g => `<option ${OVF.subject === g ? 'selected' : ''}>${esc(g)}</option>`).join('')}</select>
      <span style="margin-left:auto" class="row"><span class="small muted">平均得分率（按 ${d.graded} 份答卷加权）</span><b style="font-size:22px;color:var(--red)">${pct(d.avg_rate)}</b>
        <button type="button" class="btn alt sm" id="expcsv">导出成绩汇总 CSV</button></span></form>
    ${(d.by_division || []).length > 1 ? `<div class="card" style="margin-bottom:14px"><h3 style="font-size:16px;margin-bottom:10px">学部横向对比</h3>
      <div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr))">${d.by_division.map(dv => `<div class="paper" style="padding:12px 14px">
        <div class="row" style="margin-bottom:6px"><b>${esc(dv.division)}</b><span class="small muted" style="margin-left:auto">${dv.classes} 班 · ${dv.students} 人</span></div>
        <div style="margin-bottom:6px">${rateBar(dv.rate)}</div>
        <div class="small muted">答卷 ${dv.graded} 份 · 及格率 ${pct(dv.pass_rate)} · 优秀率 ${pct(dv.excellent_rate)}</div></div>`).join('')}</div></div>` : ''}
    ${(d.by_grade || []).length > 1 ? `<div class="card" style="margin-bottom:14px"><h3 style="font-size:16px;margin-bottom:8px">年级横向对比</h3>
      <div class="tbl-wrap"><table><tr><th>学部 / 年级</th><th class="n">班级数</th><th class="n">学生数</th><th class="n">答卷数</th><th style="width:28%">平均得分率</th><th class="n">及格率</th><th class="n">优秀率</th></tr>
      ${d.by_grade.map(g => `<tr><td>${g.division ? `<span class="pill">${esc(g.division)}</span> ` : ''}<b>${esc(g.grade)}</b></td><td class="n">${g.classes}</td><td class="n">${g.students}</td><td class="n">${g.graded}</td>
        <td>${rateBar(g.rate)}</td><td class="n">${pct(g.pass_rate)}</td><td class="n">${pct(g.excellent_rate)}</td></tr>`).join('')}</table></div></div>` : ''}
    <div id="scoringcard"></div>
    <div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr))">
      <div class="card"><div class="row" style="margin-bottom:8px"><h3 style="font-size:16px;margin-right:auto">各班成绩</h3>${d.archived_classes ? `<a class="small muted" href="#/classes">含 ${d.archived_classes} 个已归档/毕业班 →</a>` : ''}</div>
        ${d.snapshot_uncertain ? `<div class="small muted" style="margin:-4px 0 8px">说明：升级前的 ${d.snapshot_uncertain} 份答卷查不到学生当时所在的班级（没有学籍履历），按学生现在的班级统计。</div>` : ''}${d.classes.length ? `<div class="tbl-wrap"><table><tr><th>班级</th><th class="n">学生</th><th class="n">答卷</th><th style="width:38%">平均得分率</th><th></th></tr>
        ${d.classes.map(c => `<tr><td>${esc(c.name)}<div class="small muted">${esc([c.division, c.grade].filter(Boolean).join(' · '))}</div></td><td class="n">${c.students}</td><td class="n">${c.graded}</td><td>${rateBar(c.rate)}</td>
        <td class="n"><a class="btn ghost sm" href="#/class/${c.id}">查看</a></td></tr>`).join('')}</table></div>` : '<div class="muted">暂无管辖班级</div>'}</div>
      <div class="card"><h3 style="font-size:16px;margin-bottom:8px">近期考试</h3>${d.recent_exams.length ? `<div class="tbl-wrap"><table><tr><th>考试</th><th>教师</th><th class="n">已批改</th><th class="n">待复核</th><th class="n">得分率</th></tr>
        ${d.recent_exams.map(e => `<tr><td><a href="#/exam/${e.id}/stats">${esc(e.title)}</a><div class="small muted">${esc(e.subject || '')} · ${fmtDate(e.created_at)}</div></td>
          <td>${esc(e.teacher || '')}${e.teacher_status && e.teacher_status !== 'active' ? ' <span class="pill red">已停用</span>' : ''}</td><td class="n">${e.graded}</td><td class="n">${e.review || ''}</td><td class="n">${pct(e.rate)}</td></tr>`).join('')}</table></div>` : '<div class="muted">暂无</div>'}</div></div>`;
  if (d.is_principal) renderScoringCard();
  if (d.can_backup) { const bk = document.createElement('div'); bk.className = 'card'; bk.style.marginTop = '14px'; main.appendChild(bk); drawBackupCard(bk, false); }
  const rst = $('#reset'); if (rst) rst.onclick = guard(async () => { if (!confirm('重置教师邀请码？旧码立即失效，已注册的教师不受影响。')) return; await api('/api/school/teacher-code/reset', { method: 'POST' }); toast('已重置'); renderSchool(); });
  $('#ovf').onchange = e => { OVF = { term_id: '', days: '', division: '', grade: '', subject: '', ...Object.fromEntries(new FormData(e.currentTarget)) }; renderSchool(); };
  $('#expcsv').onclick = () => download('/api/school/scores.csv?' + new URLSearchParams(OVF), `${d.school.name}_成绩汇总.csv`);
}

/* ---------------------------------------------------------------- 班级管理 */
let CLS_ARCH = '0';
async function renderClasses() {
  const canMgr = CAN_MANAGE_CLASSES();
  const [list, allTeachers] = await Promise.all([api(`/api/school/classes?archived=${CLS_ARCH}`), canMgr ? api('/api/school/teachers') : Promise.resolve([])]);
  const activeTeachers = allTeachers.filter(t => t.status === 'active' && (t.role === 'teacher' || t.can_teach));
  const divChoices = CAN_MANAGE_SCHOOL() ? DIVISIONS : (ME.manage_divisions || []);
  main.innerHTML = `<div class="head"><h1>${canMgr ? '班级管理' : '本年级班级'}</h1>
    <div class="row" id="archtab" style="gap:4px">
      <button type="button" class="btn ${CLS_ARCH === '0' ? '' : 'ghost'} sm" data-arch="0">在读班级</button>
      <button type="button" class="btn ${CLS_ARCH === '1' ? '' : 'ghost'} sm" data-arch="1">已归档 / 毕业</button>
    </div>
    ${canMgr ? '<button class="btn alt sm" id="promote">学年升学结转</button><button class="btn ghost sm" id="undopromote">撤销上次结转</button><button class="btn red" id="new">＋ 新建班级</button>' : '<span class="small muted">年级负责人只读视图</span>'}</div>
    <div class="card" style="padding:6px 12px">${list.length ? `<div class="tbl-wrap"><table><tr><th>班级</th><th>${MULTI_DIV() ? '学部 / 年级' : '年级'}</th><th>班主任</th>${canMgr ? '<th>班级邀请码</th>' : ''}<th>任课教师</th><th class="n">学生</th><th class="n">已注册</th><th></th></tr>
    ${list.map(c => `<tr><td><b>${esc(c.name)}</b>${c.strict_roster ? ' <span class="pill ok" title="仅允许预导入名单内学生自助注册">仅限名单</span>' : ''}${c.archived ? ' <span class="pill">已归档</span>' : ''}</td><td>${divPill(c.division)}${esc(c.grade) || '<span class="muted">—</span>'}</td>
      <td>${c.head_teacher ? `<span class="pill red">班主任</span> ${esc(c.head_teacher.name)}${c.head_teacher.status !== 'active' ? ' <span class="pill red">已停用</span>' : ''}` : '<span class="pill warn">未指定</span>'}</td>
      ${canMgr ? `<td><span class="code sm">${esc(c.invite_code)}</span> ${copyBtn(c.invite_code)} <button class="btn ghost sm" data-reset="${c.id}">重置</button></td>` : ''}
      <td class="small">${c.teachers.map(t => `${esc(t.name)}${t.is_head ? '（班主任' + (t.subject ? '·' + esc(t.subject) : '') + '）' : (t.subject ? `（${esc(t.subject)}）` : '')}${t.status !== 'active' ? ' <span class="pill red">已停用</span>' : ''}`).join('、') || '<span class="pill warn">未分配</span>'}</td>
      <td class="n">${c.students}</td><td class="n">${c.registered}</td>
      <td class="n" style="white-space:nowrap"><a class="btn sm" href="#/class/${c.id}">${canMgr ? '学生与家长' : '查看名单'}</a>${canMgr ? ` <button class="btn ghost sm" data-edit="${c.id}">修改</button> <button class="btn ghost sm" data-arch-tog="${c.id}">${c.archived ? '恢复' : '归档'}</button> <button class="btn ghost sm" data-del="${c.id}">删除</button>` : ''}</td></tr>`).join('')}</table></div>`
    : `<div class="empty"><b>${CLS_ARCH === '1' ? '暂无已归档或毕业班级' : '还没有班级'}</b></div>`}</div>
    <p class="small muted">本校（${esc(ORG?.edu_system_name || '')}）开设：${esc(DIVISIONS.join('、') || '—')}。每个班级按年级归属学部，最多指定 1 位班主任；每学年可用「学年升学结转」把各年级升入下一年级，各学部最高年级自动毕业归档（历史成绩完整保留）。</p>`;
  $('#archtab').onclick = ev => { const v = ev.target.dataset.arch; if (!v) return; CLS_ARCH = v; renderClasses(); };
  if (!canMgr) return;
  const form = (c = {}, withHead = false) => `<div class="grid2"><div><label class="f">班级名称</label><input type="text" name="name" required value="${esc(c.name || '')}" placeholder="如 高三（2）班"></div>
    <div><label class="f">年级</label><select name="grade_no">${gradeOptions(c.grade_no, CAN_MANAGE_SCHOOL() ? null : divChoices, !c.grade_no && c.grade ? c.grade : '')}</select></div>
    <div ${MULTI_DIV() ? '' : 'hidden'}><label class="f">学部（不设年级时选择，如兴趣班）</label><select name="division">${CAN_MANAGE_SCHOOL() ? '<option value="">— 按年级确定 —</option>' : ''}${divChoices.map(dv => `<option value="${esc(dv)}" ${c.division === dv ? 'selected' : ''}>${esc(dv)}</option>`).join('')}</select></div></div>
    <label class="small"><input type="checkbox" name="strict_roster" ${c.strict_roster ? 'checked' : ''}> 仅允许预导入名单内学生自助注册（防陌生人凭班级码冒名建档）</label>
    ${withHead ? `<div><label class="f">班主任（每班最多 1 位，指派新班主任自动替换原班主任）</label><select name="head_teacher_id"><option value="">— 暂不指定 —</option>${activeTeachers.map(t => `<option value="${t.id}" ${c.head_teacher?.id === t.id ? 'selected' : ''}>${esc(t.name)}（${esc(t.login)}）</option>`).join('')}</select></div>
    <label class="small"><input type="checkbox" name="old_head_leave"> 更换时原班主任完全离开本班（不勾选则保留他在本班的学科任课，只交出班主任权限）</label>` : ''}`;
  // 选了年级时学部由年级决定，不再提交学部；保持原样时不提交年级
  const gradeJson = d => d.grade_no === 'keep' ? { division: d.division } : d.grade_no ? { grade_no: +d.grade_no } : { grade: '', division: d.division };
  $('#new').onclick = () => modal(`<h2>新建班级</h2>${form()}`, async (d, f) => {
    await api('/api/school/classes', { method: 'POST', json: { name: d.name, ...gradeJson(d), strict_roster: !!f.elements.strict_roster?.checked } });
    toast('已创建'); renderClasses();
  });
  const warnBox = w => w ? `<div class="card small" style="background:var(--warnsoft);padding:10px 12px">${esc(w)}<label style="display:block;margin-top:6px"><input type="checkbox" name="force"> 我确认要再次执行（强制执行）</label></div>` : '';
  const up = $('#undopromote'); if (up) up.onclick = guard(async () => {
    if (!confirm('撤销最近一次升学结转？班级名称、年级和归档状态会恢复到结转前；结转后被手动改过的班级不会改动。')) return;
    const r = await api('/api/school/classes/promote/undo', { method: 'POST', json: {} });
    toast(`已撤销 ${r.grad_year} 学年结转，恢复 ${r.restored} 个班级${r.changed.length ? `；${r.changed.length} 个班级结转后被修改过，未恢复：${r.changed.join('、')}` : ''}`);
    renderClasses();
  });
  $('#promote').onclick = guard(async () => {
    const year = String(new Date().getFullYear());
    const initDiv = CAN_MANAGE_SCHOOL() ? '' : (divChoices[0] || '');
    const preview = await api('/api/school/classes/promote', { method: 'POST', json: { dry_run: true, division: initDiv, grad_year: year } });
    const renderPlan = pl => pl.length ? `<div class="tbl-wrap" style="max-height:280px;overflow:auto"><table class="small"><tr><th>原班级</th><th>动作</th><th>结转后</th></tr>
      ${pl.map(x => `<tr><td>${esc(x.old_name)} <span class="muted">${esc(x.old_grade || '未标年级')}</span></td>
        <td>${x.action === 'promote' ? '<span class="pill ok">升入下一年级</span>' : x.action === 'advance' ? `<span class="pill ok">直升${esc(x.new_division || '下一学部')}</span>` : x.action === 'archive' ? '<span class="pill warn">毕业归档</span>' : '<span class="pill">跳过</span>'}</td>
        <td><b>${esc(x.new_name)}</b> <span class="muted">${esc(x.new_grade)}</span></td></tr>`).join('')}</table></div>` : '<div class="muted small">当前范围没有可结转的在读班级</div>';
    const m = modal(`<h2>学年升学结转</h2>
      <p class="small muted" style="margin:0">各年级升入下一年级；各学部最高年级（${esc(ORG ? ORG.divisions.map(dv => dv.name + ORG.grades.find(g => g.grade_no === dv.grade_max).name).join('、') : '')}）冠届次并毕业归档，学生与历史成绩全部保留。</p>
      ${DIVISIONS.length > 1 ? '<label class="small"><input type="checkbox" name="continue_next"> 学部最高年级整班直升本校下一学部（如初中毕业年级 → 高一），不毕业</label>' : ''}
      <div class="grid2">
        <div ${MULTI_DIV() ? '' : 'hidden'}><label class="f">范围学部</label><select name="division">${CAN_MANAGE_SCHOOL() ? '<option value="">全校全部学部</option>' : ''}${divChoices.map(dv => `<option value="${esc(dv)}" ${initDiv === dv ? 'selected' : ''}>${esc(dv)}</option>`).join('')}</select></div>
        <div><label class="f">毕业届次年份</label><input type="text" name="grad_year" value="${esc(year)}" required></div>
      </div>
      <div id="pplan">${renderPlan(preview.plan)}</div>
      <div class="small muted" id="psum">预计升学 <b>${preview.promoted}</b> 班，毕业归档 <b>${preview.archived}</b> 班，跳过 ${preview.skipped} 班。</div>
      <div id="pwarn">${warnBox(preview.warning)}</div>`,
      async (d, f) => {
        if (!confirm('确定执行升学结转？执行后可以用“撤销上次结转”恢复。')) return false;
        const r = await api('/api/school/classes/promote', { method: 'POST', json: { dry_run: false, division: d.division, grad_year: d.grad_year, continue_next: !!f.elements.continue_next?.checked, force: !!f.elements.force?.checked } });
        toast(`结转完成：升学 ${r.promoted} 班${r.advanced ? `（直升 ${r.advanced} 班）` : ''}，毕业归档 ${r.archived} 班`);
        renderClasses();
      }, { wide: true });
    const reloadPrev = guard(async () => {
      const f = $('form', m);
      const pv = await api('/api/school/classes/promote', { method: 'POST', json: { dry_run: true, division: f.elements.division.value, grad_year: f.elements.grad_year.value, continue_next: !!f.elements.continue_next?.checked } });
      $('#pplan', m).innerHTML = renderPlan(pv.plan);
      $('#psum', m).innerHTML = `预计升学 <b>${pv.promoted}</b> 班，毕业归档 <b>${pv.archived}</b> 班，跳过 ${pv.skipped} 班。`;
      $('#pwarn', m).innerHTML = warnBox(pv.warning);
    });
    $('select[name=division]', m).onchange = reloadPrev;
    $('input[name=grad_year]', m).onchange = reloadPrev;
    const cn = $('input[name=continue_next]', m); if (cn) cn.onchange = reloadPrev;
  });
  main.onclick = guard(async ev => {
    const t = ev.target, c = list.find(x => x.id === +(t.dataset.reset || t.dataset.edit || t.dataset.del || t.dataset.archTog));
    if (!c) return;
    if (t.dataset.reset && confirm(`重置 ${c.name} 的班级邀请码？旧码立即失效。`)) { await api(`/api/school/classes/${c.id}`, { method: 'PATCH', json: { reset_code: true } }); toast('已重置'); renderClasses(); }
    if (t.dataset.archTog && confirm(c.archived ? `将 ${c.name} 恢复为在读班级？` : `将 ${c.name} 归档（毕业）？历史成绩仍完整保留。`)) {
      await api(`/api/school/classes/${c.id}`, { method: 'PATCH', json: { archived: !c.archived } }); toast(c.archived ? '已恢复' : '已归档'); renderClasses();
    }
    if (t.dataset.edit) modal(`<h2>修改班级</h2>${form(c, true)}`, async (d, f) => {
      await api(`/api/school/classes/${c.id}`, { method: 'PATCH', json: { name: d.name, ...gradeJson(d), strict_roster: !!f.elements.strict_roster?.checked, head_teacher_id: d.head_teacher_id ? +d.head_teacher_id : null, old_head_action: f.elements.old_head_leave?.checked ? 'leave' : '' } });
      toast('已保存'); renderClasses();
    });
    if (t.dataset.del) {
      if (!c.students) { if (confirm(`删除空班级 ${c.name}？`)) { await api(`/api/school/classes/${c.id}`, { method: 'DELETE' }); toast('已删除'); renderClasses(); } return; }
      const others = list.filter(x => x.id !== c.id);
      if (!others.length) return toast(`${c.name} 还有 ${c.students} 名学生，请先新建一个班级用来接收他们`, true);
      modal(`<h2>删除 ${esc(c.name)}</h2><p class="small" style="margin:0">这个班还有 <b>${c.students}</b> 名学生。删除前需要把他们转到另一个班级，他们的成绩和家长绑定都会保留。</p>
        <div><label class="f">转入班级</label><select name="move_to" required>${others.map(o => `<option value="${o.id}">${esc(o.name)}</option>`).join('')}</select></div>
        <p class="small muted" style="margin:0">任课教师与该班的关系会一并删除。旧考试里的这个班级会显示为“已删除的班级”。</p>`,
        async d => { const r = await api(`/api/school/classes/${c.id}`, { method: 'DELETE', json: d }); toast(`已删除，${r.moved} 名学生已转班`); renderClasses(); });
    }
  });
}

/* 管理员打开班级页：复用教师端班级页（学生名单、绑定码、导入），再加上“家长绑定情况” */
async function renderAdminClass(id) {
  const refresh = () => renderAdminClass(id);
  await renderClass(id, refresh);
  const rows = await api(`/api/school/classes/${id}/students`);
  const withParents = rows.filter(r => r.parent_list.length);
  const box = document.createElement('div'); box.className = 'card'; box.style.marginTop = '14px';
  box.innerHTML = `<div class="row"><h3 style="font-size:16px;margin-right:auto">家长绑定情况</h3><a class="btn ghost sm" href="#/students?class=${id}">在“学生与家长”里管理本班 →</a></div>
    ${withParents.length ? `<table><tr><th>学生</th><th>家长</th><th>关系</th><th>手机</th><th></th></tr>
    ${withParents.flatMap(r => r.parent_list.map(p => `<tr><td>${esc(r.name)}</td><td>${esc(p.name)}</td><td>${esc(p.relation)}</td><td>${esc(p.phone || '')}</td>
      <td class="n"><button class="btn ghost sm" data-unlink="${r.id}:${p.id}">解除绑定</button></td></tr>`)).join('')}</table>` : '<div class="muted small" style="margin-top:6px">本班还没有家长绑定</div>'}`;
  main.appendChild(box);
  box.onclick = guard(async ev => {
    const v = ev.target.dataset.unlink; if (!v || !confirm('解除这名家长与学生的绑定？')) return;
    const [student_id, parent_id] = v.split(':').map(Number);
    await api('/api/school/parent-links/delete', { method: 'POST', json: { student_id, parent_id } }); toast('已解除'); refresh();
  });
}

/* ---------------------------------------------------------------- 学生与家长 */
let SQ = { q: '', class_id: '', registered: '', status: '', enroll_status: '', archived: '', page: 1 };
async function renderStudents(params) {
  const hashQ = new URLSearchParams(location.hash.split('?')[1] || '');
  if (hashQ.has('class')) { SQ = { ...SQ, class_id: hashQ.get('class'), page: 1 }; history.replaceState(null, '', '#/students'); }
  const [classes, d] = await Promise.all([api('/api/school/classes'), api('/api/school/students?' + new URLSearchParams(SQ))]);
  const pages = Math.max(1, Math.ceil(d.total / d.size));
  const clsOpts = sel => classes.map(c => `<option value="${c.id}" ${String(sel) === String(c.id) ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
  const canMgr = !!d.can_manage;
  main.innerHTML = `<div class="head"><h1>${canMgr ? '学生与家长' : '本年级学生'}</h1><span class="small muted">${canMgr ? '所辖范围内的学生档案、学生账号与家长绑定' : '只读视图：可点击查看学生全科档案'}</span>
    <button class="btn alt sm" id="csv">导出名单</button>${d.rows.some(r => r.id_masked) ? '<button class="btn alt sm" id="csvfull" title="含完整证件号，导出动作记入操作日志">导出（含完整证件号）</button>' : ''}
    ${canMgr ? '<button class="btn red" id="new">＋ 新增学生</button>' : ''}</div>
    ${d.unassigned ? `<div class="card" style="margin-bottom:14px;background:#fff7e6"><b>${d.unassigned} 名学生还没有班级</b>（班级被删除前的旧数据，或导入时未分班）。<a href="javascript:void 0" id="showun">只看未分班学生</a>，勾选后批量转入班级。</div>` : ''}
    <form class="card row" id="sf" style="margin-bottom:14px;gap:10px">
      <input type="text" name="q" placeholder="学号 / 姓名 / 登录名" value="${esc(SQ.q)}" style="flex:1;min-width:160px">
      <select name="class_id"><option value="">全部班级</option>${CAN_MANAGE_SCHOOL() ? `<option value="none" ${SQ.class_id === 'none' ? 'selected' : ''}>未分班</option>` : ''}${clsOpts(SQ.class_id)}</select>
      <select name="registered"><option value="">注册状态</option><option value="1" ${SQ.registered === '1' ? 'selected' : ''}>已注册</option><option value="0" ${SQ.registered === '0' ? 'selected' : ''}>未注册</option></select>
      <select name="status"><option value="">账号状态</option><option value="disabled" ${SQ.status === 'disabled' ? 'selected' : ''}>已停用</option></select>
      <select name="enroll_status"><option value="">全部学籍</option><option value="active" ${SQ.enroll_status === 'active' ? 'selected' : ''}>在读</option><option value="withdrawn" ${SQ.enroll_status === 'withdrawn' ? 'selected' : ''}>退学</option><option value="graduated" ${SQ.enroll_status === 'graduated' ? 'selected' : ''}>毕业</option></select>
      <select name="archived"><option value="">未归档</option><option value="1" ${SQ.archived === '1' ? 'selected' : ''}>已归档</option><option value="all" ${SQ.archived === 'all' ? 'selected' : ''}>全部（含归档）</option></select>
      <button class="btn">筛选</button></form>
    <div class="card" style="padding:6px 12px">${d.rows.length ? `${canMgr ? `<div class="row small" style="padding:6px 0;gap:8px"><label><input type="checkbox" id="all"> 全选本页</label>
        <span class="muted" id="selcount">未选择</span><select id="moveto"><option value="">批量转入班级…</option>${clsOpts('')}</select></div>` : ''}
      <table><tr>${canMgr ? '<th></th>' : ''}<th>学号</th><th>姓名</th><th>班级</th><th>证件 / 届别</th><th>学生账号</th><th>家长</th>${canMgr ? '<th>家长绑定码</th>' : ''}<th class="n">答卷</th><th></th></tr>
      ${d.rows.map(s => `<tr>${canMgr ? `<td><input type="checkbox" data-sel="${s.id}"></td>` : ''}<td>${esc(s.student_no)}</td><td><b>${esc(s.name)}</b>${s.enroll_status && s.enroll_status !== 'active' ? ` <span class="pill warn">${esc(ENROLL_LABEL[s.enroll_status] || s.enroll_status)}</span>` : ''}${s.archived_at ? ' <span class="pill" title="学生不能登录，家长看不到">已归档</span>' : ''}</td>
        <td>${s.class_name ? `${divPill(s.division)}${esc(s.class_name)}` : '<span class="pill warn">未分班</span>'}</td>
        <td class="small">${s.id_masked ? `${esc(s.id_masked)} <a href="javascript:void 0" data-idv="${s.id}" title="查看完整号码（写操作日志）">查看</a>` : (s.has_id_no ? '已登记' : '<span class="muted">未登记</span>')}
          <div class="muted">${s.cohort ? s.cohort + '届' : ''}${s.category && s.category !== 'regular' ? ' · ' + (CATEGORY_TXT[s.category] || '') : ''}${(s.former_nos || []).length ? ` · 曾用学号 ${esc(s.former_nos.join('、'))}` : ''}</div></td>
        <td>${s.user_id ? `${s.account_status === 'active' ? '<span class="pill ok">正常</span>' : '<span class="pill red">已停用</span>'} <span class="small muted">${esc(s.login)}</span><div class="small muted">最近登录 ${fmtT(s.last_login)}</div>` : '<span class="pill">未注册</span>'}</td>
        <td class="small">${s.parents.map(p => `${esc(p.name)}（${esc(p.relation)}）${p.is_primary ? '<span class="pill ok" title="主联系人：优先接收重要通知">主</span>' : ''}${p.phone ? ' ' + esc(p.phone) : ''}${canMgr ? `${p.is_primary || s.parents.length < 2 ? '' : ` <a href="javascript:void 0" data-prim="${s.id}:${p.id}" title="设为主联系人">设为主</a>`} <a href="javascript:void 0" data-unlink="${s.id}:${p.id}" title="解除绑定">×</a>` : ''}`).join('<br>') || '<span class="muted">—</span>'}</td>
        ${canMgr ? `<td><span class="code sm">${esc(s.bind_code)}</span></td>` : ''}<td class="n">${s.exams}</td>
        <td class="n" style="white-space:nowrap">${canMgr ? `<button class="btn ghost sm" data-edit="${s.id}">编辑</button> <button class="btn ghost sm" data-more="${s.id}">更多</button>` : `<a class="btn ghost sm" href="#/student/${s.id}">学情档案</a>`}</td></tr>`).join('')}</table>`
      : '<div class="empty">没有符合条件的学生</div>'}</div>
    <div class="row" style="justify-content:space-between;margin-top:10px"><span class="small muted">共 ${d.total} 名学生</span>
      <span class="row"><button class="btn ghost sm" id="prev" ${SQ.page <= 1 ? 'disabled' : ''}>上一页</button><span class="small">${SQ.page} / ${pages}</span><button class="btn ghost sm" id="next" ${SQ.page >= pages ? 'disabled' : ''}>下一页</button></span></div>`;
  const reload = () => renderStudents();
  $('#sf').onsubmit = e => { e.preventDefault(); SQ = { ...Object.fromEntries(new FormData(e.target)), page: 1 }; reload(); };
  $('#prev').onclick = () => { SQ.page--; reload(); };
  $('#next').onclick = () => { SQ.page++; reload(); };
  const un = $('#showun'); if (un) un.onclick = () => { SQ = { q: '', class_id: 'none', registered: '', status: '', page: 1 }; reload(); };
  const csvq = full => '/api/school/students.csv?' + new URLSearchParams({ class_id: /^\d+$/.test(SQ.class_id || '') ? SQ.class_id : '', enroll_status: SQ.enroll_status || '', ...(full ? { include_id: 1 } : {}) });
  $('#csv').onclick = () => download(csvq(false), 'students.csv');
  const cf = $('#csvfull'); if (cf) cf.onclick = () => { if (confirm('导出的名单含完整证件号，请妥善保管、不要外传。导出动作会记入操作日志。继续？')) download(csvq(true), 'students_full.csv'); };
  if (!canMgr) {
    main.onclick = guard(async ev => { if (ev.target.dataset.idv) await revealIdNo(`/api/school/students/${ev.target.dataset.idv}/id-no`); });
    return;
  }
  $('#new').onclick = () => {
    if (!classes.length) return toast('请先在“班级管理”里创建班级', true);
    modal(`<h2>新增学生</h2><div class="grid2"><div><label class="f">学号</label><input type="text" name="student_no" required></div><div><label class="f">姓名</label><input type="text" name="name" required></div>
      <div><label class="f">班级</label><select name="class_id">${clsOpts('')}</select></div></div>${studentProfileFields({}, { isNew: true })}<p class="small muted" style="margin:0">批量添加请到班级页“导入学生名单”。学号一经分配永不复用。</p>`,
      async (v, f) => { await api('/api/school/students', { method: 'POST', json: { student_no: v.student_no, name: v.name, class_id: v.class_id, ...profileJson(v, f) } }); toast('已添加'); reload(); });
  };
  const sel = () => $$('[data-sel]').filter(x => x.checked).map(x => +x.dataset.sel);
  const updSel = () => { const n = sel().length; const el = $('#selcount'); if (el) el.textContent = n ? `已选 ${n} 名` : '未选择'; };
  const all = $('#all'); if (all) all.onchange = () => { $$('[data-sel]').forEach(x => x.checked = all.checked); updSel(); };
  $$('[data-sel]').forEach(x => x.onchange = updSel);
  const mv = $('#moveto'); if (mv) mv.onchange = guard(async () => {
    const ids = sel(), cid = mv.value; if (!cid) return;
    if (!ids.length) { mv.value = ''; return toast('请先勾选学生', true); }
    const cname = classes.find(c => c.id === +cid)?.name;
    if (!confirm(`把选中的 ${ids.length} 名学生转入 ${cname}？`)) { mv.value = ''; return; }
    const r = await api('/api/school/students/move', { method: 'POST', json: { ids, class_id: +cid } }); toast(`已转入 ${r.moved} 名`); reload();
  });
  main.onclick = guard(async ev => {
    const t = ev.target;
    if (t.dataset.idv) return await revealIdNo(`/api/school/students/${t.dataset.idv}/id-no`);
    if (t.dataset.prim) {
      const [student_id, parent_id] = t.dataset.prim.split(':').map(Number);
      await api('/api/school/parent-links/primary', { method: 'POST', json: { student_id, parent_id } }); toast('已设为主联系人'); return reload();
    }
    if (t.dataset.unlink) {
      const [student_id, parent_id] = t.dataset.unlink.split(':').map(Number);
      if (!confirm('解除这名家长与学生的绑定？解除后家长看不到这名学生的成绩。')) return;
      await api('/api/school/parent-links/delete', { method: 'POST', json: { student_id, parent_id } }); toast('已解除'); return reload();
    }
    const s = d.rows.find(x => x.id === +(t.dataset.edit || t.dataset.more)); if (!s) return;
    if (t.dataset.edit) return modal(`<h2>编辑学生</h2><div class="grid2"><div><label class="f">学号</label><input type="text" name="student_no" value="${esc(s.student_no)}" required></div>
      <div><label class="f">姓名</label><input type="text" name="name" value="${esc(s.name)}" required></div>
      <div><label class="f">班级（转班）</label><select name="class_id">${s.class_id ? '' : '<option value="">（未分班）</option>'}${clsOpts(s.class_id)}</select></div>
      <div><label class="f">学籍状态</label><select name="enroll_status">${Object.entries(ENROLL_LABEL).map(([k, v]) => `<option value="${k}" ${(s.enroll_status || 'active') === k ? 'selected' : ''}>${v}</option>`).join('')}</select></div></div>
      ${s.id_masked !== undefined ? studentProfileFields(s) : ''}
      <p class="small muted" style="margin:0">改学号后原学号保留为曾用学号，不会再分配给其他学生。</p>`,
      async (v, f) => {
        const json = { student_no: v.student_no, name: v.name, class_id: v.class_id, enroll_status: v.enroll_status, ...(s.id_masked !== undefined ? profileJson(v, f) : {}) };
        await api(`/api/school/students/${s.id}`, { method: 'PATCH', json }); toast('已保存'); reload();
      });
    // 更多操作
    const m = modal(`<h2>${esc(s.name)}（${esc(s.student_no)}）</h2>
      <div style="display:flex;flex-direction:column;gap:8px">
        ${s.user_id ? `<button type="button" class="btn alt" data-a="pw">重置学生账号密码</button>
          <button type="button" class="btn alt" data-a="st">${s.account_status === 'active' ? '停用学生账号（立即下线，无法登录）' : '启用学生账号'}</button>` : '<div class="small muted">学生还没有注册账号。</div>'}
        <button type="button" class="btn alt" data-a="bind">重置家长绑定码（旧码失效，已绑定的家长不受影响）</button>
        <button type="button" class="btn alt" data-a="hist">查看学籍与班级变更历史</button>
        ${CAN_MANAGE_CLASSES() ? `<button type="button" class="btn alt" data-a="arc">${s.archived_at ? '取消归档（恢复学生登录和家长查看）' : '归档（学生不能登录，家长看不到，数据保留）'}</button>
          ${s.archived_at ? '<button type="button" class="btn ghost" data-a="purge" style="color:var(--red)">彻底删除这名学生的全部数据（不可恢复）</button>' : ''}` : ''}
        <a class="btn alt" href="#/student/${s.id}" style="justify-content:center">查看学情档案</a>
        <button type="button" class="btn ghost" data-a="del" style="color:var(--red)">${s.exams ? `删除档案（已有 ${s.exams} 份答卷，不能删除）` : '删除档案（误导入时使用，连同学生账号和家长绑定一起删除）'}</button>
      </div>`, async () => { });
    $('.modal button.red').remove(); $('.modal [data-x]').textContent = '关闭';
    m.onclick = guard(async e2 => {
      const a = e2.target.dataset.a; if (!a) { if (e2.target === m) m.remove(); return; }
      if (a === 'pw') { m.remove(); return modal(`<h2>重置 ${esc(s.name)} 的密码</h2><div><label class="f">新密码（至少 6 位）</label><input type="text" name="password" required minlength="6"></div>`, async v => { await api(`/api/school/users/${s.user_id}/password`, { method: 'POST', json: v }); toast('已重置，请告知学生'); }); }
      if (a === 'st' && confirm(s.account_status === 'active' ? `停用 ${s.name} 的账号？` : `启用 ${s.name} 的账号？`)) { await api(`/api/school/students/${s.id}`, { method: 'PATCH', json: { account_status: s.account_status === 'active' ? 'disabled' : 'active' } }); m.remove(); toast('已更新'); reload(); }
      if (a === 'bind' && confirm('重置家长绑定码？')) { await api(`/api/school/students/${s.id}`, { method: 'PATCH', json: { reset_bind_code: true } }); m.remove(); toast('已重置'); reload(); }
      if (a === 'arc') {
        if (!confirm(s.archived_at ? `取消归档 ${s.name}？` : `归档 ${s.name}？归档后学生账号不能登录，家长看不到这个孩子的数据，数据保留。毕业满一年的学生会自动归档。`)) return;
        await api(`/api/school/students/${s.id}/archive`, { method: 'POST', json: { archive: !s.archived_at } }); m.remove(); toast('已更新'); return reload();
      }
      if (a === 'purge') {
        m.remove();
        return modal(`<h2 style="color:var(--red)">彻底删除 ${esc(s.name)} 的全部数据</h2><p class="small">将删除这名学生的全部答卷、批改图片、错题记录、家长绑定和学生账号，<b>无法恢复</b>。建议先让学生或家长下载个人数据包。</p>
          <label class="f">请输入学生姓名“${esc(s.name)}”确认</label><input name="confirm_name" required>`,
          async v => { const r = await api(`/api/school/students/${s.id}/purge`, { method: 'POST', json: v }); toast(`已删除（答卷 ${r.submissions} 份）`); reload(); });
      }
      if (a === 'hist') {
        const h = await api(`/api/school/students/${s.id}/history`);
        m.remove();
        const hm = modal(`<h2>${esc(s.name)} 的学籍与班级历史</h2>
          ${h.history.length ? `<table class="small"><tr><th>时间</th><th>学期</th><th>班级</th><th>学号</th><th>变动说明</th></tr>
            ${h.history.map(x => `<tr><td class="muted">${fmtDate(x.created_at)}</td><td>${esc(x.term_name || '—')}</td><td>${esc(x.class_name || '未分班')}</td><td>${esc(x.student_no)}</td><td>${esc(x.reason || '')}</td></tr>`).join('')}</table>` : '<div class="muted small">暂无历史变动记录</div>'}`, async () => {});
        $('.modal button.red', hm).remove(); $('.modal [data-x]', hm).textContent = '关闭';
        return;
      }
      if (a === 'del') {
        if (s.exams) return toast('已有答卷的学生不能删除，可以转班或停用账号', true);
        if (confirm(`删除 ${s.name} 的档案？学生账号和家长绑定会一起删除，无法恢复。`)) { await api(`/api/school/students/${s.id}`, { method: 'DELETE' }); m.remove(); toast('已删除'); reload(); }
      }
    });
  });
}

/* ---------------------------------------------------------------- 教师与负责人管理 */
async function renderTeachers() {
  const [list, classes] = await Promise.all([api('/api/school/teachers'), api('/api/school/classes')]);
  const active = list.filter(t => t.status === 'active' && (t.role === 'teacher' || t.can_teach));
  const isP = CAN_MANAGE_SCHOOL();
  const canEditStaff = u => isP || !(u.admin_level === 'principal' || u.admin_level === 'division_head');
  main.innerHTML = `<div class="head"><h1>教师与负责人</h1><span class="small muted">${MULTI_DIV() ? '可任命学部/年级负责人与备课组长' : '可任命年级负责人与备课组长'}，并给任意负责人配置兼任教师权限</span><button class="btn alt sm" id="imp">批量导入教职工</button><button class="btn red" id="new">＋ 新增教师</button></div>
    <div class="card" style="padding:6px 12px">${list.length ? `<table><tr><th>姓名</th><th>登录名</th><th>校内职务</th><th>任教班级</th><th class="n">名下考试</th><th>最近登录</th><th>状态</th><th></th></tr>
    ${list.map(t => `<tr><td><b>${esc(t.name)}</b><div class="small muted">${[t.employee_no ? '工号 ' + esc(t.employee_no) : '', esc(t.phone || '')].filter(Boolean).join(' · ')}</div></td><td>${esc(t.login)}</td>
      <td class="small">${formatStaffRoles(t.staff_roles) || '<span class="pill">教师</span>'}${t.staff_roles?.length && t.can_teach ? ' <span class="pill ok">兼任教师</span>' : ''}</td>
      <td class="small">${t.classes.map(c => `${esc(c.name)}${c.is_head ? ' <span class="pill red">班主任</span>' : ''}${c.subject ? `·${esc(c.subject)}` : ''}`).join('、') || (t.can_teach ? '<span class="pill warn">未分配</span>' : '<span class="muted">—</span>')}</td>
      <td class="n">${t.exams}${t.exams && t.status !== 'active' ? ' <span class="pill red">需移交</span>' : ''}</td><td class="small muted">${fmtT(t.last_login)}</td>
      <td>${t.status === 'active' ? '<span class="pill ok">在职</span>' : `<span class="pill red">离职</span>${t.left_at ? `<div class="small muted">${fmtDate(t.left_at)}${t.left_reason ? ' · ' + esc(t.left_reason) : ''}</div>` : ''}`}</td>
      <td class="n" style="white-space:nowrap">${canEditStaff(t) ? `<button class="btn sm" data-roles="${t.id}">职务与权限</button> ${t.can_teach ? `<button class="btn ghost sm" data-assign="${t.id}">分配班级</button> ` : ''}<button class="btn ghost sm" data-edit="${t.id}">编辑</button> <button class="btn ghost sm" data-pw="${t.id}">重置密码</button>${t.exams ? ` <button class="btn ghost sm" data-transfer="${t.id}">移交考试</button>` : ''}${t.id === ME.id ? '' : ` <button class="btn ghost sm" data-status="${t.id}">${t.status === 'active' ? '办理离职' : '复职'}</button>`}` : ''} <button class="btn ghost sm" data-hist="${t.id}">履历</button></td></tr>`).join('')}</table>` : '<div class="empty">还没有教师</div>'}</div>
    <p class="small muted">校长可任命学部负责人、年级负责人、备课组长并配置兼任教师权限；学部负责人仅可任命本学部下的年级负责人和备课组长。每班最多 1 位班主任，新指派会自动替换原班主任。<br><b>权限跟着岗位走</b>：调离班级、更换班主任、办理离职后，原老师不再能访问这个班的任何数据；他给这个班出的考试会自动移交给该班这门课的现任老师，暂时无人接任时显示为“待接手”。</p>`;
  const classPicker = (cur = {}) => `<div style="display:flex;flex-direction:column;gap:8px">${classes.map(c => `<div class="row" style="flex-wrap:nowrap">
      <label style="flex:1"><input type="checkbox" name="c${c.id}" ${c.id in cur ? 'checked' : ''}> ${esc(c.name)} <span class="small muted">${esc([MULTI_DIV() ? c.division : '', c.grade].filter(Boolean).join('·'))}</span></label>
      <label class="small" style="white-space:nowrap"><input type="checkbox" name="h${c.id}" ${cur[c.id]?.is_head ? 'checked' : ''}> 班主任</label>
      ${subjectSelect('s' + c.id, (cur[c.id]?.subject || '').split(/[,，、/;；]/)[0], { empty: '任教学科', attrs: 'style="width:120px"' })}
      ${subjectSelect('t' + c.id, (cur[c.id]?.subject || '').split(/[,，、/;；]/)[1] || '', { empty: '第二门（选填）', attrs: 'style="width:130px"' })}</div>`).join('') || '<span class="muted small">还没有班级</span>'}<div class="small muted">勾选“班主任”会自动将该老师加入本班，并替换原班主任；班主任可同时填写任教学科。</div></div>`;
  const pickedClasses = d => classes.filter(c => d['c' + c.id] || d['h' + c.id]).map(c => ({ class_id: c.id, subject: [...new Set([d['s' + c.id], d['t' + c.id]].filter(Boolean))].join('、'), is_head: !!d['h' + c.id] }));
  $('#new').onclick = () => modal(`<h2>新增教师</h2><div class="grid2"><div><label class="f">姓名</label><input type="text" name="name" required></div><div><label class="f">手机号（选填）</label><input type="text" name="phone"></div>
      <div><label class="f">工号（选填，全校唯一）</label><input type="text" name="employee_no" maxlength="30"></div><div><label class="f">邮箱（选填，用于系统通知）</label><input type="email" name="email" maxlength="80"></div>
      <div><label class="f">登录名</label><input type="text" name="login" required></div><div><label class="f">初始密码（至少 6 位）</label><input type="text" name="password" required minlength="6"></div></div>
      <div><label class="f">任教班级（可稍后分配）</label>${classPicker()}</div>`,
    async d => { await api('/api/school/teachers', { method: 'POST', json: { ...d, classes: pickedClasses(d) } }); toast('已创建，请把登录名和初始密码告诉教师'); renderTeachers(); }, { wide: true });
  $('#imp').onclick = () => modal(`<h2>批量导入教职工</h2>
      <p class="small muted" style="margin:0">每行一位教师，格式：<code>登录名,姓名,初始密码,手机号,工号,邮箱</code>（姓名之后的列都可以留空，支持从 Excel 复制粘贴；工号全校唯一）。导入后可在列表中分配班级或任命职务。</p>
      <div><label class="f">统一初始密码（可留空：留空时为每人随机生成，导入后显示一次并可下载）</label><input type="text" name="default_password" minlength="6" placeholder="建议留空"></div>
      <p class="small muted" style="margin:0">导入的账号首次登录时必须修改密码。</p>
      <div><label class="f">教职工名单</label><textarea name="text" rows="8" required placeholder="t_zhang,张伟,123456,13800001111&#10;t_li,李敏"></textarea></div>`,
    async d => {
      const r = await api('/api/school/teachers/import', { method: 'POST', json: d });
      const msg = `导入完成：新增 ${r.added} 名` + (r.skipped.length ? `，跳过重名 ${r.skipped.length} 名` : '') + (r.bad.length ? `，格式错误 ${r.bad.length} 行` : '');
      toast(msg, r.bad.length > 0 && r.added === 0);
      renderTeachers();
      if (r.accounts && r.accounts.length) {
        const csv = '\ufeff登录名,姓名,初始密码\n' + r.accounts.map(a => [a.login, a.name, a.password].join(',')).join('\n');
        const mm = modal(`<h2>初始密码（只显示这一次）</h2><p class="small muted" style="margin:0">请下载或抄下后分发给各位老师；关闭后系统不会再显示。老师首次登录时必须修改密码。</p>
          <div class="tbl-wrap" style="max-height:300px;overflow:auto"><table class="small"><tr><th>登录名</th><th>姓名</th><th>初始密码</th></tr>${r.accounts.map(a => `<tr><td>${esc(a.login)}</td><td>${esc(a.name)}</td><td><code>${esc(a.password)}</code></td></tr>`).join('')}</table></div>`,
          async () => { const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv' })); const el = document.createElement('a'); el.href = url; el.download = '教职工初始密码.csv'; el.click(); setTimeout(() => URL.revokeObjectURL(url), 3000); toast('已下载，确认分发后可关闭此窗口'); return false; }, { wide: true });
        const ok_ = $('.modal button.red', mm); if (ok_) ok_.textContent = '下载 CSV';
        const x_ = $('.modal [data-x]', mm); if (x_) x_.textContent = '关闭';
      }
    }, { wide: true });
  main.onclick = guard(async ev => {
    const t = ev.target, tid = +(t.dataset.roles || t.dataset.assign || t.dataset.pw || t.dataset.status || t.dataset.edit || t.dataset.transfer || t.dataset.hist); const u = list.find(x => x.id === tid); if (!u) return;
    if (t.dataset.roles) return staffRolesModal(u, isP, classes, renderTeachers);
    if (t.dataset.hist) {
      const h = await api(`/api/school/teachers/${tid}/positions`);
      const RT = { principal: '校长', division_head: '学部负责人', grade_head: '年级负责人', subject_lead: '备课组长' };
      const rh = h.role_history || [];
      const mm = modal(`<h2>${esc(u.name)} 的履历</h2>
        <h3 style="font-size:15px;margin:0">职务任期</h3>${rh.length ? `<div class="tbl-wrap" style="max-height:220px;overflow:auto"><table class="small"><tr><th>职务</th><th>范围</th><th>开始</th><th>结束</th><th>任命 / 卸任</th></tr>
        ${rh.map(r => `<tr><td>${RT[r.role_type] || esc(r.role_type)}</td><td>${esc([r.division, r.grade, r.subject].filter(Boolean).join(' · ') || '全校')}</td><td>${fmtDate(r.start_ts)}</td>
          <td>${r.end_ts ? fmtDate(r.end_ts) : '<span class="pill ok">在任</span>'}</td><td>${esc(r.appointed_by_name || '—')}${r.end_ts ? ` / ${esc(r.ended_by_name || '—')}${r.end_reason ? '（' + esc(r.end_reason) + '）' : ''}` : ''}</td></tr>`).join('')}</table></div>` : '<div class="muted small">没有担任过校内职务</div>'}
        <h3 style="font-size:15px;margin:6px 0 0">任教岗位</h3>${h.history.length ? `<div class="tbl-wrap" style="max-height:360px;overflow:auto"><table class="small"><tr><th>班级</th><th>岗位</th><th>开始</th><th>结束</th><th>原因</th><th>操作人</th></tr>
        ${h.history.map(r => `<tr><td>${esc(r.class_name || '已删除的班级')}</td><td>${r.position === 'head' ? '班主任' : esc(r.subject) + '任课'}</td><td>${fmtDate(r.start_ts)}</td>
          <td>${r.end_ts ? fmtDate(r.end_ts) : '<span class="pill ok">在任</span>'}</td><td>${esc(r.end_ts ? r.end_reason : r.start_reason)}</td><td>${esc((r.end_ts ? r.end_by_name : r.start_by_name) || '—')}</td></tr>`).join('')}</table></div>` : '<div class="muted small">还没有任教记录</div>'}`, async () => { }, { wide: true });
      $('.modal button.red', mm).remove(); $('.modal [data-x]', mm).textContent = '关闭';
      return;
    }
    if (t.dataset.status && u.status !== 'active') {
      if (!confirm(`为 ${u.name} 办理复职？复职后可以登录，但不会自动恢复原来的班级和职务，请再为他分配。`)) return;
      await api(`/api/school/teachers/${tid}`, { method: 'PATCH', json: { status: 'active' } }); toast('已复职'); return renderTeachers();
    }
    if (t.dataset.status) {
      const h = await api(`/api/school/teachers/${tid}/positions`);
      const cands = active.filter(x => x.id !== tid);
      return modal(`<h2>为 ${esc(u.name)} 办理离职</h2>
        <p class="small muted" style="margin:0">权限跟着岗位走：请为他的每个岗位指定接任老师。接任者立即获得该岗位的全部权限，${esc(u.name)} 给这个班出的考试也会移交给接任者。暂不指定的岗位会空出，相关考试显示为“待接手”。</p>
        ${h.positions.length ? `<table class="small"><tr><th>班级</th><th>岗位</th><th>接任老师</th></tr>${h.positions.map(p => `<tr><td>${esc(p.class_name)}</td><td>${esc(p.role)}</td>
          <td><select name="s:${esc(p.key)}"><option value="">— 暂不指定（岗位空缺）—</option>${cands.map(x => `<option value="${x.id}">${esc(x.name)}（${esc(x.login)}）</option>`).join('')}</select></td></tr>`).join('')}</table>` : '<div class="small muted">他目前没有任教岗位。</div>'}
        ${h.exams ? `<div class="small">名下共有 <b>${h.exams}</b> 场考试，会随岗位移交；不属于任何岗位的考试变为“待接手”。</div>` : ''}
        <div><label class="f">离职原因（选填，记入任教履历）</label><input type="text" name="reason" maxlength="60" placeholder="如：合同到期"></div>
        <p class="small" style="margin:0;color:var(--red)">办理后该老师立即下线、不能再登录，校内职务和协同阅卷任务一并撤销。</p>`,
        async d => {
          const successors = {};
          Object.entries(d).forEach(([k, v]) => { if (k.startsWith('s:') && v) successors[k.slice(2)] = +v; });
          const r = await api(`/api/school/teachers/${tid}/offboard`, { method: 'POST', json: { successors, reason: d.reason || '离职' } });
          toast(r.notes.join('；')); renderTeachers();
        }, { wide: true });
    }
    if (t.dataset.edit) modal(`<h2>编辑教师</h2><div class="small muted">登录名：${esc(u.login)}</div><div class="grid2"><div><label class="f">姓名</label><input type="text" name="name" value="${esc(u.name)}" required></div>
      <div><label class="f">手机号</label><input type="text" name="phone" value="${esc(u.phone || '')}"></div>
      <div><label class="f">工号</label><input type="text" name="employee_no" maxlength="30" value="${esc(u.employee_no || '')}"></div>
      <div><label class="f">邮箱</label><input type="email" name="email" maxlength="80" value="${esc(u.email || '')}"></div></div>`, async d => { await api(`/api/school/teachers/${tid}`, { method: 'PATCH', json: d }); toast('已保存'); renderTeachers(); });
    if (t.dataset.pw) modal(`<h2>重置 ${esc(u.name)} 的密码</h2><div><label class="f">新密码（至少 6 位）</label><input type="text" name="password" required minlength="6"></div>`,
      async d => { await api(`/api/school/users/${tid}/password`, { method: 'POST', json: d }); toast('密码已重置，请告知教师'); });
    if (t.dataset.assign) modal(`<h2>${esc(u.name)} 的任教班级</h2>${classPicker(Object.fromEntries(u.classes.map(c => [c.id, { subject: c.subject, is_head: !!c.is_head }])))}`,
      async d => { await api(`/api/school/teachers/${tid}`, { method: 'PATCH', json: { classes: pickedClasses(d) } }); toast('已保存'); renderTeachers(); }, { wide: true });
    if (t.dataset.transfer) {
      const targets = active.filter(x => x.id !== tid);
      if (!targets.length) return toast('没有其他在职教师可以接收，请先新增教师', true);
      const exams = await api(`/api/school/teachers/${tid}/exams`);
      modal(`<h2>移交 ${esc(u.name)} 的考试</h2><p class="small muted" style="margin:0">移交后，接收的老师可以编辑、批改和发布这些考试；${esc(u.name)} 将不能再修改。</p>
        <div><label class="f">接收教师</label><select name="to">${targets.map(x => `<option value="${x.id}">${esc(x.name)}（${esc(x.login)}）</option>`).join('')}</select></div>
        <div><label class="f">要移交的考试</label><div style="display:flex;flex-direction:column;gap:6px;max-height:260px;overflow:auto">${exams.map(e => `<label class="small"><input type="checkbox" name="e${e.id}" checked> ${esc(e.title)} <span class="muted">${esc(e.subject || '')} · ${e.nsub} 份答卷 · ${fmtDate(e.created_at)}</span></label>`).join('')}</div></div>`,
        async d => {
          const ids = exams.filter(e => d['e' + e.id]).map(e => e.id);
          if (!ids.length) throw new Error('请至少选择一场考试');
          const r = await api(`/api/school/teachers/${tid}/transfer`, { method: 'POST', json: { to: +d.to, exam_ids: ids } }); toast(`已移交 ${r.moved} 场考试`); renderTeachers();
        }, { wide: true });
    }
  });
}

/* ---------------------------------------------------------------- 模型用量 */
let USE_DAYS = 30;
async function renderUsage() {
  const u = await api(`/api/models/usage?days=${USE_DAYS}`);
  main.innerHTML = `<div class="head"><h1>${u.division_only ? '本学部模型用量' : '模型用量'}</h1><span class="small muted">${u.division_only ? '按考试班级所属学部统计的 AI 调用情况；无法归属学部的记录只有校长可见。' : '本校的 AI 调用情况。模型由平台管理员统一配置。'}${(u.by_region || []).length ? ' 按地区：' + u.by_region.map(r => `${esc({ domestic: '国内', overseas: '境外', local: '本地' }[r.region] || r.region)} ${r.calls} 次`).join('，') : ''}</span>
    <select id="days" style="width:auto">${[7, 30, 90, 365].map(n => `<option value="${n}" ${USE_DAYS === n ? 'selected' : ''}>最近 ${n} 天</option>`).join('')}</select></div>${usageHTML(u)}`;
  $('#days').onchange = e => { USE_DAYS = +e.target.value; renderUsage(); };
}

function usageHTML(u) {
  const taskName = { grade: '答卷批改', solve: '原卷解题' };
  return `<div class="card" style="margin-bottom:14px">
    ${(u.by_task || []).length ? `<div class="row" style="margin-bottom:12px">${u.by_task.map(t => `<span class="pill ink">${esc(taskName[t.task] || t.task)}：${t.calls} 次${t.cost ? ` · 约 ¥${t.cost.toFixed(2)}` : ''}</span>`).join('')}</div>` : ''}
    ${u.rows.length ? `<div class="tbl-wrap"><table><tr><th>模型</th><th>任务</th><th class="n">调用</th><th class="n">成功率</th><th class="n">平均耗时</th><th class="n">输入 token</th><th class="n">输出 token</th><th class="n">估算费用</th></tr>
    ${u.rows.map(r => `<tr><td>${esc(r.model_name)}</td><td>${esc(taskName[r.task] || r.task)}</td><td class="n">${r.calls}</td><td class="n">${pct(r.ok_calls / r.calls)}</td><td class="n">${(r.avg_ms / 1000).toFixed(1)}s</td><td class="n">${r.tin || 0}</td><td class="n">${r.tout || 0}</td><td class="n">${r.cost ? r.cost.toFixed(2) : '—'}</td></tr>`).join('')}</table></div>` : '<div class="muted small">这段时间没有调用记录（离线模式不调用模型）</div>'}
    ${(u.by_school || []).length ? `<h3 style="font-size:15px;margin:14px 0 6px">按学校</h3><table>${u.by_school.map(r => `<tr><td>${esc(r.school)}</td><td class="n">${r.calls} 次</td><td class="n">${r.cost ? r.cost.toFixed(2) : '—'}</td></tr>`).join('')}</table>` : ''}
    ${u.errors.length ? `<h3 style="font-size:15px;margin:14px 0 6px">最近的错误</h3><table class="small">${u.errors.map(e => `<tr><td class="muted" style="white-space:nowrap">${new Date(e.ts * 1000).toLocaleString()}</td><td>${esc(e.model_name)}</td><td>${esc(e.task)}</td><td>${esc(e.error)}</td></tr>`).join('')}</table>` : ''}</div>`;
}

/* ---------------------------------------------------------------- 本校操作日志 */
let SAQ = { q: '', action: '', page: 1 };
async function renderSchoolAudit() {
  const d = await api('/api/school/audit?' + new URLSearchParams(SAQ));
  const pages = Math.max(1, Math.ceil(d.total / d.size));
  main.innerHTML = `<div class="head"><h1>${d.division_only ? '本学部操作日志' : '操作日志'}</h1><span class="small muted">${d.division_only ? '操作对象（学生、班级、考试）属于本学部的记录；无法归属学部的只有校长可见' : '本校账号、班级、学生、教师相关的关键操作'}</span></div>
    <form class="card row" id="af" style="margin-bottom:14px;gap:10px"><input type="text" name="q" placeholder="操作人 / 对象 / 详情" value="${esc(SAQ.q)}" style="flex:1;min-width:180px">
      <select name="action"><option value="">全部操作</option>${Object.entries(d.actions).map(([k, v]) => `<option value="${k}" ${SAQ.action === k ? 'selected' : ''}>${v}</option>`).join('')}</select><button class="btn">筛选</button></form>
    <div class="card" style="padding:6px 12px">${d.rows.length ? `<table class="small"><tr><th>时间</th><th>操作人</th><th>操作</th><th>对象</th><th>详情</th></tr>
      ${d.rows.map(r => `<tr${r.ok ? '' : ' style="background:#fdf1ee"'}><td class="muted" style="white-space:nowrap">${fmtT(r.ts)}</td><td>${esc(r.user_name || '—')}<div class="muted">${ROLE_NAME[r.role] || ''}</div></td>
        <td><span class="pill ${r.ok ? '' : 'red'}">${esc(r.action_name)}</span></td><td>${esc(r.target)}</td><td>${esc(r.detail)}</td></tr>`).join('')}</table>` : '<div class="empty">没有记录</div>'}</div>
    <div class="row" style="justify-content:space-between;margin-top:10px"><span class="small muted">共 ${d.total} 条</span>
      <span class="row"><button class="btn ghost sm" id="prev" ${SAQ.page <= 1 ? 'disabled' : ''}>上一页</button><span class="small">${SAQ.page} / ${pages}</span><button class="btn ghost sm" id="next" ${SAQ.page >= pages ? 'disabled' : ''}>下一页</button></span></div>`;
  $('#af').onsubmit = e => { e.preventDefault(); SAQ = { ...Object.fromEntries(new FormData(e.target)), page: 1 }; renderSchoolAudit(); };
  $('#prev').onclick = () => { SAQ.page--; renderSchoolAudit(); };
  $('#next').onclick = () => { SAQ.page++; renderSchoolAudit(); };
}

register('school', ['admin'], () => renderSchool());
register('classes', ['admin'], () => renderClasses());
register('students', ['admin'], p => renderStudents(p));
register('subjects', ['admin'], () => renderSubjects());

/* ---------------------------------------------------------------- 学科设置（v1.1 T15） */
const STAGE_LABEL = { primary: '小学', junior: '初中', senior: '高中' };
async function renderSubjects() {
  const d = await api('/api/school/subjects');
  const ed = d.can_edit, list = d.subjects, rep = d.report;
  const stagesOpen = (ORG?.divisions || []).map(x => x.stage);
  const used = u => u.exams + u.teaching + u.staff_roles + u.knowledge_points;
  main.innerHTML = `<div class="head"><h1>学科设置</h1><span class="small muted">考试、任课、备课组长、知识点都从这张表里选学科，同一学科全校只有一个名称</span>
    ${ed ? '<button class="btn red" id="newsub">＋ 新增学科</button>' : ''}</div>
    ${rep.needs_review.length ? `<div class="card" style="background:var(--warnsoft);margin-bottom:14px"><h3 style="font-size:16px;margin-bottom:6px">升级时发现 ${rep.needs_review.length} 个不认识的学科名称，请确认</h3>
      <div class="small muted" style="margin-bottom:8px">它们来自升级前随手填写的学科。如果其实是某门标准学科的另一种写法，请“合并到”标准学科；确实是本校开设的学科，请“确认保留”。</div>
      ${rep.needs_review.map(s => `<div class="row" style="margin:4px 0"><b>${esc(s.name)}</b><span class="small muted">考试 ${s.usage.exams} · 任课 ${s.usage.teaching} · 职务 ${s.usage.staff_roles} · 知识点 ${s.usage.knowledge_points}</span>
        ${ed ? `<span style="margin-left:auto"><button class="btn sm" data-merge="${s.id}">合并到…</button> <button class="btn ghost sm" data-confirm="${s.id}">确认保留</button></span>` : ''}</div>`).join('')}</div>` : ''}
    <div class="card" style="padding:6px 12px"><div class="tbl-wrap"><table><tr><th>学科</th><th>适用学部</th><th>再选科目</th><th>别名</th><th class="n">使用情况</th><th>状态</th>${ed ? '<th></th>' : ''}</tr>
    ${list.map((s, i) => `<tr><td><b>${esc(s.name)}</b>${s.needs_review ? ' <span class="pill warn">待确认</span>' : ''}</td>
      <td class="small">${s.stages.map(x => STAGE_LABEL[x]).join('、') || '<span class="muted">—</span>'}</td>
      <td>${s.is_elective ? '<span class="pill ok" title="高中选考赋分科目">再选</span>' : '<span class="muted small">—</span>'}</td>
      <td class="small muted">${s.aliases.map(esc).join('、') || '—'}</td>
      <td class="n small">${used(s.usage) ? `考试 ${s.usage.exams} · 任课 ${s.usage.teaching}${s.usage.staff_roles ? ` · 职务 ${s.usage.staff_roles}` : ''}${s.usage.knowledge_points ? ` · 知识点 ${s.usage.knowledge_points}` : ''}` : '<span class="muted">未使用</span>'}</td>
      <td>${s.enabled ? '<span class="pill ok">启用</span>' : '<span class="pill">已停用</span>'}</td>
      ${ed ? `<td class="n" style="white-space:nowrap"><button class="btn ghost sm" data-up="${i}" ${i ? '' : 'disabled'}>↑</button> <button class="btn ghost sm" data-edit="${s.id}">修改</button> <button class="btn ghost sm" data-merge="${s.id}">合并</button> <button class="btn ghost sm" data-tog="${s.id}">${s.enabled ? '停用' : '启用'}</button>${used(s.usage) ? '' : ` <button class="btn ghost sm" data-del="${s.id}">删除</button>`}</td>` : ''}</tr>`).join('')}</table></div></div>
    <p class="small muted">改名后，所有考试、任课、职务、知识点里的学科名同步更新，旧名称自动记为别名（以后输入旧名称也能认出）。停用的学科不再出现在下拉框里，历史数据保留。“再选科目”用于高中选考赋分。${ed ? '' : '<br>只有校长可以修改学科表。'}</p>`;
  if (!ed) return;
  const form = (s = { stages: stagesOpen, is_elective: false }) => `<div><label class="f">学科名称</label><input type="text" name="name" required maxlength="20" value="${esc(s.name || '')}"></div>
    <div><label class="f">适用学部</label><div class="row" style="gap:14px">${Object.entries(STAGE_LABEL).filter(([k]) => stagesOpen.includes(k) || s.stages.includes(k)).map(([k, n]) => `<label><input type="checkbox" name="st_${k}" ${s.stages.includes(k) ? 'checked' : ''}> ${n}</label>`).join('')}</div></div>
    ${stagesOpen.includes('senior') ? `<label class="small"><input type="checkbox" name="is_elective" ${s.is_elective ? 'checked' : ''}> 高中再选科目（选考赋分）</label>` : ''}`;
  const stagesOf = f => Object.keys(STAGE_LABEL).filter(k => f.elements['st_' + k]?.checked);
  $('#newsub').onclick = () => modal(`<h2>新增学科</h2>${form()}`, async (dd, f) => {
    await api('/api/school/subjects', { method: 'POST', json: { name: dd.name, stages: stagesOf(f), is_elective: !!f.elements.is_elective?.checked } });
    toast('已添加'); ORG = null; await loadOrg(); renderSubjects();
  });
  main.onclick = guard(async ev => {
    const t = ev.target;
    if (t.dataset.idv) return await revealIdNo(`/api/school/students/${t.dataset.idv}/id-no`);
    if (t.dataset.up) {
      const i = +t.dataset.up, ids = list.map(s => s.id); [ids[i - 1], ids[i]] = [ids[i], ids[i - 1]];
      await api('/api/school/subjects/order', { method: 'PUT', json: { ids } }); ORG = null; await loadOrg(); return renderSubjects();
    }
    const s = list.find(x => x.id === +(t.dataset.edit || t.dataset.merge || t.dataset.tog || t.dataset.del || t.dataset.confirm)) || rep.needs_review.find(x => x.id === +t.dataset.merge);
    if (!s) return;
    const done = async msg => { toast(msg); ORG = null; await loadOrg(); renderSubjects(); };
    if (t.dataset.edit) return modal(`<h2>修改学科</h2>${form(s)}<p class="small muted" style="margin:0">改名会同步更新所有考试、任课、职务、知识点，旧名称记为别名。</p>`, async (dd, f) => {
      await api(`/api/school/subjects/${s.id}`, { method: 'PATCH', json: { name: dd.name, stages: stagesOf(f), is_elective: !!f.elements.is_elective?.checked } }); await done('已保存');
    });
    if (t.dataset.merge) {
      const others = list.filter(x => x.id !== s.id && x.enabled);
      return modal(`<h2>把“${esc(s.name)}”合并到…</h2><div><label class="f">合并到的学科</label><select name="into">${others.map(o => `<option value="${o.id}">${esc(o.name)}</option>`).join('')}</select></div>
        <p class="small muted" style="margin:0">“${esc(s.name)}”下的考试、任课、职务、知识点全部改到目标学科，“${esc(s.name)}”成为目标学科的别名，然后删除。此操作不能撤销。</p>`,
        async dd => { if (!confirm(`确定把“${s.name}”合并到“${others.find(o => o.id === +dd.into)?.name}”？`)) return false; await api(`/api/school/subjects/${s.id}/merge`, { method: 'POST', json: { into: +dd.into } }); await done('已合并'); });
    }
    if (t.dataset.confirm) { await api(`/api/school/subjects/${s.id}`, { method: 'PATCH', json: { confirm: true } }); return done('已确认保留'); }
    if (t.dataset.tog) { await api(`/api/school/subjects/${s.id}`, { method: 'PATCH', json: { enabled: !s.enabled } }); return done(s.enabled ? '已停用' : '已启用'); }
    if (t.dataset.del && confirm(`删除学科“${s.name}”？`)) { await api(`/api/school/subjects/${s.id}`, { method: 'DELETE' }); return done('已删除'); }
  });
}
register('teachers', ['admin'], () => renderTeachers());
register('usage', ['admin', 'teacher'], () => renderUsage());
register('saudit', ['admin', 'teacher'], () => renderSchoolAudit());

function staffRolesModal(u, isP, classes, reload) {
  const divs = isP ? DIVISIONS : (ME.manage_divisions || []);
  const grades = ORG ? ORG.grades.filter(g => divs.includes(g.division)).map(g => g.name) : [...new Set(classes.map(c => c.grade).filter(Boolean))];
  const initRoles = (u.staff_roles || []).filter(r => isP || (['grade_head', 'subject_lead'].includes(r.role_type) && divs.includes(r.division)));
  const roles = initRoles.map(r => ({ role_type: r.role_type, division: r.division || '', grade: r.grade || '', subject: r.subject || '' }));
  const m = modal(`<h2>${esc(u.name)} 的校内职务与权限</h2>
    <p class="small muted" style="margin:0">${isP ? '可配置多个校内管理职务（校长 / 学部负责人 / 年级负责人 / 备课组长），并可叠加兼任教师权限。' : `学部负责人可在所管学部（${esc(divs.join('、'))}）内任命年级负责人或备课组长。`}</p>
    <div id="rrows" style="display:flex;flex-direction:column;gap:8px"></div>
    <div><button type="button" class="btn ghost sm" id="addrole">＋ 添加职务</button></div>
    ${isP && u.role === 'admin' ? `<label class="small"><input type="checkbox" name="can_teach" ${u.can_teach ? 'checked' : ''}> 开启兼任教师权限（允许创建考试、批改和分配任教班级）</label>` : ''}`,
    async (d, form) => {
      const payload = { roles };
      if (isP && u.role === 'admin') payload.can_teach = !!form.elements.can_teach?.checked;
      await api(`/api/school/staff/${u.id}/roles`, { method: 'PUT', json: payload });
      toast('职务与权限已保存'); reload();
    }, { wide: true });
  const roleOpts = isP ? [['principal', '校长（全校）'], ...(MULTI_DIV() || roles.some(r => r.role_type === 'division_head') ? [['division_head', '学部负责人']] : []), ['grade_head', '年级负责人'], ['subject_lead', '备课组长']] : [['grade_head', '年级负责人'], ['subject_lead', '备课组长']];
  const draw = () => {
    $('#rrows', m).innerHTML = roles.length ? roles.map((r, i) => `<div class="row" style="flex-wrap:nowrap;gap:6px" data-ri="${i}">
      <select data-rk="role_type" style="width:150px">${roleOpts.map(([k, l]) => `<option value="${k}" ${r.role_type === k ? 'selected' : ''}>${l}</option>`).join('')}</select>
      ${r.role_type !== 'principal' ? `<select data-rk="division" style="width:100px" ${MULTI_DIV() ? '' : 'hidden'}>${isP && r.role_type !== 'division_head' ? '<option value="">学部</option>' : ''}${divs.map(dv => `<option value="${esc(dv)}" ${r.division === dv ? 'selected' : ''}>${esc(dv)}</option>`).join('')}</select>` : ''}
      ${r.role_type === 'grade_head' || r.role_type === 'subject_lead' ? `<input type="text" data-rk="grade" list="grsug" value="${esc(r.grade)}" placeholder="年级如 高三" style="width:110px">` : ''}
      ${r.role_type === 'subject_lead' ? subjectSelect('', r.subject, { empty: '学科', attrs: 'data-rk="subject" style="width:110px"' }) : ''}
      <button type="button" class="btn ghost sm" data-rdel="${i}" style="margin-left:auto">删除</button></div>`).join('')
      + `<datalist id="grsug">${grades.map(g => `<option value="${esc(g)}">`).join('')}</datalist>`
      : '<div class="small muted">当前无校内管理职务（纯教师）</div>';
  };
  draw();
  $('#addrole', m).onclick = () => { roles.push({ role_type: isP && MULTI_DIV() ? 'division_head' : 'grade_head', division: divs[0] || '高中', grade: grades[0] || '', subject: '' }); draw(); };
  $('#rrows', m).onchange = ev => {
    const t = ev.target, row = t.closest('[data-ri]'); if (!row) return;
    const r = roles[+row.dataset.ri];
    r[t.dataset.rk] = t.value;
    if (t.dataset.rk === 'role_type') {
      if (r.role_type === 'principal') { r.division = ''; r.grade = ''; r.subject = ''; }
      else if (r.role_type === 'division_head') { r.division = r.division || divs[0] || '高中'; r.grade = ''; r.subject = ''; }
      else { r.division = r.division || divs[0] || ''; }
      draw();
    }
  };
  $('#rrows', m).oninput = ev => {
    const t = ev.target, row = t.closest('[data-ri]'); if (!row || t.tagName !== 'INPUT') return;
    roles[+row.dataset.ri][t.dataset.rk] = t.value;
  };
  $('#rrows', m).onclick = ev => { if (ev.target.dataset.rdel != null) { roles.splice(+ev.target.dataset.rdel, 1); draw(); } };
}
const _classRoute = ROUTES['class'];
register('class', ['teacher', 'admin'], p => HAS_SCHOOL() && CAN_MANAGE_CLASSES() ? renderAdminClass(+p[0]) : _classRoute.render(p), r => r === 'teacher' ? 'myclasses' : 'classes');
