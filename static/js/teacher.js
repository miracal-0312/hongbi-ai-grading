/* 教师端（学校管理员只读访问考试与成绩）：考试列表、建卷、答题卡/原卷、批改、复核、成绩分析、班级与学生档案 */
/* ---------------------------------------------------------------- 考试列表 */
let EXF = { q: '', subject: '', owner: '', cls: '' };
async function renderExams() {
  const all = await api('/api/exams');
  const isT = CAN_TEACH();
  const isSchool = HAS_SCHOOL();
  const title = isSchool ? (CAN_MANAGE_SCHOOL() ? '全校考试' : CAN_MANAGE_CLASSES() ? '学部考试' : ME.admin_level === 'grade_head' ? '年级考试' : '学科考试') : '我的考试';
  const uniq = a => [...new Set(a.filter(Boolean))].sort();
  const exams = !isSchool ? all : all.filter(e => (!EXF.q || e.title.includes(EXF.q)) && (!EXF.subject || e.subject === EXF.subject)
    && (!EXF.owner || e.owner_name === EXF.owner) && (!EXF.cls || (e.class_names || []).includes(EXF.cls)));
  const filters = !isSchool ? '' : `<form class="card row" id="exf" style="margin-bottom:14px;gap:10px">
      <input type="text" name="q" placeholder="搜索考试名称" value="${esc(EXF.q)}" style="flex:1;min-width:160px">
      <select name="subject"><option value="">全部学科</option>${uniq(all.map(e => e.subject)).map(x => `<option ${EXF.subject === x ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select>
      <select name="owner"><option value="">全部教师</option>${uniq(all.map(e => e.owner_name)).map(x => `<option ${EXF.owner === x ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select>
      <select name="cls"><option value="">全部班级</option>${uniq(all.flatMap(e => e.class_names || [])).map(x => `<option ${EXF.cls === x ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select>
      <span class="small muted">${exams.length} / ${all.length} 场</span></form>`;
  main.innerHTML = `<div class="head"><h1>${title}</h1>${isT ? '<button class="btn red" id="new">＋ 新建考试</button>' : '<span class="small muted">可查看所辖范围内的考试批改结果和成绩分析（只读）</span>'}</div>
    ${filters}
    ${exams.length ? `<div class="examcards">${exams.map(e => `<a class="examcard" href="#/exam/${e.id}/${e.nsub || e.owner_id !== ME.id ? 'subs' : 'key'}">
      <div class="row"><span class="pill ${e.kind === 'A' ? 'ink' : ''}">${KIND[e.kind]}</span><span class="pill">${esc(e.subject)}</span>${e.status === 'building' ? '<span class="pill warn">处理中</span>' : ''}</div>
      <h3>${esc(e.title)}</h3><div class="small muted">${esc((e.class_names || []).join('、'))}${isSchool || e.owner_id !== ME.id ? ' · ' + esc(e.owner_name || '') : ''}${!e.owner_id || (e.owner_status && e.owner_status !== 'active') ? ' <span class="pill warn">待接手</span>' : ''}</div>
      ${CAN_MANAGE_CLASSES() && (!e.owner_id || (e.owner_status && e.owner_status !== 'active')) ? `<button type="button" class="btn ghost sm" data-own="${e.id}" style="align-self:flex-start">指定负责老师</button>` : ''}
      <div class="stats4"><div><b>${e.nq}</b><span>题目</span></div><div><b>${e.ndone}/${e.nsub}</b><span>已批改</span></div>
      <div><b style="color:${e.nreview ? 'var(--warn)' : 'inherit'}">${e.nreview}</b><span>待复核</span></div><div><b>${e.npub}</b><span>已发布</span></div></div>
      ${e.status_msg ? `<div class="small muted">${esc(e.status_msg)}</div>` : ''}</a>`).join('')}</div>`
      : `<div class="card empty"><b>${all.length ? '没有符合筛选条件的考试' : '还没有考试'}</b>${all.length ? '' : isT ? '点“新建考试”开始。还没有任教班级的话，请联系学校管理员分配。' : '本校教师创建考试后会显示在这里。'}</div>`}`;
  main.onclick = guard(async ev => {
    const eid = ev.target.dataset.own; if (!eid) return;
    ev.preventDefault(); ev.stopPropagation();
    const ts = (await api('/api/school/teachers')).filter(x => x.status === 'active' && (x.role === 'teacher' || x.can_teach));
    modal(`<h2>指定负责老师</h2><p class="small muted" style="margin:0">这场考试的出卷老师已离职或调离。指定后，该老师负责这场考试的答卷、成绩和复核申请。</p>
      <div><label class="f">负责老师</label><select name="to">${ts.map(x => `<option value="${x.id}">${esc(x.name)}（${esc(x.login)}）</option>`).join('')}</select></div>`,
      async d => { await api(`/api/school/exams/${eid}/owner`, { method: 'POST', json: { to: +d.to } }); toast('已指定'); renderExams(); });
  });
  if (isT) $('#new').onclick = guard(newExamModal);
  const f = $('#exf'); if (f) { f.onchange = f.onsubmit = e => { e.preventDefault?.(); EXF = Object.fromEntries(new FormData(f)); renderExams(); }; f.q.oninput = () => { clearTimeout(f._t); f._t = setTimeout(() => { EXF.q = f.q.value; renderExams().then(() => { const q = $('#exf input[name=q]'); q.focus(); q.setSelectionRange(q.value.length, q.value.length); }); }, 300); }; }
  const busy = l => l.some(e => e.status === 'building' || e.ndone + (e.nerr || 0) < e.nsub);
  if (busy(all)) poll(() => api('/api/exams'), l => l.map(e => [e.id, e.status, e.ndone, e.nsub, e.nreview, e.npub]), () => renderExams(), l => !busy(l));
}

/* 计分方式（v1.1 T7）：开设高中的学校可以选赋分；赋分只用于再选科目（后台校验），规则由校长维护 */
const ELECTIVE = () => (ORG?.subjects || []).filter(s => s.is_elective).map(s => s.name);
function scoreModeField(e = {}, rules = []) {
  if (!ORG?.capabilities?.assigned_scores || !rules.length) return '';
  const mode = e.score_mode || 'raw';
  return `<div class="grid2"><div><label class="f">计分方式</label><select name="score_mode"><option value="raw" ${mode === 'raw' ? 'selected' : ''}>原始分</option>
      <option value="assigned" ${mode === 'assigned' ? 'selected' : ''}>赋分（只用于再选科目：${esc(ELECTIVE().join('、') || '—')}）</option></select></div>
    <div><label class="f">赋分规则</label><select name="score_rule_id">${rules.map(r => `<option value="${r.id}" ${e.score_rule_id === r.id ? 'selected' : ''}>${esc(r.name)}（第 ${r.version} 版）</option>`).join('')}</select></div></div>
    <div class="small muted" style="margin-top:-6px">赋分在全体已发布答卷中计算，改分、补录、撤回后自动重算；老师、学生、家长同时看到原始分和赋分，统考总分按所选分数计算。</div>`;
}
const scoreRules = () => (ORG?.capabilities?.assigned_scores ? api('/api/score-rules').then(d => d.rules || []).catch(() => []) : Promise.resolve([]));

/* 学科下拉：来自本校学科表（学校管理员在「学科设置」维护）；value 可以是“数学、物理”这样的多门，取第一门 */
const SUBJECTS_OF = () => (ORG && ORG.subjects ? ORG.subjects.map(s => s.name) : ['语文', '数学', '英语']);
function subjectSelect(name, value, opts = {}) {
  const list = SUBJECTS_OF(), v = String(value || '').split(/[,，、/;；]/)[0].trim();
  const extra = v && !list.includes(v) ? `<option value="${esc(v)}" selected>${esc(v)}（不在学科表）</option>` : '';
  return `<select name="${name}" ${opts.attrs || ''}>${opts.empty ? `<option value="">${opts.empty}</option>` : ''}${extra}${list.map(x => `<option ${x === v ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select>`;
}
function subjectList() { return ''; }

async function newExamModal() {
  const [classes, terms, groups, rules] = await Promise.all([
    api('/api/teacher/classes'),
    api('/api/school/terms').catch(() => []),
    api('/api/exam-groups').catch(() => []),
    scoreRules(),
  ]);
  if (!classes.length) { toast('你还没有任教班级，请先到“我的班级”用班级邀请码加入', true); location.hash = '#/myclasses'; return; }
  const m = document.createElement('div'); m.className = 'modal';
  m.innerHTML = `<form class="card" style="display:flex;flex-direction:column;gap:12px">
    <h2>新建考试</h2>
    <div class="grid2"><div><label class="f">考试名称</label><input type="text" name="title" required placeholder="例如：高三数学 12 月月考"></div>
    <div><label class="f">学科</label>${subjectSelect('subject', classes.find(c => c.subject)?.subject || '数学')}</div>
    ${terms.length ? `<div><label class="f">所属学期</label><select name="term_id">${terms.map(t => `<option value="${t.id}" ${t.is_current ? 'selected' : ''}>${esc(t.name)}</option>`).join('')}</select></div>` : ''}
    ${groups.length ? `<div><label class="f">归属统考批次（选填）</label><select name="group_id"><option value="">单科考试（不归属统考）</option>${groups.map(g => `<option value="${g.id}">${esc(g.title)}</option>`).join('')}</select></div>` : ''}</div>
    <div><label class="f">参加考试的班级</label><div class="row">${classes.map((c, i) => `<label class="pill" style="padding:6px 12px;font-size:14px;cursor:pointer"><input type="checkbox" name="cls" value="${c.id}" ${i ? '' : 'checked'}> ${esc(c.name)}</label>`).join('')}</div></div>
    <div><label class="f">试卷类型</label><div class="kindopt">
      <label><input type="radio" name="kind" value="A" checked><b>标准答题卡</b><div class="small muted">系统生成答题卡（定位块、学号涂卡、二维码），学生在答题卡上作答。识别最准，适合正式考试。</div></label>
      <label><input type="radio" name="kind" value="B"><b>在试卷上作答</b><div class="small muted">上传原卷作为模板，学生直接在试卷上写。适合日常作业和周测。</div></label></div></div>
    <div><label class="f">评分规则</label><select name="rule"><option value="answer_first">答案优先：最终答案错误，本题记 0 分</option><option value="steps">按步骤给分：每个得分点独立判分</option></select></div>
    ${scoreModeField({}, rules)}
    ${gradingModeField({})}
    ${examMultiField({})}
    <fieldset id="lay" style="border:1px solid var(--line);border-radius:10px;padding:10px 12px"><legend class="small muted">答题卡版式（之后可以修改）</legend>
      <div class="grid2"><div><label class="f">单选题数</label><input type="number" name="choice" value="8" min="0" max="40"></div>
      <div><label class="f">多选题数</label><input type="number" name="multi" value="3" min="0" max="20"></div>
      <div><label class="f">填空题数</label><input type="number" name="fill" value="3" min="0" max="20"></div>
      <div><label class="f">解答题作答框高度（毫米，逗号分隔）</label><input type="text" name="solve" value="60,70,70,80,80"></div></div></fieldset>
    <div class="row" style="justify-content:flex-end"><button type="button" class="btn alt" id="cancel">取消</button><button class="btn red">创建</button></div></form>`;
  document.body.appendChild(m);
  const f = $('form', m);
  f.kind.forEach(r => r.onchange = () => $('#lay', m).hidden = f.kind.value !== 'A');
  $('#cancel', m).onclick = () => m.remove();
  m.onclick = e => { if (e.target === m) m.remove(); };
  f.onsubmit = guard(async e => {
    e.preventDefault();
    const body = {
      title: f.title.value, subject: f.subject.value, kind: f.kind.value, rule: f.rule.value, grading_mode: f.grading_mode.value, multi_partial_rule: multiRuleOf(f), score_step: +f.score_step.value,
      class_ids: $$('input[name=cls]:checked', m).map(x => +x.value),
      term_id: f.term_id?.value ? +f.term_id.value : undefined,
      group_id: f.group_id?.value ? +f.group_id.value : undefined,
      ...(f.score_mode ? { score_mode: f.score_mode.value, score_rule_id: +f.score_rule_id.value } : {}),
    };
    if (body.kind === 'A') body.layout = { choice: +f.choice.value, multi: +f.multi.value, fill: +f.fill.value, solve: f.solve.value.split(/[,，\s]+/).filter(Boolean).map(Number) };
    const r = await api('/api/exams', { method: 'POST', json: body });
    m.remove(); location.hash = `#/exam/${r.id}/${body.kind === 'A' ? 'key' : 'tpl'}`;
  });
}

/* 打分板（v1.1 T18）：按满分和给分步长生成分值按钮 */
const EXAM_STEP = ex => +(ex && ex.score_step) || 1;
function padVals(max, step) { const out = []; for (let v = 0; v <= +max + 1e-9; v += step) out.push(+v.toFixed(1)); return out; }

/* 多选题少选规则（v1.1 T21） */
const MULTI_RULE = { ratio: '按比例给分', zero: '少选不给分', fixed: '少选固定给分' };
function multiRuleField(q) {
  const r = q.multi_rule || '', kind = r.startsWith('fixed') ? 'fixed' : r, v = r.startsWith('fixed:') ? r.split(':')[1] : 2;
  return `<div><label class="f">少选得分</label><div class="row" style="gap:4px;flex-wrap:nowrap"><select data-mr>
    <option value="" ${!kind ? 'selected' : ''}>按考试设置</option>${Object.entries(MULTI_RULE).map(([k, t]) => `<option value="${k}" ${kind === k ? 'selected' : ''}>${t}</option>`).join('')}</select>
    <input type="number" data-mrv step="0.5" min="0" value="${esc(v)}" style="width:64px" ${kind === 'fixed' ? '' : 'hidden'} title="少选给几分"></div></div>`;
}
function examMultiField(e) {
  const r = e.multi_partial_rule || 'ratio', kind = r.startsWith('fixed') ? 'fixed' : r, v = r.startsWith('fixed:') ? r.split(':')[1] : 2;
  return `<div class="grid2"><div><label class="f">多选题少选</label><div class="row" style="gap:4px;flex-wrap:nowrap"><select name="multi_kind" onchange="this.form.multi_fixed.hidden=this.value!=='fixed'">
    ${Object.entries(MULTI_RULE).map(([k, t]) => `<option value="${k}" ${kind === k ? 'selected' : ''}>${t}</option>`).join('')}</select>
    <input type="number" name="multi_fixed" step="0.5" min="0" value="${esc(v)}" style="width:70px" ${kind === 'fixed' ? '' : 'hidden'} title="少选给几分"></div>
    <div class="small muted" style="margin-top:4px">全对满分；有错选、不选 0 分。单道题可以在“答案与解析”里单独设置。</div></div>
    <div><label class="f">打分板给分步长</label><select name="score_step"><option value="1" ${+e.score_step !== .5 ? 'selected' : ''}>1 分</option><option value="0.5" ${+e.score_step === .5 ? 'selected' : ''}>0.5 分</option></select></div></div>`;
}
const multiRuleOf = f => f.multi_kind.value === 'fixed' ? `fixed:${+f.multi_fixed.value || 0}` : f.multi_kind.value;
async function confirmRescorePublished(eid, n) {
  if (!confirm(`有 ${n} 道已发布的多选题按新规则得分会变化。现在重算吗？每处改分都会留痕，并通知学生和家长。`)) return;
  const r = await api(`/api/exams/${eid}/rescore-multi`, { method: 'POST', json: { confirm: true } });
  toast(`已重算 ${r.rescored} 道已发布的题目`);
}

/* 阅卷方式（v1.1 T9）：任何场景 AI 都不给主观题正式分 */
const GRADING_MODE = { teacher_only: '老师打分', ai_assist: '双评：AI 参考 + 老师打分' };
function gradingModeField(e) {
  const v = e.grading_mode || 'teacher_only';
  return `<div><label class="f">主观题阅卷方式</label><select name="grading_mode">
    <option value="teacher_only" ${v === 'teacher_only' ? 'selected' : ''}>老师打分（主观题不调用 AI）</option>
    <option value="ai_assist" ${v === 'ai_assist' ? 'selected' : ''}>双评：AI 给参考分，老师打正式分</option></select>
    <div class="small muted" style="margin-top:4px">客观题（选择、填空）由系统自动判分。解答题的正式分数只能由老师打，AI 参考分不会计入成绩。</div></div>`;
}

/* ---------------------------------------------------------------- 考试详情 */
let EXAM = null, QS = [];
async function renderExam(id, tab) {
  EXAM = await api(`/api/exams/${id}`);
  const e = EXAM;
  const tabs = e.can_edit
    ? [['key', '答案与解析'], ['tpl', e.kind === 'A' ? '答题卡' : '原卷与切题'], ['subs', '答卷批改'], ['qgrade', '按题复核'], ['progress', '阅卷进度'], ['stats', '成绩分析']]
    : e.blind_grader_only ? [['qgrade', '按题复核（匿名）'], ['progress', '我的阅卷任务']]
    : (e.can_grade ? [['qgrade', '按题复核'], ['progress', '阅卷进度'], ['subs', '答卷'], ['stats', '成绩分析']] : [['subs', '答卷'], ['qgrade', '按题查看'], ['progress', '阅卷进度'], ['stats', '成绩分析']]);
  if (!tabs.some(t => t[0] === tab)) tab = tabs[0][0];
  main.innerHTML = `<div class="head"><a href="#/exams" class="btn ghost sm">← 考试</a><h1>${esc(e.title)}</h1>
    <span class="pill ${e.kind === 'A' ? 'ink' : ''}">${KIND[e.kind]}</span>
    <span class="small muted">${esc(e.subject || '')}</span>
    ${e.score_mode === 'assigned' ? `<span class="pill ink" title="${esc(e.score_rule_name || '')}（第 ${e.score_rule_version} 版）">赋分</span>` : ''}
    <span class="pill ${e.grading_mode === 'ai_assist' ? 'ink' : ''}" title="主观题正式分数由老师打">${GRADING_MODE[e.grading_mode] || GRADING_MODE.teacher_only}</span>
    ${e.can_edit ? `<select id="rule" style="width:auto"><option value="answer_first">答案优先（错记 0 分）</option><option value="steps">按步骤给分</option></select>
      <button class="btn ghost sm" id="editexam">编辑考试</button><button class="btn ghost sm" id="candlist">考号名单</button><button class="btn ghost sm" id="delexam" style="color:var(--red)">删除</button>` : '<span class="pill">只读</span> <button class="btn ghost sm" id="candlist">考号名单</button>'}
    ${e.can_assign ? '<a class="btn ghost sm" href="#/exam/' + e.id + '/progress">阅卷分配</a>' : ''}</div>
    ${e.score_mode === 'assigned' && e.score_rule_outdated && e.can_edit ? `<div class="card small" style="padding:10px 14px;margin-bottom:12px;background:var(--warnsoft)">学校修改了赋分规则“${esc(e.score_rule_name)}”。本场考试仍按选定时的第 ${e.score_rule_version} 版计算。<button class="btn sm" id="rulenew">改用最新版本</button></div>` : ''}
    ${e.status_msg ? `<div class="card small" style="padding:10px 14px;margin-bottom:12px;${e.status === 'building' ? 'background:var(--warnsoft)' : ''}">${e.status === 'building' ? '⏳ ' : ''}<span id="bstatus">${esc(e.status_msg)}</span></div>` : ''}
    <nav class="tabs">${tabs.map(([k, t]) => `<a href="#/exam/${id}/${k}" class="${k === tab ? 'on' : ''}">${t}</a>`).join('')}</nav>
    <section id="tab"></section>`;
  if (e.can_edit) $('#rule').value = e.rule;
  const rn = $('#rulenew'); if (rn) rn.onclick = guard(async () => {
    if (!confirm('改用最新版本的赋分规则？本场考试的赋分会重新计算。')) return;
    await api(`/api/exams/${id}`, { method: 'PATCH', json: { score_mode: 'assigned', refresh_rule_version: true } }); toast('已改用最新版本'); route();
  });
  $('#candlist').onclick = guard(() => candidatesModal(`/api/exams/${id}/candidates`, `/api/exams/${id}/candidates`, e.title, !!e.can_edit,
    e.group_id ? ' 统考的考号一般由学校在统考批次里统一导入。' : ''));
  if (e.can_edit) $('#rule').onchange = guard(async ev => { await api(`/api/exams/${id}`, { method: 'PATCH', json: { rule: ev.target.value } }); toast('评分规则已更新，对之后批改的答卷生效'); });
  if (e.can_edit) {
    $('#editexam').onclick = guard(editExamModal);
    $('#delexam').onclick = guard(async () => {
      const subs = await api(`/api/exams/${id}/submissions`);
      if (!confirm(`删除考试“${e.title}”？${subs.length ? `\n\n其中 ${subs.length} 份答卷、成绩和批改记录会一起删除，学生和家长也将看不到，无法恢复。` : ''}`)) return;
      if (subs.length && prompt(`请输入考试名称确认删除：${e.title}`) !== e.title) return toast('名称不一致，已取消', true);
      await api(`/api/exams/${id}`, { method: 'DELETE' }); LEAVE_GUARD = null; toast('已删除'); location.hash = '#/exams';
    });
  }
  if (e.status === 'building') poll(() => api(`/api/exams/${id}`), x => [x.status, x.status_msg], x => {
    if (x.status === 'building') { const b = $('#bstatus'); if (b) b.textContent = x.status_msg; return; }
    if (LEAVE_GUARD && LEAVE_GUARD()) {
      const b = $('#bstatus'); if (b) b.innerHTML = `${esc(x.status_msg)} <button class="btn sm" id="reloadexam">刷新页面查看结果</button>（你有未保存的修改，请先保存）`;
      const r = $('#reloadexam'); if (r) r.onclick = () => { LEAVE_GUARD = null; route(); };
    } else route();
  }, x => x.status !== 'building');
  ({ key: tabKey, tpl: tabTpl, subs: tabSubs, qgrade: window.tabByQuestion, progress: window.tabProgress, stats: tabStats }[tab] || tabKey)(e);
}

async function editExamModal() {
  const e = EXAM;
  const [classes, terms, groups, rules] = await Promise.all([
    api('/api/teacher/classes'),
    api('/api/school/terms').catch(() => []),
    api('/api/exam-groups').catch(() => []),
    scoreRules(),
  ]);
  const cur = new Set(e.class_ids || []);
  modal(`<h2>编辑考试</h2><div class="grid2"><div><label class="f">考试名称</label><input type="text" name="title" value="${esc(e.title)}" required></div>
    <div><label class="f">学科</label>${subjectSelect('subject', e.subject)}</div>
    ${terms.length ? `<div><label class="f">所属学期</label><select name="term_id">${terms.map(t => `<option value="${t.id}" ${e.term_id === t.id ? 'selected' : ''}>${esc(t.name)}</option>`).join('')}</select></div>` : ''}
    ${groups.length ? `<div><label class="f">归属统考批次</label><select name="group_id"><option value="">单科考试</option>${groups.map(g => `<option value="${g.id}" ${e.group_id === g.id ? 'selected' : ''}>${esc(g.title)}</option>`).join('')}</select></div>` : ''}</div>
    ${scoreModeField(e, rules)}
    ${gradingModeField(e)}
    ${examMultiField(e)}
    <div class="small muted" style="margin-top:-6px">修改阅卷方式只影响之后批改（或重新批改）的答卷。</div>
    <label class="small"><input type="checkbox" name="blind_review" ${e.blind_review ? 'checked' : ''}> 开启按题复核匿名盲评<span class="muted">（阅卷界面不显示姓名，减少打分时受学生身份影响；同年级老师在其他页面仍能看到学生）</span></label>
    <div><label class="f">参加考试的班级</label><div class="row">${classes.map(c => `<label class="pill" style="padding:6px 12px;font-size:14px;cursor:pointer"><input type="checkbox" name="cls${c.id}" ${cur.has(c.id) ? 'checked' : ''}> ${esc(c.name)}</label>`).join('')}</div>
    <div class="small muted" style="margin-top:4px">去掉某个班级后，该班学生的答卷仍然保留，但不再计入名单对照。</div></div>`,
    async (d, form) => {
      const class_ids = classes.filter(c => d['cls' + c.id]).map(c => c.id);
      if (!class_ids.length) throw new Error('请至少选择一个班级');
      const res = await api(`/api/exams/${e.id}`, {
        method: 'PATCH',
        json: {
          title: d.title, subject: d.subject, class_ids,
          term_id: d.term_id ? +d.term_id : null,
          group_id: d.group_id ? +d.group_id : null,
          blind_review: !!form.elements.blind_review?.checked, grading_mode: d.grading_mode,
          multi_partial_rule: multiRuleOf(form.elements), score_step: +d.score_step,
          ...(form.elements.score_mode ? { score_mode: d.score_mode, score_rule_id: +d.score_rule_id } : {}),
        },
      }); toast(res.rescored ? `已保存，${res.rescored} 道未发布的多选题已按新规则重算` : '已保存');
      if (res.published_pending) await confirmRescorePublished(e.id, res.published_pending);
      route();
    });
}

function originalUploader(label) {
  return `<span class="btn red">${label}<input type="file" id="orig" accept="image/*,.pdf" multiple></span>`;
}
function bindOriginal() {
  const inp = $('#orig'); if (!inp) return;
  inp.onchange = guard(async () => {
    if (!inp.files.length) return;
    const fd = new FormData(); [...inp.files].forEach(f => fd.append('files', f));
    await api(`/api/exams/${EXAM.id}/original`, { method: 'POST', body: fd });
    toast('原卷已上传，正在识别'); route();
  });
}

let QS_SAVED = '[]', QOPEN = new Set(), KP_SUGGEST = [];
const qsDirty = () => JSON.stringify(QS) !== QS_SAVED;
function tabKey(e) {
  QS = JSON.parse(JSON.stringify(e.questions)); QS_SAVED = JSON.stringify(QS); QOPEN = new Set();
  LEAVE_GUARD = qsDirty;
  const T = $('#tab');
  api('/api/knowledge-points?subject=' + encodeURIComponent(e.subject || '')).then(list => {
    KP_SUGGEST = list.map(x => x.name);
    const dl = $('#kplist'); if (dl) dl.innerHTML = KP_SUGGEST.map(x => `<option value="${esc(x)}">`).join('');
  }).catch(() => {});
  T.innerHTML = `<div class="card" style="margin-bottom:14px"><div class="row">
      <div style="flex:1;min-width:240px"><b>题目、标准答案与解析</b><div class="small muted">${CFG?.solve ? '上传原卷后，AI 会自动识别每道题、解出答案、生成得分点和解析。AI 的答案请老师审核后再批改。' : '当前没有配置解题模型，不能自动解题，请手动填写答案。请平台管理员在“模型与厂商”里配置后可自动生成。'}</div></div>
      ${originalUploader(e.kind === 'B' ? (e.pages.length ? '重新上传原卷' : '上传原卷') : '上传原卷让 AI 解题')}
      <button class="btn" id="save">保存</button></div></div>
    ${e.kind === 'B' && !e.pages.length ? `<div class="card empty"><b>先上传原卷</b>“在试卷上作答”需要一份空白原卷（照片或 PDF）作为模板，系统会自动切题。</div>` : ''}
    <div id="qsync"></div><datalist id="kplist">${KP_SUGGEST.map(x => `<option value="${esc(x)}">`).join('')}</datalist><div id="qlist"></div>${e.kind === 'B' ? '<button class="btn ghost" id="addq">＋ 添加题目</button>' : ''}`;
  bindOriginal();
  drawQs();
  $('#save').onclick = guard(saveQs);
  if ($('#addq')) $('#addq').onclick = () => { const n = QS.length ? Math.max(...QS.map(q => +q.qno || 0)) + 1 : 1; QS.push({ qno: String(n), qtype: 'solve', score: 12, answer: '', rubric: [], solution: [] }); drawQs(); };
}
/* B 类：题目与切题区域按题号对应，不一致时提醒（否则会漏批或错位） */
function syncWarn() {
  const box = $('#qsync'); if (!box || EXAM.kind !== 'B') return;
  const rq = new Set(EXAM.regions.filter(r => r.qno && r.kind !== 'name').map(r => String(r.qno)));
  const qq = new Set(QS.map(q => String(q.qno)));
  const noReg = [...qq].filter(x => !rq.has(x)), noQ = [...rq].filter(x => !qq.has(x));
  box.innerHTML = noReg.length || noQ.length ? `<div class="card small" style="background:var(--warnsoft);margin-bottom:12px;padding:10px 14px">题目和切题区域对不上：
    ${noReg.length ? `第 ${noReg.map(esc).join('、')} 题没有切题区域（学生作答不会被批改）` : ''}${noReg.length && noQ.length ? '；' : ''}${noQ.length ? `区域里的第 ${noQ.map(esc).join('、')} 题没有题目和答案` : ''}。
    请到 <a href="#/exam/${EXAM.id}/tpl">原卷与切题</a> 调整区域，或在这里增删题目。</div>` : '';
}
function drawQs() {
  $$('#qlist .qcard details').forEach(d => { const i = +d.closest('.qcard').dataset.i; d.open ? QOPEN.add(i) : QOPEN.delete(i); });
  $('#qlist').innerHTML = QS.map((q, i) => `<div class="qcard" data-i="${i}">
    <div class="top"><div><label class="f">题号</label><input type="text" data-k="qno" value="${esc(q.qno)}"></div>
      <div><label class="f">题型</label><select data-k="qtype">${Object.entries(QTYPE).map(([k, v]) => `<option value="${k}" ${q.qtype === k ? 'selected' : ''}>${v}</option>`).join('')}</select></div>
      <div><label class="f">分值</label><input type="number" step="0.5" min="0" data-k="score" value="${esc(q.score)}"></div>
      <div><label class="f">标准答案${q.qtype === 'choice' || q.qtype === 'multi' ? '（选项字母，如 B / ACD）' : '（最终结果）'}</label><input type="text" data-k="answer" value="${esc(q.answer)}" placeholder="${q.qtype === 'solve' ? '如 x = 7；多问用分号分隔' : ''}" style="${q.answer ? '' : 'border-color:var(--red)'}"></div>
      ${q.qtype === 'multi' ? multiRuleField(q) : ''}${q.qtype === 'solve' ? `<div><label class="f">给分步长</label><select data-k="score_step"><option value="0" ${!+q.score_step ? 'selected' : ''}>按考试设置</option><option value="1" ${+q.score_step === 1 ? 'selected' : ''}>1 分</option><option value="0.5" ${+q.score_step === .5 ? 'selected' : ''}>0.5 分</option></select></div>` : ''}
      <div class="row" style="gap:6px">${q.ai_generated ? '<span class="pill warn" title="由 AI 生成，请核对">AI</span>' : ''}${EXAM.kind === 'B' ? `<button class="btn ghost sm" data-del="${i}">删除</button>` : ''}</div></div>
    <div class="two"><div><label class="f">题干</label><textarea data-k="stem" rows="2" placeholder="可留空">${esc(q.stem)}</textarea></div>
      <div><label class="f">知识点（用“、”分隔）</label><input type="text" data-k="knowledge" list="kplist" value="${esc(q.knowledge)}" placeholder="如 导数的应用"></div></div>
    <details ${QOPEN.has(i) || (q.qtype === 'solve' && !QOPEN.size) ? 'open' : ''}><summary>标准解答、得分点与解析</summary>
      ${q.qtype === 'solve' ? `<label class="f" style="margin-top:8px">得分点（分值之和应等于本题分值）</label><div data-rub="${i}">${(q.rubric || []).map((r, j) => `<div class="rub"><input type="text" data-rk="point" data-j="${j}" value="${esc(r.point)}" placeholder="得分点"><input type="number" step="0.5" data-rk="score" data-j="${j}" value="${esc(r.score)}"><button type="button" class="btn ghost sm" data-rdel="${j}">×</button></div>`).join('')}</div>
      <button type="button" class="btn ghost sm" data-radd="${i}">＋ 得分点</button>` : ''}
      <div class="two"><div><label class="f">标准解答（每行一步）</label><textarea data-k="solution" rows="5">${esc((q.solution || []).join('\n'))}</textarea></div>
        <div>${hwCard(q.solution) || '<div class="small muted" style="padding-top:22px">填写后在这里预览手写体效果</div>'}</div></div>
      <div class="two"><div><label class="f">解题思路</label><textarea data-k="thinking" rows="2">${esc(q.thinking)}</textarea></div>
        <div><label class="f">易错点</label><textarea data-k="pitfalls" rows="2">${esc(q.pitfalls)}</textarea></div></div>
    </details></div>`).join('') || '<div class="empty">还没有题目</div>';
  $$('#qlist .qcard').forEach(card => {
    const q = QS[+card.dataset.i];
    card.addEventListener('input', ev => {
      const t = ev.target;
      if (t.dataset.k) q[t.dataset.k] = t.dataset.k === 'solution' ? t.value.split('\n') : (t.dataset.k === 'score' || t.dataset.k === 'score_step') ? +t.value : t.value;
      if (t.dataset.mr != null || t.dataset.mrv != null) {
        const kind = $('[data-mr]', card).value, v = $('[data-mrv]', card);
        v.hidden = kind !== 'fixed'; q.multi_rule = kind === 'fixed' ? `fixed:${+v.value || 0}` : kind;
      }
      if (t.dataset.rk) q.rubric[+t.dataset.j][t.dataset.rk] = t.dataset.rk === 'score' ? +t.value : t.value;
    });
    card.addEventListener('change', ev => { if (ev.target.dataset.k === 'qtype' || ev.target.dataset.k === 'solution') drawQs(); });
    card.addEventListener('click', ev => {
      const t = ev.target;
      if (t.dataset.del != null) { QS.splice(+t.dataset.del, 1); drawQs(); }
      if (t.dataset.radd != null) { (q.rubric = q.rubric || []).push({ point: '', score: 2 }); drawQs(); }
      if (t.dataset.rdel != null) { q.rubric.splice(+t.dataset.rdel, 1); drawQs(); }
    });
  });
  syncWarn();
}
async function saveQs() {
  for (const q of QS) {
    if (q.qtype === 'solve' && q.rubric?.length) {
      const s = q.rubric.reduce((a, r) => a + (+r.score || 0), 0);
      if (Math.abs(s - (+q.score || 0)) > 0.01) { toast(`第 ${q.qno} 题：得分点合计 ${s} 分，与题目分值 ${q.score} 分不一致`, true); return; }
    }
    q.solution = (q.solution || []).filter(l => String(l).trim());
  }
  const r = await api(`/api/exams/${EXAM.id}/questions`, { method: 'PUT', json: { questions: QS } });
  toast(r.rescored ? `已保存，${r.rescored} 道未发布的多选题已按新规则重算` : '已保存');
  if (r.published_pending) await confirmRescorePublished(EXAM.id, r.published_pending); EXAM = await api(`/api/exams/${EXAM.id}`); QS = JSON.parse(JSON.stringify(EXAM.questions)); QS_SAVED = JSON.stringify(QS); drawQs();
}

/* ---------------------------------------------------------------- 模板 */
let REGS = [], selReg = -1;
function tabTpl(e) {
  const T = $('#tab');
  REGS = JSON.parse(JSON.stringify(e.regions)); selReg = -1;
  const regSaved = JSON.stringify(REGS);
  if (e.kind === 'B') LEAVE_GUARD = () => JSON.stringify(REGS) !== regSaved;
  if (e.kind === 'A') {
    const L = e.layout || {};
    T.innerHTML = `<div class="split"><div id="pages"></div><div class="side card">
      <h3 style="font-size:17px;margin-bottom:10px">答题卡</h3>
      <div class="row" style="margin-bottom:14px"><button class="btn red" id="dl1">下载空白答题卡</button><button class="btn alt" id="dl2">每名学生一份（带二维码）</button></div>
      <p class="small muted">每页四角有定位块，右上角二维码记录考试和页码；“每名学生一份”会把学号写进二维码、姓名印在卡上，识别学生最可靠。也可以用空白卡，学生填涂学号。</p>
      <h3 style="font-size:15px;margin:16px 0 8px">修改版式</h3>
      <div class="grid2"><div><label class="f">单选题数</label><input type="number" id="l_c" value="${L.choice ?? 8}"></div><div><label class="f">多选题数</label><input type="number" id="l_m" value="${L.multi ?? 3}"></div>
      <div><label class="f">填空题数</label><input type="number" id="l_f" value="${esc(L.fill ?? 3)}"></div><div><label class="f">解答题框高度（毫米）</label><input type="text" id="l_s" value="${esc((L.solve || [60, 70, 70, 80, 80]).join(','))}"></div></div>
      <p class="small" style="color:var(--warn)">重新生成后题号会重新编排，已录入的答案按题号保留；已打印的旧答题卡不能再使用。</p>
      <button class="btn" id="regen">重新生成答题卡</button></div></div>`;
    $('#dl1').onclick = () => download(`/api/exams/${e.id}/sheet.pdf`, `答题卡_${e.title}.pdf`);
    $('#dl2').onclick = () => download(`/api/exams/${e.id}/sheet.pdf?students=1`, `答题卡_每人一份_${e.title}.pdf`);
    $('#regen').onclick = guard(async () => {
      if (!confirm('确定重新生成答题卡？')) return;
      await api(`/api/exams/${e.id}`, { method: 'PATCH', json: { layout: { choice: +$('#l_c').value, multi: +$('#l_m').value, fill: +$('#l_f').value, solve: $('#l_s').value.split(/[,，\s]+/).filter(Boolean).map(Number) } } });
      toast('已重新生成'); route();
    });
    drawTpl(false);
    return;
  }
  if (!e.pages.length) {
    T.innerHTML = `<div class="card empty"><b>上传空白原卷</b><p>照片或 PDF 都可以，多页试卷请一起上传。系统会以原卷为模板，按题号自动切题。</p>${originalUploader('选择原卷文件')}</div>`;
    bindOriginal(); return;
  }
  T.innerHTML = `<div class="split"><div id="pages"></div><div class="side card">
    <div class="row" style="margin-bottom:8px"><h3 style="font-size:17px;margin-right:auto">题目区域</h3>${originalUploader('重新上传原卷')}</div>
    <p class="small muted">每个区域包含一道题的题干和作答空间。选中一个区域后，在左边试卷上拖动鼠标即可重新框选；学生答卷会自动对齐到原卷，用同一套区域切题。</p>
    <div id="reglist"></div>
    <div class="row" style="margin-top:10px"><button class="btn ghost sm" id="addr">＋ 新增区域</button><button class="btn" id="saver" style="margin-left:auto">保存区域</button></div></div></div>`;
  bindOriginal();
  drawTpl(true);
  $('#addr').onclick = () => { const n = REGS.filter(r => r.qno).length ? Math.max(...REGS.map(r => +r.qno || 0)) + 1 : 1; REGS.push({ page_no: 1, qno: String(n), kind: 'solve', bbox: [0.1, 0.1, 0.8, 0.1], extra: {} }); selReg = REGS.length - 1; drawTpl(true); };
  $('#saver').onclick = guard(async () => {
    await api(`/api/exams/${e.id}/regions`, { method: 'PUT', json: { regions: REGS } });
    const qq = new Set(e.questions.map(q => String(q.qno))), rq = REGS.filter(r => r.qno && r.kind !== 'name').map(r => String(r.qno));
    const extra = rq.filter(x => !qq.has(x)), lack = [...qq].filter(x => !rq.includes(x));
    toast(extra.length || lack.length ? `区域已保存。注意：${lack.length ? `第 ${lack.join('、')} 题没有区域` : ''}${extra.length ? ` 第 ${extra.join('、')} 题还没有题目和答案` : ''}` : '区域已保存', !!(extra.length || lack.length));
    route();
  });
}
function drawTpl(editable) {
  const names = { student_id: '学号涂卡', name: '姓名', choice: '选择', fill: '填空', solve: '解答' };
  $('#pages').innerHTML = EXAM.pages.map(p => `<div class="tplwrap sheet" data-page="${esc(p.page_no)}" style="margin-bottom:18px"><img src="/${esc(p.image)}" alt="第 ${esc(p.page_no)} 页" draggable="false">
    ${REGS.map((r, i) => r.page_no === p.page_no ? `<div class="rg k-${esc(r.kind)} ${i === selReg ? 'sel' : ''}" data-i="${i}" style="left:${Number(r.bbox[0]) * 100}%;top:${Number(r.bbox[1]) * 100}%;width:${Number(r.bbox[2]) * 100}%;height:${Number(r.bbox[3]) * 100}%"><span>${r.qno ? esc(r.qno) + ' · ' : ''}${esc(names[r.kind] || r.kind)}</span></div>` : '').join('')}</div>`).join('');
  if (editable) {
    $('#reglist').innerHTML = `<table><tr><th>题号</th><th>类型</th><th>页</th><th></th></tr>${REGS.map((r, i) => `<tr style="${i === selReg ? 'background:#eef1f8' : ''}" data-sel="${i}">
      <td><input type="text" data-rq="${i}" value="${esc(r.qno)}" style="width:56px;min-height:30px;padding:2px 6px"></td>
      <td><select data-rk="${i}" style="min-height:30px;padding:2px 6px">${['choice', 'fill', 'solve', 'name'].map(k => `<option value="${k}" ${r.kind === k ? 'selected' : ''}>${names[k]}</option>`).join('')}</select></td>
      <td>${esc(r.page_no)}</td><td><button class="btn ghost sm" data-rx="${i}">删除</button></td></tr>`).join('')}</table>`;
    $('#reglist').onclick = ev => {
      const t = ev.target;
      if (t.dataset.rx != null) { REGS.splice(+t.dataset.rx, 1); selReg = -1; drawTpl(true); return; }
      const tr = t.closest('[data-sel]'); if (tr && !['INPUT', 'SELECT'].includes(t.tagName)) { selReg = +tr.dataset.sel; drawTpl(true); }
    };
    $('#reglist').oninput = ev => { const t = ev.target; if (t.dataset.rq != null) REGS[+t.dataset.rq].qno = t.value; if (t.dataset.rk != null) REGS[+t.dataset.rk].kind = t.value; };
    $$('#pages .tplwrap').forEach(w => {
      w.onmousedown = ev => {
        const rg = ev.target.closest('.rg'); if (rg) { selReg = +rg.dataset.i; drawTpl(true); return; }
        if (selReg < 0) { toast('先在右侧选中一个区域，再在试卷上拖动框选'); return; }
        ev.preventDefault();
        const box = w.getBoundingClientRect(), x0 = (ev.clientX - box.left) / box.width, y0 = (ev.clientY - box.top) / box.height;
        const g = document.createElement('div'); g.className = 'rg sel'; w.appendChild(g);
        const mv = e2 => { const x1 = Math.min(1, Math.max(0, (e2.clientX - box.left) / box.width)), y1 = Math.min(1, Math.max(0, (e2.clientY - box.top) / box.height));
          Object.assign(g.style, { left: Math.min(x0, x1) * 100 + '%', top: Math.min(y0, y1) * 100 + '%', width: Math.abs(x1 - x0) * 100 + '%', height: Math.abs(y1 - y0) * 100 + '%' }); g._b = [Math.min(x0, x1), Math.min(y0, y1), Math.abs(x1 - x0), Math.abs(y1 - y0)]; };
        const up = () => { removeEventListener('mousemove', mv); removeEventListener('mouseup', up);
          if (g._b && g._b[2] > 0.02 && g._b[3] > 0.01) { REGS[selReg].bbox = g._b.map(v => +v.toFixed(5)); REGS[selReg].page_no = +w.dataset.page; }
          drawTpl(true); };
        addEventListener('mousemove', mv); addEventListener('mouseup', up);
      };
    });
  }
}

/* ---------------------------------------------------------------- 答卷批改 */
const IDENT = { qr: '二维码', omr: '学号涂卡', qr_exam_no: '二维码（考号）', omr_exam_no: '考号涂卡', filename: '文件名', manual: '手动' };
const SUBF = {};   // 每场考试的筛选条件：{ status, cls, q }
function subMatch(s, f) {
  if (f.cls && String(s.class_id || '') !== f.cls) return false;
  if (f.q && !((s.name || '') + (s.student_no || '') + (s.source_name || '')).includes(f.q)) return false;
  switch (f.status) {
    case 'review': return s.status === 'done' && s.needs_review && !s.published;
    case 'unknown': return s.status === 'done' && !s.student_id;
    case 'error': return s.status === 'error';
    case 'busy': return s.status === 'queued' || s.status === 'processing';
    case 'unpub': return s.status === 'done' && !s.published;
    case 'pub': return !!s.published;
    case 'dup': return s.dup;
    default: return true;
  }
}
async function tabSubs(e) {
  const T = $('#tab');
  const [subs, cov] = await Promise.all([api(`/api/exams/${e.id}/submissions`), api(`/api/exams/${e.id}/coverage`)]);
  const f = SUBF[e.id] = SUBF[e.id] || { status: '', cls: '', q: '' };
  const busy = subs.some(s => s.status === 'queued' || s.status === 'processing');
  const noKey = e.questions.filter(q => !q.answer).length;
  const ro = !e.can_edit;
  const list = subs.filter(s => subMatch(s, f));
  const cnt = k => subs.filter(s => subMatch(s, { status: k })).length;
  const classes = [...new Map(subs.filter(s => s.class_id).map(s => [s.class_id, s.class_name])).entries()];
  const statusRow = s => s.status === 'done' ? '<span class="pill ok">已批改</span>'
    : s.status === 'error' ? `<span class="pill red">失败</span> <span class="small muted">${esc(s.status_msg)}</span>`
    : `<span class="pill warn">${s.status === 'queued' ? '排队中' : '处理中'}</span> <span class="small muted">${esc(s.status_msg)}</span>`;
  T.innerHTML = `${noKey && !ro ? `<div class="card small" style="background:var(--warnsoft);margin-bottom:12px;padding:10px 14px">还有 ${noKey} 道题没有标准答案，这些题无法批改。请先到“答案与解析”补全。</div>` : ''}
    <div class="drop" id="drop" ${ro ? 'hidden' : ''}><b style="color:var(--ink)">拖入学生答卷，或 <span class="btn red sm" style="vertical-align:middle">选择文件<input type="file" id="subs" accept="image/*,.pdf" multiple></span></b>
      <div class="small" style="margin-top:6px">每个文件是一名学生的答卷（照片或 PDF）。一个 PDF 里有多名学生时，按每份 ${e.pages.length || 1} 页自动拆分；页数不能整除时会提示，不会乱拆。学生通过答卷上的二维码、学号涂卡或文件名（含姓名或学号）自动识别。</div>
      <label class="small" style="display:inline-block;margin-top:6px"><input type="checkbox" id="single"> 每个文件整体算一名学生（不按页数拆分）</label></div>
    <div class="card" style="margin:14px 0;padding:12px 16px"><div class="row" style="gap:18px">
      <span>应交 <b>${cov.expected}</b></span><span>实交 <b>${cov.submitted}</b></span>
      <span>缺考 <b style="color:${cov.missing.length ? 'var(--red)' : 'inherit'}">${cov.missing.length}</b></span>
      ${cov.duplicates.length ? `<span>重复 <b style="color:var(--warn)">${cov.duplicates.length}</b> 人</span>` : ''}
      ${cov.unidentified ? `<span>未识别学生 <b style="color:var(--red)">${cov.unidentified}</b> 份</span>` : ''}
      ${cov.missing.length ? '<a href="javascript:void 0" id="showmiss" class="small">查看缺考名单</a>' : ''}</div>
      <div id="misslist" hidden class="small" style="margin-top:8px">${cov.missing.map(st => `<span class="pill">${esc(st.name)} ${esc(st.student_no)}${st.class_name ? ' · ' + esc(st.class_name) : ''}</span>`).join(' ')}</div>
      ${cov.duplicates.length ? `<div class="small muted" style="margin-top:6px">重复上传：${cov.duplicates.map(d => esc(d.student.name)).join('、')}。成绩统计只计每人最新的一份，多余的可以在下方“重复”筛选里删除。</div>` : ''}</div>
    <div class="row" style="margin-bottom:10px;gap:8px">
      <div class="row" id="sfilter" style="gap:4px">${[['', '全部', subs.length], ['review', '待复核', cnt('review')], ['unknown', '未识别', cnt('unknown')], ['error', '失败', cnt('error')], ['busy', '处理中', cnt('busy')], ['unpub', '未发布', cnt('unpub')], ['pub', '已发布', cnt('pub')], ['dup', '重复', cnt('dup')]]
        .filter(([k, , n]) => !k || n).map(([k, t, n]) => `<button class="btn ${f.status === k ? '' : 'ghost'} sm" data-f="${k}">${t} ${n}</button>`).join('')}</div>
      ${classes.length > 1 ? `<select id="fcls"><option value="">全部班级</option>${classes.map(([id, n]) => `<option value="${id}" ${f.cls === String(id) ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select>` : ''}
      <input type="text" id="fq" placeholder="搜索姓名、学号、文件名" value="${esc(f.q)}" style="width:200px">
      <span style="margin-left:auto" class="row"><button class="btn alt sm" id="csv">导出成绩 CSV</button>${ro ? '' : '<button class="btn sm" id="pub">发布全部已复核</button>'}</span></div>
    ${ro ? '' : `<div class="row small" id="bulk" style="margin-bottom:8px;gap:8px"><label><input type="checkbox" id="selall"> 全选当前列表</label><span class="muted" id="selinfo">未选择</span>
      <button class="btn ghost sm" data-bulk="publish">发布选中</button><button class="btn ghost sm" data-bulk="unpublish">撤回选中</button>
      <button class="btn ghost sm" data-bulk="regrade">重新批改选中</button><button class="btn ghost sm" data-bulk="delete" style="color:var(--red)">删除选中</button>
      ${cnt('error') ? `<button class="btn ghost sm" data-bulk="retryfail">重试全部失败（${cnt('error')}）</button>` : ''}
      <button class="btn ghost sm" data-bulk="regradeall" title="修改了标准答案或评分规则后使用">全部重新批改</button></div>`}
    <div class="card" style="padding:6px 12px">${list.length ? `<table><tr>${ro ? '' : '<th></th>'}<th>答卷</th><th>学生</th><th>状态</th><th class="n">得分</th><th>复核</th><th>发布</th><th></th></tr>
      ${list.map(s => `<tr>${ro ? '' : `<td><input type="checkbox" data-sel="${s.id}"></td>`}<td class="small">${esc(s.source_name)}</td>
        <td>${s.name ? `${esc(s.name)} <span class="small muted">${esc(s.student_no)}${s.class_name && classes.length > 1 ? ' · ' + esc(s.class_name) : ''}</span>` : '<span class="pill red">未识别</span>'}${s.identify ? ` <span class="small muted">· ${IDENT[s.identify] || ''}</span>` : ''}
          ${s.dup ? `<span class="pill warn" title="${s.dup_old ? '同一学生有更新的答卷，这份不计入统计' : '同一学生有多份答卷，统计只计这份最新的'}">${s.dup_old ? '重复（旧）' : '重复（最新）'}</span>` : ''}</td>
        <td>${statusRow(s)}</td>
        <td class="n">${s.status === 'done' ? `<b>${fmt(s.total)}</b> / ${fmt(s.max_total)}${s.assigned != null ? `<div class="small" title="赋分（${esc(s.assigned_level)} 等）">赋分 <b>${fmt(s.assigned)}</b> · ${esc(s.assigned_level)}</div>` : ''}` : ''}</td>
        <td>${s.problems ? `<span class="pill red" title="有未处理的问题卷，处理后才能发布">问题卷 ${s.problems}</span> ` : ''}${s.status === 'done' ? (s.ungraded ? `<span class="pill red" title="主观题必须由老师打分后才能发布">${s.ungraded} 题待打分</span>` : s.needs_review ? '<span class="pill warn">待复核</span>' : '<span class="pill">—</span>') : ''}</td>
        <td>${s.published ? '<span class="pill ok">已发布</span>' : ''}${s.parent_ack_at ? ` <span class="pill ok" title="${esc(s.parent_ack_by)} ${fmtDate(s.parent_ack_at)} ${esc(s.parent_ack_note || '')}">家长已阅</span>` : ''}</td>
        <td class="n" style="white-space:nowrap">${s.status === 'done' ? `<a class="btn sm" href="#/sub/${s.id}">${s.needs_review && !ro ? '复核' : '查看'}</a>` : ''}
          ${!ro && s.status === 'error' ? `<button class="btn sm" data-retry="${s.id}">重试</button>` : ''} ${ro ? '' : `<button class="btn ghost sm" data-del="${s.id}">删除</button>`}</td></tr>`).join('')}</table>`
      : `<div class="empty">${subs.length ? '没有符合筛选条件的答卷' : '还没有答卷'}</div>`}</div>`;
  const rerender = () => tabSubs(e);
  const up = guard(async files => {
    if (!files.length) return;
    const fd = new FormData(); [...files].forEach(x => fd.append('files', x));
    if ($('#single')?.checked) fd.append('split', 'single');
    toast(`正在上传 ${files.length} 个文件…`);
    const r = await api(`/api/exams/${e.id}/submissions`, { method: 'POST', body: fd });
    toast(`已加入批改队列：${r.created.length} 份`); rerender();
  });
  if (!ro) $('#subs').onchange = ev => up(ev.target.files);
  const d = $('#drop');
  d.ondragover = ev => { ev.preventDefault(); d.classList.add('on'); };
  d.ondragleave = () => d.classList.remove('on');
  d.ondrop = ev => { ev.preventDefault(); d.classList.remove('on'); up(ev.dataTransfer.files); };
  $('#csv').onclick = () => download(`/api/exams/${e.id}/scores.csv`, `成绩_${e.title}.csv`);
  const sm = $('#showmiss'); if (sm) sm.onclick = () => { $('#misslist').hidden = !$('#misslist').hidden; };
  $('#sfilter').onclick = ev => { const k = ev.target.dataset.f; if (k == null) return; f.status = k; rerender(); };
  const fc = $('#fcls'); if (fc) fc.onchange = () => { f.cls = fc.value; rerender(); };
  $('#fq').oninput = () => { clearTimeout(T._q); T._q = setTimeout(() => { f.q = $('#fq').value.trim(); rerender().then(() => { const q = $('#fq'); q.focus(); q.setSelectionRange(q.value.length, q.value.length); }); }, 300); };
  const sel = () => $$('[data-sel]', T).filter(x => x.checked).map(x => +x.dataset.sel);
  const upd = () => { const n = sel().length; const el = $('#selinfo'); if (el) el.textContent = n ? `已选 ${n} 份` : '未选择'; };
  if (!ro) {
    $('#selall').onchange = ev => { $$('[data-sel]', T).forEach(x => x.checked = ev.target.checked); upd(); };
    $$('[data-sel]', T).forEach(x => x.onchange = upd);
    $('#pub').onclick = guard(async () => { const r = await api(`/api/exams/${e.id}/publish`, { method: 'POST', json: {} }); toast(`已发布 ${r.published} 份，学生可以在学生端查看。${r.skipped_ungraded ? `${r.skipped_ungraded} 份还有主观题没有老师打分，未发布。` : ''}${r.skipped_problems ? `${r.skipped_problems} 份有未处理的问题卷，未发布。` : ''}${r.skipped_ungraded || r.skipped_problems ? '' : '待复核的答卷请复核后再发布'}`, !!(r.skipped_ungraded || r.skipped_problems)); rerender(); });
    $('#bulk').onclick = guard(async ev => {
      const a = ev.target.dataset.bulk; if (!a) return;
      const ids = sel();
      if (['publish', 'unpublish', 'regrade', 'delete'].includes(a) && !ids.length) return toast('请先勾选答卷', true);
      if (a === 'publish') { if (!confirm(`发布选中的 ${ids.length} 份答卷？客观题的待复核会一并视为已复核；主观题没有老师打分的、没有关联学生的不会发布。`)) return; const r = await api(`/api/exams/${e.id}/publish`, { method: 'POST', json: { ids } }); toast(`当前共发布 ${r.published} 份${r.skipped_ungraded ? `；${r.skipped_ungraded} 份有主观题待老师打分，未发布` : ''}`, !!r.skipped_ungraded); }
      if (a === 'unpublish') { if (!confirm(`撤回选中的 ${ids.length} 份答卷？学生和家长将暂时看不到。`)) return; const r = await api(`/api/exams/${e.id}/publish`, { method: 'POST', json: { ids, unpublish: true } }); toast(`已撤回 ${r.unpublished} 份`); }
      if (a === 'regrade') { if (!confirm(`重新批改选中的 ${ids.length} 份？老师改过的分数会被覆盖（主观题需要老师重新打分），已发布的会先撤回。`)) return; const r = await api(`/api/exams/${e.id}/regrade`, { method: 'POST', json: { ids } }); toast(`已加入队列 ${r.queued} 份`); }
      if (a === 'retryfail') { const r = await api(`/api/exams/${e.id}/regrade`, { method: 'POST', json: { scope: 'failed' } }); toast(`已重新加入队列 ${r.queued} 份`); }
      if (a === 'regradeall') { if (!confirm('全部重新批改？适用于修改了标准答案或评分规则之后。老师改过的分数会被覆盖（主观题需要老师重新打分），已发布的会先撤回。')) return; const r = await api(`/api/exams/${e.id}/regrade`, { method: 'POST', json: { scope: 'all' } }); toast(`已加入队列 ${r.queued} 份`); }
      if (a === 'delete') { if (!confirm(`删除选中的 ${ids.length} 份答卷？无法恢复。`)) return; for (const i of ids) await api(`/api/submissions/${i}`, { method: 'DELETE' }); toast(`已删除 ${ids.length} 份`); }
      rerender();
    });
  }
  T.onclick = guard(async ev => {
    const t = ev.target;
    if (t.dataset.del && confirm('删除这份答卷？')) { await api(`/api/submissions/${t.dataset.del}`, { method: 'DELETE' }); rerender(); }
    if (t.dataset.retry) { await api(`/api/submissions/${t.dataset.retry}/regrade`, { method: 'POST' }); toast('已重新加入批改队列'); rerender(); }
  });
  if (busy) poll(() => api(`/api/exams/${e.id}/submissions`), l => l.map(s => [s.id, s.status, s.status_msg]), () => {
    const y = scrollY, checked = sel(); return rerender().then(() => { scrollTo(0, y); checked.forEach(i => { const c = $(`[data-sel="${i}"]`, T); if (c) c.checked = true; }); upd(); });
  }, l => !l.some(s => s.status === 'queued' || s.status === 'processing'));
}

/* ---------------------------------------------------------------- 成绩分析 */
const STATC = {};
async function tabStats(e) {
  const cid = STATC[e.id] || '';
  const s = await api(`/api/exams/${e.id}/stats${cid ? '?class_id=' + cid : ''}`);
  const T = $('#tab');
  const clsBar = s.classes && s.classes.length > 1 ? `<div class="row" style="margin-bottom:12px;gap:4px" id="cbar"><button class="btn ${cid ? 'ghost' : ''} sm" data-c="">全部班级</button>${s.classes.map(c => `<button class="btn ${+cid === c.class_id ? '' : 'ghost'} sm" data-c="${c.class_id}">${esc(c.name)}</button>`).join('')}</div>` : '';
  const bindBar = () => { const b = $('#cbar'); if (b) b.onclick = ev => { const c = ev.target.dataset.c; if (c == null) return; STATC[e.id] = c; tabStats(e); }; };
  if (!s.count) { T.innerHTML = clsBar + '<div class="card empty"><b>还没有批改完成的答卷</b>批改后这里会显示分数分布、每题得分率和知识点薄弱项。</div>'; bindBar(); return; }
  const maxBin = Math.max(...s.distribution.map(d => d.count), 1);
  const cmp = s.classes && s.classes.length > 1 ? `<div class="card" style="margin-bottom:14px"><h3 style="font-size:16px;margin-bottom:8px">分班对比</h3>
    <table><tr><th>班级</th><th class="n">人数</th><th class="n">平均分</th><th class="n">最高分</th><th class="n">最低分</th><th class="n">及格率</th><th class="n">优秀率</th><th style="width:22%">平均得分率</th></tr>
    ${s.classes.map(c => `<tr ${+cid === c.class_id ? 'style="background:#eef1f8"' : ''}><td>${esc(c.name)}</td><td class="n">${c.count}</td><td class="n"><b>${fmt(c.avg)}</b></td><td class="n">${fmt(c.max)}</td><td class="n">${fmt(c.min)}</td><td class="n">${pct(c.pass_rate)}</td><td class="n">${pct(c.excellent_rate)}</td>
      <td><div class="bar ${c.avg / s.max_total >= .8 ? 'ok' : ''}"><i style="width:${c.avg / s.max_total * 100}%"></i></div></td></tr>`).join('')}</table>
    <div class="small muted" style="margin-top:6px">及格线 60%，优秀线 85%。同一学生重复上传时只计最新一份。</div></div>` : '';
  T.innerHTML = `${clsBar}<div class="kpis" style="margin-bottom:14px">${[['人数', s.count], ['平均分', fmt(s.avg)], ['最高分', fmt(s.max)], ['最低分', fmt(s.min)], ['及格率', pct(s.pass_rate)], ['优秀率', pct(s.excellent_rate)], ['标准差', fmt(s.std)], ['满分', fmt(s.max_total)]].map(([k, v]) => `<div class="kpi"><b>${v}</b><span>${k}</span></div>`).join('')}</div>
    ${cmp}
    <div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr));margin-bottom:14px">
      <div class="card"><h3 style="font-size:16px">分数分布（按得分率）</h3>
        <div class="distr">${s.distribution.map(d => `<div style="height:${d.count / maxBin * 100}%;opacity:${d.count ? 1 : .15}"><span>${d.count || ''}</span></div>`).join('')}</div>
        <div class="distrl">${s.distribution.map((d, i) => `<span>${i * 10}</span>`).join('')}</div></div>
      <div class="card"><h3 style="font-size:16px;margin-bottom:8px">知识点掌握（得分率，低在前）</h3>
        <table>${s.knowledge.map(k => `<tr><td>${esc(k.name)} <span class="small muted">第 ${k.questions.map(esc).join('、')} 题</span></td><td style="width:40%"><div class="bar ${k.rate >= .8 ? 'ok' : ''}"><i style="width:${k.rate * 100}%"></i></div></td><td class="n">${pct(k.rate)}</td></tr>`).join('')}</table></div></div>
    <div class="card" style="margin-bottom:14px"><h3 style="font-size:16px;margin-bottom:8px">每题得分情况</h3>
      <table><tr><th>题号</th><th>题型</th><th>知识点</th><th class="n">分值</th><th class="n">平均分</th><th>得分率</th><th class="n">正确率</th><th>主要错误</th></tr>
      ${s.questions.map(q => `<tr><td>${esc(q.qno)}</td><td>${QTYPE[q.qtype] || ''}</td><td class="small">${esc(q.knowledge)}</td><td class="n">${fmt(q.score)}</td><td class="n">${fmt(q.avg)}</td>
        <td style="width:16%"><div class="bar ${q.rate >= .8 ? 'ok' : ''}"><i style="width:${q.rate * 100}%"></i></div></td><td class="n">${pct(q.correct_rate)}</td>
        <td class="small">${q.errors.map(([k, n]) => `${esc(k)} ×${n}`).join('，')}</td></tr>`).join('')}</table></div>
    <div class="card"><h3 style="font-size:16px;margin-bottom:8px">成绩排名</h3><table><tr><th>#</th><th>学生</th>${s.classes.length > 1 ? '<th>班级</th>' : ''}<th class="n">得分</th><th></th></tr>
      ${s.ranking.map((r, i) => `<tr><td>${i + 1}</td><td>${esc(r.name)} <span class="small muted">${esc(r.student_no)}</span></td>${s.classes.length > 1 ? `<td class="small">${esc(r.class_name)}</td>` : ''}<td class="n"><b>${fmt(r.total)}</b></td><td class="n"><a class="btn ghost sm" href="#/sub/${r.id}">答卷</a></td></tr>`).join('')}</table></div>
    ${(s.score_bands || []).length ? `<div class="card" style="margin-top:14px"><h3 style="font-size:16px;margin-bottom:8px">分数段累计统计表</h3>
      <div class="tbl-wrap"><table class="small"><tr><th>分数段</th><th class="n">段内人数</th><th class="n">累计人数（含以上）</th><th class="n">累计占比</th></tr>
      ${s.score_bands.map(b => `<tr><td>${esc(b.label)}</td><td class="n">${b.count}</td><td class="n"><b>${b.cum_count}</b></td><td class="n">${pct(b.cum_rate)}</td></tr>`).join('')}</table></div></div>` : ''}
    ${s.warnings && (s.warnings.declining?.length || s.warnings.borderline_pass?.length || s.warnings.borderline_excellent?.length) ? `<div class="card" style="margin-top:14px"><h3 style="font-size:16px;margin-bottom:8px">学情预警（退步与临界生）</h3>
      ${s.warnings.declining?.length ? `<div style="margin-bottom:10px"><b class="small" style="color:var(--red)">较上次同科明显下滑（≥10%）</b><div class="row" style="margin-top:4px;gap:6px">${s.warnings.declining.map(w => `<a class="pill red" style="text-decoration:none" href="#/sub/${w.submission_id}">${esc(w.name)}（降 ${fmt(w.drop_pct)}%）</a>`).join('')}</div></div>` : ''}
      ${s.warnings.borderline_pass?.length ? `<div style="margin-bottom:10px"><b class="small">及格线临界生（55%–65%）</b><div class="row" style="margin-top:4px;gap:6px">${s.warnings.borderline_pass.map(w => `<a class="pill warn" style="text-decoration:none" href="#/sub/${w.submission_id}">${esc(w.name)} ${fmt(w.total)}分</a>`).join('')}</div></div>` : ''}
      ${s.warnings.borderline_excellent?.length ? `<div><b class="small">优秀线临界生（80%–88%）</b><div class="row" style="margin-top:4px;gap:6px">${s.warnings.borderline_excellent.map(w => `<a class="pill ok" style="text-decoration:none" href="#/sub/${w.submission_id}">${esc(w.name)} ${fmt(w.total)}分</a>`).join('')}</div></div>` : ''}
    </div>` : ''}
    <div id="aidev"></div>`;
  if (e.grading_mode === 'ai_assist' || e.can_edit) api(`/api/exams/${e.id}/ai-deviation`).then(d => {
    const el = $('#aidev'); if (!el || !d.overall.n) return;
    const row = (k, x) => `<tr><td>${k}</td><td class="n">${x.n}</td><td class="n">${pct(x.agree_rate)}</td><td class="n">${pct(x.within_1)}</td><td class="n">${fmt(x.mean_abs)}</td><td class="n" style="color:${x.bias > 0 ? 'var(--red)' : 'inherit'}">${x.bias > 0 ? '+' : ''}${fmt(x.bias)}</td></tr>`;
    el.innerHTML = `<div class="card" style="margin-top:14px"><h3 style="font-size:16px;margin-bottom:4px">AI 参考分偏差（双评）</h3>
      <div class="small muted" style="margin-bottom:8px">比较老师打的正式分和 AI 参考分，只统计老师已打分的主观题。偏差 = AI − 老师，正数表示 AI 偏高。AI 参考分不计入任何成绩。</div>
      <table class="small"><tr><th>题号</th><th class="n">题数</th><th class="n">完全一致</th><th class="n">±1 分以内</th><th class="n">平均绝对偏差</th><th class="n">平均偏差</th></tr>
      ${row('<b>全部</b>', d.overall)}${d.by_question.map(q => row('第 ' + esc(q.qno) + ' 题', q)).join('')}</table></div>`;
  }).catch(() => {});
  bindBar();
}

/* ---------------------------------------------------------------- 复核 */
let SUB = null, RV_CACHE = { exam: null, roster: null, subs: null, at: 0 };
async function reviewContext(examId, fresh) {
  if (fresh || !RV_CACHE.exam || RV_CACHE.exam.id !== examId || Date.now() - RV_CACHE.at > 60000) {
    const [exam, roster, subs] = await Promise.all([api(`/api/exams/${examId}`), api(`/api/exams/${examId}/roster`), api(`/api/exams/${examId}/submissions`)]);
    RV_CACHE = { exam, roster, subs, at: Date.now() };
  }
  return RV_CACHE;
}
async function renderReview(sid, opt = {}) {
  const p = await api(`/api/submissions/${sid}`);
  const { exam, roster: students, subs } = await reviewContext(p.exam.id, opt.fresh);
  SUB = p; const s = p.submission; const ro = !p.can_edit;
  const qmap = Object.fromEntries(p.questions.map(q => [q.qno, q]));
  const regs = {}; exam.regions.forEach(r => { if (r.qno && !regs[r.qno]) regs[r.qno] = r; });
  const done = subs.filter(x => x.status === 'done'), idx = done.findIndex(x => x.id === sid);
  const prev = done[idx - 1], next = done[idx + 1];
  const nextRev = [...done.slice(idx + 1), ...done.slice(0, Math.max(idx, 0))].find(x => x.needs_review && !x.published && x.id !== sid);
  const marks = p.items.flatMap(i => i.marks || []);
  const pending = p.items.filter(it => it.needs_review && !it.reviewed && !it.ungraded).length;
  const ungraded = p.items.filter(it => it.ungraded).length;
  const sideY = $('.split>.side')?.scrollTop || 0, winY = scrollY, selQ = $('.item.sel')?.dataset.i;
  main.innerHTML = `<div class="head"><a href="#/exam/${p.exam.id}/subs" class="btn ghost sm">← ${esc(p.exam.title)}</a>
      <h1>${p.student ? esc(p.student.name) : '未识别学生'} 的答卷</h1>
      ${prev ? `<a class="btn ghost sm" href="#/sub/${prev.id}" title="快捷键 ←">上一份</a>` : ''}${next ? `<a class="btn ghost sm" href="#/sub/${next.id}" title="快捷键 →">下一份</a>` : ''}
      ${nextRev && !ro ? `<a class="btn sm" href="#/sub/${nextRev.id}" title="快捷键 N">下一份待复核</a>` : ''}</div>
    <div class="split"><div id="sheets">${sheetsHTML(s.pages, marks, '')}</div>
    <div class="side">
      <div class="card" style="margin-bottom:12px"><div class="row" style="align-items:flex-start;flex-wrap:nowrap;gap:14px">
        <div class="stamp"><div><b>${fmt(s.total)}</b><span>/ ${fmt(s.max_total)}</span></div></div>
        <div style="flex:1"><label class="f">学生</label><select id="stu" ${ro ? 'disabled' : ''}><option value="">— 请选择 —</option>${students.map(x => `<option value="${x.id}" ${x.id === s.student_id ? 'selected' : ''}>${esc(x.name)}（${esc(x.student_no)}）</option>`).join('')}</select>
          <div class="small muted" style="margin-top:4px">${s.identify ? '识别方式：' + esc({ ...IDENT, manual: '手动选择' }[s.identify] || s.identify) : '未自动识别出学生'} · 来源：${esc(s.source_name)}</div></div></div>
        ${(s.issues || []).length ? `<div style="margin-top:10px;background:var(--warnsoft);border-radius:8px;padding:8px 10px" class="small">${s.issues.map(esc).join('<br>')}</div>` : ''}
        ${s.parent_ack_at ? `<div style="margin-top:8px;background:var(--oksoft);border-radius:8px;padding:6px 10px" class="small"><b>家长已阅签字</b>：${esc(s.parent_ack_by)}（${fmtDate(s.parent_ack_at)}）${s.parent_ack_note ? ' · ' + esc(s.parent_ack_note) : ''}</div>` : ''}
        ${(p.problems || []).length ? `<div class="small" style="margin-top:8px;background:#fdecea;border-radius:8px;padding:6px 10px"><b>问题卷</b>（处理后才能发布）：${p.problems.map(x => `第 ${esc(x.qno)} 题 · ${esc(x.reason_label)}${x.note ? '：' + esc(x.note) : ''}（${esc(x.marked_name || '')}）${ro ? '' : ` <a href="javascript:void 0" data-prob="${x.id}">处理</a>`}`).join('<br>')}</div>` : ''}
        ${ungraded && !ro ? `<div class="small" style="margin-top:8px;color:var(--red)">还有 ${ungraded} 道主观题待老师打分：输入分数或点“采用参考分”。主观题全部打分后才能发布。</div>` : ''}
        ${pending && !ro ? `<div class="small" style="margin-top:8px;color:var(--warn)">还有 ${pending} 道题待复核：逐题点“确认”，或直接“确认并发布”（客观题视为已复核）。</div>` : ''}
        <div class="row" style="margin-top:12px">
          ${ro ? `<span class="pill ${s.published ? 'ok' : ''}">${s.published ? '已发布' : '未发布'}</span>` : `<button class="btn ${s.published ? 'alt' : 'red'}" id="pubone">${s.published ? '取消发布' : '确认并发布'}</button>`}
          <button class="btn alt" id="pdf">下载批红 PDF</button>${ro ? '' : '<button class="btn ghost" id="regrade">重新批改</button>'}</div></div>
      <div id="items">${p.items.map((it, i) => {
        const q = qmap[it.qno] || {}; const ug = !!it.ungraded; const rv = it.needs_review && !it.reviewed && !ug;
        const rub = q.rubric || [], steps = it.step_scores || [], refSteps = it.ai_ref_steps || [];
        const hasRef = it.ai_ref_score != null;
        const canSteps = !ro && q.qtype === 'solve' && rub.length;
        return `<div class="item ${rv || ug ? 'rev' : ''}" data-i="${i}">
          <div class="row" style="flex-wrap:nowrap"><b style="font-size:16px">第 ${esc(it.qno)} 题</b><span class="pill">${QTYPE[q.qtype] || ''}</span>
            ${ug ? '<span class="pill red">待老师打分</span>' : it.correct ? '<span class="pill ok">正确</span>' : it.score > 0 ? '<span class="pill warn">部分</span>' : '<span class="pill red">错误</span>'}
            ${it.score_source === 'teacher' ? '<span class="pill ok" title="正式分数由老师给出">老师打分</span>' : it.score_source === 'ai_legacy' ? '<span class="pill" title="升级前已发布的 AI 分数，保持原样">升级前分数</span>' : ''}
            ${rv ? '<span class="pill warn">待复核</span>' : it.reviewed && it.needs_review ? '<span class="pill ok">已复核</span>' : ''}${it.confidence === 'low' ? '<span class="pill red">置信度低</span>' : ''}
            <span style="margin-left:auto" class="row"><input type="number" class="scorein" step="0.5" min="0" max="${it.max_score}" value="${it.score ?? ''}" placeholder="${ug ? '打分' : ''}" data-id="${it.id}" ${ro || canSteps ? 'disabled' : ''} title="${canSteps ? '解答题按下方得分点给分，总分自动相加' : ''}"> <span class="small muted">/ ${fmt(it.max_score)}</span></span></div>
          ${q.qtype !== 'solve' || it.student_answer ? `<div class="cmp"><div><b>正确答案</b>${esc(q.answer || '—')}</div><div class="${it.correct ? '' : 'bad'}"><b>学生答案</b>${esc(it.student_answer || '（空）')}</div></div>` : ''}
          ${rub.length ? `<div class="steps small">${rub.map((r, j) => `<div class="row" style="flex-wrap:nowrap;gap:6px;margin-top:4px"><span style="flex:1">${esc(r.point || `得分点 ${j + 1}`)}</span>
              ${canSteps ? `<input type="number" class="stepin" step="0.5" min="0" max="${r.score}" value="${ug ? '' : steps[j] ?? ''}" data-id="${it.id}" data-j="${j}" style="width:70px;min-height:30px;padding:2px 6px">` : `<b>${ug ? '—' : fmt(steps[j])}</b>`}<span class="muted">/ ${fmt(r.score)}</span>${hasRef && refSteps[j] != null ? `<span class="muted" title="AI 参考">（参考 ${fmt(refSteps[j])}）</span>` : ''}</div>`).join('')}</div>` : ''}
          ${hasRef && !ro ? `<div class="small" style="margin-top:6px;background:var(--inksoft, #eef2fb);border-radius:8px;padding:6px 10px">
              <b>AI 参考分 ${fmt(it.ai_ref_score)}</b> / ${fmt(it.max_score)}<span class="muted"> · 仅供参考，不计入成绩</span>${it.ai_ref_comment ? `<div class="muted">${esc(it.ai_ref_comment)}</div>` : ''}
              ${ug ? `<button class="btn ghost sm" style="margin-top:4px" data-adopt="${it.id}">采用参考分</button>` : ''}</div>` : ''}
          ${!ro && !canSteps && (ug || it.subjective) && it.max_score <= 30 ? `<div class="row" style="gap:4px;margin-top:6px">${padVals(it.max_score, +q.score_step || EXAM_STEP(p.exam)).map(v => `<button class="btn ${it.score === v && !ug ? '' : 'ghost'} sm" style="min-width:36px" data-pv="${it.id}" data-v="${v}">${fmt(v)}</button>`).join('')}</div>` : ''}
          <div class="fb" data-id="${it.id}">${it.feedback ? `<div class="small" style="margin-top:4px">${esc(it.feedback)}</div>` : ''}</div>
          ${it.error_location ? `<div class="small muted">出错位置：${esc(it.error_location)}</div>` : ''}
          ${ro ? '' : `<div class="row small" style="margin-top:6px;gap:6px">${rv ? `<button class="btn sm" data-ok="${it.id}">确认</button>` : ''}${it.score_source === 'ai_pending' ? `<button class="btn sm" data-okt="${it.id}" title="确认升级前 AI 给出的分数，记为老师打分">确认这个分数</button>` : ''}<button class="btn ghost sm" data-fb="${it.id}">${it.feedback ? '改评语' : '写评语'}</button></div>`}
          ${it.recognized ? `<details class="small" style="margin-top:4px"><summary class="muted">识别到的作答</summary><pre style="white-space:pre-wrap;margin:4px 0;font:inherit">${esc(it.recognized)}</pre></details>` : ''}
        </div>`;
      }).join('')}</div></div></div>`;
  attachMarks($('#sheets'), marks);
  const side = $('.split>.side'); if (side) side.scrollTop = sideY; if (opt.keep) scrollTo(0, winY);
  const select = el => { $$('.item').forEach(x => x.classList.toggle('sel', x === el)); const it = p.items[+el.dataset.i], r = regs[it.qno]; if (r) highlight($('#sheets'), r.page_no, r.bbox); };
  if (selQ != null && opt.keep) { const el = $(`.item[data-i="${selQ}"]`); if (el) select(el); }
  $('#items').onclick = guard(async ev => {
    const t = ev.target;
    if (t.dataset.ok) { await api(`/api/submissions/${sid}`, { method: 'PATCH', json: { items: [{ id: +t.dataset.ok }] } }); toast('已确认'); return renderReview(sid, { keep: true }); }
    if (t.dataset.pv) { await api(`/api/submissions/${sid}`, { method: 'PATCH', json: { items: [{ id: +t.dataset.pv, score: +t.dataset.v }] } }); toast(`已打分 ${t.dataset.v} 分`); return renderReview(sid, { keep: true }); }
    if (t.dataset.okt) { await api(`/api/submissions/${sid}`, { method: 'PATCH', json: { items: [{ id: +t.dataset.okt, confirm: true }] } }); toast('已确认，记为老师打分'); return renderReview(sid, { keep: true }); }
    if (t.dataset.adopt) {
      const it = p.items.find(x => x.id === +t.dataset.adopt), q = qmap[it.qno] || {};
      const rs = it.ai_ref_steps || [], body = rs.length && rs.length === (q.rubric || []).length ? { step_scores: rs } : { score: it.ai_ref_score };
      await api(`/api/submissions/${sid}`, { method: 'PATCH', json: { items: [{ id: it.id, ...body }] } }); toast('已采用参考分，记为你的打分'); return renderReview(sid, { keep: true });
    }
    if (t.dataset.fb) {
      const it = p.items.find(x => x.id === +t.dataset.fb);
      return modal(`<h2>第 ${esc(it.qno)} 题评语</h2><textarea name="feedback" rows="4" placeholder="学生和家长在试卷解析里能看到">${esc(it.feedback || '')}</textarea>`,
        async v => { await api(`/api/submissions/${sid}`, { method: 'PATCH', json: { items: [{ id: it.id, feedback: v.feedback }] } }); toast('评语已保存'); renderReview(sid, { keep: true }); });
    }
    if (t.matches('input,button,textarea,summary')) return;
    const el = t.closest('.item'); if (el) select(el);
  });
  $('#items').onchange = guard(async ev => {
    const t = ev.target;
    if (t.classList.contains('scorein')) {
      await api(`/api/submissions/${sid}`, { method: 'PATCH', json: { items: [{ id: +t.dataset.id, score: +t.value }] } });
      toast('分数已修改，卷面批红已同步'); return renderReview(sid, { keep: true });
    }
    if (t.classList.contains('stepin')) {
      const vals = $$(`.stepin[data-id="${t.dataset.id}"]`).map(x => +x.value || 0);
      await api(`/api/submissions/${sid}`, { method: 'PATCH', json: { items: [{ id: +t.dataset.id, step_scores: vals }] } });
      toast('步骤分已修改，总分和卷面批红已同步'); return renderReview(sid, { keep: true });
    }
  });
  document.onkeydown = ev => {
    if (!location.hash.startsWith('#/sub/') || ev.target.matches('input,textarea,select')) return;
    if (ev.key === 'ArrowLeft' && prev) location.hash = `#/sub/${prev.id}`;
    if (ev.key === 'ArrowRight' && next) location.hash = `#/sub/${next.id}`;
    if ((ev.key === 'n' || ev.key === 'N') && nextRev && !ro) location.hash = `#/sub/${nextRev.id}`;
  };
  $('#pdf').onclick = () => download(`/api/submissions/${sid}/marked.pdf`, `批红_${p.student?.name || sid}.pdf`);
  $$('[data-prob]').forEach(a => a.onclick = guard(() => resolveProblemModal(p.problems.find(x => x.id === +a.dataset.prob), () => renderReview(sid, { keep: true }))));
  if (ro) return;
  $('#stu').onchange = guard(async ev => {
    const r = await api(`/api/submissions/${sid}`, { method: 'PATCH', json: { student_id: +ev.target.value || null } });
    toast(r.duplicates ? '已更新学生。注意：这名学生在本场考试已有另一份答卷，统计只计最新一份' : '已更新学生', !!r.duplicates);
    renderReview(sid, { keep: true, fresh: true });
  });
  $('#pubone').onclick = guard(async () => {
    if (!s.published && ungraded) return toast(`还有 ${ungraded} 道主观题没有老师打分，不能发布`, true);
    if (!s.published && (p.problems || []).length) return toast(`还有 ${p.problems.length} 个问题卷没有处理，不能发布`, true);
    await api(`/api/submissions/${sid}`, { method: 'PATCH', json: s.published ? { published: false } : { review_all: true, published: true } });
    toast(s.published ? '已取消发布' : '已确认并发布，学生端可以查看');
    if (!s.published && nextRev) { RV_CACHE.at = 0; location.hash = `#/sub/${nextRev.id}`; } else renderReview(sid, { keep: true, fresh: true });
  });
  $('#regrade').onclick = guard(async () => { if (!confirm('重新批改会覆盖老师修改过的分数和评语，确定吗？')) return; await api(`/api/submissions/${sid}/regrade`, { method: 'POST' }); toast('已加入批改队列'); location.hash = `#/exam/${p.exam.id}/subs`; });
}


/* ---------------------------------------------------------------- 我的班级（教师） */
async function renderMyClasses() {
  const d = await api('/api/teacher/classes?with_grade=1'), list = d.mine, peers = d.grade_peers || [];
  main.innerHTML = `<div class="head"><h1>我的班级</h1><span class="small muted">任教班级和班主任由学校管理员（校长或学部负责人）安排</span></div>
    ${list.length ? `<div class="examcards">${list.map(c => `<a class="examcard" href="#/class/${c.id}">
      <div class="row"><span class="pill">${esc(c.grade || '')}</span>${c.is_head ? '<span class="pill red">班主任</span>' : '<span class="pill">科任老师</span>'}${c.subject ? `<span class="pill ink">${esc(c.subject)}</span>` : ''}</div>
      <h3>${esc(c.name)}</h3>
      <div class="stats4" style="grid-template-columns:repeat(2,1fr)"><div><b>${c.students}</b><span>学生</span></div><div><b>${c.registered}</b><span>已注册账号</span></div></div>
      <div class="small muted">${c.is_head ? `班主任 · 可查看全科数据、管理名单与绑定码 · 班级码 <span class="code sm">${esc(c.invite_code)}</span>` : `科任老师 · 可只读查看全科成绩与学生名单`}</div></a>`).join('')}</div>`
      : `<div class="card empty"><b>还没有任教班级</b>请联系学校管理员（校长或学部负责人）为你分配任教班级和学科。</div>`}
    ${peers.length ? `<h2 style="font-size:18px;margin:22px 0 10px">同年级其他班级 <span class="small muted" style="font-weight:400">只读：可以查看这些班级的全科成绩和学生档案，不能修改</span></h2>
      <div class="examcards">${peers.map(c => `<a class="examcard" href="#/class/${c.id}" style="opacity:.92">
        <div class="row"><span class="pill">${esc(c.grade || '')}</span><span class="pill">只读</span></div><h3>${esc(c.name)}</h3>
        <div class="stats4" style="grid-template-columns:repeat(2,1fr)"><div><b>${c.students}</b><span>学生</span></div><div><b>${c.registered}</b><span>已注册账号</span></div></div></a>`).join('')}</div>` : ''}`;
}

const ENROLL_TXT = { active: '在读', withdrawn: '退学', graduated: '毕业' };
let CLS_FILTER = 'active';
async function renderClass(id, refresh) {
  refresh = refresh || (() => renderClass(id));
  const d = await api(`/api/classes/${id}`);
  const c = d.class, isAdminView = HAS_SCHOOL(), isT = CAN_TEACH() && !isAdminView, canMgr = !!d.can_manage;
  const cnt = k => d.students.filter(s => (s.enroll_status || 'active') === k).length;
  const shown = CLS_FILTER === 'all' ? d.students : d.students.filter(s => (s.enroll_status || 'active') === CLS_FILTER);
  main.innerHTML = `<div class="head"><a href="#/${isAdminView ? 'classes' : 'myclasses'}" class="btn ghost sm">← 班级</a><h1>${esc(c.name)}</h1>
    ${divPill(c.division)}
    ${CAN_TEACH() ? (d.is_head ? '<span class="pill red">班主任</span>' : (d.subject ? `<span class="pill">科任老师 · ${esc(d.subject)}</span>` : '')) : ''}
    ${canMgr ? `<span class="small muted">班级邀请码</span><span class="code sm">${esc(c.invite_code)}</span>${copyBtn(c.invite_code)}<a class="btn ghost sm" href="#/views/${c.id}">成绩查看情况</a>` : ''}
    ${isT ? '<span class="small muted" style="margin-left:auto">调整任教班级请联系学校管理员</span>' : ''}</div>
    <div class="split narrow"><div class="card" style="padding:6px 12px">
      ${canMgr && c.strict_roster ? `<div class="small" style="background:var(--warnsoft);border-radius:8px;padding:8px 10px;margin:6px 0">本班开启了“仅限名单内学生注册”：学生注册时除了学号和姓名，还要输入下表里<b>每人不同的注册激活码</b>。请单独发给每个学生（不要发到群里），这样同学之间无法冒用别人的学号注册。</div>` : ''}
      <div class="row" style="gap:6px;margin:8px 0 4px;flex-wrap:wrap" id="clsf">${[['active', '在读'], ['withdrawn', '退学'], ['graduated', '毕业'], ['all', '全部']].map(([k, v]) =>
        `<button type="button" class="btn ${CLS_FILTER === k ? '' : 'ghost'} sm" data-f="${k}">${v}（${k === 'all' ? d.students.length : cnt(k)}）</button>`).join('')}</div>
      ${shown.length ? `<table><tr><th>学号</th><th>姓名</th><th>学籍</th>${d.can_see_sensitive ? '<th>证件</th><th>届别</th>' : ''}<th>账号</th>${canMgr && c.strict_roster ? '<th>注册激活码</th>' : ''}${canMgr ? '<th>家长绑定码</th>' : ''}<th class="n">家长</th><th class="n">已批改</th><th></th></tr>
      ${shown.map(s => `<tr><td>${esc(s.student_no)}</td><td><b>${esc(s.name)}</b>${s.category && s.category !== 'regular' ? ` <span class="pill">${CATEGORY_TXT[s.category] || ''}</span>` : ''}</td>
        <td><span class="pill ${(s.enroll_status || 'active') === 'active' ? 'ok' : 'warn'}">${ENROLL_TXT[s.enroll_status || 'active'] || esc(s.enroll_status)}</span></td>
        ${d.can_see_sensitive ? `<td class="small">${s.id_masked ? `${esc(s.id_masked)} <a href="javascript:void 0" data-idv="${s.id}" title="查看完整号码（写操作日志）">查看</a>` : '<span class="muted">未登记</span>'}</td>
        <td class="small">${s.cohort ? s.cohort + '届' : '—'}</td>` : ''}
        <td>${s.registered ? `<span class="pill ok">已注册</span> <span class="small muted">${esc(s.login || '')}</span>` : '<span class="pill">未注册</span>'}</td>
        ${canMgr && c.strict_roster ? `<td>${s.registered ? '<span class="muted small">—</span>' : `<span class="code sm">${esc(s.activation_code || '')}</span> <button class="btn ghost sm" data-act="${s.id}">换码</button>`}</td>` : ''}
        ${canMgr ? `<td><span class="code sm">${esc(s.bind_code)}</span> <button class="btn ghost sm" data-reset="${s.id}" title="重置后旧绑定码失效，已绑定的家长不受影响">重置</button></td>` : ''}
        <td class="n">${canMgr && s.parents ? `<a href="javascript:void 0" data-plist="${s.id}">${s.parents}</a>` : s.parents}</td><td class="n">${s.exams}</td><td class="n" style="white-space:nowrap"><a class="btn ghost sm" href="#/student/${s.id}">学情档案</a>
          ${canMgr ? `<button class="btn ghost sm" data-es="${s.id}">学籍档案</button> <button class="btn ghost sm" data-ren="${s.id}">改名</button>${!s.registered && !s.exams ? ` <button class="btn ghost sm" data-rm="${s.id}">移出</button>` : ''}` : ''}</td></tr>`).join('')}</table>`
      : `<div class="empty">${d.students.length ? '这个分类下没有学生。' : (canMgr ? '还没有学生。可以在右侧新增学生、导入名单，或把班级邀请码发给学生自助注册。' : '还没有学生。请联系本班班主任或学校管理员导入学生名单。')}</div>`}</div>
    <div class="side card">${canMgr ? `${c.archived ? '' : `<h3 style="font-size:16px;margin-bottom:6px">新增学生</h3>
      <p class="small muted">新生入学或临时插班时使用，可以同时开通学生账号。</p>
      <button class="btn red" id="addst" style="margin-bottom:18px">＋ 新增学生</button>`}
      <h3 style="font-size:16px;margin-bottom:6px">导入学生名单</h3>
      <p class="small muted">每行一名：学号,姓名[,证件号[,证件类型]]（可以从 Excel 复制；证件类型不填为身份证，也可以填 护照 / 港澳台 / 其他）。学生之后用班级邀请码加学号、姓名注册，会自动认领名单里的记录。</p>
      <textarea id="imp" rows="8" placeholder="202601,李明&#10;202602,王芳,11010520100101123X"></textarea>
      <button class="btn red" id="doimp" style="margin-top:10px">导入</button>
      <h3 style="font-size:16px;margin:18px 0 6px">家长怎么绑定</h3>
      <p class="small muted" style="margin:0">把表格里的“家长绑定码”发给对应的家长。家长注册后输入绑定码，就能看到孩子的成绩。每个学生一个码，家长看不到其他学生。<b>绑定码用过一次就会自动更换</b>，第二位家长需要用新码。点“家长”列的数字可以查看已绑定的家长，发现不认识的人可以直接解除绑定。</p>`
      : `<h3 style="font-size:16px;margin-bottom:6px">只读视图</h3>
      <p class="small muted" style="margin:0">你当前对本班为只读权限：本班在你的负责年级内，可以查看学生名单和全科学情档案，不能修改。<br><br>学生名单、学籍和家长绑定码由本班<b>班主任</b>、<b>年级负责人</b>、<b>学部负责人</b>和<b>校长</b>管理。</p>`}</div></div>`;
  const doimp = $('#doimp');
  if (doimp) doimp.onclick = guard(async () => {
    const url = CAN_MANAGE_CLASSES() ? `/api/school/classes/${id}/students/import` : `/api/classes/${id}/students/import`;
    const text = $('#imp').value;
    const r = await api(url, { method: 'POST', json: { text } });
    toast(`新增 ${r.added} 人，更新 ${r.updated} 人${r.conflicts.length ? `，${r.conflicts.length} 人已在其他班级` : ''}${r.bad.length ? `，${r.bad.length} 行未导入` : ''}`);
    if (r.bad.length) alert('以下行没有导入：\n' + r.bad.join('\n'));
    if (r.conflicts.length) return importConflicts(r, text, url, !CAN_MANAGE_SCHOOL(), refresh);
    refresh();
  });
  const addst = $('#addst');
  if (addst) addst.onclick = () => modal(`<h2>新增学生</h2>
      <div class="grid2"><div><label class="f">学号</label><input type="text" name="student_no" required maxlength="30"></div>
      <div><label class="f">姓名</label><input type="text" name="name" required maxlength="30"></div></div>
      <div><label class="f">类型</label><select name="kind"><option value="new">新生入学</option><option value="transfer">插班（含临时插班）</option></select></div>
      <div><label class="f">备注（选填）</label><input type="text" name="remark" maxlength="60" placeholder="如：从外校转入，借读一学期"></div>
      ${studentProfileFields({}, { isNew: true })}
      <label class="small" style="display:flex;gap:8px;align-items:flex-start"><input type="checkbox" name="create_account" value="1" checked style="margin-top:3px"><span>同时开通学生账号<span class="muted">（系统生成初始密码，只显示一次；学生首次登录必须修改密码）</span></span></label>
      <div><label class="f">登录名（选填，默认 s + 学号）</label><input type="text" name="login" maxlength="32"></div>`,
    async (v, f) => {
      const r = await api(`/api/classes/${id}/students`, { method: 'POST', json: { student_no: v.student_no, name: v.name, kind: v.kind, remark: v.remark, login: v.login, ...profileJson(v, f), create_account: !!v.create_account } });
      CLS_FILTER = 'active'; refresh();
      if (r.account) {
        const mm = modal(`<h2>学生账号已开通</h2><p class="small muted" style="margin:0">请把登录名和初始密码单独告诉这名学生。<b>密码只显示这一次</b>，学生首次登录时必须修改。</p>
          <table><tr><th>姓名</th><td>${esc(v.name)}</td></tr><tr><th>登录名</th><td><span class="code sm">${esc(r.account.login)}</span> ${copyBtn(r.account.login)}</td></tr>
          <tr><th>初始密码</th><td><span class="code sm">${esc(r.account.password)}</span> ${copyBtn(r.account.password)}</td></tr></table>`, async () => { });
        $('.modal [data-x]', mm).remove(); $('.modal button.red', mm).textContent = '我已记下';
      } else toast('已新增');
    });
  main.onclick = guard(async ev => {
    const t = ev.target, st = d.students.find(x => x.id === +(t.dataset.ren || t.dataset.rm || t.dataset.reset || t.dataset.act || t.dataset.plist || t.dataset.es || t.dataset.idv));
    if (t.dataset.f) { CLS_FILTER = t.dataset.f; return refresh(); }
    if (t.dataset.idv && st) return revealIdNo(`/api/classes/${id}/students/${st.id}/id-no`);
    if (t.dataset.es && st) return modal(`<h2>学籍档案</h2><div class="small muted">${esc(st.name)}（${esc(st.student_no)}）</div>
        ${d.can_see_sensitive ? studentProfileFields(st) : ''}
        <div><label class="f">学籍状态</label><select name="enroll_status">${Object.entries(ENROLL_TXT).map(([k, v]) => `<option value="${k}" ${(st.enroll_status || 'active') === k ? 'selected' : ''}>${v}</option>`).join('')}</select></div>
        <div><label class="f">原因（选填，会记入学籍履历）</label><input type="text" name="remark" maxlength="60" placeholder="如：随家长迁居外地"></div>
        <p class="small muted" style="margin:0"><b>在读</b>：正常使用，计入考试应交名单。<b>退学</b>：学生账号停用、不能登录，不计入应交名单，历史成绩保留，可以随时改回在读。<b>毕业</b>：可以登录查看历史成绩，不计入应交名单。</p>`,
      async (v, f) => {
        const json = { enroll_status: v.enroll_status, remark: v.remark, ...(d.can_see_sensitive ? profileJson(v, f) : {}) };
        await api(`/api/classes/${id}/students/${st.id}`, { method: 'PATCH', json }); toast('已修改'); refresh();
      });
    if (t.dataset.act) { if (!confirm('给这名学生换一个注册激活码？旧码立即失效。')) return; await api(`/api/students/${t.dataset.act}/activation-code/reset`, { method: 'POST' }); toast('已更换'); return refresh(); }
    if (t.dataset.plist && st) {
      const mm = modal(`<h2>${esc(st.name)} 的家长</h2><table class="small"><tr><th>家长</th><th>关系</th><th>手机</th><th>绑定时间</th><th></th></tr>
        ${(st.parent_list || []).map(p => `<tr><td>${esc(p.name)}${p.is_primary ? ' <span class="pill ok">主联系人</span>' : ''}</td><td>${esc(p.relation)}</td><td>${esc(p.phone || '')}</td>
          <td>${fmtDate(p.created_at)}<div class="muted">${BIND_TXT[p.bind_method] || ''}</div></td>
          <td style="white-space:nowrap">${p.is_primary ? '' : `<button type="button" class="btn ghost sm" data-prim="${p.id}">设为主联系人</button> `}<button type="button" class="btn ghost sm" data-unl="${p.id}">解除绑定</button></td></tr>`).join('')}</table>
        <p class="small muted" style="margin:0">主联系人优先接收班主任的重要通知，每个学生一位。解除绑定后对方立即看不到孩子的成绩，同时会更换这名学生的家长绑定码。</p>`, async () => { });
      $('.modal button.red', mm).remove(); $('.modal [data-x]', mm).textContent = '关闭';
      mm.addEventListener('click', guard(async e2 => {
        if (e2.target.dataset.prim) {
          await api(`/api/classes/${id}/parent-links/primary`, { method: 'POST', json: { student_id: st.id, parent_id: +e2.target.dataset.prim } });
          mm.remove(); toast('已设为主联系人'); return refresh();
        }
        const pid = e2.target.dataset.unl; if (!pid || !confirm('解除这位家长与学生的绑定？')) return;
        await api(`/api/classes/${id}/parent-links/delete`, { method: 'POST', json: { student_id: st.id, parent_id: +pid } });
        mm.remove(); toast('已解除绑定，并已更换绑定码'); refresh();
      }));
      return;
    }
    if (t.dataset.reset) { if (!confirm('重置这名学生的家长绑定码？')) return; await api(`/api/students/${t.dataset.reset}/bind-code/reset`, { method: 'POST' }); toast('已重置'); return refresh(); }
    if (t.dataset.ren && st) return modal(`<h2>修改姓名</h2><div class="small muted">学号 ${esc(st.student_no)}。学号和转班请联系学校管理员。</div><div><label class="f">姓名</label><input type="text" name="name" value="${esc(st.name)}" required></div>`,
      async v => { await api(`/api/classes/${id}/students/${st.id}`, { method: 'PATCH', json: v }); toast('已修改'); refresh(); });
    if (t.dataset.rm && st && confirm(`把 ${st.name}（${st.student_no}）移出本班？只适用于误导入、还没注册也没有答卷的学生。`)) { await api(`/api/classes/${id}/students/${st.id}`, { method: 'DELETE' }); toast('已移出'); refresh(); }
  });
}

/* 导入名单时，学号已属于其他班级的学生不会被自动转走：列出来让操作人核对 */
function importConflicts(r, text, url, isT, refresh) {
  modal(`<h2>${r.conflicts.length} 名学生已在其他班级</h2>
    <p class="small muted" style="margin:0">下面这些学号在本校已经属于其他班级，系统没有改动他们。请核对是否输错了学号。${isT ? '确实需要转班的，请联系学校管理员处理。' : '确认是转班的话，可以点“转入本班”。'}</p>
    <table class="small"><tr><th>学号</th><th>名单里的姓名</th><th>系统里的姓名</th><th>现在所在班级</th></tr>
    ${r.conflicts.map(c => `<tr><td>${esc(c.student_no)}</td><td>${esc(c.name)}</td><td>${esc(c.current_name)}${c.current_name !== c.name ? ' <span class="pill warn">姓名不同</span>' : ''}</td><td>${esc(c.current_class || '')}</td></tr>`).join('')}</table>`,
    async () => {
      if (isT) return refresh();
      const nos = new Set(r.conflicts.map(c => c.student_no));
      const lines = text.split(/\r?\n/).filter(l => nos.has(l.replace(/，/g, ',').replace(/\t/g, ',').split(',')[0].trim()));
      const m = await api(url, { method: 'POST', json: { text: lines.join('\n'), move: true } });
      toast(`已转入 ${m.moved} 人`); refresh();
    });
  const btn = $('.modal button.red:last-of-type'); if (btn) btn.textContent = isT ? '知道了' : '转入本班';
  const cancel = $('.modal [data-x]'); if (cancel) { cancel.textContent = isT ? '关闭' : '不转，保持原班'; cancel.addEventListener('click', refresh); }
}

async function renderStudent(id) {
  const p = await api(`/api/students/${id}/profile`);
  const s = p.student;
  const scopePill = p.scope_label
    ? `<span class="pill red">${esc(p.scope_label)}</span>`
    : (ME.role === 'teacher' || ME.role === 'admin'
      ? `<span class="pill warn">限定视角 · 仅 ${esc((p.scope_subjects || []).join('、') || '本人出卷')} 学科</span>`
      : '');
  const link = sid => `#/sub/${sid}`;
  main.innerHTML = `<div class="head"><a href="javascript:history.back()" class="btn ghost sm">← 返回</a><h1>${esc(s.name)}</h1><span class="pill">${esc(s.student_no)}</span><span class="pill">${esc(s.class_name || '')}</span>${scopePill}</div>
    <div id="tprof"></div>`;
  const box = $('#tprof');
  box.innerHTML = profileHTML(p, link, {});
  bindProfileSubj(box, p, link, {});
}

register('exams', ['teacher', 'admin'], () => renderExams());
register('exam', ['teacher', 'admin'], p => renderExam(+p[0], p[1] || 'key'), 'exams');
register('sub', ['teacher', 'admin'], p => renderReview(+p[0]), 'exams');
register('myclasses', ['teacher'], () => renderMyClasses());
register('class', ['teacher', 'admin'], p => renderClass(+p[0]), r => r === 'teacher' ? 'myclasses' : 'classes');

/* ---------------------------------------------------------------- 成绩查看情况（v1.1 T22） */
async function renderScoreViews(cid, eid) {
  const d = await api(`/api/classes/${cid}/score-views${eid ? '?exam_id=' + eid : ''}`), s = d.summary;
  const tick = (t, label) => t ? `<span class="pill ok" title="${fmtDate(t)}">${label}</span>` : '<span class="pill red">未查看</span>';
  const pub = d.rows.filter(r => r.published), un = pub.filter(r => !r.student_read_at || !r.parent_read_at).length;
  main.innerHTML = `<div class="head"><a href="#/class/${cid}" class="btn ghost sm">← ${esc(d.class.name)}</a><h1>成绩查看情况</h1>
      ${d.exams.length ? `<select id="vex" style="width:auto">${d.exams.map(e => `<option value="${e.id}" ${e.id === d.exam_id ? 'selected' : ''}>${esc(e.title)}${e.subject ? ' · ' + esc(e.subject) : ''}</option>`).join('')}</select>` : ''}</div>
    ${d.exams.length ? `<div class="kpis" style="margin-bottom:14px">${[['已发布', s.published], ['学生已读', s.student_read], ['家长已读', s.parent_read], ['家长签字', s.parent_ack]].map(([k, v]) => `<div class="kpi"><b>${v}</b><span>${k}</span></div>`).join('')}</div>
    <div class="card" style="padding:6px 12px"><div class="row" style="padding:8px 0"><span class="small muted">家长打开孩子的批改试卷后记为“家长已读”，刷新页面可以看到最新状态。</span>
      <button class="btn sm" id="remind" style="margin-left:auto" ${un && !d.reminded_today ? '' : 'disabled'}>${d.reminded_today ? `今天已提醒（${d.reminded_today.n} 人）` : `提醒未查看的学生和家长（${un}）`}</button></div>
      <table><tr><th>学号</th><th>姓名</th><th>学生</th><th>家长</th><th>家长签字</th></tr>
      ${d.rows.map(r => `<tr><td class="small">${esc(r.student_no)}</td><td>${esc(r.name)}</td>${r.published ? `<td>${tick(r.student_read_at, '已读')}</td><td>${r.parents ? tick(r.parent_read_at, '已读') : '<span class="small muted">未绑定家长</span>'}</td><td>${r.parent_ack_at ? `<span class="pill ok" title="${esc(r.parent_ack_by || '')}">已签字</span>` : '<span class="small muted">—</span>'}</td>` : '<td colspan="3" class="small muted">没有已发布的答卷</td>'}</tr>`).join('')}</table></div>`
      : '<div class="card empty"><b>本班还没有已发布的考试成绩</b></div>'}`;
  const sel = $('#vex'); if (sel) sel.onchange = () => renderScoreViews(cid, +sel.value);
  const b = $('#remind'); if (b) b.onclick = guard(async () => {
    if (!confirm('给还没查看这场考试成绩的学生和家长发站内提醒？同一场考试每天只能提醒一次。')) return;
    const r = await api(`/api/classes/${cid}/score-views/remind`, { method: 'POST', json: { exam_id: d.exam_id } }); toast(`已提醒 ${r.sent} 人`); renderScoreViews(cid, d.exam_id);
  });
}
register('views', ['teacher', 'admin'], p => renderScoreViews(+p[0]), r => r === 'teacher' ? 'myclasses' : 'classes');
register('student', ['teacher', 'admin'], p => renderStudent(+p[0]), r => r === 'teacher' ? 'myclasses' : 'students');
