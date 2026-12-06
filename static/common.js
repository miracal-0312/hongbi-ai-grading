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

/* 渲染答卷页：pages [{page_no,image}]；marks 全部标注；header 卷首总分 */
function sheetsHTML(pages, marks, header) {
  return pages.map((p, i) => `<div class="sheet" data-page="${p.page_no}" style="margin-bottom:18px">
    <img src="/${esc(p.image)}" alt="第 ${p.page_no} 页" data-ar="1">${i === 0 && header ? `<div style="position:absolute;left:9.5%;top:2.2%;color:#d6281e;font:700 clamp(18px,3.4vw,40px)/1 Caveat,KaiTi,serif">${esc(header)}</div>` : ''}
    <div class="ov"></div></div>`).join('');
}
function attachMarks(root, marks) {
  $$('.sheet', root).forEach(sh => {
    const img = $('img', sh), pno = +sh.dataset.page;
    const draw = () => { const ar = img.naturalHeight / img.naturalWidth || 1.414; $('.ov', sh).innerHTML = marksSVG(marks.filter(m => m.page_no === pno), ar); };
    img.complete && img.naturalWidth ? draw() : img.addEventListener('load', draw, { once: true });
  });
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
