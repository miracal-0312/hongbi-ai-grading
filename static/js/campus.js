/* 进阶校务与教学模块：学年学期、学校合规策略、知识点词库、多科统考总分、按题流水复核与协同阅卷、判分申诉、站内通知 */

const ENROLL_LABEL = { active: '在读', withdrawn: '退学', graduated: '毕业' };
const GROUP_KIND_LABEL = { monthly: '月考', midterm: '期中考试', final: '期末考试', mock: '模拟考试', quiz: '阶段联考' };
const APPEAL_STATUS = { pending: ['待处理', 'warn'], approved: ['已采纳', 'ok'], rejected: ['维持原判', ''] };

/* ---------------------------------------------------------------- 1. 学期、学校合规策略与知识点库 */
/* 成绩展示策略：学校 → 学部 → 年级逐级继承（v1.1 T2）。下级只保存覆写的项目，其余沿用上级 */
let POL_SCOPE = '0:0';
async function renderPolicyCard(box) {
  const [did, gno] = POL_SCOPE.split(':').map(Number);
  const v = await api(`/api/school/policy?detail=1&division_id=${did}&grade_no=${gno}`);
  const isP = CAN_MANAGE_SCHOOL();
  const canEdit = did ? (isP || (ME.manage_divisions || []).includes((ORG.divisions.find(d => d.id === did) || {}).name)) : isP;
  const sub = did > 0, eff = v.effective, own = v.own, par = v.parent;
  const ovKey = (d, g) => (v.overrides.find(o => o.division_id === d && o.grade_no === g) || { keys: [] }).keys.length;
  const scopes = [['0:0', '全校']].concat(...(ORG?.divisions || []).map(d => [...(MULTI_DIV() || ovKey(d.id, 0) ? [[`${d.id}:0`, `${MULTI_DIV() ? d.name : '全部年级'}${ovKey(d.id, 0) ? ' ●' : ''}`]] : []),
    ...ORG.grades.filter(g => g.division_id === d.id).map(g => [`${d.id}:${g.grade_no}`, `　${MULTI_DIV() ? d.name + ' · ' : ''}${g.name}${ovKey(d.id, g.grade_no) ? ' ●' : ''}`])]));
  const SD = { exact: '精确分数（如 92 / 100）', grade: '仅等级制（A / B / C / D，不显示具体分）', both: '分数 + 等级同时显示' };
  const RV = { exact: '展示具体名次（如 第 5 / 42 名）', percentile: '仅展示百分位区间（如 前 25%）', hide: '完全隐藏排名（小学 / 初中合规推荐）' };
  const LV = { default: '系统默认', school: '全校', division: '学部', grade: '年级' };
  const dis = canEdit ? '' : 'disabled';
  // 下级：每项前面一个“单独设置”开关；不勾选表示沿用上级
  const inh = (k, label) => sub ? `<label class="small" style="display:block;margin-bottom:4px"><input type="checkbox" data-own="${k}" ${k in own ? 'checked' : ''} ${dis}> 单独设置${label ? '“' + label + '”' : ''}
      <span class="muted">${k in own ? '' : `（沿用${LV[v.source[k]] || '上级'}）`}</span></label>` : '';
  const th = eff.grade_thresholds;
  box.innerHTML = `<form class="card" id="polform" style="display:flex;flex-direction:column;gap:12px">
    <div class="row"><h3 style="font-size:16px;margin-right:auto">家校成绩展示策略</h3>
      <label class="small">设置范围 <select id="polscope" style="width:auto">${scopes.map(([k, n]) => `<option value="${k}" ${k === POL_SCOPE ? 'selected' : ''}>${esc(n)}</option>`).join('')}</select></label>
      ${canEdit ? '<button class="btn red sm">保存</button>' : ''}</div>
    <p class="small muted" style="margin:0">${sub ? '这一级只保存勾选了“单独设置”的项目，其余沿用上一级；带 ● 的范围有单独设置。学生和家长看到的成绩按学生所在年级的设置展示。' : '全校的默认设置。学部、年级可以在“设置范围”里单独覆写（例如小学只显示等级、不显示排名）。'}</p>
    <div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(240px,1fr))">
      <div>${inh('score_display')}<label class="f">学生 / 家长端成绩展示方式</label>
        <select name="score_display" ${dis}>${Object.entries(SD).map(([k, n]) => `<option value="${k}" ${eff.score_display === k ? 'selected' : ''}>${n}</option>`).join('')}</select></div>
      <div>${inh('rank_visibility')}<label class="f">学生 / 家长端排名展示</label>
        <select name="rank_visibility" ${dis}>${Object.entries(RV).map(([k, n]) => `<option value="${k}" ${eff.rank_visibility === k ? 'selected' : ''}>${n}</option>`).join('')}</select></div>
    </div>
    <div>${inh('grade_thresholds', '等级分数线')}<div class="grid2" style="grid-template-columns:repeat(auto-fit,minmax(140px,1fr))">
      ${['A', 'B', 'C'].map(g => `<div><label class="f">${g} 等分数线（%）</label><input type="number" name="th${g}" min="1" max="100" value="${Math.round((th[g] ?? 0) * 100)}" ${dis}></div>`).join('')}</div></div>
    <div class="row" style="gap:18px;align-items:flex-start">
      <div>${inh('show_class_avg_to_family', '班均')}<label class="small"><input type="checkbox" name="show_class_avg_to_family" ${eff.show_class_avg_to_family ? 'checked' : ''} ${dis}> 向学生 / 家长展示班级平均分</label></div>
      <div>${inh('allow_regrade_request', '复核申请')}<label class="small"><input type="checkbox" name="allow_regrade_request" ${eff.allow_regrade_request ? 'checked' : ''} ${dis}> 允许学生 / 家长线上申请判分复核</label></div>
    </div></form>`;
  $('#polscope', box).onchange = e => { POL_SCOPE = e.target.value; renderPolicyCard(box); };
  const f = $('#polform', box);
  if (sub) {   // 未勾选“单独设置”时显示上级的值、不可编辑
    const map = { score_display: ['score_display'], rank_visibility: ['rank_visibility'], grade_thresholds: ['thA', 'thB', 'thC'], show_class_avg_to_family: ['show_class_avg_to_family'], allow_regrade_request: ['allow_regrade_request'] };
    const sync = () => Object.entries(map).forEach(([k, names]) => {
      const on = f.querySelector(`[data-own="${k}"]`).checked;
      names.forEach(n => { f.elements[n].disabled = !canEdit || !on; });
    });
    f.querySelectorAll('[data-own]').forEach(cb => cb.onchange = sync); sync();
  }
  f.onsubmit = guard(async ev => {
    ev.preventDefault();
    const all = {
      score_display: f.elements.score_display.value, rank_visibility: f.elements.rank_visibility.value,
      grade_thresholds: { A: +f.elements.thA.value / 100, B: +f.elements.thB.value / 100, C: +f.elements.thC.value / 100, D: 0 },
      show_class_avg_to_family: !!f.elements.show_class_avg_to_family.checked, allow_regrade_request: !!f.elements.allow_regrade_request.checked,
    };
    let json = { ...all, detail: 1, division_id: did, grade_no: gno };
    if (sub) {
      const on = Object.keys(all).filter(k => f.querySelector(`[data-own="${k}"]`).checked);
      json = { division_id: did, grade_no: gno, detail: 1, reset: Object.keys(all).filter(k => !on.includes(k)), ...Object.fromEntries(on.map(k => [k, all[k]])) };
    }
    await api('/api/school/policy', { method: 'PUT', json });
    toast('策略已保存'); renderPolicyCard(box);
  });
}

/* 赋分规则（v1.1 T7）：只在开设高中的学校出现；修改后生成新版本，已选用旧版本的考试不受影响 */
async function renderScoreRules(box) {
  const d = await api('/api/score-rules');
  const ed = d.can_edit;
  box.innerHTML = `<div class="card"><div class="row" style="margin-bottom:8px"><h3 style="font-size:16px;margin-right:auto">赋分规则</h3>${ed ? '<button class="btn alt sm" id="newrule">＋ 新建规则</button>' : ''}</div>
    <p class="small muted" style="margin:0 0 10px">再选科目的考试可以选择“赋分”：按原始分从高到低、按各等级人数比例划分等级，等级内按等比例换算到赋分区间，四舍五入取整。修改规则会生成新版本，已经选用旧版本的考试结果不变，出卷老师可以自行改用新版本。</p>
    ${d.rules.map(r => `<div style="border-top:1px solid var(--line);padding:10px 0"><div class="row"><b>${esc(r.name)}</b><span class="pill">第 ${r.version} 版</span><span class="small muted">${r.exams} 场考试使用</span>
      ${ed ? `<span style="margin-left:auto"><button class="btn ghost sm" data-redit="${r.id}">修改</button> <button class="btn ghost sm" data-rarch="${r.id}">停用</button></span>` : ''}</div>
      <table class="small" style="margin-top:6px"><tr><th>等级</th>${r.rule.levels.map(l => `<td>${esc(l.name)}</td>`).join('')}</tr>
        <tr><th>人数比例</th>${r.rule.levels.map(l => `<td>${Math.round(l.ratio * 1000) / 10}%</td>`).join('')}</tr>
        <tr><th>赋分区间</th>${r.rule.levels.map(l => `<td>${fmt(l.high)}～${fmt(l.low)}</td>`).join('')}</tr></table></div>`).join('')}</div>`;
  if (!ed) return;
  const form = (r = { name: '', rule: { levels: [{ name: 'A', ratio: .15, high: 100, low: 86 }, { name: 'B', ratio: .35, high: 85, low: 71 }, { name: 'C', ratio: .35, high: 70, low: 56 }, { name: 'D', ratio: .13, high: 55, low: 41 }, { name: 'E', ratio: .02, high: 40, low: 30 }] } }) =>
    `<div><label class="f">规则名称</label><input type="text" name="name" maxlength="40" required value="${esc(r.name)}" placeholder="如 某省等级赋分 2026 版"></div>
    <table class="small" id="lvtab"><tr><th>等级</th><th>人数比例（%）</th><th>赋分上限</th><th>赋分下限</th></tr>
    ${r.rule.levels.map((l, i) => `<tr><td><input type="text" name="n${i}" value="${esc(l.name)}" maxlength="4" style="width:60px"></td><td><input type="number" step="0.1" name="r${i}" value="${Math.round(l.ratio * 1000) / 10}"></td>
      <td><input type="number" step="1" name="h${i}" value="${l.high}"></td><td><input type="number" step="1" name="l${i}" value="${l.low}"></td></tr>`).join('')}</table>
    <p class="small muted" style="margin:0">从高到低填写；各等级比例加起来为 100%，赋分区间不能重叠。不需要的等级把名称清空即可。</p>`;
  const read = (v, n) => ({ levels: Array.from({ length: n }, (_, i) => ({ name: v['n' + i], ratio: +v['r' + i], high: +v['h' + i], low: +v['l' + i] })).filter(l => (l.name || '').trim()) });
  $('#newrule', box).onclick = () => modal(`<h2>新建赋分规则</h2>${form()}`, async v => {
    await api('/api/score-rules', { method: 'POST', json: { name: v.name, rule: read(v, 5) } }); toast('已新建'); renderScoreRules(box);
  }, { wide: true });
  box.onclick = guard(async ev => {
    const r = d.rules.find(x => x.id === +(ev.target.dataset.redit || ev.target.dataset.rarch)); if (!r) return;
    if (ev.target.dataset.rarch) {
      if (!confirm(`停用“${r.name}”？已经选用它的考试不受影响，新考试不能再选。`)) return;
      await api(`/api/score-rules/${r.id}`, { method: 'PATCH', json: { archive: true } }); toast('已停用'); return renderScoreRules(box);
    }
    modal(`<h2>修改赋分规则</h2>${form(r)}<p class="small" style="margin:0">修改等级或区间会生成第 ${r.version + 1} 版；正在使用第 ${r.version} 版的 ${r.exams} 场考试结果不变。</p>`, async v => {
      const x = await api(`/api/score-rules/${r.id}`, { method: 'PATCH', json: { name: v.name, rule: read(v, r.rule.levels.length) } });
      toast(x.version !== r.version ? `已保存为第 ${x.version} 版` : '已保存'); renderScoreRules(box);
    }, { wide: true });
  });
}

async function renderTermsAndPolicy() {
  const isP = CAN_MANAGE_SCHOOL();
  const [terms, pol, kps] = await Promise.all([
    api('/api/school/terms'),
    api('/api/school/policy'),
    api('/api/knowledge-points'),
  ]);
  main.innerHTML = `<div class="head"><h1>学期、合规策略与知识点库</h1>${isP ? '<button class="btn red" id="newterm">＋ 新建学期</button>' : '<span class="small muted">只读视图</span>'}</div>
    <div class="card" style="margin-bottom:14px">
      <div class="row" style="margin-bottom:8px"><h3 style="font-size:16px;margin-right:auto">学年学期管理</h3><span class="small muted">新建考试自动绑定当前激活学期，概览和导出支持按学期筛选</span></div>
      <div class="tbl-wrap"><table><tr><th>学期名称</th><th>起止日期</th><th class="n">关联考试</th><th>状态</th>${isP ? '<th></th>' : ''}</tr>
      ${terms.map(t => `<tr>
        <td><b>${esc(t.name)}</b></td>
        <td class="small muted">${esc(t.start_date || '—')} ~ ${esc(t.end_date || '—')}</td>
        <td class="n">${t.exams || 0}</td>
        <td>${t.is_current ? '<span class="pill ok">当前学期</span>' : t.archived ? '<span class="pill">已归档</span>' : '<span class="pill warn">历史/待用</span>'}</td>
        ${isP ? `<td class="n" style="white-space:nowrap">${t.is_current ? '' : `<button class="btn sm" data-tcur="${t.id}">设为当前</button> `}<button class="btn ghost sm" data-tedit="${t.id}">编辑</button>${t.is_current ? '' : ` <button class="btn ghost sm" data-tarch="${t.id}">${t.archived ? '恢复' : '归档'}</button>`}</td>` : ''}
      </tr>`).join('')}</table></div>
    </div>

    <div id="polbox" style="margin-bottom:14px"></div>
    <div id="rulebox" style="margin-bottom:14px"></div>

    <div class="card">
      <div class="row" style="margin-bottom:8px"><h3 style="font-size:16px;margin-right:auto">本校标准知识点词库（${kps.length}）</h3><button class="btn alt sm" id="addkp">＋ 批量添加知识点</button></div>
      <p class="small muted" style="margin:0 0 10px">统一各科知识点名称，建卷编辑题目时自动联想补全，避免同义不同字导致跨考试统计分散。</p>
      ${kps.length ? `<div class="row" style="gap:6px">${kps.map(k => `<span class="pill">${esc(k.subject)}${k.division ? '·' + esc(k.division) : ''}：${esc(k.name)}${CAN_MANAGE_CLASSES() ? ` <a href="javascript:void 0" data-delkp="${k.id}" title="删除">×</a>` : ''}</span>`).join('')}</div>` : '<div class="muted small">还没有自定义标准知识点</div>'}
    </div>`;

  if (isP) {
    $('#newterm').onclick = () => modal(`<h2>新建学年学期</h2>
      <div><label class="f">学期名称</label><input type="text" name="name" required placeholder="如 2026-2027学年第二学期"></div>
      <div class="grid2"><div><label class="f">开始日期（选填）</label><input type="text" name="start_date" placeholder="2027-02-20"></div>
      <div><label class="f">结束日期（选填）</label><input type="text" name="end_date" placeholder="2027-07-05"></div></div>
      <label class="small"><input type="checkbox" name="set_current" checked> 创建后立即设为当前激活学期</label>`,
      async (d, f) => {
        await api('/api/school/terms', { method: 'POST', json: { ...d, set_current: !!f.elements.set_current?.checked } });
        toast('学期已创建'); renderTermsAndPolicy();
      });
  }
  renderPolicyCard($('#polbox'));
  if (ORG?.capabilities?.assigned_scores) renderScoreRules($('#rulebox'));
  $('#addkp').onclick = () => modal(`<h2>批量添加标准知识点</h2>
    <div class="grid2">
      <div><label class="f">学科</label>${subjectSelect('subject', '')}</div>
      <div ${MULTI_DIV() ? '' : 'hidden'}><label class="f">适用学部（选填）</label><select name="division"><option value="">全校通用</option>${DIVISIONS.map(dv => `<option value="${esc(dv)}">${esc(dv)}</option>`).join('')}</select></div>
    </div>
    <div><label class="f">知识点名称（每行一个，或用顿号/逗号分隔）</label><textarea name="text" rows="5" required placeholder="函数与导数&#10;三角函数&#10;立体几何"></textarea></div>`,
    async d => { const r = await api('/api/knowledge-points', { method: 'POST', json: d }); toast(`已新增 ${r.added} 个知识点`); renderTermsAndPolicy(); });

  main.onclick = guard(async ev => {
    const t = ev.target;
    if (t.dataset.tcur) { await api(`/api/school/terms/${t.dataset.tcur}`, { method: 'PATCH', json: { set_current: true } }); toast('已切换当前学期'); return renderTermsAndPolicy(); }
    if (t.dataset.tarch) {
      const row = terms.find(x => x.id === +t.dataset.tarch);
      await api(`/api/school/terms/${row.id}`, { method: 'PATCH', json: { archived: !row.archived } });
      toast(row.archived ? '已恢复' : '已归档'); return renderTermsAndPolicy();
    }
    if (t.dataset.tedit) {
      const row = terms.find(x => x.id === +t.dataset.tedit);
      return modal(`<h2>编辑学期</h2><div><label class="f">学期名称</label><input type="text" name="name" value="${esc(row.name)}" required></div>
        <div class="grid2"><div><label class="f">开始日期</label><input type="text" name="start_date" value="${esc(row.start_date || '')}"></div>
        <div><label class="f">结束日期</label><input type="text" name="end_date" value="${esc(row.end_date || '')}"></div></div>`,
        async d => { await api(`/api/school/terms/${row.id}`, { method: 'PATCH', json: d }); toast('已保存'); renderTermsAndPolicy(); });
    }
    if (t.dataset.delkp && confirm('删除该标准知识点？')) {
      await api(`/api/knowledge-points/${t.dataset.delkp}`, { method: 'DELETE' });
      toast('已删除'); return renderTermsAndPolicy();
    }
  });
}

/* ---------------------------------------------------------------- 2. 多科统考 / 联考总分聚合 */
async function renderExamGroups() {
  const canMgr = CAN_MANAGE_CLASSES();
  const [groups, terms] = await Promise.all([api('/api/exam-groups'), api('/api/school/terms').catch(() => [])]);
  const divChoices = CAN_MANAGE_SCHOOL() ? DIVISIONS : (ME.manage_divisions || []);
  main.innerHTML = `<div class="head"><h1>统考 / 联考管理</h1>
    <span class="small muted">将同一次期中、期末或月考的多科试卷聚合为全科总分成绩单</span>
    ${canMgr ? '<button class="btn red" id="newgrp">＋ 新建统考批次</button>' : ''}</div>
    <div class="card" style="padding:6px 12px">${groups.length ? `<div class="tbl-wrap"><table>
      <tr><th>统考名称</th><th>类型</th><th>学期</th><th>学部 / 年级</th><th class="n">关联科目</th><th></th></tr>
      ${groups.map(g => `<tr>
        <td><b><a href="#/group/${g.id}">${esc(g.title)}</a></b></td>
        <td><span class="pill">${esc(g.kind_name || g.kind)}</span></td>
        <td class="small muted">${esc(g.term_name || '—')}</td>
        <td class="small">${divPill(g.division)}${esc(g.grade || '全年级')}</td>
        <td class="n">${g.exam_count || 0} 科</td>
        <td class="n" style="white-space:nowrap"><a class="btn sm" href="#/group/${g.id}">总分汇总</a>${canMgr ? ` <button class="btn ghost sm" data-gdel="${g.id}">删除</button>` : ''}</td>
      </tr>`).join('')}</table></div>` : '<div class="empty"><b>还没有统考批次</b>由校长或学部负责人创建统考批次后，各科老师建卷时关联该批次即可自动汇总全科总分。</div>'}</div>`;

  if (canMgr) {
    $('#newgrp').onclick = () => modal(`<h2>新建统考 / 联考批次</h2>
      <div><label class="f">统考名称</label><input type="text" name="title" required placeholder="如 2026-2027上学期高三期中联考"></div>
      <div class="grid2">
        <div><label class="f">考试类型</label><select name="kind">${Object.entries(GROUP_KIND_LABEL).map(([k, v]) => `<option value="${k}">${v}</option>`).join('')}</select></div>
        <div><label class="f">所属学期</label><select name="term_id">${terms.map(t => `<option value="${t.id}" ${t.is_current ? 'selected' : ''}>${esc(t.name)}</option>`).join('')}</select></div>
        <div ${MULTI_DIV() ? '' : 'hidden'}><label class="f">学部</label><select name="division">${CAN_MANAGE_SCHOOL() ? '<option value="">全校/不限</option>' : ''}${divChoices.map(dv => `<option value="${esc(dv)}">${esc(dv)}</option>`).join('')}</select></div>
        <div><label class="f">年级（选填）</label><input type="text" name="grade" placeholder="如 高三"></div>
      </div>`,
      async d => { await api('/api/exam-groups', { method: 'POST', json: d }); toast('统考批次已创建'); renderExamGroups(); });
  }
  main.onclick = guard(async ev => {
    const id = ev.target.dataset.gdel;
    if (!id || !confirm('删除该统考批次？关联的单科考试不会被删除，仅解除分组关联。')) return;
    await api(`/api/exam-groups/${id}`, { method: 'DELETE' });
    toast('已删除'); renderExamGroups();
  });
}

async function renderExamGroupDetail(id) {
  const d = await api(`/api/exam-groups/${id}/summary`);
  const g = d.group;
  main.innerHTML = `<div class="head"><a href="#/groups" class="btn ghost sm">← 统考列表</a><h1>${esc(g.title)}</h1>
    <span class="pill">${esc(GROUP_KIND_LABEL[g.kind] || g.kind)}</span>
    <span class="small muted">${d.exams.length} 科 · ${d.students.length} 名参考学生</span>
    <span style="margin-left:auto"></span>${CAN_MANAGE_CLASSES() ? '<button class="btn ghost sm" id="gcand">考号名单</button>' : ''}
    ${d.students.length ? '<button class="btn alt sm" id="gcsv">导出全科总分 CSV</button>' : ''}</div>
    ${d.class_summary.length ? `<div class="card" style="margin-bottom:14px"><h3 style="font-size:16px;margin-bottom:8px">各班总分对比</h3>
      <div class="tbl-wrap"><table><tr><th>班级</th><th class="n">人数</th><th class="n">平均总分</th><th class="n">最高分</th><th class="n">最低分</th><th class="n">平均得分率</th><th class="n">及格率</th><th class="n">优秀率</th></tr>
      ${d.class_summary.map(c => `<tr><td><b>${esc(c.class_name)}</b></td><td class="n">${c.count}</td><td class="n"><b>${fmt(c.avg_total)}</b></td><td class="n">${fmt(c.max_total)}</td><td class="n">${fmt(c.min_total)}</td><td class="n">${pct(c.avg_rate)}</td><td class="n">${pct(c.pass_rate)}</td><td class="n">${pct(c.excellent_rate)}</td></tr>`).join('')}</table></div></div>` : ''}
    <div class="card"><h3 style="font-size:16px;margin-bottom:8px">学生全科总分成绩单</h3>
      ${d.students.length ? `<div class="tbl-wrap"><table><tr><th>${d.rank_scope === 'visible' ? '<span title="只在你有权查看的学生中排名">范围内排名</span>' : '总排'}</th><th>班排</th><th>学生</th><th>班级</th><th class="n">总分</th><th>等级</th><th>偏科诊断</th>
        ${d.exams.map(e => `<th class="n">${esc(e.subject || e.title)}${e.score_mode === 'assigned' ? '<div class="small muted" style="font-weight:400">赋分 / 原始分</div>' : ''}</th>`).join('')}</tr>
        ${d.students.map(s => `<tr><td>${s.rank ?? '—'}</td><td>${s.class_rank ?? '—'}</td>
          <td><b><a href="#/student/${s.student_id}">${esc(s.name)}</a></b> <span class="small muted">${esc(s.student_no)}</span></td>
          <td class="small">${esc(s.class_name)}</td>
          <td class="n"><b>${fmt(s.total)}</b> <span class="small muted">/ ${fmt(s.max_total)}</span></td>
          <td><span class="pill ${s.grade_level === 'A' ? 'ok' : s.grade_level === 'D' ? 'red' : ''}">${esc(s.grade_level || '—')}</span></td>
          <td class="small">${s.weak_subjects?.length ? s.weak_subjects.map(w => `<span class="pill warn">${esc(w)}偏弱</span>`).join(' ') : '<span class="muted">均衡</span>'}</td>
          ${d.exams.map(e => {
            const sc = s.scores[String(e.id)];
            const raw = sc && sc.score_mode === 'assigned' ? ` <span class="small muted" title="原始分">${fmt(sc.raw_total)}</span>` : '';
            return `<td class="n">${sc ? `<a href="#/sub/${sc.submission_id}">${fmt(sc.total)}</a>${sc.assigned_level ? `<span class="small">·${esc(sc.assigned_level)}</span>` : ''}${raw}` : '<span class="muted">—</span>'}</td>`;
          }).join('')}</tr>`).join('')}</table></div>`
      : '<div class="empty">还没有关联的已批改科目答卷。老师在新建/编辑考试时选择归属此统考批次即可自动汇总。</div>'}</div>`;
  const gc = $('#gcand');
  if (gc) gc.onclick = guard(() => candidatesModal(`/api/exam-groups/${id}/candidates`, `/api/exam-groups/${id}/candidates`, g.title, true, ' 统考各科共用这份名单。'));
  const btn = $('#gcsv');
  if (btn) btn.onclick = () => download(`/api/exam-groups/${id}/scores.csv`, `${g.title}_全科总分.csv`);
}

/* ---------------------------------------------------------------- 3. 按题流水复核 & 协同阅卷（Gradescope 模式） */
let QG_STATE = { qno: '', onlyReview: false, onlyUngraded: false, reveal: false };
window.tabByQuestion = async function tabByQuestion(e) {
  const T = $('#tab');
  const params = new URLSearchParams();
  if (QG_STATE.qno) params.set('qno', QG_STATE.qno);
  if (QG_STATE.onlyReview) params.set('only_review', '1');
  if (QG_STATE.onlyUngraded) params.set('only_ungraded', '1');
  if (QG_STATE.reveal) params.set('reveal', '1');
  const d = await api(`/api/exams/${e.id}/by-question?${params}`);
  const curQ = d.question;
  if (curQ) QG_STATE.qno = String(curQ.qno);
  const canGrade = !!d.can_grade;
  const rub = curQ?.rubric || [];

  T.innerHTML = `<div class="card" style="margin-bottom:12px">
      <div class="row" style="gap:8px;margin-bottom:10px">
        <b>按题流水复核</b>
        ${d.exam.blind_review ? `<span class="pill ink">${d.blind ? '匿名盲评中' : '已临时显名'}</span>` : ''}
        <label class="small" style="cursor:pointer"><input type="checkbox" id="qg_only" ${QG_STATE.onlyReview ? 'checked' : ''}> 仅看待复核</label>
        <label class="small" style="cursor:pointer"><input type="checkbox" id="qg_ung" ${QG_STATE.onlyUngraded ? 'checked' : ''}> 仅看待老师打分</label>
        <span class="small muted">主观题的正式分数由老师打，AI 参考分不计入成绩</span>
        ${d.exam.blind_review && d.is_owner ? `<label class="small" style="cursor:pointer"><input type="checkbox" id="qg_rev" ${QG_STATE.reveal ? 'checked' : ''}> 显示学生姓名</label>` : ''}
        ${canGrade && curQ ? `<button class="btn red sm" id="qg_fast" style="margin-left:auto" title="一份一份地打分，支持键盘和手机">快速打分</button>` : ''}
        ${d.can_assign ? `<button class="btn alt sm" id="qg_graders" ${canGrade && curQ ? '' : 'style="margin-left:auto"'}>分配协同阅卷 / 盲评设置</button>` : ''}
      </div>
      <div class="row" id="qg_qs" style="gap:6px">${d.questions.map(q => `<button type="button" class="btn ${String(q.qno) === String(curQ?.qno) ? '' : 'ghost'} sm" data-q="${esc(q.qno)}">第 ${esc(q.qno)} 题${q.ungraded ? ` <span class="pill red" title="待老师打分">${q.ungraded}</span>` : q.pending ? ` <span class="pill warn">${q.pending}</span>` : ''}</button>`).join('') || '<span class="muted small">还没有可复核的题目</span>'}</div>
      ${curQ ? `<div class="small" style="margin-top:10px;padding-top:10px;border-top:1px solid var(--line)">
        <b>第 ${esc(curQ.qno)} 题</b>（${QTYPE[curQ.qtype] || ''} · 满分 ${fmt(curQ.score)} 分）　<b>标准答案：</b>${esc(curQ.answer || '—')}
        ${curQ.stem ? `<div class="muted" style="margin-top:4px">${esc(curQ.stem)}</div>` : ''}
      </div>` : ''}
    </div>
    <div id="qg_list">${d.items.length ? d.items.map((it, idx) => `<div class="card" data-item="${it.id}" style="margin-bottom:10px;border-left:4px solid ${it.ungraded ? 'var(--red)' : it.needs_review && !it.reviewed ? 'var(--warn)' : it.correct ? 'var(--ok)' : 'var(--line)'}">
      <div class="row" style="margin-bottom:8px">
        <b>#${idx + 1} · ${esc(it.student_label)}</b>
        ${it.class_name ? `<span class="pill">${esc(it.class_name)}</span>` : ''}
        ${it.ungraded ? '<span class="pill red">待老师打分</span>' : it.needs_review && !it.reviewed ? '<span class="pill warn">待复核</span>' : it.reviewed ? '<span class="pill ok">已复核</span>' : ''}
        ${it.score_source === 'teacher' ? '<span class="pill ok">老师打分</span>' : ''}
        ${it.problem ? `<span class="pill red" title="${esc(it.problem.note || '')}">问题卷：${esc(it.problem.reason)}</span>` : ''}
        <span class="small muted" style="margin-left:auto">AI 识别答案：<b>${esc(it.student_answer || '（空）')}</b></span>
      </div>
      <div class="grid2" style="grid-template-columns:minmax(0,1.2fr) minmax(260px,1fr);gap:12px;align-items:start">
        <div>${it.crop ? `<img src="/${esc(it.crop)}" alt="作答切图" style="max-width:100%;border:1px solid var(--line);border-radius:8px;background:#fff">` : `<div class="paper small" style="padding:10px">${esc(it.recognized || it.student_answer || '（客观题或无切图）')}</div>`}</div>
        <div style="display:flex;flex-direction:column;gap:8px">
          ${rub.length && curQ.qtype === 'solve' ? rub.map((r, j) => `<div class="row" style="flex-wrap:nowrap;gap:6px"><span class="small" style="flex:1">${esc(r.point || `步骤 ${j + 1}`)}</span>
            <input type="number" class="qg-step" data-j="${j}" step="0.5" min="0" max="${r.score}" value="${it.ungraded ? '' : (it.step_scores || [])[j] ?? 0}" placeholder="${it.ungraded ? '打分' : ''}" ${canGrade ? '' : 'disabled'} style="width:72px;min-height:30px;padding:2px 6px"><span class="small muted">/ ${fmt(r.score)}</span></div>`).join('')
          : `<div class="row"><label class="small">本题得分</label><input type="number" class="qg-score" step="0.5" min="0" max="${it.max_score}" value="${it.score ?? ''}" placeholder="${it.ungraded ? '打分' : ''}" ${canGrade ? '' : 'disabled'} style="width:90px;min-height:32px;padding:2px 8px"><span class="small muted">/ ${fmt(it.max_score)}</span></div>`}
          ${it.ai_ref_score != null ? `<div class="small" style="background:#eef2fb;border-radius:8px;padding:6px 10px"><b>AI 参考分 ${fmt(it.ai_ref_score)}</b> / ${fmt(it.max_score)}${(it.ai_ref_steps || []).length ? `<span class="muted">（分步 ${it.ai_ref_steps.map(fmt).join(' + ')}）</span>` : ''}<span class="muted"> · 仅供参考</span>
            ${it.ai_ref_comment ? `<div class="muted">${esc(it.ai_ref_comment)}</div>` : ''}${canGrade && it.ungraded ? `<button type="button" class="btn ghost sm" style="margin-top:4px" data-qadopt="${it.id}">填入参考分</button>` : ''}</div>` : ''}
          <div><input type="text" class="qg-fb" value="${esc(it.feedback || '')}" placeholder="评语（选填，回车保存）" ${canGrade ? '' : 'disabled'}></div>
          ${canGrade && it.published && !d.is_owner ? '<div class="small muted">成绩已发布，只有出卷老师可以修改</div>'
            : canGrade ? `<div class="row" style="gap:6px"><button type="button" class="btn sm" data-qsave="${it.id}">保存并确认</button><button type="button" class="btn ghost sm" data-qfull="${it.id}">给满分</button><button type="button" class="btn ghost sm" data-qzero="${it.id}">记 0 分</button>${it.problem ? '' : `<button type="button" class="btn ghost sm" data-qprob="${it.id}" style="margin-left:auto">标记问题卷</button>`}</div>` : ''}
        </div>
      </div>
    </div>`).join('') : '<div class="card empty">当前筛选条件下没有答卷记录</div>'}</div>`;

  $('#qg_only').onchange = ev => { QG_STATE.onlyReview = ev.target.checked; tabByQuestion(e); };
  $('#qg_ung').onchange = ev => { QG_STATE.onlyUngraded = ev.target.checked; tabByQuestion(e); };
  const rev = $('#qg_rev'); if (rev) rev.onchange = ev => { QG_STATE.reveal = ev.target.checked; tabByQuestion(e); };
  $('#qg_qs').onclick = ev => {
    const b = ev.target.closest('[data-q]'); if (!b) return;
    QG_STATE.qno = b.dataset.q; tabByQuestion(e);
  };
  const fb = $('#qg_fast'); if (fb) fb.onclick = () => fastGrade(e, String(curQ.qno));
  if (PENDING_FAST && PENDING_FAST.eid === e.id && fb) { const q = PENDING_FAST.qno; PENDING_FAST = null; return fastGrade(e, q); }
  const gbtn = $('#qg_graders');
  if (gbtn) gbtn.onclick = guard(() => openGradersModal(e, d.questions));

  const saveCard = async (card, overrideScore) => {
    const iid = +card.dataset.item;
    const payload = { feedback: $('.qg-fb', card)?.value || '' };
    const stepIns = $$('.qg-step', card);
    if (overrideScore != null) {
      if (stepIns.length) {
        payload.step_scores = stepIns.map(inp => overrideScore === 'full' ? +inp.max : 0);
      } else {
        payload.score = overrideScore === 'full' ? +$('.qg-score', card).max : 0;
      }
    } else if (stepIns.length) {
      if (stepIns.some(inp => inp.value === '')) throw new Error('请给每个得分点打分（没有得分填 0）');
      payload.step_scores = stepIns.map(inp => +inp.value || 0);
    } else {
      if ($('.qg-score', card).value === '') throw new Error('请先输入本题得分');
      payload.score = +$('.qg-score', card).value || 0;
    }
    await api(`/api/exams/${e.id}/items/${iid}`, { method: 'PATCH', json: payload });
    toast('已保存并复核');
    tabByQuestion(e);
  };
  $('#qg_list').onclick = guard(async ev => {
    const t = ev.target;
    const card = t.closest('[data-item]'); if (!card) return;
    if (t.dataset.qsave) return saveCard(card, null);
    if (t.dataset.qfull) return saveCard(card, 'full');
    if (t.dataset.qzero) return saveCard(card, 'zero');
    if (t.dataset.qprob) return modal(`<h2>标记问题卷</h2><div class="small muted">出卷老师会收到消息；处理前这份答卷不能发布。</div>
      <label class="f">原因</label><select name="reason">${Object.entries(PROBLEM_REASONS).map(([k, v]) => `<option value="${k}">${v}</option>`).join('')}</select>
      <label class="f">说明</label><textarea name="note" rows="3" placeholder="例如：第二行字迹看不清；原因选“其他”时必填"></textarea>`,
      async v => { await api(`/api/exams/${e.id}/problems`, { method: 'POST', json: { item_id: +t.dataset.qprob, reason: v.reason, note: v.note } }); toast('已标记问题卷，已通知出卷老师'); tabByQuestion(e); });
    if (t.dataset.qadopt) {          // 只是把参考分填进输入框，老师确认后点“保存并确认”才算打分
      const it = d.items.find(x => x.id === +t.dataset.qadopt), stepIns = $$('.qg-step', card), rs = it.ai_ref_steps || [];
      if (stepIns.length && rs.length === stepIns.length) stepIns.forEach((inp, j) => inp.value = rs[j]);
      else if ($('.qg-score', card)) $('.qg-score', card).value = it.ai_ref_score;
      else return toast('参考分没有分步得分，请按得分点手动打分', true);
      toast('已填入参考分，核对后点“保存并确认”');
    }
  });
  $('#qg_list').onkeydown = guard(async ev => {
    if (ev.key !== 'Enter') return;
    const card = ev.target.closest('[data-item]');
    if (card && ev.target.matches('input')) { ev.preventDefault(); await saveCard(card, null); }
  });
};

/* ---------------------------------------------------------------- 快速打分（v1.1 T18）
   一份一份地打：分值按钮 / 得分点勾选，数字键输入，回车保存并跳到下一份未打分，退格清空，←→ 翻份；
   图片可以放大、旋转；手机竖屏图片在上、打分板固定在底部。分数写入与按题复核相同（老师打分、改分留痕）。 */
let FG = null, PENDING_FAST = null;     // 从“阅卷任务”页点题号进来时，按题复核页渲染后直接进入快速打分
async function fastGrade(e, qno, keepIdx) {
  const T = $('#tab');
  const onlyU = FG?.onlyU ?? true;
  const d = await api(`/api/exams/${e.id}/by-question?qno=${encodeURIComponent(qno)}${QG_STATE.reveal ? '&reveal=1' : ''}`);
  const q = d.question, rub = q.qtype === 'solve' ? (q.rubric || []) : [];
  const step = +q.score_step || d.exam.score_step || 1, max = +q.score || 0;
  const list = d.items;
  FG = { e, qno, list, onlyU, idx: 0, zoom: 1, rot: 0, val: '', steps: [] };
  const firstU = list.findIndex(x => x.ungraded);
  FG.idx = keepIdx != null ? Math.min(keepIdx, list.length - 1) : (onlyU && firstU >= 0 ? firstU : 0);
  const vals = []; for (let v = 0; v <= max + 1e-9; v += step) vals.push(+v.toFixed(1));
  const draw = () => {
    const it = list[FG.idx];
    if (!it) { T.innerHTML = '<div class="card empty"><b>这道题没有需要打分的答卷</b></div>'; return; }
    const left = list.filter(x => x.ungraded).length;
    FG.val = it.score != null ? String(it.score) : ''; FG.fresh = true; FG.steps = rub.map((r, j) => it.step_scores?.[j] != null && !it.ungraded ? +it.step_scores[j] : null);
    T.innerHTML = `<div class="card" style="margin-bottom:10px;padding:10px 14px"><div class="row" style="gap:8px">
        <button class="btn ghost sm" id="fg_back">← 返回列表</button><b>第 ${esc(q.qno)} 题 · 快速打分</b><span class="small muted">满分 ${fmt(max)} · 步长 ${fmt(step)}</span>
        <span class="pill ${left ? 'red' : 'ok'}">还剩 ${left} 份未打分</span><span class="small muted">第 ${FG.idx + 1} / ${list.length} 份</span>
        <label class="small" style="margin-left:auto"><input type="checkbox" id="fg_only" ${FG.onlyU ? 'checked' : ''}> 打完自动跳到下一份未打分</label></div>
        <div class="small muted" style="margin-top:4px">键盘：数字和小数点输入分数，回车保存并到下一份，退格清空，← → 翻份，+ / − 缩放，R 旋转</div></div>
      <div class="fg"><div><div class="row small" style="margin-bottom:6px;gap:6px"><b>${esc(it.student_label)}</b>${it.class_name ? `<span class="pill">${esc(it.class_name)}</span>` : ''}
          ${it.ungraded ? '<span class="pill red">未打分</span>' : `<span class="pill ok">已打分 ${fmt(it.score)}</span>`}${it.problem ? `<span class="pill red">问题卷：${esc(it.problem.reason)}</span>` : ''}${it.published ? '<span class="pill">已发布</span>' : ''}
          <span style="margin-left:auto" class="row" style="gap:4px"><button class="btn ghost sm" data-z="-">−</button><button class="btn ghost sm" data-z="+">＋</button><button class="btn ghost sm" data-z="r">旋转</button></span></div>
        <div class="fg-img" id="fg_img">${it.crop ? `<img src="/${esc(it.crop)}" alt="作答" style="transform:scale(${FG.zoom}) rotate(${FG.rot}deg);width:100%">` : `<div class="paper small" style="padding:14px;width:100%">${esc(it.recognized || it.student_answer || '（无切图）')}</div>`}</div>
        ${q.answer ? `<div class="small" style="margin-top:6px"><b>标准答案：</b>${esc(q.answer)}</div>` : ''}</div>
      <div class="fg-pad card">
        ${it.ai_ref_score != null ? `<div class="small" style="background:#eef2fb;border-radius:8px;padding:6px 10px"><b>AI 参考 ${fmt(it.ai_ref_score)}</b><span class="muted"> · 仅供参考</span> <button class="btn ghost sm" id="fg_ref">填入参考分</button></div>` : ''}
        ${rub.length ? `<div style="display:flex;flex-direction:column;gap:6px">${rub.map((r, j) => `<div class="fg-step" data-s="${j}"><span style="flex:1" class="small">${esc(r.point || `得分点 ${j + 1}`)}</span>
            <input type="number" class="fg-sv" data-j="${j}" step="${step}" min="0" max="${r.score}" value="${FG.steps[j] ?? ''}" style="width:64px;min-height:32px;padding:2px 6px"><span class="small muted">/ ${fmt(r.score)}</span></div>`).join('')}</div>
          <div class="small muted">点得分点给满该点分，再点一次清零；也可以直接改数字。合计 <b id="fg_sum"></b> 分</div>`
          : `<input class="fg-in" id="fg_in" inputmode="decimal" value="${esc(FG.val)}" placeholder="分数">
          <div class="fg-keys">${vals.map(v => `<button type="button" class="btn ghost ${String(v) === FG.val ? 'on' : ''}" data-v="${v}">${fmt(v)}</button>`).join('')}</div>`}
        <div class="row" style="gap:6px"><button class="btn ghost" id="fg_prev">←</button><button class="btn red" id="fg_save" style="flex:1">保存并下一份（回车）</button><button class="btn ghost" id="fg_next">→</button></div>
        ${it.published && !d.is_owner ? '<div class="small muted">成绩已发布，只有出卷老师可以修改</div>' : ''}</div></div>`;
    const sum = () => { const s = FG.steps.reduce((a, v) => a + (+v || 0), 0); const el = $('#fg_sum'); if (el) el.textContent = FG.steps.every(v => v == null) ? '—' : fmt(s); };
    sum();
    $('#fg_back').onclick = () => { document.onkeydown = null; FG = null; tabByQuestion(e); };
    $('#fg_only').onchange = ev => { FG.onlyU = ev.target.checked; };
    $('#fg_prev').onclick = () => go(-1); $('#fg_next').onclick = () => go(1);
    $('#fg_save').onclick = guard(save);
    const ref = $('#fg_ref'); if (ref) ref.onclick = () => {
      if (rub.length) { if ((it.ai_ref_steps || []).length !== rub.length) return toast('参考分没有分步得分，请按得分点打分', true); FG.steps = it.ai_ref_steps.map(Number); $$('.fg-sv').forEach((x, j) => x.value = FG.steps[j]); sum(); }
      else setVal(String(it.ai_ref_score));
      toast('已填入参考分，核对后回车保存');
    };
    $$('[data-v]').forEach(b => b.onclick = () => setVal(b.dataset.v));
    const inp = $('#fg_in'); if (inp) inp.oninput = () => setVal(inp.value, true);
    $$('.fg-step').forEach(row => row.onclick = ev => {
      if (ev.target.matches('input')) return; const j = +row.dataset.s;
      FG.steps[j] = FG.steps[j] === +rub[j].score ? 0 : +rub[j].score; $(`.fg-sv[data-j="${j}"]`).value = FG.steps[j]; row.classList.toggle('on', FG.steps[j] > 0); sum();
    });
    $$('.fg-sv').forEach(x => x.oninput = () => { FG.steps[+x.dataset.j] = x.value === '' ? null : +x.value; sum(); });
    $$('[data-z]').forEach(b => b.onclick = () => zoom(b.dataset.z));
  };
  const setVal = (v, typing) => {
    FG.val = v; const inp = $('#fg_in'); if (inp && !typing) inp.value = v;
    $$('[data-v]').forEach(b => b.classList.toggle('on', b.dataset.v === String(+v) && v !== ''));
  };
  const zoom = z => {
    if (z === '+') FG.zoom = Math.min(4, FG.zoom + .25); if (z === '-') FG.zoom = Math.max(.5, FG.zoom - .25); if (z === 'r') FG.rot = (FG.rot + 90) % 360;
    const im = $('#fg_img img'); if (im) im.style.transform = `scale(${FG.zoom}) rotate(${FG.rot}deg)`;
  };
  const go = dlt => { const n = FG.idx + dlt; if (n < 0 || n >= list.length) return; FG.idx = n; draw(); };
  const save = async () => {
    const it = list[FG.idx]; const payload = {};
    if (rub.length) {
      if (FG.steps.some(v => v == null)) throw new Error('请给每个得分点打分（没有得分填 0）');
      payload.step_scores = FG.steps.map(v => +v || 0);
    } else {
      if (FG.val === '' || isNaN(+FG.val)) throw new Error('请先输入分数');
      const v = +FG.val; if (v < 0 || v > max) throw new Error(`分数应在 0～${fmt(max)} 之间`);
      if (Math.abs(v / step - Math.round(v / step)) > 1e-6) throw new Error(`本题按 ${fmt(step)} 分给分`);
      payload.score = v;
    }
    const r = await api(`/api/exams/${e.id}/items/${it.id}`, { method: 'PATCH', json: payload });
    Object.assign(it, { score: r.score, step_scores: r.step_scores, ungraded: false, reviewed: true });
    let n = -1;
    if (FG.onlyU) { n = list.findIndex((x, i) => i > FG.idx && x.ungraded); if (n < 0) n = list.findIndex(x => x.ungraded); }
    else n = FG.idx + 1 < list.length ? FG.idx + 1 : -1;
    if (n < 0) { toast('这道题已经全部打完'); draw(); return; }
    FG.idx = n; draw();
  };
  draw();
  document.onkeydown = guard(async ev => {
    if (!FG || !$('#fg_save')) { document.onkeydown = null; return; }
    if ($('.modal')) return;
    const inStep = ev.target.matches('.fg-sv'), inMain = ev.target.id === 'fg_in';
    if (ev.key === 'Enter') { ev.preventDefault(); return save(); }
    if (inStep) return;
    if (ev.key === 'ArrowLeft') { ev.preventDefault(); return go(-1); }
    if (ev.key === 'ArrowRight') { ev.preventDefault(); return go(1); }
    if (inMain || ev.target.matches('input,textarea,select')) return;
    if (/^[0-9.]$/.test(ev.key) && !rub.length) { ev.preventDefault(); setVal((FG.fresh ? '' : FG.val || '') + ev.key); FG.fresh = false; return; }
    if (ev.key === 'Backspace' && !rub.length) { ev.preventDefault(); setVal(''); FG.fresh = false; return; }
    if (ev.key === '+' || ev.key === '=') zoom('+'); else if (ev.key === '-') zoom('-'); else if (ev.key === 'r' || ev.key === 'R') zoom('r');
  });
}
window.fastGrade = fastGrade;

/* ---------------------------------------------------------------- 问题卷（v1.1 T20）、阅卷进度与按份数分配（v1.1 T19） */
const PROBLEM_REASONS = { blurry: '看不清', misaligned: '扫描错位', similar: '疑似雷同', other: '其他' };
window.resolveProblemModal = function (pr, done) {
  return modal(`<h2>处理问题卷：第 ${esc(pr.qno)} 题</h2>
    <div class="small">${esc(pr.student_name || '')} · ${esc(pr.reason_label)}${pr.note ? '：' + esc(pr.note) : ''}<span class="muted">（${esc(pr.marked_name || '')}标记）</span></div>
    <label class="f">处理方式</label><select name="action"><option value="graded">已直接打分（请先在复核页给这道题打分）</option><option value="reupload">已重新上传该生答卷</option><option value="closed">关闭（写明原因）</option></select>
    <label class="f">处理说明</label><textarea name="note" rows="3" placeholder="关闭时必填"></textarea>`,
    async v => { await api(`/api/problems/${pr.id}/resolve`, { method: 'POST', json: v }); toast('问题卷已处理'); done && done(); });
};

window.tabProgress = async function tabProgress(e) {
  const T = $('#tab');
  const [d, pr] = await Promise.all([api(`/api/exams/${e.id}/progress`), api(`/api/exams/${e.id}/problems`)]);
  const pc = (a, b) => b ? Math.round(a / b * 100) : 0;
  const bar = (a, b) => `<div class="row" style="flex-wrap:nowrap;gap:6px"><div class="bar ${a >= b && b ? 'ok' : ''}" style="flex:1"><i style="width:${pc(a, b)}%"></i></div><span class="small">${a} / ${b}</span></div>`;
  const byQ = {}; d.graders.forEach(g => (byQ[g.qno] = byQ[g.qno] || []).push(g));
  const open = pr.problems.filter(x => x.status === 'open');
  T.innerHTML = `<div class="kpis" style="margin-bottom:14px">${[['已打分 / 应打分', `${d.done} / ${d.total}`], ['完成度', pc(d.done, d.total) + '%'], ['待老师打分的主观题', d.ungraded], ['未处理问题卷', d.problems]].map(([k, v]) => `<div class="kpi"><b>${v}</b><span>${k}</span></div>`).join('')}</div>
    <div class="card" style="margin-bottom:14px"><h3 style="font-size:16px;margin-bottom:4px">${d.scope === 'mine' ? '我的阅卷任务' : '按题进度'}${d.can_assign ? ' <button class="btn alt sm" id="pg_graders" style="float:right">按题 × 班级分配 / 盲评设置</button>' : ''}</h3>
      <div class="small muted" style="margin-bottom:8px">“已打分”指有正式分数且不在待复核状态；主观题必须老师打分。${d.can_assign ? '“按份数分配”把这道题的答卷平均分给几位老师，每份固定给一位老师；已打分的保持原归属。' : ''}</div>
      <div class="tbl-wrap"><table><tr><th>题号</th><th style="width:34%">进度</th><th class="n">待打分</th><th class="n">问题卷</th><th>阅卷老师</th>${d.can_assign ? '<th></th>' : ''}</tr>
      ${d.questions.map(q => `<tr><td><b>第 ${esc(q.qno)} 题</b> <span class="small muted">${QTYPE[q.qtype] || ''}</span></td><td>${bar(q.done, q.total)}</td>
        <td class="n">${q.ungraded || ''}</td><td class="n">${q.problems ? `<span class="pill red">${q.problems}</span>` : ''}</td>
        <td class="small">${(byQ[q.qno] || []).map(g => `<div class="row" style="gap:6px;flex-wrap:nowrap"><span style="min-width:64px">${esc(g.name)}</span>${bar(g.done, g.total)}${d.can_reassign && g.done < g.total ? `<button class="btn ghost sm" data-reclaim=""${g.grader_id}" data-q="${esc(q.qno)}">收回未完成</button>` : ''}</div>`).join('') || '<span class="muted">未按份数分配</span>'}</td>
        ${d.can_assign ? `<td class="n" style="white-space:nowrap">${!q.split ? `<button class="btn ghost sm" data-assign="${esc(q.qno)}">按份数分配</button>`
          : q.unassigned ? `<button class="btn ghost sm" data-assign="${esc(q.qno)}" title="只分配还没分配过的答卷（例如补传的）">分配新增答卷（${q.unassigned} 份）</button>` : `<span class="pill" title="每份试卷只能分配一次；需要调整时请学科组长重新分配">已分配 · 锁定</span>`}
          ${q.split && d.can_reassign ? `<button class="btn ghost sm" data-assign="${esc(q.qno)}" data-re="1">重新分配</button><button class="btn ghost sm" data-unassign="${esc(q.qno)}">取消分配</button>` : ''}</td>` : ''}</tr>`).join('') || `<tr><td colspan="6" class="muted">还没有批改完成的答卷</td></tr>`}</table></div></div>
    <div class="card"><h3 style="font-size:16px;margin-bottom:8px">问题卷 <span class="small muted" style="font-weight:400">${pr.can_handle ? '有未处理的问题卷时，这份答卷不能发布' : '你标记的问题卷'}</span></h3>
      ${pr.problems.length ? `<div class="tbl-wrap"><table class="small"><tr><th>学生</th><th>题号</th><th>原因</th><th>标记人</th><th>状态</th><th></th></tr>
      ${pr.problems.map(x => `<tr><td>${esc(x.student_name || '未识别')}</td><td>第 ${esc(x.qno)} 题</td><td>${esc(x.reason_label)}${x.note ? `<div class="muted">${esc(x.note)}</div>` : ''}</td><td>${esc(x.marked_name || '')}<div class="muted">${fmtDate(x.marked_at)}</div></td>
        <td>${x.status === 'open' ? '<span class="pill red">待处理</span>' : `<span class="pill ok">${esc(x.action_label)}</span>${x.handle_note ? `<div class="muted">${esc(x.handle_note)}</div>` : ''}`}</td>
        <td class="n" style="white-space:nowrap">${x.status === 'open' && pr.can_handle ? `<a class="btn ghost sm" href="#/sub/${x.submission_id}">打开答卷</a> <button class="btn sm" data-resolve="${x.id}">处理</button>` : ''}</td></tr>`).join('')}</table></div>` : '<div class="muted small">没有问题卷</div>'}
      ${open.length && !pr.can_handle ? '' : ''}</div>`;
  const pgb = $('#pg_graders'); if (pgb) pgb.onclick = guard(() => openGradersModal(e, (typeof QS !== 'undefined' && QS.length ? QS : d.questions).map(q => ({ qno: String(q.qno) }))));
  T.onclick = guard(async ev => {
    const t = ev.target;
    if (t.dataset.resolve) return resolveProblemModal(pr.problems.find(x => x.id === +t.dataset.resolve), () => tabProgress(e));
    if (t.dataset.unassign) { if (!confirm(`取消第 ${t.dataset.unassign} 题的按份数分配？已打的分数不受影响。`)) return; await api(`/api/exams/${e.id}/assignments?qno=${encodeURIComponent(t.dataset.unassign)}`, { method: 'DELETE' }); toast('已取消'); return tabProgress(e); }
    const opts = sel => d.teachers.map(x => `<label class="pill" style="padding:6px 12px;cursor:pointer"><input type="checkbox" name="t${x.id}" ${sel(x.id) ? 'checked' : ''}> ${esc(x.name)}${x.id === EXAM.owner_id ? '（我）' : ''}</label>`).join(' ');
    if (t.dataset.assign) {
      const q = t.dataset.assign, re = !!t.dataset.re, cur = new Set((byQ[q] || []).map(g => g.grader_id));
      return modal(`<h2>第 ${esc(q)} 题：${re ? '学科组长重新分配' : '按份数平均分配'}</h2><div class="small muted">${re
          ? '重新把这道题的答卷平均分给选中的老师；已打分的答卷保持原归属。操作会记入日志并通知老师。'
          : '选几位老师，把还没分配过的答卷平均分给他们，每份固定给一位老师，并通知他们。<b>每份试卷只能分配一次</b>，分配后只有学科组长可以调整。'}</div><div class="row" style="gap:6px">${opts(id => re && cur.has(id))}</div>`,
        async v => { const ids = d.teachers.filter(x => v['t' + x.id]).map(x => x.id); const r = await api(`/api/exams/${e.id}/assignments`, { method: 'POST', json: { qno: q, grader_ids: ids, reassign: re } });
          toast('已分配：' + Object.entries(r.assigned).map(([g, n]) => `${d.teachers.find(x => x.id === +g)?.name || g} ${n} 份`).join('，')); tabProgress(e); });
    }
    if (t.dataset.reclaim) {
      const q = t.dataset.q, from = +t.dataset.reclaim, name = d.teachers.find(x => x.id === from)?.name || '';
      return modal(`<h2>收回 ${esc(name)} 第 ${esc(q)} 题未完成的答卷</h2><div class="small muted">没完成的部分平均分给下面选中的老师；${esc(name)} 已打的分数保留。</div><div class="row" style="gap:6px">${d.teachers.filter(x => x.id !== from).map(x => `<label class="pill" style="padding:6px 12px;cursor:pointer"><input type="checkbox" name="t${x.id}"> ${esc(x.name)}</label>`).join(' ')}</div>`,
        async v => { const ids = d.teachers.filter(x => v['t' + x.id]).map(x => x.id); const r = await api(`/api/exams/${e.id}/assignments/reclaim`, { method: 'POST', json: { qno: q, from_id: from, to_ids: ids } });
          toast(`已收回 ${r.moved} 份，已打分的 ${r.kept} 份保留`); tabProgress(e); });
    }
  });
};

async function openGradersModal(e, qs) {
  const g = await api(`/api/exams/${e.id}/graders`);
  const list = (g.graders || []).map(x => ({ user_id: x.user_id, scope_type: x.scope_type, scope_values: (x.scope_values || []).join(',') }));
  const m = modal(`<h2>协同阅卷与匿名盲评设置</h2>${g.can_reassign ? '' : '<p class="small" style="margin:0;color:var(--warn)">每份试卷只能分配一次：已保存的分配不能修改或删除，只能为还没分配的题目、班级追加老师；需要调整时请学科组长操作。</p>'}
    <label class="small"><input type="checkbox" name="blind_review" ${g.blind_review ? 'checked' : ''}> 开启匿名盲评（按题复核时隐藏学生姓名与学号，减少打分时受学生身份影响；不是保密措施，同年级老师在其他页面仍能看到学生）</label>
    <p class="small muted" style="margin:0">可分配本校同科教师按题号或全卷协助复核；题号用英文逗号分隔（如 <code>8,9</code>）。</p>
    <div id="grows" style="display:flex;flex-direction:column;gap:8px"></div>
    <div><button type="button" class="btn ghost sm" id="addg">＋ 添加协批教师</button></div>`,
    async (d, form) => {
      const graders = list.filter(x => x.user_id).map(x => ({
        user_id: +x.user_id, scope_type: x.scope_type,
        scope_values: x.scope_type === 'questions' ? x.scope_values.split(/[,，\s]+/).filter(Boolean) : [],
      }));
      await api(`/api/exams/${e.id}/graders`, { method: 'PUT', json: { graders, blind_review: !!form.elements.blind_review?.checked } });
      toast('协同阅卷配置已保存');
      tabByQuestion(e);
    }, { wide: true });
  const draw = () => {
    $('#grows', m).innerHTML = list.length ? list.map((x, i) => `<div class="row" data-gi="${i}" style="gap:6px;flex-wrap:nowrap">
      <select data-gk="user_id" style="width:170px">${g.candidates.map(c => `<option value="${c.id}" ${+x.user_id === c.id ? 'selected' : ''}>${esc(c.name)}（${esc(c.login)}）</option>`).join('')}</select>
      <select data-gk="scope_type" style="width:120px"><option value="questions" ${x.scope_type === 'questions' ? 'selected' : ''}>按题号分工</option><option value="all" ${x.scope_type === 'all' ? 'selected' : ''}>全卷协批</option></select>
      ${x.scope_type === 'questions' ? `<input type="text" data-gk="scope_values" value="${esc(x.scope_values)}" placeholder="题号如 ${esc(qs.slice(-2).map(q => q.qno).join(','))}" style="flex:1">` : '<span class="small muted" style="flex:1">全部题目</span>'}
      <button type="button" class="btn ghost sm" data-grm="${i}">删除</button></div>`).join('') : '<div class="small muted">尚未分配协批教师</div>';
  };
  draw();
  $('#addg', m).onclick = () => {
    if (!g.candidates.length) return toast('本校暂无其他在职教师可分配', true);
    list.push({ user_id: g.candidates[0].id, scope_type: 'questions', scope_values: '' }); draw();
  };
  $('#grows', m).onchange = ev => { const r = ev.target.closest('[data-gi]'); if (!r) return; list[+r.dataset.gi][ev.target.dataset.gk] = ev.target.value; if (ev.target.dataset.gk === 'scope_type') draw(); };
  $('#grows', m).oninput = ev => { const r = ev.target.closest('[data-gi]'); if (!r || ev.target.tagName !== 'INPUT') return; list[+r.dataset.gi][ev.target.dataset.gk] = ev.target.value; };
  $('#grows', m).onclick = ev => { if (ev.target.dataset.grm != null) { list.splice(+ev.target.dataset.grm, 1); draw(); } };
}

/* ---------------------------------------------------------------- 4. 判分复核申诉中心 */
let AP_FILTER = '';
async function renderAppeals() {
  const rows = await api('/api/appeals' + (AP_FILTER ? '?status=' + AP_FILTER : ''));
  const isFamily = ME.role === 'student' || ME.role === 'parent';
  main.innerHTML = `<div class="head"><h1>判分复核申诉</h1>
    <div class="row" id="apf" style="gap:4px">
      ${[['', '全部'], ['pending', '待处理'], ['approved', '已采纳'], ['rejected', '已驳回']].map(([k, l]) => `<button type="button" class="btn ${AP_FILTER === k ? '' : 'ghost'} sm" data-st="${k}">${l}</button>`).join('')}
    </div></div>
    <div class="card" style="padding:6px 12px">${rows.length ? `<div class="tbl-wrap"><table>
      <tr><th>考试 / 题号</th>${isFamily ? '' : '<th>学生 / 申请人</th>'}<th>当前得分</th><th>申诉理由</th><th>状态与回复</th><th></th></tr>
      ${rows.map(r => {
        const [stLabel, stCls] = APPEAL_STATUS[r.status] || [r.status, ''];
        return `<tr>
          <td><b>${esc(r.exam_title)}</b><div class="small muted">第 ${esc(r.qno)} 题 · ${fmtDate(r.created_at)}</div></td>
          ${isFamily ? '' : `<td class="small"><b>${esc(r.student_name || '—')}</b>${r.class_name ? ' · ' + esc(r.class_name) : ''}<div class="muted">申请人：${esc(r.requester_name || '')}</div></td>`}
          <td class="n"><b>${fmt(r.score)}</b> / ${fmt(r.max_score)}</td>
          <td class="small">${esc(r.reason)}</td>
          <td class="small"><span class="pill ${stCls}">${esc(stLabel)}</span>${r.reply ? `<div class="muted" style="margin-top:4px">${esc(r.reply)}</div>` : ''}</td>
          <td class="n" style="white-space:nowrap">${!isFamily && r.status === 'pending' && r.can_handle ? `<button class="btn sm" data-handle="${r.id}">处理</button> ` : ''}${isFamily ? '' : `<a class="btn ghost sm" href="#/sub/${r.submission_id}">看答卷</a>`}</td>
        </tr>`;
      }).join('')}</table></div>` : '<div class="empty">暂无判分复核申诉记录</div>'}</div>`;
  $('#apf').onclick = ev => { const s = ev.target.dataset.st; if (s == null) return; AP_FILTER = s; renderAppeals(); };
  main.onclick = guard(async ev => {
    const id = +ev.target.dataset.handle; if (!id) return;
    const r = rows.find(x => x.id === id); if (!r) return;
    modal(`<h2>处理复核申诉 · ${esc(r.exam_title)} 第 ${esc(r.qno)} 题</h2>
      <div class="paper small" style="padding:10px"><b>申诉理由：</b>${esc(r.reason)}</div>
      <div class="grid2">
        <div><label class="f">处理决定</label><select name="status"><option value="approved">采纳并修改分数</option><option value="rejected">维持原判</option></select></div>
        <div><label class="f">修改后得分（满分 ${fmt(r.max_score)}，仅采纳时生效）</label><input type="number" name="score" step="0.5" min="0" max="${r.max_score}" value="${r.score}"></div>
      </div>
      <div><label class="f">给学生/家长的回复说明</label><textarea name="reply" rows="3" placeholder="说明改分依据或维持原判原因"></textarea></div>`,
      async d => {
        const payload = { status: d.status, reply: d.reply };
        if (d.status === 'approved' && d.score !== '') payload.score = +d.score;
        await api(`/api/appeals/${id}/handle`, { method: 'POST', json: payload });
        toast('复核申诉已处理并通知申请人'); renderAppeals();
      });
  });
}

/* ---------------------------------------------------------------- 5. 站内通知中心 */
async function renderNotifications() {
  const d = await api('/api/notifications');
  window.UNREAD_NOTIFS = d.unread || 0;
  main.innerHTML = `<div class="head"><h1>消息通知</h1><span class="small muted">未读 ${d.unread} 条</span>
    ${d.unread ? '<button class="btn alt sm" id="readall">全部标为已读</button>' : ''}</div>
    <div class="card" style="padding:6px 12px">${d.rows.length ? `<table>
      ${d.rows.map(n => `<tr style="${n.read_at ? 'opacity:.7' : 'background:#fffaf0'}">
        <td>${n.read_at ? '' : '<span class="pill red">未读</span> '}<b>${esc(n.title)}</b>${n.body ? `<div class="small muted" style="margin-top:2px">${esc(n.body)}</div>` : ''}</td>
        <td class="small muted" style="white-space:nowrap">${fmtDate(n.created_at)}</td>
        <td class="n" style="white-space:nowrap">${n.link ? `<button class="btn ghost sm" data-nopen="${n.id}" data-link="${esc(n.link)}">查看</button>` : (!n.read_at ? `<button class="btn ghost sm" data-nread="${n.id}">已读</button>` : '')}</td>
      </tr>`).join('')}</table>` : '<div class="empty">还没有收到任何消息通知</div>'}</div>`;
  const ra = $('#readall');
  if (ra) ra.onclick = guard(async () => { await api('/api/notifications/read', { method: 'POST', json: { all: true } }); window.UNREAD_NOTIFS = 0; toast('已全部标为已读'); drawNav('notices'); renderNotifications(); });
  main.onclick = guard(async ev => {
    const t = ev.target;
    if (t.dataset.nopen) {
      await api('/api/notifications/read', { method: 'POST', json: { id: +t.dataset.nopen } });
      window.UNREAD_NOTIFS = Math.max(0, (window.UNREAD_NOTIFS || 1) - 1);
      location.hash = t.dataset.link;
    } else if (t.dataset.nread) {
      await api('/api/notifications/read', { method: 'POST', json: { id: +t.dataset.nread } });
      renderNotifications();
    }
  });
}

register('terms', ['admin'], () => renderTermsAndPolicy());
register('groups', ['admin', 'teacher'], () => renderExamGroups());
register('group', ['admin', 'teacher', 'student', 'parent'], p => renderExamGroupDetail(+p[0]), 'groups');
register('appeals', ['admin', 'teacher', 'student', 'parent'], () => renderAppeals());
register('notices', ['super', 'admin', 'teacher', 'student', 'parent'], () => renderNotifications());

/* ---------------------------------------------------------------- 阅卷任务 / 阅卷安排（入口页） */
async function renderGrading() {
  const d = await api('/api/grading/tasks');
  const todo = d.mine.filter(x => x.ungraded || x.review), done = d.mine.filter(x => !x.ungraded && !x.review);
  const pct = (a, b) => b ? Math.round(a / b * 100) : 0;
  const card = x => `<div class="card" style="margin-bottom:10px"><div class="row" style="gap:8px">
      <b style="font-size:16px">${esc(x.title)}</b>${x.subject ? `<span class="pill">${esc(x.subject)}</span>` : ''}<span class="pill ${x.role === '出卷人' ? 'ink' : ''}">${x.role}</span>
      <span class="small muted">${x.submissions} 份答卷</span>
      <span style="margin-left:auto" class="row" style="gap:6px">${x.can_assign ? `<a class="btn ghost sm" href="#/exam/${x.id}/progress">阅卷分配与进度</a>` : ''}
        ${x.ungraded || x.review ? `<a class="btn red sm" href="#/exam/${x.id}/qgrade" data-fast="${x.id}" data-q="${esc(x.questions[0]?.qno || '')}">开始阅卷</a>` : `<a class="btn ghost sm" href="#/exam/${x.id}/qgrade">查看</a>`}</span></div>
    ${x.questions.length ? `<div class="row small" style="gap:6px;margin-top:8px">${x.questions.map(q => `<a class="pill ${q.ungraded ? 'red' : 'warn'}" href="#/exam/${x.id}/qgrade" data-fast="${x.id}" data-q="${esc(q.qno)}" title="点击进入快速打分">第 ${esc(q.qno)} 题：${q.ungraded ? `待打分 ${q.ungraded}` : ''}${q.ungraded && q.review ? '，' : ''}${q.review ? `待复核 ${q.review}` : ''}</a>`).join('')}</div>` : '<div class="small muted" style="margin-top:6px">你负责的部分已经全部完成</div>'}</div>`;
  main.innerHTML = `<div class="head"><h1>${ME.role === 'teacher' && !d.manage.length ? '阅卷任务' : '阅卷任务与安排'}</h1>
      <span class="small muted">主观题的正式分数由老师打。点题号直接进入快速打分；出卷人和校长、学部负责人、年级主任可以分配阅卷任务。</span></div>
    ${d.mine.length ? `<h3 style="font-size:16px;margin:4px 0 10px">我的阅卷任务 ${todo.length ? `<span class="pill red">${todo.length} 场待完成</span>` : ''}</h3>${todo.map(card).join('') || '<div class="card small muted" style="margin-bottom:10px">没有待完成的阅卷任务</div>'}
      ${done.length ? `<details style="margin-bottom:14px"><summary class="small muted">已完成（${done.length}）</summary>${done.map(card).join('')}</details>` : ''}` : (d.manage.length ? '' : '<div class="card empty"><b>还没有阅卷任务</b><div class="small muted">出卷老师或学校安排你参与阅卷后，任务会出现在这里，并有消息通知。</div></div>')}
    ${d.manage.length ? `<h3 style="font-size:16px;margin:14px 0 10px">可以安排阅卷的考试</h3><div class="card"><table><tr><th>考试</th><th>出卷人</th><th style="width:30%">进度</th><th class="n">待打分</th><th class="n">问题卷</th><th></th></tr>
      ${d.manage.map(x => `<tr><td><b>${esc(x.title)}</b>${x.subject ? ` <span class="small muted">${esc(x.subject)}</span>` : ''}</td><td>${esc(x.owner)}</td>
        <td><div class="row" style="flex-wrap:nowrap;gap:6px"><div class="bar ${x.done >= x.total ? 'ok' : ''}" style="flex:1"><i style="width:${pct(x.done, x.total)}%"></i></div><span class="small">${x.done} / ${x.total}</span></div></td>
        <td class="n">${x.ungraded || ''}</td><td class="n">${x.problems ? `<span class="pill red">${x.problems}</span>` : ''}</td>
        <td class="n"><a class="btn ghost sm" href="#/exam/${x.id}/progress">分配阅卷</a></td></tr>`).join('')}</table></div>` : ''}`;
  $$('[data-fast]').forEach(a => a.onclick = ev => {
    ev.preventDefault();
    if (a.dataset.q) { QG_STATE.qno = a.dataset.q; PENDING_FAST = { eid: +a.dataset.fast, qno: a.dataset.q }; }
    location.hash = `#/exam/${a.dataset.fast}/qgrade`;
  });
}
register('grading', ['teacher', 'admin'], () => renderGrading());
