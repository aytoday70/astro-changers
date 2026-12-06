(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const snd = (k) => { try { window.AstroSound?.play(k); } catch (_) {} };
  const toast = (m, kind = '') => { const h = $('toastStack'); if (!h) return; const e = document.createElement('div'); e.className = `toast ${kind}`; e.textContent = m; h.appendChild(e); setTimeout(() => e.remove(), 4200); };
  const S = { frames: [], rows: [], target: null, timer: null, running: false, showA: true, urls: null, aligned: false, marks: [] };

  // ---------- UI sound on buttons ----------
  document.addEventListener('click', (e) => { if (e.target.closest('button,.ghost-btn,.band-legend button')) snd('click'); }, true);

  // ---------- Subtle twinkling stars over the backdrop ----------
  (function twinkle() {
    const cv = $('twinkleCanvas'); if (!cv || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const ctx = cv.getContext('2d'); let stars = [], W = 0, H = 0;
    const resize = () => { W = cv.width = innerWidth; H = cv.height = innerHeight; stars = Array.from({length: Math.min(90, Math.floor(W * H / 16000))}, () => ({x: Math.random() * W, y: Math.random() * H, r: Math.random() * 1.3 + .3, p: Math.random() * 6.28, s: .4 + Math.random() * 1.2})); };
    resize(); addEventListener('resize', resize);
    (function draw(t) { ctx.clearRect(0, 0, W, H); for (const s of stars) { ctx.globalAlpha = .25 + .6 * Math.abs(Math.sin(t / 1000 * s.s + s.p)); ctx.fillStyle = '#dff3ff'; ctx.beginPath(); ctx.arc(s.x, s.y, s.r, 0, 6.28); ctx.fill(); } requestAnimationFrame(draw); })(0);
  })();

  // ---------- Data ----------
  async function loadFrames() {
    try {
      const d = await (await fetch('/api/demo')).json();
      S.demoRows = d.astrometry?.rows || []; S.demoTarget = d.target || null;
      if (!S.framesSynced) S.frames = d.frames || [];
      // The WISE 0855 astrometry only belongs to the test target; keep it out of other targets.
      if (!S.nonDemo) { S.rows = S.demoRows; S.target = S.demoTarget; }
      fillSelects(); drawOrbit();
    } catch (e) { toast('تعذر تحميل المشاهدات: ' + e.message, 'error'); }
  }
  window.addEventListener('astro-frames-updated', (ev) => { if (Array.isArray(ev.detail?.frames)) { S.framesSynced = true; S.frames = ev.detail.frames; fillSelects(); } });
  window.addEventListener('astro-target-resolved', (ev) => {
    const t = ev.detail || {};
    if (!Number.isFinite(Number(t.ra)) || !Number.isFinite(Number(t.dec))) return;
    S.nonDemo = t.isDemo === false;
    S.target = S.nonDemo ? {name: t.name, ra_deg: t.ra, dec_deg: t.dec} : (S.demoTarget || S.target);
    S.rows = S.nonDemo ? [] : (S.demoRows || S.rows);
    S.marks = []; renderMarks(); drawOrbit(); computeScore();
  });
  function fillSelects() {
    const fr = [...S.frames].sort((a, b) => String(a.date).localeCompare(String(b.date)));
    const opts = fr.map(f => `<option value="${esc(f.id)}">${esc(String(f.date).slice(0, 10))} · ${esc(f.id)}</option>`).join('');
    const a = $('blinkA'), b = $('blinkB'), oa = a.value, ob = b.value;
    a.innerHTML = opts; b.innerHTML = opts;
    a.value = fr.some(f => f.id === oa) ? oa : (fr[0]?.id || ''); b.value = fr.some(f => f.id === ob) ? ob : (fr[fr.length - 1]?.id || '');
    S.urls = null;
  }
  const frameById = (id) => S.frames.find(f => f.id === id);

  // ---------- Cosmic Blink ----------
  async function prepareBlink() {
    const a = frameById($('blinkA').value), b = frameById($('blinkB').value);
    if (!a || !b) throw new Error('لا توجد مشاهدات كافية.');
    if (a.id === b.id) throw new Error('اختر مشاهدتين مختلفتين.');
    const key = a.id + '|' + b.id; if (S.urls?.key === key) return;
    let ua = a.preview_url, ub = b.preview_url, aligned = false;
    try {
      const r = await fetch('/api/align', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({image_a: a.id, image_b: b.id, subtract_zodi: false})});
      const j = await r.json(); if (r.ok && j.aligned_a_url) { ua = j.aligned_a_url; ub = j.aligned_b_url; aligned = true; }
    } catch (_) {}
    S.urls = {key, ua, ub, a, b}; S.aligned = aligned; S.marks = []; renderMarks();
    $('blinkImgA').src = ua; $('blinkImgB').src = ub;
    $('blinkStatus').innerHTML = aligned ? `تم تثبيت النجوم عبر محاذاة WCS (B على شبكة A). <b>${esc(String(a.date).slice(0, 10))}</b> ⇄ <b>${esc(String(b.date).slice(0, 10))}</b>` : 'تعذرت محاذاة WCS؛ الصور المعروضة غير مثبتة ولا تصلح للحكم على الحركة.';
    if (!aligned) toast('تعذرت المحاذاة؛ الوميض بصري فقط.', 'warn');
  }
  function tick() { S.showA = !S.showA; $('blinkImgA').classList.toggle('on', S.showA); $('blinkImgB').classList.toggle('on', !S.showA); $('blinkTag').textContent = S.showA ? 'A' : 'B'; }
  function setTimer() { clearInterval(S.timer); S.timer = setInterval(tick, 1000 / Number($('blinkRate').value)); }
  async function toggleBlink() {
    const btn = $('blinkToggle');
    if (S.running) { clearInterval(S.timer); S.running = false; btn.innerHTML = '<i class="fa-solid fa-play"></i> ابدأ الوميض'; return; }
    try { btn.disabled = true; await prepareBlink(); } catch (e) { toast(e.message, 'error'); btn.disabled = false; return; }
    btn.disabled = false; $('blinkEmpty').hidden = true; S.running = true; setTimer(); tick(); snd('scan');
    btn.innerHTML = '<i class="fa-solid fa-pause"></i> إيقاف / تجميد';
  }
  function renderMarks() {
    $('blinkStage').querySelectorAll('.blink-dot').forEach(n => n.remove());
    S.marks.forEach((m, i) => { const d = document.createElement('div'); d.className = 'blink-dot'; d.style.left = m.x + '%'; d.style.top = m.y + '%'; d.innerHTML = `<i>${i + 1}</i>`; $('blinkStage').appendChild(d); });
    $('blinkMarks').innerHTML = S.marks.map((m, i) => `<span class="blink-mark">#${i + 1} · x ${m.px} · y ${m.py}</span>`).join('');
  }
  function markCandidate(ev) {
    if (!S.urls) return;
    const r = $('blinkStage').getBoundingClientRect(), img = $('blinkImgA');
    const nw = img.naturalWidth || 1, nh = img.naturalHeight || 1, sc = Math.min(r.width / nw, r.height / nh);
    const ox = (r.width - nw * sc) / 2, oy = (r.height - nh * sc) / 2;
    const px = (ev.clientX - r.left - ox) / sc, py = (ev.clientY - r.top - oy) / sc;
    if (px < 0 || py < 0 || px > nw || py > nh) return;
    S.marks.push({x: +((ev.clientX - r.left) / r.width * 100).toFixed(2), y: +((ev.clientY - r.top) / r.height * 100).toFixed(2), px: Math.round(px), py: Math.round(py), pair: S.urls.key, aligned: S.aligned});
    renderMarks(); snd('blip'); computeScore();
  }

  // ---------- Orbit Trace ----------
  function drawOrbit() {
    const cv = $('orbitCanvas'); if (!cv) return; const rows = S.rows;
    const dpr = devicePixelRatio || 1, w = cv.clientWidth || 300, h = cv.clientHeight || 240; cv.width = w * dpr; cv.height = h * dpr;
    const c = cv.getContext('2d'); c.scale(dpr, dpr); c.clearRect(0, 0, w, h);
    if (!rows.length) { c.fillStyle = '#8fa5bd'; c.font = '11px Cairo'; c.fillText('لا توجد بيانات مسار', 12, 24); return; }
    const pts = rows.map(r => ({d: String(r.date).slice(0, 10), ox: r.observed_registered_E_arcsec, oy: r.observed_registered_N_arcsec, px: r.predicted_E_arcsec, py: r.predicted_N_arcsec})).filter(p => [p.ox, p.oy, p.px, p.py].every(Number.isFinite));
    const xs = pts.flatMap(p => [p.ox, p.px]), ys = pts.flatMap(p => [p.oy, p.py]);
    const pad = 30, x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
    const sc = Math.min((w - 2 * pad) / ((x1 - x0) || 1), (h - 2 * pad) / ((y1 - y0) || 1));
    const X = v => w - pad - (v - x0) * sc - ((w - 2 * pad) - (x1 - x0) * sc) / 2, Y = v => h - pad - (v - y0) * sc - ((h - 2 * pad) - (y1 - y0) * sc) / 2; // East to the left
    const line = (k1, k2, col, dash) => { c.beginPath(); c.setLineDash(dash); c.strokeStyle = col; c.lineWidth = 1.6; pts.forEach((p, i) => i ? c.lineTo(X(p[k1]), Y(p[k2])) : c.moveTo(X(p[k1]), Y(p[k2]))); c.stroke(); c.setLineDash([]); };
    line('px', 'py', '#ffc56e', [5, 4]); line('ox', 'oy', '#60d8f4', []);
    pts.forEach((p, i) => { c.fillStyle = '#ffc56e'; c.beginPath(); c.arc(X(p.px), Y(p.py), 3, 0, 6.28); c.fill(); c.fillStyle = '#60d8f4'; c.beginPath(); c.arc(X(p.ox), Y(p.oy), 4, 0, 6.28); c.fill(); c.fillStyle = '#c3d8ea'; c.font = '9px Space Grotesk'; c.fillText(p.d.slice(2), X(p.ox) + 6, Y(p.oy) - 6); });
    c.fillStyle = '#8fa5bd'; c.font = '9px Space Grotesk'; c.fillText('← E', 6, h - 8); c.fillText('N ↑', w - 30, 14);
  }
  addEventListener('resize', () => drawOrbit());

  // ---------- Discovery Score ----------
  function computeScore() {
    const ev = window.AstroEvidence || {}, rows = S.rows, comps = [];
    const snrP = ev.photometry?.snr, snrR = rows.length ? rows.reduce((s, r) => s + (r.forced_snr_nominal || 0), 0) / rows.length : null;
    const snr = Number.isFinite(snrP) ? snrP : snrR;
    comps.push({name: 'جودة الإشارة', w: 25, v: snr == null ? null : Math.min(1, snr / 5), why: snr == null ? 'لا قياس S/N بعد — شغّل Photometry.' : `S/N ≈ ${snr.toFixed(2)} (${Number.isFinite(snrP) ? 'من القياس الضوئي' : 'متوسط S/N الاسمي للحقب'}) مقابل حد 5.`});
    const n = ev.lightcurve?.count ?? S.frames.length;
    comps.push({name: 'عدد المشاهدات', w: 20, v: Math.min(1, n / 6), why: `${n} مشاهدة/قياس متاح مقابل 6 للتغطية الجيدة.`});
    let mv = null, mw = 'لا توجد مواضع متوقعة للمقارنة.';
    const ok = rows.filter(r => Number.isFinite(r.position_offset_E_arcsec) && r.formal_sigma_E_arcsec > 0 && r.formal_sigma_N_arcsec > 0);
    if (ok.length) { const good = ok.filter(r => Math.hypot(r.position_offset_E_arcsec / r.formal_sigma_E_arcsec, r.position_offset_N_arcsec / r.formal_sigma_N_arcsec) < 2).length; mv = good / ok.length; mw = `${good} من ${ok.length} حقب ضمن 2σ من الموضع المتوقع.`; }
    comps.push({name: 'اتساق الحركة', w: 25, v: mv, why: mw});
    const chis = rows.map(r => r.free_chi2red).filter(Number.isFinite);
    let qv = null, qw = 'لا توجد قيم χ² للمطابقة.';
    if (chis.length) { const avg = chis.reduce((a, b) => a + b, 0) / chis.length; qv = Math.max(0, 1 - Math.abs(avg - 1) / 1.5); qw = `متوسط χ²ᵣ = ${avg.toFixed(2)} (القيمة القريبة من 1 تعني ملاءمة منطقية، وبعيدًا عنها احتمال خطأ).`; }
    comps.push({name: 'غياب الأخطاء المحتملة', w: 15, v: qv, why: qw});
    const g = ev.gaia; let gv = 0.5, gw = 'لم يُشغَّل Gaia؛ الجدّة غير معروفة (درجة محايدة).';
    if (g) { gv = g.count === 0 ? 1 : Math.max(0, 1 - Math.min(1, g.count) * .75); gw = g.count === 0 ? 'لا مطابق Gaia ضمن نصف القطر المختار.' : `${g.count} مصدر Gaia قريب — الجرم على الأرجح معروف.`; }
    comps.push({name: 'غير معروف مقابل معروف', w: 15, v: gv, why: gw});
    const known = comps.filter(c => c.v != null), wsum = known.reduce((s, c) => s + c.w, 0);
    const total = wsum ? Math.round(known.reduce((s, c) => s + c.w * c.v, 0) / wsum * 100) : 0;
    const grade = total >= 75 ? 'مرشح يستحق المراجعة العاجلة' : total >= 50 ? 'مرشح يحتاج أدلة إضافية' : 'أدلة غير كافية';
    $('scoreRing').style.setProperty('--p', total); $('scoreValue').textContent = total; $('scoreGrade').textContent = grade;
    $('scoreHint').textContent = `مبنية على ${known.length} من ${comps.length} معايير${S.marks.length ? ` · ${S.marks.length} علامة من Blink` : ''}`;
    $('scoreReasons').innerHTML = comps.map(c => `<div class="score-row"><div class="top"><b>${c.name}</b><span>${c.v == null ? 'غير متاح' : Math.round(c.v * c.w) + ' / ' + c.w}</span></div><div class="bar"><i style="width:${(c.v ?? 0) * 100}%"></i></div><small>${esc(c.why)}</small></div>`).join('');
    S.score = {total, grade, comps};
    return S.score;
  }

  // ---------- Case File ----------
  async function buildCase() {
    const sc = computeScore(), ev = window.AstroEvidence || {}, now = new Date().toISOString().slice(0, 16).replace('T', ' ');
    const t = S.target || {name: 'Sky position', ra_deg: Number($('searchRa')?.value), dec_deg: Number($('searchDec')?.value)};
    let notes = []; try { notes = (await (await fetch('/api/discoveries')).json()).discoveries || []; } catch (_) {}
    const f = (v, d = 2) => Number.isFinite(Number(v)) ? Number(v).toFixed(d) : '—';
    const thumbs = S.frames.map(fr => `<figure><img src="${location.origin}${esc(fr.preview_url)}" alt=""><figcaption>${esc(String(fr.date).slice(0, 10))}<br>${esc(fr.bandpass || fr.detector || '')}</figcaption></figure>`).join('');
    const motion = S.rows.map(r => `<tr><td>${esc(String(r.date).slice(0, 10))}</td><td>${f(r.forced_snr_nominal)}</td><td>${f(r.observed_registered_E_arcsec)} / ${f(r.observed_registered_N_arcsec)}</td><td>${f(r.predicted_E_arcsec)} / ${f(r.predicted_N_arcsec)}</td><td>${f(r.position_offset_E_arcsec)} / ${f(r.position_offset_N_arcsec)}</td><td>${f(r.free_chi2red)}</td></tr>`).join('');
    const sections = [];
    if (ev.detection) sections.push(`<h2>اكتشاف المصادر</h2><p>${ev.detection.count} مصدر مرشح في ${esc(ev.detection.date || '')} (σ الخلفية ${f(ev.detection.background_sigma, 4)}). ${esc(ev.detection.caveat || '')}</p>`);
    if (ev.photometry) sections.push(`<h2>القياس الضوئي</h2><p>S/N = ${f(ev.photometry.snr)} · الخلفية/بكسل = ${f(ev.photometry.background_per_pixel, 4)} · الموضع (${f(ev.photometry.x_pixel, 1)}, ${f(ev.photometry.y_pixel, 1)}). ${esc(ev.photometry.caveat || '')}</p>`);
    if (ev.lightcurve) sections.push(`<h2>المنحنى الضوئي</h2><p>${ev.lightcurve.count} قياسات ناجحة، ${ev.lightcurve.skipped?.length || 0} مستبعدة. ${esc(ev.lightcurve.caveat || '')}</p>`);
    if (ev.gaia) sections.push(`<h2>مطابقة Gaia DR3</h2><p>${ev.gaia.count} مطابقة ضمن ${ev.gaia.radius_arcsec}″. ${ev.gaia.count ? 'أقرب مصدر: ' + esc(ev.gaia.matches[0].source_id) + ' (' + f(ev.gaia.matches[0].separation_arcsec, 3) + '″).' : ''}</p>`);
    const marks = S.marks.length ? `<h2>علامات Cosmic Blink</h2><ul>${S.marks.map((m, i) => `<li>#${i + 1}: بكسل (${m.px}, ${m.py}) — ${m.aligned ? 'بعد تثبيت WCS' : 'بدون محاذاة'}</li>`).join('')}</ul>` : '';
    const alt = ['جرم معروف عالي الحركة الذاتية (راجع SIMBAD وGaia).', 'أثر آلة: أشعة كونية، بكسل ساخن، أو حافة الكاشف.', 'تلوث من نجم لامع قريب أو أنماط حيود.', 'خطأ محاذاة WCS أو اختلاف معايرة بين الحقب.', 'ضوضاء إحصائية عند S/N منخفض.'];
    return `<h1>ASTRO CHANGERS — Detective Case File</h1><div>${esc(t.name)} · RA ${f(t.ra_deg, 5)}° · Dec ${f(t.dec_deg, 5)}° · ${now}</div>
      <div class="warn" style="margin-top:10px">هذا ملف أدلة أولي لمراجعة بشرية، وليس إعلان اكتشاف. القياسات بلا معايرة نهائية.</div>
      <h2>درجة المرشح</h2><div><span class="score-big">${sc.total}</span> / 100 — <b>${esc(sc.grade)}</b></div><table><tr><th>المعيار</th><th>الدرجة</th><th>السبب</th></tr>${sc.comps.map(c => `<tr><td>${c.name}</td><td>${c.v == null ? '—' : Math.round(c.v * c.w)} / ${c.w}</td><td>${esc(c.why)}</td></tr>`).join('')}</table>
      <h2>المشاهدات (${S.frames.length})</h2><div class="thumbs">${thumbs}</div>
      <h2>القياسات والمسار (ثانية قوسية: شرق / شمال)</h2><table><tr><th>التاريخ</th><th>S/N</th><th>المقاس</th><th>المتوقع</th><th>الفرق</th><th>χ²ᵣ</th></tr>${motion || '<tr><td colspan="6">لا بيانات</td></tr>'}</table>
      ${marks}${sections.join('')}
      <h2>تفسيرات بديلة يجب استبعادها</h2><ul>${alt.map(a => `<li>${a}</li>`).join('')}</ul>
      <h2>ملاحظات الفريق</h2>${notes.length ? `<ul>${notes.map(n => `<li><b>${esc(n.object_id)}</b> — ${esc(n.classification)}: ${esc(n.notes || '')}</li>`).join('')}</ul>` : '<p>لا ملاحظات مسجلة.</p>'}`;
  }
  async function openCase() { $('caseBody').innerHTML = '<p>جارٍ تجميع الأدلة...</p>'; $('caseModal').hidden = false; snd('open'); $('caseBody').innerHTML = await buildCase(); }
  function downloadCase() {
    const css = 'body{font:14px Arial,sans-serif;max-width:980px;margin:30px auto;padding:0 20px;color:#172033;line-height:1.7;direction:rtl}h1{color:#173e68}h2{border-bottom:1px solid #ccd5e0;padding-bottom:5px;color:#173e68}table{border-collapse:collapse;width:100%;font-size:12px}th,td{border:1px solid #d9e1ea;padding:4px 7px;text-align:right}th{background:#eef3f9}.warn{padding:10px;background:#fff3dc;border:1px solid #ecd29a;border-radius:8px}.thumbs{display:flex;flex-wrap:wrap;gap:8px}.thumbs img{width:96px;height:96px;object-fit:cover;background:#000}.thumbs figure{margin:0;font-size:10px;text-align:center}.score-big{font-size:34px;font-weight:800}';
    const blob = new Blob([`<!doctype html><html lang="ar" dir="rtl"><meta charset="utf-8"><title>Case File</title><style>${css}</style><body>${$('caseBody').innerHTML}</body></html>`], {type: 'text/html;charset=utf-8'});
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = 'astro-changers-case-file.html'; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  async function saveCaseToProject() {
    try {
      const list = await (await fetch('/api/projects')).json(); const p = (list.projects || [])[0];
      if (!p) throw new Error('أنشئ مشروعًا أولًا من Research Workspace.');
      const r = await fetch(`/api/projects/${encodeURIComponent(p.id)}/entries`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({kind: 'case_file', title: 'Detective Case File', content: {score: S.score, marks: S.marks, frames: S.frames.map(f => f.id)}})});
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).message || 'فشل الحفظ');
      toast(`تم حفظ ملف الأدلة في مشروع «${p.title}».`); snd('success');
    } catch (e) { toast(e.message, 'error'); }
  }

  document.addEventListener('DOMContentLoaded', () => {
    $('blinkToggle').addEventListener('click', toggleBlink);
    $('blinkRate').addEventListener('input', () => { $('blinkRateLabel').textContent = $('blinkRate').value; if (S.running) setTimer(); });
    $('blinkClear').addEventListener('click', () => { S.marks = []; renderMarks(); });
    ['blinkA', 'blinkB'].forEach(id => $(id).addEventListener('change', () => { S.urls = null; if (S.running) toggleBlink().then(toggleBlink); }));
    $('blinkStage').addEventListener('click', markCandidate);
    $('scoreRefresh').addEventListener('click', () => { computeScore(); snd('success'); });
    $('openCaseFile').addEventListener('click', openCase);
    $('caseClose').addEventListener('click', () => { $('caseModal').hidden = true; });
    $('casePrint').addEventListener('click', () => window.print());
    $('caseDownload').addEventListener('click', downloadCase);
    $('caseSaveProject').addEventListener('click', saveCaseToProject);
    loadFrames().then(computeScore);
  });
})();
