(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const state = {
    frames: [], currentIndex: 0, playing: false, playTimer: null,
    zoom: 1, markerVisible: true, alignedPair: null,
    cubeId: null, cubeSpectrum: null, cubeFilename: '',
    currentChannel: 1, channelPlaying: false, channelTimer: null,
    spectrumChart: null, motionChart: null, searchRows: [], cubeRows: [], allFrames: [], showDemo: true, demoTouched: false,
    // One page-wide target: every image/panel follows it (see applyTarget).
    target: null, targetToken: 0, cubePixel: null, knownTargets: [],
    demoTarget: { name: 'WISE 0855−0714', ra: 133.7588, dec: -7.2422 },
  };

  function esc(value) {
    return String(value ?? '').replace(/[&<>"']/g, (ch) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[ch]));
  }

  async function api(url, options = {}) {
    const response = await fetch(url, options);
    let payload;
    const type = response.headers.get('content-type') || '';
    if (type.includes('application/json')) payload = await response.json();
    else payload = { status: response.ok ? 'success' : 'error', message: await response.text() };
    if (!response.ok || payload.status === 'error') throw new Error(payload.message || `HTTP ${response.status}`);
    return payload;
  }

  function toast(message, type = 'info') {
    const node = document.createElement('div');
    node.className = `toast ${type === 'error' ? 'error' : type === 'warn' ? 'warn' : ''}`;
    node.textContent = message;
    $('toastStack').appendChild(node);
    window.setTimeout(() => node.remove(), 5200);
  }

  function setBusy(button, busy, label) {
    if (!button) return;
    if (busy) {
      button.dataset.original = button.innerHTML;
      button.disabled = true;
      button.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> ${esc(label || 'جارٍ التنفيذ...')}`;
    } else {
      button.disabled = false;
      if (button.dataset.original) button.innerHTML = button.dataset.original;
      delete button.dataset.original;
    }
  }

  function selectedCoords() {
    const ra = Number($('searchRa').value);
    const dec = Number($('searchDec').value);
    if (!Number.isFinite(ra) || !Number.isFinite(dec) || ra < 0 || ra >= 360 || dec < -90 || dec > 90) {
      throw new Error('تحقق من RA وDec قبل البحث أو تحميل المكعب.');
    }
    return { ra, dec };
  }

  function selectedFrame() {
    return state.frames[state.currentIndex] || null;
  }

  function angSepArcsec(a, b) {
    const dra = ((((a.ra - b.ra) % 360) + 540) % 360) - 180;
    const dx = dra * Math.cos(((a.dec + b.dec) / 2) * Math.PI / 180);
    return Math.hypot(dx, a.dec - b.dec) * 3600;
  }

  function fmtNum(value, digits = 4) { return String(Number(Number(value).toFixed(digits))); }

  function fmtMonth(isoDate) {
    const [y, m] = String(isoDate).split('-');
    const names = ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'];
    return `${names[Number(m) - 1] || ''} ${y}`.trim();
  }

  function markerCopy(frame) {
    return frame?.marker_kind === 'fixed_coordinates'
      ? ['الإحداثيات المطلوبة', 'موضع ثابت · دون تصحيح حركة ذاتية']
      : ['الموضع المتوقع', 'ليس كشفًا مؤكدًا'];
  }

  function containBox(stage, iw, ih) {
    const rect = stage.getBoundingClientRect();
    const boxRatio = rect.width / Math.max(rect.height, 1);
    const imageRatio = iw / Math.max(ih, 1);
    let drawW, drawH, offX, offY;
    if (boxRatio > imageRatio) {
      drawH = rect.height; drawW = drawH * imageRatio;
      offX = (rect.width - drawW) / 2; offY = 0;
    } else {
      drawW = rect.width; drawH = drawW / imageRatio;
      offX = 0; offY = (rect.height - drawH) / 2;
    }
    return { rect, drawW, drawH, offX, offY };
  }

  function imageFitPosition(frame) {
    return containBox($('viewerStage'), Number(frame?.width) || 1, Number(frame?.height) || 1);
  }

  function renderExpectedMarker(frame) {
    const marker = $('expectedMarker');
    if (!frame || frame.target_pixel_x == null || frame.target_pixel_y_fits == null || !state.markerVisible) {
      marker.hidden = true;
      return;
    }
    const { rect, drawW, drawH, offX, offY } = imageFitPosition(frame);
    const width = Number(frame.width) || 1;
    const height = Number(frame.height) || 1;
    const x = (Number(frame.target_pixel_x) / Math.max(width - 1, 1)) * drawW + offX;
    // FITS origin is lower; the web image is displayed with the first PNG row at the top.
    const y = ((height - 1 - Number(frame.target_pixel_y_fits)) / Math.max(height - 1, 1)) * drawH + offY;
    const cx = rect.width / 2, cy = rect.height / 2;
    const [label, sub] = markerCopy(frame);
    $('markerLabel').innerHTML = `${esc(label)}<br><small>${esc(sub)}</small>`;
    marker.style.left = `${cx + (x - cx) * state.zoom}px`;
    marker.style.top = `${cy + (y - cy) * state.zoom}px`;
    marker.hidden = false;
  }

  function frameWaveLabel(frame) {
    const wave = Number(frame?.wavelength_zone_um);
    return Number.isFinite(wave) ? `~${wave.toFixed(3)} µm` : 'غير متاح';
  }

  const byDate = (a, b) => String(a.date).localeCompare(String(b.date));
  const covers = (f) => f.covers !== false; // frames not covering the target are hidden
  function visibleFrames() {
    const covering = state.allFrames.filter(covers);
    const hasReal = covering.some(f => !f.is_demo);
    return covering.filter(f => state.showDemo || !hasReal || !f.is_demo).sort(byDate);
  }
  function updateFilterBar() {
    const anyReal = state.allFrames.some(f => !f.is_demo);
    const here = state.allFrames.filter(covers);
    const mixedHere = here.some(f => f.is_demo) && here.some(f => !f.is_demo); // toggle only matters when both kinds cover the target
    const bar = $('frameFilterBar');
    bar.hidden = !anyReal;
    $('toggleDemoBtn').hidden = !mixedHere;
    $('toggleDemoBtn').innerHTML = state.showDemo
      ? '<i class="fa-solid fa-eye-slash"></i> إخفاء بيانات الاختبار'
      : '<i class="fa-solid fa-eye"></i> إظهار بيانات الاختبار';
  }
  function refreshFrames(focusId) {
    state.frames = visibleFrames();
    const idx = focusId ? state.frames.findIndex(f => f.id === focusId) : Math.min(state.currentIndex, state.frames.length - 1);
    state.currentIndex = Math.max(0, idx);
    updateFilterBar();
    if (state.frames.length) { renderFrame(); updateCompareSelectors(); $('viewerEmpty').hidden = true; }
    else {
      renderEmpty('لا توجد مشاهدات محفوظة تغطي هذا الموضع', 'ابحث في IRSA من اللوحة الجانبية ثم نزّل القصاصات لإضافتها هنا');
      updateCompareSelectors();
    }
    window.dispatchEvent(new CustomEvent('astro-frames-updated', {detail: {frames: state.frames}}));
  }
  async function clearDownloads() {
    const real = state.allFrames.filter(f => !f.is_demo);
    if (!real.length || !window.confirm(`سيتم حذف ${real.length} مشاهدة منزّلة من الخادم (بيانات الاختبار لن تُمس). متابعة؟`)) return;
    for (const f of real) { try { await api(`/api/frames/${encodeURIComponent(f.id)}`, {method: 'DELETE'}); } catch (_) {} }
    state.allFrames = state.allFrames.filter(f => f.is_demo); state.showDemo = true; state.currentIndex = 0;
    refreshFrames(); toast('تم حذف المشاهدات المنزّلة.', 'info');
  }

  function renderFrame() {
    const frame = selectedFrame();
    if (!frame) return;
    $('viewerEmpty').hidden = true;
    const image = $('mainFrameImage');
    image.onerror = () => toast('تعذر تحميل صورة هذه المشاهدة. جرّب حذفها وتنزيلها من جديد.', 'warn');
    image.style.display = '';
    image.src = frame.preview_url;
    image.alt = `SPHEREx ${frame.id} ${frame.date}`;
    image.style.filter = `brightness(${$('brightnessSlider').value}%) contrast(${$('contrastSlider').value}%)`;
    image.style.transform = `scale(${state.zoom})`;
    $('frameDate').textContent = String(frame.date || '').slice(0, 10);
    $('frameCounter').textContent = `${String(state.currentIndex + 1).padStart(2, '0')} / ${String(state.frames.length).padStart(2, '0')}`;
    $('frameDetector').textContent = (frame.bandpass || frame.detector || '—').replace('SPHEREx-', '');
    $('frameObsId').textContent = frame.id || '—';
    $('frameWave').textContent = frameWaveLabel(frame);
    $('frameTargetStatus').textContent = frame.target_pixel_x == null
      ? 'لا توجد علامة موضع' : (frame.target_inside_image === false ? 'خارج القصاصة'
        : (frame.marker_kind === 'fixed_coordinates' ? 'الإحداثيات المطلوبة' : 'موضع متوقع فقط'));
    $('timelineSlider').max = Math.max(0, state.frames.length - 1);
    $('timelineSlider').value = state.currentIndex;
    $('startDateLabel').textContent = String(state.frames[0]?.date || '—').slice(0, 10);
    $('endDateLabel').textContent = String(state.frames[state.frames.length - 1]?.date || '—').slice(0, 10);
    renderTargetMeta();
    renderExpectedMarker(frame);
    renderThumbnails();
  }

  function renderTargetMeta() {
    const frames = state.frames;
    $('framesCount').textContent = frames.length;
    const dets = [...new Set(frames.map((f) => String(f.bandpass || f.detector || '').replace('SPHEREx-', '')).filter(Boolean))];
    $('targetDetector').textContent = dets.length ? dets.join(' · ') : '—';
    const dates = frames.map((f) => String(f.date || '').slice(0, 10)).filter((d) => /^\d{4}-\d{2}/.test(d)).sort();
    $('targetRange').textContent = !dates.length ? '—'
      : (dates[0].slice(0, 7) === dates[dates.length - 1].slice(0, 7) ? fmtMonth(dates[0]) : `${fmtMonth(dates[0])} — ${fmtMonth(dates[dates.length - 1])}`);
    const short = state.target ? String(state.target.name).split(/\s[—−-]\s/)[0] : '';
    $('dataCaption').textContent = `${short} · ${frames.length} epochs${dets.length ? ' · ' + dets.join('/') : ''}`;
  }

  function renderEmpty(title, hint) {
    stopPlayback();
    const image = $('mainFrameImage');
    image.removeAttribute('src');
    image.style.display = 'none';
    $('expectedMarker').hidden = true;
    const empty = $('viewerEmpty');
    empty.hidden = false;
    empty.innerHTML = `<i class="fa-solid fa-satellite-dish"></i><b>${esc(title)}</b><span>${esc(hint)}</span>`;
    $('frameDate').textContent = '—';
    $('frameCounter').textContent = '00 / 00';
    $('frameDetector').textContent = '—';
    $('frameObsId').textContent = '—';
    $('frameWave').textContent = '—';
    $('frameTargetStatus').textContent = 'لا توجد مشاهدات';
    $('timelineSlider').max = 0; $('timelineSlider').value = 0;
    $('startDateLabel').textContent = '—'; $('endDateLabel').textContent = '—';
    $('timelineThumbnails').innerHTML = '';
    renderTargetMeta();
  }

  function renderThumbnails() {
    const host = $('timelineThumbnails');
    host.innerHTML = state.frames.map((frame, index) => `
      <button class="thumb ${index === state.currentIndex ? 'active' : ''}" data-frame-index="${index}" title="${esc(frame.id)}">
        <img src="${esc(frame.preview_url)}" alt="">
        <span>${esc(String(frame.date || '').slice(0, 10))}</span>
        <small>${esc(frame.bandpass || frame.detector || '')} · ${frame.is_demo ? 'TEST' : 'IRSA'}</small>
      </button>`).join('');
    host.querySelectorAll('img').forEach((img) => img.addEventListener('error', () => {
      if (!img.dataset.retried) { img.dataset.retried = '1'; img.src = img.src.split('?')[0] + '?r=' + Date.now(); }
      else { img.classList.add('broken'); img.title = 'تعذر تحميل المعاينة'; }
    }));
    host.querySelectorAll('[data-frame-index]').forEach((btn) => {
      btn.addEventListener('click', () => jumpFrame(Number(btn.dataset.frameIndex)));
    });
  }

  function jumpFrame(index) {
    if (!state.frames.length) return;
    state.currentIndex = Math.min(state.frames.length - 1, Math.max(0, index));
    renderFrame();
    updateCompareSelectors(false);
  }

  function stopPlayback() {
    if (state.playTimer) window.clearInterval(state.playTimer);
    state.playTimer = null;
    state.playing = false;
    $('playBtn').innerHTML = '<i class="fa-solid fa-play"></i>';
    $('playBtn').title = 'تشغيل';
    $('playbackStatus').textContent = 'متوقف';
  }

  function startPlayback() {
    if (state.frames.length < 2) return toast('أضف مشاهدتين على الأقل لتشغيل التسلسل.', 'warn');
    stopPlayback();
    state.playing = true;
    $('playBtn').innerHTML = '<i class="fa-solid fa-pause"></i>';
    $('playBtn').title = 'إيقاف مؤقت';
    $('playbackStatus').textContent = 'يعرض تسلسل المشاهدات';
    const interval = Number($('playSpeed').value) || 1000;
    state.playTimer = window.setInterval(() => {
      state.currentIndex = (state.currentIndex + 1) % state.frames.length;
      renderFrame();
    }, interval);
  }

  function togglePlayback() {
    if (state.playing) stopPlayback(); else startPlayback();
  }

  function updateCompareSelectors(reset = true) {
    const aSelect = $('compareA'), bSelect = $('compareB');
    const oldA = aSelect.value, oldB = bSelect.value;
    const options = state.frames.map((f) => `<option value="${esc(f.id)}">${esc(String(f.date).slice(0,10))} · ${esc(f.id)}</option>`).join('');
    aSelect.innerHTML = options;
    bSelect.innerHTML = options;
    if (state.frames.length) {
      aSelect.value = state.frames.some(f => f.id === oldA) ? oldA : state.frames[0].id;
      bSelect.value = state.frames.some(f => f.id === oldB) ? oldB : state.frames[Math.min(1, state.frames.length - 1)].id;
    }
    // Keep an existing WCS alignment when only the viewer frame moved.
    if (reset || aSelect.value !== oldA || bSelect.value !== oldB) {
      if (reset) state.alignedPair = null;
      renderCurtain();
    }
  }

  function getPairFrames() {
    return {
      a: state.frames.find(f => f.id === $('compareA').value),
      b: state.frames.find(f => f.id === $('compareB').value),
    };
  }

  function renderCurtain() {
    const { a, b } = getPairFrames();
    if (!a || !b) {
      $('curtainA').removeAttribute('src'); $('curtainB').removeAttribute('src');
      state.alignedPair = null;
      $('differenceResult').hidden = true;
      $('compareNote').innerHTML = '<i class="fa-solid fa-circle-info"></i> لا توجد مشاهدات لهذا الهدف بعد. نزّل مشاهدات من بحث IRSA لتفعيل المقارنة.';
      return;
    }
    $('curtainA').src = a.preview_url;
    $('curtainB').src = b.preview_url;
    const value = Number($('curtainSlider').value);
    $('curtainReveal').style.clipPath = `inset(0 ${100 - value}% 0 0)`;
    $('curtainDivider').style.left = `${value}%`;
    $('curtainValue').textContent = `${value}%`;
    state.alignedPair = null;
    $('compareNote').innerHTML = '<i class="fa-solid fa-circle-info"></i> صور المعاينة ممدّدة بصريًا بشكل مستقل. اضغط «محاذاة WCS» حتى نعيد إسقاط B على شبكة A قبل المقارنة المكانية.';
    $('differenceResult').hidden = true;
  }

  async function alignCurrentPair() {
    const { a, b } = getPairFrames();
    if (!a || !b || a.id === b.id) return toast('اختر مشاهدتين مختلفتين.', 'warn');
    const btn = $('alignBtn'); setBusy(btn, true, 'محاذاة WCS...');
    try {
      const result = await api('/api/align', {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({ image_a: a.id, image_b: b.id, subtract_zodi: $('subtractZodi').checked })
      });
      $('curtainA').src = result.aligned_a_url;
      $('curtainB').src = result.aligned_b_url;
      state.alignedPair = { a: a.id, b: b.id, result };
      const assessment = result.assessment;
      $('compareNote').innerHTML = `<i class="fa-solid fa-crosshairs"></i> تمت محاذاة B إلى WCS الصورة A. نسبة التداخل: ${(result.overlap_fraction*100).toFixed(1)}%. ${assessment.quantitative_science_ready ? 'مؤهلة مبدئيًا' : 'المقارنة ما زالت للعرض فقط؛'} لم تُطبّق مطابقة PSF أو معايرة الطيف بعد.`;
      toast('نجحت المحاذاة المكانية عبر WCS.', 'info');
    } catch (err) {
      toast(err.message, 'error');
    } finally { setBusy(btn, false); }
  }

  async function runDifference() {
    const { a, b } = getPairFrames();
    if (!a || !b || a.id === b.id) return toast('اختر مشاهدتين مختلفتين.', 'warn');
    const btn = $('differenceBtn'); setBusy(btn, true, 'حساب الفرق...');
    try {
      const result = await api('/api/difference', {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({ image_a: a.id, image_b: b.id, subtract_zodi: $('subtractZodi').checked })
      });
      $('differenceImage').src = result.image_url;
      $('differenceStats').innerHTML = `نسبة التداخل <b>${(result.overlap_fraction*100).toFixed(1)}%</b> · وسيط A−B <b>${Number(result.median_residual).toExponential(2)}</b> · σ متينة <b>${Number(result.robust_sigma).toExponential(2)}</b>`;
      $('differenceWarnings').innerHTML = (result.warnings || []).map(w => `<li>${esc(w)}</li>`).join('');
      $('differenceResult').hidden = false;
      toast('تم إنشاء خريطة الفرق. راجع التحذيرات قبل تفسيرها.', 'warn');
    } catch (err) { toast(err.message, 'error'); }
    finally { setBusy(btn, false); }
  }

  function customTarget(coords) {
    return {
      name: `RA ${coords.ra.toFixed(4)}° · Dec ${coords.dec >= 0 ? '+' : ''}${coords.dec.toFixed(4)}°`,
      ra: coords.ra, dec: coords.dec, source: 'coordinates', kind: 'إحداثيات مخصصة', note: 'إحداثيات أُدخلت يدويًا.',
    };
  }

  async function searchArchive(event, opts = {}) {
    event?.preventDefault();
    const silent = Boolean(opts.silent);
    let coords;
    try { coords = selectedCoords(); } catch (err) { if (!silent) toast(err.message, 'error'); return; }
    // Typing new coordinates makes them the page-wide target first.
    if (!silent && (!state.target || angSepArcsec(coords, state.target) > 0.3)) {
      await applyTarget(customTarget(coords), { autoSearch: false });
    }
    const token = state.targetToken;
    const btn = $('searchBtn'); setBusy(btn, true, 'جارٍ الاستعلام...');
    $('searchResultsBlock').hidden = false;
    $('downloadAllBtn').hidden = true;
    $('searchResults').innerHTML = '<div class="empty-log">جارٍ الاستعلام من IRSA...</div>';
    try {
      const radius = Number($('searchRadius').value) || 3;
      const collection = $('collection').value;
      const result = await api('/api/search', {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({...coords, radius_arcsec: radius, collection, limit: 100})
      });
      if (token !== state.targetToken) return; // the target changed while waiting
      state.searchRows = result.observations || [];
      $('resultsCount').textContent = state.searchRows.length;
      $('downloadAllBtn').hidden = !state.searchRows.some((row) => row.access_url);
      $('searchResults').innerHTML = state.searchRows.length ? state.searchRows.map((row, i) => `
        <div class="result-item">
          <div class="result-title">${esc(row.obs_id || `Observation ${i+1}`)}</div>
          <div class="result-meta">${esc(row.observation_start_utc || 'تاريخ غير متاح')}<br>${esc(row.energy_bandpassname || 'Band unknown')} · ${esc(row.obs_collection || collection)}<br>${row.em_min_um != null ? `${Number(row.em_min_um).toFixed(3)}–${Number(row.em_max_um).toFixed(3)} µm` : 'حدود الطول الموجي غير متاحة'}</div>
          <button class="secondary-btn download-observation" data-row="${i}"><i class="fa-solid fa-download"></i> تنزيل القصاصة</button>
        </div>`).join('') : '<div class="empty-log">لم يعثر الأرشيف على مشاهدات ضمن دائرة البحث هذه. جرّب توسيع النطاق.</div>';
      $('searchResults').querySelectorAll('.download-observation').forEach(button => button.addEventListener('click', () => downloadObservation(Number(button.dataset.row))));
      $('dataMode').textContent = state.target?.isDemo ? 'بحث مباشر + بيانات الاختبار' : 'هدف مخصص · بحث IRSA';
      if (!silent || state.searchRows.length) toast(`عاد IRSA بـ ${state.searchRows.length} مشاهدة.`, 'info');
    } catch (err) {
      if (token !== state.targetToken) return;
      $('searchResults').innerHTML = `<div class="empty-log">${esc(err.message)}</div>`;
      if (!silent) toast(err.message, 'error');
    } finally { setBusy(btn, false); }
  }

  async function fetchObservation(row, coords) {
    const result = await api('/api/download', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({
        ...coords, access_url: row.access_url, obs_id: row.obs_id,
        observation_start_utc: row.observation_start_utc,
        energy_bandpassname: row.energy_bandpassname,
        obs_collection: row.obs_collection || $('collection').value,
        size_arcmin: Number($('cutoutSize').value) || 4,
      })
    });
    const frame = { marker_kind: 'fixed_coordinates', covers: true, ...result.frame };
    const at = state.allFrames.findIndex(f => f.id === frame.id);
    if (at >= 0) state.allFrames[at] = frame; else state.allFrames.push(frame);
    return frame;
  }

  async function downloadObservation(index) {
    const row = state.searchRows[index];
    if (!row) return;
    const coords = selectedCoords();
    const token = state.targetToken;
    const button = $('searchResults').querySelector(`[data-row="${index}"]`);
    setBusy(button, true, 'تنزيل FITS...');
    try {
      const frame = await fetchObservation(row, coords);
      if (token !== state.targetToken) return;
      if (!state.demoTouched) state.showDemo = false;
      refreshFrames(frame.id);
      if (frame.target_inside_image === false) toast('تنبيه: موضع الهدف يقع خارج هذه القصاصة.', 'warn');
      $('dataMode').textContent = state.target?.isDemo ? 'بيانات اختبار + مشاهدات IRSA' : 'هدف مخصص · مشاهدات IRSA';
      toast(`أُضيفت المشاهدة ${frame.id} إلى التسلسل الزمني.`, 'info');
    } catch (err) { toast(err.message, 'error'); }
    finally { setBusy(button, false); }
  }

  async function downloadAllObservations() {
    const rows = state.searchRows.filter((row) => row.access_url).slice(0, 12);
    if (!rows.length) return;
    let coords;
    try { coords = selectedCoords(); } catch (err) { return toast(err.message, 'error'); }
    const token = state.targetToken;
    const btn = $('downloadAllBtn');
    const original = btn.innerHTML;
    btn.disabled = true;
    let ok = 0, failed = 0, firstId = null;
    for (let i = 0; i < rows.length; i += 1) {
      if (token !== state.targetToken) break;
      btn.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> تنزيل ${i + 1} / ${rows.length}`;
      try { const f = await fetchObservation(rows[i], coords); firstId = firstId || f.id; ok += 1; } catch (_err) { failed += 1; }
    }
    btn.disabled = false; btn.innerHTML = original;
    if (token !== state.targetToken) return;
    if (ok) {
      if (!state.demoTouched) state.showDemo = false;
      refreshFrames(firstId);
      $('dataMode').textContent = state.target?.isDemo ? 'بيانات اختبار + مشاهدات IRSA' : 'هدف مخصص · مشاهدات IRSA';
    }
    toast(`أُضيفت ${ok} مشاهدة إلى التسلسل${failed ? `، وتعذر تنزيل ${failed} (قصاصات فارغة أو خارج التغطية)` : ''}.`, failed ? 'warn' : 'info');
  }

  async function uploadCube(event) {
    event.preventDefault();
    const file = $('cubeFile').files[0];
    if (!file) return toast('اختر ملف مكعب FITS.', 'warn');
    const btn = $('uploadCubeBtn'); setBusy(btn, true, 'قراءة المكعب...');
    try {
      const coords = selectedCoords();
      const form = new FormData();
      form.append('file', file);
      form.append('ra', coords.ra);
      form.append('dec', coords.dec);
      const result = await api('/api/cubes/upload', {method:'POST', body:form});
      setCubeResult(result, file.name);
      toast('تم استخراج الطيف من ملف المكعب الحقيقي.', 'info');
    } catch (err) { toast(err.message, 'error'); }
    finally { setBusy(btn, false); }
  }

  async function searchCubes() {
    const btn = $('searchCubesBtn'); setBusy(btn, true, 'البحث عن المكعبات...');
    $('cubeResults').innerHTML = '<div class="empty-log">جارٍ البحث عن مكعبات DR1...</div>';
    try {
      const coords = selectedCoords();
      const result = await api('/api/cubes/search', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...coords, radius_arcsec:5})
      });
      state.cubeRows = result.cubes || [];
      $('cubeResults').innerHTML = state.cubeRows.length ? state.cubeRows.map((row,i)=>`
        <div class="result-item">
          <div class="result-title">${esc(row.obs_id || `Cube ${i+1}`)}</div>
          <div class="result-meta">${esc(row.observation_start_utc || 'DR1 All-Sky Cube')}<br>${esc(row.obs_collection || 'spherex_dr1_cube')}</div>
          <button class="secondary-btn load-cube-result" data-cube-row="${i}"><i class="fa-solid fa-cloud-arrow-down"></i> تنزيل المكعب</button>
        </div>`).join('') : '<div class="empty-log">لا توجد مكعبات تغطي الموضع في نتيجة البحث.</div>';
      $('cubeResults').querySelectorAll('.load-cube-result').forEach(button=>button.addEventListener('click',()=>downloadCube(Number(button.dataset.cubeRow),button)));
    } catch(err) { $('cubeResults').innerHTML = `<div class="empty-log">${esc(err.message)}</div>`; toast(err.message,'error'); }
    finally { setBusy(btn,false); }
  }

  async function downloadCube(index, button) {
    const row = state.cubeRows[index]; if (!row) return;
    if (!window.confirm('قد يكون مكعب FITS كبيرًا (قد يتجاوز 100 MB). هل تريد تنزيله الآن؟')) return;
    setBusy(button,true,'تنزيل المكعب...');
    try {
      const coords = selectedCoords();
      const result = await api('/api/cubes/download', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...coords, access_url:row.access_url, obs_id:row.obs_id})
      });
      setCubeResult(result, result.cube_filename || row.obs_id || 'SPHEREx DR1 cube');
      toast('اكتمل تنزيل المكعب واستخراج القنوات.', 'info');
    } catch(err) { toast(err.message,'error'); }
    finally { setBusy(button,false); }
  }

  function setCubeResult(result, filename, opts = {}) {
    state.cubeId = result.cube_id;
    window.astroCubeId = result.cube_id;
    state.cubeSpectrum = result;
    state.cubeFilename = filename;
    state.cubePixel = { x: Number(result.pixel_x), y: Number(result.pixel_y), w: Number(result.image_width), h: Number(result.image_height) };
    if (!opts.keepChannel) state.currentChannel = 1;
    $('cubeLoadedState').hidden = false;
    $('cubeFilename').textContent = filename;
    $('cubeStatus').textContent = 'مكعب فعلي محمّل';
    $('cubeStatus').classList.add('loaded');
    $('spectrumEmpty').hidden = true;
    $('channelImageEmpty').hidden = true;
    $('channelSlider').disabled = false;
    $('playChannelsBtn').disabled = false;
    $('prevChannelBtn').disabled = false;
    $('nextChannelBtn').disabled = false;
    $('spectrumCoordLabel').textContent = `RA ${Number(result.ra_deg).toFixed(5)}° · Dec ${Number(result.dec_deg).toFixed(5)}°`;
    $('spectrumNote').textContent = `${result.wavelength_note || ''} ${result.note || ''}`;
    $('spectrumEmpty').innerHTML = '<i class="fa-solid fa-chart-line"></i><b>لا توجد بيانات طيفية بعد</b><span>حمّل مكعبًا حقيقيًا من SPHEREx لتفعيل القنوات</span>';
    drawSpectrumChart(result.channels || []);
    updateChannel(state.currentChannel);
    placeChannelMarker();
  }

  // The loaded cube follows the page-wide target: re-read its 102-channel spectrum there.
  async function refreshCubeForTarget(token) {
    if (!state.cubeId || !state.target) return;
    const coords = { ra: state.target.ra, dec: state.target.dec };
    try {
      const result = await api('/api/cubes/spectrum', {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({ ...coords, cube_id: state.cubeId })
      });
      if (token !== state.targetToken) return;
      setCubeResult(result, state.cubeFilename, { keepChannel: true });
    } catch (err) {
      if (token !== state.targetToken) return;
      state.cubePixel = null; placeChannelMarker();
      $('cubeStatus').textContent = 'الهدف خارج المكعب المحمّل';
      $('cubeStatus').classList.remove('loaded');
      $('spectrumEmpty').hidden = false;
      $('spectrumEmpty').innerHTML = '<i class="fa-solid fa-location-crosshairs"></i><b>الهدف الحالي خارج المكعب المحمّل</b><span>ابحث عن مكعب يغطي هذا الموضع أو ارفع ملفًا آخر</span>';
      $('spectrumCoordLabel').textContent = `RA ${fmtNum(coords.ra, 5)}° · Dec ${fmtNum(coords.dec, 5)}°`;
      $('spectrumNote').textContent = err.message;
      if (state.spectrumChart) { state.spectrumChart.destroy(); state.spectrumChart = null; }
    }
  }

  function placeChannelMarker() {
    const marker = $('channelMarker'), px = state.cubePixel;
    if (!px || !$('channelImage').getAttribute('src') || !(px.w > 0) || !(px.h > 0) || !Number.isFinite(px.x) || !Number.isFinite(px.y)) {
      marker.hidden = true; return;
    }
    const { drawW, drawH, offX, offY } = containBox($('channelStage'), px.w, px.h);
    marker.style.left = `${(px.x / Math.max(px.w - 1, 1)) * drawW + offX}px`;
    marker.style.top = `${((px.h - 1 - px.y) / Math.max(px.h - 1, 1)) * drawH + offY}px`;
    marker.hidden = false;
  }

  function drawSpectrumChart(channels) {
    const labels = channels.map(ch => ch.wavelength_um != null ? Number(ch.wavelength_um).toFixed(4) : String(ch.channel));
    const values = channels.map(ch => ch.flux_mjy_sr == null ? null : ch.flux_mjy_sr);
    const ctx = $('spectrumChart').getContext('2d');
    if (state.spectrumChart) state.spectrumChart.destroy();
    if (window.Chart) {
      state.spectrumChart = new Chart(ctx, {
        type:'line',
        data:{labels, datasets:[{label:'MJy/sr',data:values,borderColor:'#71d9f1',backgroundColor:'rgba(72,191,224,.12)',borderWidth:1.8,pointRadius:1.7,pointHoverRadius:4,spanGaps:false,tension:.12,fill:true}]},
        options:{responsive:true,maintainAspectRatio:false,interaction:{mode:'index',intersect:false},plugins:{legend:{display:false},tooltip:{backgroundColor:'#0a1428',titleColor:'#d8e9fc',bodyColor:'#8de4f5'}},scales:{x:{ticks:{color:'#8095b0',maxTicksLimit:8,font:{size:8}},grid:{color:'rgba(130,156,190,.08)'}},y:{ticks:{color:'#8095b0',font:{size:8}},grid:{color:'rgba(130,156,190,.08)'}}}}
      });
    } else {
      drawSimpleChart(ctx, values);
    }
  }

  function drawSimpleChart(ctx, values) {
    const canvas = ctx.canvas, w = canvas.width = canvas.clientWidth * 2, h = canvas.height = 360;
    ctx.clearRect(0,0,w,h); ctx.strokeStyle='#6ed5ee'; ctx.lineWidth=3; ctx.beginPath();
    const finite = values.filter(v=>Number.isFinite(v)); const min=Math.min(...finite), max=Math.max(...finite);
    values.forEach((v,i)=>{if(v==null||!Number.isFinite(v))return;const x=18+i/(values.length-1)*(w-36);const y=h-18-(v-min)/(Math.max(max-min,1e-12))*(h-36);if(i===0)ctx.moveTo(x,y);else ctx.lineTo(x,y)});ctx.stroke();
  }

  async function updateChannel(channel) {
    if (!state.cubeId || !state.cubeSpectrum) return;
    const ch = Math.max(1,Math.min(102,Number(channel)));
    state.currentChannel = ch;
    $('channelSlider').value = ch;
    const record = state.cubeSpectrum.channels?.[ch-1];
    $('channelNumber').textContent = String(ch).padStart(3,'0');
    $('channelWavelength').textContent = record?.wavelength_um != null ? `${Number(record.wavelength_um).toFixed(4)} µm` : 'λ غير متاحة';
    $('channelReadout').textContent = record?.wavelength_um != null ? `القناة ${ch} · ${Number(record.wavelength_um).toFixed(4)} µm` : `القناة ${ch} · مركز الطول الموجي غير متاح`;
    if (ch === 51 || ch === 52 || record?.flux_mjy_sr == null && record?.blank_channel_documented) {
      $('channelImage').removeAttribute('src');
      placeChannelMarker();
      $('channelImageEmpty').hidden = false;
      $('channelImageEmpty').innerHTML = '<i class="fa-solid fa-ban"></i><span>هذه القناة بلا بيانات في مكعب DR1</span>';
      return;
    }
    try {
      const result = await api(`/api/cubes/${encodeURIComponent(state.cubeId)}/channel/${ch}`);
      $('channelImage').src = result.image_url;
      $('channelImageEmpty').hidden = true;
    } catch(err) {
      $('channelImageEmpty').hidden = false;
      $('channelImageEmpty').innerHTML = `<i class="fa-solid fa-triangle-exclamation"></i><span>${esc(err.message)}</span>`;
    }
  }

  function stopChannelPlayback() {
    if (state.channelTimer) clearInterval(state.channelTimer);
    state.channelTimer = null; state.channelPlaying = false;
    $('playChannelsBtn').innerHTML = '<i class="fa-solid fa-play"></i>';
  }

  function toggleChannelPlayback() {
    if (!state.cubeId) return;
    if (state.channelPlaying) { stopChannelPlayback(); return; }
    state.channelPlaying = true;
    $('playChannelsBtn').innerHTML = '<i class="fa-solid fa-pause"></i>';
    state.channelTimer = window.setInterval(() => {
      let next = state.currentChannel + 1;
      if (next > 102) next = 1;
      if (next === 51 || next === 52) next = 53;
      updateChannel(next);
    }, 650);
  }

  function makeMotionChart(analysis) {
    const rows = analysis?.rows || [];
    if (!rows.length) return;
    const ctx = $('motionChart').getContext('2d');
    if (state.motionChart) state.motionChart.destroy();
    if (!window.Chart) return;
    const measured = rows.map((r,i)=>({x:Number(r.observed_registered_E_arcsec),y:Number(r.observed_registered_N_arcsec),label:r.date}));
    const predicted = rows.map((r,i)=>({x:Number(r.predicted_E_arcsec),y:Number(r.predicted_N_arcsec),label:r.date}));
    state.motionChart = new Chart(ctx,{
      type:'scatter',
      data:{datasets:[
        {label:'الموضع النسبي المقاس',data:measured,showLine:true,borderColor:'#68d8f0',backgroundColor:'#68d8f0',pointRadius:4,borderWidth:1.8},
        {label:'المسار المتوقع التقريبي',data:predicted,showLine:true,borderColor:'#e8b66d',backgroundColor:'#e8b66d',borderDash:[5,4],pointRadius:3,borderWidth:1.5}
      ]},
      options:{responsive:true,maintainAspectRatio:false,plugins:{legend:{labels:{color:'#9db2ca',font:{size:9}}},tooltip:{callbacks:{label:(ctx)=>`${ctx.dataset.label}: E ${ctx.raw.x.toFixed(2)}″, N ${ctx.raw.y.toFixed(2)}″ · ${ctx.raw.label}`}}},scales:{x:{title:{display:true,text:'East offset (arcsec)',color:'#8ea3bd',font:{size:8}},ticks:{color:'#7c91ab',font:{size:8}},grid:{color:'rgba(130,156,190,.08)'}},y:{title:{display:true,text:'North offset (arcsec)',color:'#8ea3bd',font:{size:8}},ticks:{color:'#7c91ab',font:{size:8}},grid:{color:'rgba(130,156,190,.08)'}}}}
    });
  }

  async function loadDiscoveries() {
    try {
      const result = await api('/api/discoveries');
      const items = result.discoveries || [];
      $('discoveryList').innerHTML = items.length ? items.map(item=>`
        <article class="discovery-item">
          <div class="discovery-item-head"><div><b>${esc(item.object_id)}</b><br><small>${esc(item.classification)} · ${esc((item.created_utc || '').slice(0,16).replace('T',' '))}</small></div><button class="delete-discovery" data-delete-id="${esc(item.id)}" title="حذف الملاحظة"><i class="fa-solid fa-trash"></i></button></div>
          <p>${esc(item.notes || 'لا توجد ملاحظات إضافية.')}</p>
          <small><i class="fa-solid fa-circle-exclamation"></i> ${esc(item.status)}</small>
        </article>`).join('') : '<div class="empty-log">لا توجد ملاحظات مسجلة بعد.</div>';
      $('discoveryList').querySelectorAll('[data-delete-id]').forEach(btn=>btn.addEventListener('click',()=>deleteDiscovery(btn.dataset.deleteId)));
    } catch(err) { $('discoveryList').innerHTML = `<div class="empty-log">${esc(err.message)}</div>`; }
  }

  async function saveDiscovery(event) {
    event.preventDefault();
    const frame = selectedFrame();
    const payload = {
      object_id: $('discoveryObjectId').value.trim(),
      classification: $('discoveryClass').value,
      notes: $('discoveryNotes').value.trim(),
      evidence: {
        ...(state.target ? { target: state.target.name, ra_deg: state.target.ra, dec_deg: state.target.dec } : {}),
        ...(frame ? {frame_id:frame.id,date:frame.date,detector:frame.detector,wavelength_zone_um:frame.wavelength_zone_um} : {}),
      },
    };
    try {
      await api('/api/discoveries',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      $('discoveryForm').reset(); prefillDiscovery(true); await loadDiscoveries();
      toast('حُفظت الملاحظة في سجل الفريق باعتبارها غير مؤكدة.', 'info');
    } catch(err) { toast(err.message,'error'); }
  }

  async function deleteDiscovery(id) {
    if (!window.confirm('هل تريد حذف هذه الملاحظة من سجل الفريق؟')) return;
    try { await api(`/api/discoveries/${encodeURIComponent(id)}`,{method:'DELETE'}); await loadDiscoveries(); }
    catch(err){toast(err.message,'error')}
  }

  function prefillDiscovery(force = false) {
    const input = $('discoveryObjectId');
    if (!state.target || !input) return;
    if (force || !input.value || input.dataset.auto === '1') { input.value = state.target.name; input.dataset.auto = '1'; }
  }

  function showTargetStatus(html, kind = 'info') {
    const box = $('targetStatus');
    box.hidden = !html;
    box.className = `target-status ${kind}`;
    box.innerHTML = html || '';
  }

  function renderTargetHeader() {
    const t = state.target;
    const pill = t.isDemo ? 'KNOWN OBJECT · TEST CASE'
      : (t.source === 'coordinates' ? 'CUSTOM COORDINATES' : `RESOLVED · ${String(t.source || 'name').toUpperCase()}`);
    $('targetName').innerHTML = `${esc(t.name)} <span class="target-pill">${esc(pill)}</span>`;
    $('targetCoords').textContent = `RA ${Number(t.ra).toFixed(4)}° · Dec ${Number(t.dec).toFixed(4)}°`;
    $('searchRa').value = fmtNum(t.ra, 6);
    $('searchDec').value = fmtNum(t.dec, 6);
    $('dataMode').textContent = t.isDemo ? 'بيانات حقيقية · وضع تجريبي' : 'هدف مخصص · بيانات محلية';
    document.title = `${String(t.name).split(/\s[—−-]\s/)[0]} | Astro Changers`;
  }

  function toggleSciencePanel() {
    const demo = Boolean(state.target?.isDemo);
    $('scienceBody').hidden = !demo;
    $('scienceNA').hidden = demo;
  }

  function syncUrl() {
    try {
      const url = new URL(window.location.href);
      if (state.target.isDemo) url.searchParams.delete('q');
      else url.searchParams.set('q', state.target.source === 'coordinates' ? `${fmtNum(state.target.ra, 6)} ${fmtNum(state.target.dec, 6)}` : state.target.name);
      window.history.replaceState(null, '', url);
    } catch (_err) { /* file:// or sandboxed frames */ }
  }

  function targetFromResolved(r) {
    return { name: r.name, ra: Number(r.ra_deg), dec: Number(r.dec_deg), source: r.source, kind: r.kind, note: r.note };
  }

  // Single entry point: every image and panel on the page follows this target.
  async function applyTarget(target, opts = {}) {
    const token = ++state.targetToken;
    stopPlayback(); stopChannelPlayback();
    target.isDemo = angSepArcsec(target, state.demoTarget) <= 3;
    state.target = target;
    renderTargetHeader();
    $('targetQuery').value = target.source === 'coordinates' ? '' : target.name;
    prefillDiscovery();
    toggleSciencePanel();
    syncUrl();
    // Results that belong to the previous target must not stay on screen.
    state.searchRows = [];
    $('searchResultsBlock').hidden = true; $('downloadAllBtn').hidden = true;
    state.alignedPair = null; $('differenceResult').hidden = true;
    window.dispatchEvent(new CustomEvent('astro-target-resolved', {detail: {name: target.name, ra: target.ra, dec: target.dec, isDemo: target.isDemo, source: target.source}}));

    let located = { frames: [], known_frames: 0 };
    try {
      located = await api('/api/frames/locate', {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({ ra: target.ra, dec: target.dec, only_covering: false })
      });
    } catch (err) { toast(err.message, 'error'); }
    if (token !== state.targetToken) return; // a newer target replaced this one

    state.allFrames = located.frames || [];
    state.demoTouched = false;
    const covering = state.allFrames.filter(covers);
    state.showDemo = !covering.some(f => !f.is_demo); // real downloads hide the test data by default
    const visible = visibleFrames();
    state.currentIndex = 0;
    refreshFrames(state.showDemo ? visible[0]?.id : visible[visible.length - 1]?.id);

    const hidden = state.allFrames.length - covering.length;
    const bits = [`<b>${esc(target.name)}</b>`, `${covering.length} مشاهدة تغطي الموضع`];
    if (hidden > 0) bits.push(`أُخفيت ${hidden} مشاهدة محفوظة لا تغطيه`);
    if (target.kind) bits.push(esc(target.kind));
    showTargetStatus(`${bits.join(' · ')}${target.note ? `<small>${esc(target.note)}</small>` : ''}`, 'info');

    refreshCubeForTarget(token);
    if (opts.autoSearch && (!target.isDemo || covering.length < 2)) searchArchive(null, { silent: true });
  }

  async function submitTargetForm(event) {
    event.preventDefault();
    const query = $('targetQuery').value.trim();
    if (!query) return toast('اكتب اسم الجسم أو إحداثياته.', 'warn');
    const btn = $('targetGoBtn'); setBusy(btn, true, 'جارٍ تحديد الهدف...');
    try {
      const result = await api(`/api/resolve?q=${encodeURIComponent(query)}`);
      await applyTarget(targetFromResolved(result), { autoSearch: true });
      $('timeline').scrollIntoView({ behavior: 'smooth', block: 'start' });
    } catch (err) {
      showTargetStatus(esc(err.message), 'error');
      toast(err.message, 'error');
    } finally { setBusy(btn, false); }
  }

  async function loadTargetSuggestions() {
    try {
      const result = await api('/api/targets');
      state.knownTargets = result.targets || [];
      // Primary names plus aliases (M31, Andromeda, الشعرى...) so typing a few letters suggests them.
      $('targetSuggestions').innerHTML = state.knownTargets.flatMap((t) => [
        `<option value="${esc(t.name)}"></option>`,
        ...(t.aliases || []).map((a) => `<option value="${esc(a)}" label="${esc(t.name)}"></option>`),
      ]).join('');
      $('targetChips').innerHTML = state.knownTargets.slice(0, 8).map((t) =>
        `<button type="button" class="target-chip" data-target-name="${esc(t.name)}" title="${esc(t.kind)}">${esc(String(t.name).split(/\s[—−-]\s/)[0])}</button>`).join('');
      $('targetChips').querySelectorAll('[data-target-name]').forEach((chip) => chip.addEventListener('click', () => {
        $('targetQuery').value = chip.dataset.targetName;
        $('targetForm').requestSubmit();
      }));
    } catch (_err) { /* suggestions are optional */ }
  }

  // Editing RA/Dec by hand moves the whole page to those coordinates (debounced).
  let coordTimer = null;
  function onCoordsEdited() {
    window.clearTimeout(coordTimer);
    coordTimer = window.setTimeout(async () => {
      let coords;
      try { coords = selectedCoords(); } catch (err) { toast(err.message, 'warn'); return; }
      if (state.target && angSepArcsec(coords, state.target) <= 0.3) return;
      await applyTarget(customTarget(coords), { autoSearch: false });
    }, 450);
  }

  async function init() {
    loadTargetSuggestions();
    try {
      const result = await api('/api/demo');
      state.demoTarget = { name: result.target.name, ra: Number(result.target.ra_deg), dec: Number(result.target.dec_deg) };
      const firstLast = result.astrometry?.first_last || {};
      if (firstLast.observed_magnitude_arcsec != null) $('observedShift').textContent = `${Number(firstLast.observed_magnitude_arcsec).toFixed(2)}″`;
      if (firstLast.predicted_magnitude_arcsec != null) $('predictedShift').textContent = `${Number(firstLast.predicted_magnitude_arcsec).toFixed(2)}″`;
      if (firstLast.residual_E_N_arcsec?.length > 1) $('northResidual').textContent = `${Number(firstLast.residual_E_N_arcsec[1]) >= 0 ? '+' : ''}${Number(firstLast.residual_E_N_arcsec[1]).toFixed(2)}″`;
      makeMotionChart(result.astrometry);
    } catch (err) {
      toast(err.message, 'error');
    }
    const demo = { ...state.demoTarget, source: 'local', kind: 'قزم بني بارد', note: 'جسم معروف مستخدم كحالة اختبار؛ التحليل استكشافي وليس اكتشافًا.' };
    const initialQuery = new URLSearchParams(window.location.search).get('q');
    if (initialQuery) {
      try {
        const resolved = await api(`/api/resolve?q=${encodeURIComponent(initialQuery)}`);
        await applyTarget(targetFromResolved(resolved), { autoSearch: true });
      } catch (err) {
        toast(err.message, 'error');
        await applyTarget(demo, { autoSearch: false });
      }
    } else {
      await applyTarget(demo, { autoSearch: false });
    }
    await loadDiscoveries();
  }

  // Timeline viewer interactions.
  $('toggleDemoBtn').addEventListener('click',()=>{state.showDemo=!state.showDemo;state.demoTouched=true;stopPlayback();state.currentIndex=0;refreshFrames()});
  $('clearDownloadsBtn').addEventListener('click',clearDownloads);
  $('playBtn').addEventListener('click',togglePlayback);
  $('prevFrameBtn').addEventListener('click',()=>{stopPlayback();jumpFrame(state.currentIndex-1)});
  $('nextFrameBtn').addEventListener('click',()=>{stopPlayback();jumpFrame(state.currentIndex+1)});
  $('timelineSlider').addEventListener('input',e=>{stopPlayback();jumpFrame(Number(e.target.value))});
  $('playSpeed').addEventListener('change',()=>{if(state.playing)startPlayback()});
  $('brightnessSlider').addEventListener('input',()=>{const f=selectedFrame();if(f)$('mainFrameImage').style.filter=`brightness(${$('brightnessSlider').value}%) contrast(${$('contrastSlider').value}%)`});
  $('contrastSlider').addEventListener('input',()=>{const f=selectedFrame();if(f)$('mainFrameImage').style.filter=`brightness(${$('brightnessSlider').value}%) contrast(${$('contrastSlider').value}%)`});
  $('markerToggle').addEventListener('click',()=>{state.markerVisible=!state.markerVisible;renderExpectedMarker(selectedFrame());$('markerToggle').style.opacity=state.markerVisible?'1':'.55'});
  $('zoomInBtn').addEventListener('click',()=>{state.zoom=Math.min(2.8,state.zoom*1.18);renderFrame()});
  $('zoomOutBtn').addEventListener('click',()=>{state.zoom=Math.max(1,state.zoom/1.18);renderFrame()});
  $('resetZoomBtn').addEventListener('click',()=>{state.zoom=1;renderFrame()});
  $('fullscreenBtn').addEventListener('click',()=>{const el=$('viewerStage');if(document.fullscreenElement)document.exitFullscreen?.();else el.requestFullscreen?.()});
  window.addEventListener('resize',()=>{renderExpectedMarker(selectedFrame());placeChannelMarker()});

  // Search / download.
  $('searchForm').addEventListener('submit',searchArchive);
  $('targetForm').addEventListener('submit',submitTargetForm);
  $('downloadAllBtn').addEventListener('click',downloadAllObservations);
  $('channelImage').addEventListener('load',placeChannelMarker);
  $('searchRa').addEventListener('change',onCoordsEdited);
  $('searchDec').addEventListener('change',onCoordsEdited);
  $('discoveryObjectId').addEventListener('input',()=>{$('discoveryObjectId').dataset.auto='0'});
  $('cubeUploadForm').addEventListener('submit',uploadCube);
  $('searchCubesBtn').addEventListener('click',searchCubes);

  // Curtain comparison and image differencing.
  $('compareA').addEventListener('change',renderCurtain);
  $('compareB').addEventListener('change',renderCurtain);
  $('curtainSlider').addEventListener('input',()=>{
    const value=Number($('curtainSlider').value);
    $('curtainReveal').style.clipPath=`inset(0 ${100-value}% 0 0)`;
    $('curtainDivider').style.left=`${value}%`;
    $('curtainValue').textContent=`${value}%`;
  });
  $('alignBtn').addEventListener('click',alignCurrentPair);
  $('differenceBtn').addEventListener('click',runDifference);
  $('subtractZodi').addEventListener('change',()=>{state.alignedPair=null;$('differenceResult').hidden=true});

  // Spectral cube player.
  $('channelSlider').addEventListener('input',e=>updateChannel(Number(e.target.value)));
  $('prevChannelBtn').addEventListener('click',()=>{stopChannelPlayback();updateChannel(state.currentChannel-1)});
  $('nextChannelBtn').addEventListener('click',()=>{stopChannelPlayback();updateChannel(state.currentChannel+1)});
  $('playChannelsBtn').addEventListener('click',toggleChannelPlayback);

  // Team log.
  $('discoveryForm').addEventListener('submit',saveDiscovery);

  // Help modal.
  const modal=$('helpModal');
  $('helpBtn').addEventListener('click',()=>{modal.hidden=false});
  $('closeHelpBtn').addEventListener('click',()=>{modal.hidden=true});
  $('startUsingBtn').addEventListener('click',()=>{modal.hidden=true});
  modal.addEventListener('click',e=>{if(e.target===modal)modal.hidden=true});

  init();
})();
