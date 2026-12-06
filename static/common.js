/* 共用工具：接口调用、转义、批红 SVG、手写体解答 */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = v => v == null || v === '' ? '—' : (Math.round(+v * 10) / 10).toString();
const pct = v => v == null ? '—' : Math.round(v * 100) + '%';
const QTYPE = { choice: '单选', multi: '多选', fill: '填空', solve: '解答' };
const KIND = { A: '标准答题卡', B: '试卷上作答' };

function toast(msg, err) {
  const t = document.createElement('div'); t.className = 'toast' + (err ? ' err' : ''); t.textContent = msg;
  document.body.appendChild(t); setTimeout(() => t.remove(), err ? 4200 : 2400);
}

/* 批红层：marks 的坐标是页面比例坐标；SVG 用 1000 宽的坐标系 */
function marksSVG(marks, ar) {
  const H = 1000 * ar, u = 1000 / 210, s = 3.2 * u, red = '#d6281e', lw = 0.7 * u;
  const out = [];
  for (const m of marks) {
    const x = m.x * 1000, y = m.y * H;
    if (m.type === 'check') out.push(`<path d="M${x - s} ${y} L${x - s * .3} ${y + s * .8} L${x + s * 1.2} ${y - s}" fill="none" stroke="${red}" stroke-width="${lw}" stroke-linecap="round" stroke-linejoin="round"/>`);
    else if (m.type === 'half') out.push(`<path d="M${x - s} ${y} L${x - s * .3} ${y + s * .8} L${x + s * 1.2} ${y - s} M${x + s * .1} ${y - s * .6} L${x + s * .9} ${y + s * .4}" fill="none" stroke="${red}" stroke-width="${lw}" stroke-linecap="round"/>`);
    else if (m.type === 'cross') out.push(`<path d="M${x - s} ${y - s} L${x + s} ${y + s} M${x - s} ${y + s} L${x + s} ${y - s}" stroke="${red}" stroke-width="${lw}" stroke-linecap="round"/>`);
    else if (m.type === 'score') out.push(`<text x="${x}" y="${y + 6 * u}" text-anchor="end" font-size="${7 * u}" fill="${red}" font-family="Caveat,KaiTi,serif">${esc(m.text)}</text>`);
    else if (m.type === 'text') out.push(`<text x="${x}" y="${y + 1.2 * u}" font-size="${3.4 * u}" fill="${red}">${esc(m.text)}</text>`);
    else if (m.type === 'wave') {
      const w = m.w * 1000, st = 1.6 * u; let d = `M${x} ${y}`;
      for (let k = 1; k * st <= w; k++) d += ` L${x + k * st} ${y + (k % 2 ? 0.8 * u : 0)}`;
      out.push(`<path d="${d}" fill="none" stroke="${red}" stroke-width="${lw * .7}"/>`);
    }
  }
  return `<svg viewBox="0 0 1000 ${H}" preserveAspectRatio="none" aria-hidden="true">${out.join('')}</svg>`;
}

/* 渲染答卷页：pages [{page_no,image}]；marks 全部标注；header 卷首总分（带缩放与全屏灯箱，C-4） */
function sheetsHTML(pages, marks, header) {
  const list = pages.map((p, i) => `<div class="sheet" data-page="${esc(p.page_no)}" style="margin-bottom:18px">
    <img src="/${esc(p.image)}" alt="第 ${esc(p.page_no)} 页" data-ar="1">${i === 0 && header ? `<div style="position:absolute;left:9.5%;top:2.2%;color:#d6281e;font:700 clamp(18px,3.4vw,40px)/1 Caveat,KaiTi,serif">${esc(header)}</div>` : ''}
    <div class="ov"></div></div>`).join('');
  return `<div class="sheet-tools" data-ztools>
    <span class="small muted">卷面缩放</span>
    <button type="button" class="btn ghost sm" data-z="out" title="缩小">−</button>
    <span class="zval" data-zval>100%</span>
    <button type="button" class="btn ghost sm" data-z="in" title="放大">＋</button>
    <button type="button" class="btn ghost sm" data-z="reset">适应宽度</button>
    <button type="button" class="btn alt sm" data-z="full" style="margin-left:auto">全屏查看</button>
  </div><div class="sheet-viewport"><div class="sheet-stage">${list}</div></div>`;
}
function _drawSheetMarks(root, marks) {
  $$('.sheet', root).forEach(sh => {
    const img = $('img', sh), pno = +sh.dataset.page;
    const draw = () => { const ar = img.naturalHeight / img.naturalWidth || 1.414; $('.ov', sh).innerHTML = marksSVG(marks.filter(m => m.page_no === pno), ar); };
    img.complete && img.naturalWidth ? draw() : img.addEventListener('load', draw, { once: true });
  });
}
function openSheetsLightbox(root, marks) {
  const stage = $('.sheet-stage', root);
  if (!stage) return;
  const lb = document.createElement('div');
  lb.className = 'lightbox';
  lb.innerHTML = `<div class="lb-bar">
    <b>全屏查看卷面</b>
    <button type="button" class="btn ghost sm" data-z="out">−</button>
    <span class="zval" data-zval>100%</span>
    <button type="button" class="btn ghost sm" data-z="in">＋</button>
    <button type="button" class="btn ghost sm" data-z="reset">100%</button>
    <button type="button" class="btn red sm" data-close style="margin-left:auto">关闭 (Esc)</button>
  </div><div class="lb-body"><div class="sheet-stage" style="max-width:1100px">${stage.innerHTML}</div></div>`;
  document.body.appendChild(lb);
  _drawSheetMarks(lb, marks);
  let zoom = 100;
  const apply = () => {
    const st = $('.sheet-stage', lb);
    st.style.width = zoom + '%';
    st.style.maxWidth = zoom > 100 ? 'none' : '1100px';
    $('[data-zval]', lb).textContent = zoom + '%';
  };
  const close = () => { removeEventListener('keydown', onKey); lb.remove(); };
  const onKey = ev => { if (ev.key === 'Escape') close(); };
  addEventListener('keydown', onKey);
  lb.onclick = ev => {
    if (ev.target === lb || ev.target.closest('[data-close]')) return close();
    const act = ev.target.dataset.z;
    if (act === 'in') { zoom = Math.min(250, zoom + 25); apply(); }
    else if (act === 'out') { zoom = Math.max(60, zoom - 25); apply(); }
    else if (act === 'reset') { zoom = 100; apply(); }
  };
}
function attachMarks(root, marks) {
  _drawSheetMarks(root, marks);
  const tools = $('[data-ztools]', root), stage = $('.sheet-stage', root);
  if (!tools || !stage || tools._bound) return;
  tools._bound = true;
  let zoom = 100;
  const apply = () => { stage.style.width = zoom + '%'; const zv = $('[data-zval]', tools); if (zv) zv.textContent = zoom + '%'; };
  tools.onclick = ev => {
    const act = ev.target.dataset.z;
    if (act === 'in') { zoom = Math.min(250, zoom + 25); apply(); }
    else if (act === 'out') { zoom = Math.max(60, zoom - 25); apply(); }
    else if (act === 'reset') { zoom = 100; apply(); }
    else if (act === 'full') { openSheetsLightbox(root, marks); }
  };
}
function highlight(root, pageNo, bbox) {
  $$('.hl', root).forEach(e => e.remove());
  if (!bbox) return;
  const sh = $(`.sheet[data-page="${pageNo}"]`, root); if (!sh) return;
  const d = document.createElement('div'); d.className = 'hl';
  Object.assign(d.style, { left: bbox[0] * 100 + '%', top: bbox[1] * 100 + '%', width: bbox[2] * 100 + '%', height: bbox[3] * 100 + '%' });
  sh.appendChild(d); d.scrollIntoView({ block: 'center', behavior: 'smooth' });
}

function hwCard(lines) {
  const ls = (lines || []).map(String).filter(x => x.trim());
  if (!ls.length) return '';
  return `<div class="hw">${ls.map(l => `<p class="${/^答[:：]/.test(l) ? 'ans' : ''}">${esc(l)}</p>`).join('')}</div>`;
}
