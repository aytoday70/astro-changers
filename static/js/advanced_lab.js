(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const cache = { frames: [], detection: null, photometry: null, gaia: null, spectra: null, lightcurve: null, projects: [], activeProjectId: null, sky: null };
  const safe = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  async function request(url, options={}) {
    const r = await fetch(url, options);
    const data = await r.json().catch(() => ({}));
    if (!r.ok || data.status === 'error') throw new Error(data.message || `HTTP ${r.status}`);
    return data;
  }
  function toast(message, kind='info') {
    const host = $('toastStack'); if (!host) return;
    const el = document.createElement('div'); el.className = `toast ${kind === 'error' ? 'error' : kind === 'warn' ? 'warn' : ''}`;
    el.textContent = message; host.appendChild(el); setTimeout(() => el.remove(), 4800);
  }
  function busy(button, on, text) {
    if (!button) return;
    if (on) { button.dataset.oldHtml = button.innerHTML; button.disabled = true; button.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> ${safe(text || 'جارٍ التنفيذ...')}`; }
    else { button.disabled = false; if (button.dataset.oldHtml) button.innerHTML = button.dataset.oldHtml; delete button.dataset.oldHtml; }
  }
  function coordsFromInputs(raId='searchRa', decId='searchDec') {
    const ra = Number($(raId).value), dec = Number($(decId).value);
    if (!Number.isFinite(ra) || !Number.isFinite(dec) || ra < 0 || ra >= 360 || dec < -90 || dec > 90) throw new Error('إحداثيات RA/Dec غير صالحة.');
    return {ra, dec};
  }
  function frameId(id) { return $(id)?.value || cache.frames[0]?.id || ''; }
  function fillFrameSelect(id) {
    const el = $(id); if (!el) return;
    el.innerHTML = cache.frames.map(f => `<option value="${safe(f.id)}">${safe(f.date || f.id)} · ${safe(f.bandpass || f.detector || '')}</option>`).join('');
  }
  function selectSource(ra, dec, frame) {
    $('photometryRa').value = Number(ra).toFixed(7); $('photometryDec').value = Number(dec).toFixed(7);
    $('searchRa').value = Number(ra).toFixed(7); $('searchDec').value = Number(dec).toFixed(7);
    $('photometryFrame').value = frame;
    $('gaiaSummary').textContent = `تم اختيار RA ${Number(ra).toFixed(6)}°, Dec ${Number(dec).toFixed(6)}°. شغّل المطابقة عند الحاجة.`;
    $('skyCoordsLabel').textContent = `RA ${Number(ra).toFixed(5)}° · Dec ${Number(dec).toFixed(5)}°`;
    if (cache.sky?.gotoRaDec) cache.sky.gotoRaDec(Number(ra), Number(dec));
    toast('تم نقل إحداثيات المصدر إلى أدوات القياس والمطابقة.');
  }

  async function runDetection() {
    const btn = $('detectSourcesBtn');
    try {
      if (!frameId('detectFrame')) throw new Error('لا توجد مشاهدة FITS متاحة.');
      busy(btn, true, 'تحليل الصورة...');
      const data = await request('/api/analysis/detect', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({frame_id:frameId('detectFrame'), threshold_sigma:Number($('detectThreshold').value), max_sources:40})});
      cache.detection = data;
      $('detectionSummary').innerHTML = `<b>${data.count}</b> مصادر مرشحة · σ الخلفية = ${Number(data.background_sigma).toPrecision(4)} · ${safe(data.detector || '')} · ${safe(data.date || '')}`;
      $('detectionCaveat').textContent = data.caveat || '';
      $('sourceResults').innerHTML = data.sources.length ? data.sources.map(s => `<tr><td>${s.source_number}</td><td dir="ltr">${s.ra_deg.toFixed(6)}</td><td dir="ltr">${s.dec_deg.toFixed(6)}</td><td>${s.peak_snr.toFixed(1)}</td><td><button class="tiny-action" data-pick-source="${s.source_number}">قياس</button></td></tr>`).join('') : '<tr><td colspan="5" class="table-empty">لم تُكتشف قمم تتجاوز العتبة المحددة.</td></tr>';
      $('sourceResults').querySelectorAll('[data-pick-source]').forEach(b => b.addEventListener('click', () => { const s=data.sources.find(x=>x.source_number===Number(b.dataset.pickSource)); if(s) selectSource(s.ra_deg,s.dec_deg,data.frame_id); }));
      playTone('success'); toast(`اكتمل الكشف الأولي: ${data.count} مرشح`, 'info');
    } catch (e) { toast(e.message, 'error'); $('detectionSummary').textContent = e.message; }
    finally { busy(btn, false); }
  }

  async function runPhotometry() {
    const btn = $('runPhotometryBtn');
    try {
      const ra=Number($('photometryRa').value), dec=Number($('photometryDec').value), radius=Number($('apertureRadius').value);
      if (!Number.isFinite(ra)||ra<0||ra>=360||!Number.isFinite(dec)||dec< -90||dec>90) throw new Error('تحقق من الإحداثيات.');
      busy(btn,true,'قياس الفتحة...');
      const data=await request('/api/analysis/photometry',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({frame_id:frameId('photometryFrame'),ra,dec,radius_pixels:radius})});
      cache.photometry=data;
      const cells=[['Aperture sum',`${data.aperture_sum.toPrecision(5)} ${safe(data.bunit)}`],['S/N',data.snr==null?'—':data.snr.toFixed(2)],['Background',data.background_per_pixel.toPrecision(4)],['Position',`${data.x_pixel.toFixed(1)}, ${data.y_pixel.toFixed(1)}`]];
      if (data.flux_mjy_preliminary != null) cells[0][1]=`${data.flux_mjy_preliminary.toPrecision(5)} mJy*`;
      $('photometryResult').innerHTML=cells.map(([k,v])=>`<div><span>${k}</span><b>${v}</b></div>`).join('');
      $('photometryCaveat').textContent=data.caveat;
      $('saveMeasurementToProject').disabled=!cache.activeProjectId;
      playTone('success'); toast('اكتمل القياس الضوئي الأولي.');
    } catch(e) { toast(e.message,'error'); $('photometryCaveat').textContent=e.message; }
    finally { busy(btn,false); }
  }


  async function runLightcurve() {
    const btn=$('runLightcurveBtn');
    try {
      const ra=Number($('lightcurveRa').value),dec=Number($('lightcurveDec').value),radius=Number($('lightcurveRadius').value);
      if(!Number.isFinite(ra)||ra<0||ra>=360||!Number.isFinite(dec)||dec< -90||dec>90)throw new Error('إحداثيات غير صالحة.');
      busy(btn,true,'قياس الحقب...');
      const data=await request('/api/analysis/lightcurve',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ra,dec,radius_pixels:radius})});cache.lightcurve=data;
      const useMjy=data.records.some(r=>r.flux_mjy_preliminary!=null);
      const values=data.records.map(r=>useMjy?r.flux_mjy_preliminary:r.aperture_sum);
      $('lightcurveEmpty').hidden=true;
      if(window.Chart){if(window.lightcurveChartObj)window.lightcurveChartObj.destroy();window.lightcurveChartObj=new Chart($('lightcurveChart').getContext('2d'),{type:'line',data:{labels:data.records.map(r=>r.date||r.frame_id),datasets:[{label:useMjy?'Preliminary aperture flux (mJy)':'Aperture sum (image units)',data:values,borderColor:'#ffc36b',backgroundColor:'rgba(255,195,107,.12)',fill:true,tension:.16,pointRadius:4,pointHoverRadius:6,borderWidth:2}]},options:{responsive:true,maintainAspectRatio:false,plugins:{legend:{labels:{color:'#d5e2f0',font:{size:9}}}},scales:{x:{ticks:{color:'#8da2bb',maxTicksLimit:8},grid:{color:'rgba(130,156,190,.08)'}},y:{ticks:{color:'#8da2bb'},grid:{color:'rgba(130,156,190,.08)'}}}}});}
      $('lightcurveSummary').textContent=`${data.count} قياسات ناجحة · ${data.skipped.length} مشاهدة مستبعدة. ${data.metric}`;
      $('lightcurveCaveat').textContent=data.caveat;
      toast('اكتمل التحليل الزمني عبر المشاهدات.');
    }catch(e){$('lightcurveSummary').textContent=e.message;toast(e.message,'error');}
    finally{busy(btn,false);}
  }

  async function runGaia() {
    const btn=$('gaiaSearchBtn');
    try {
      busy(btn,true,'الاتصال بـ Gaia...');
      const {ra,dec}=coordsFromInputs();
      const data=await request('/api/catalog/gaia',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ra,dec,radius_arcsec:Number($('gaiaRadius').value)})});
      cache.gaia=data;
      $('gaiaSummary').textContent=`${data.count} مطابقة من Gaia DR3 ضمن ${data.radius_arcsec} ثانية قوسية.`;
      $('gaiaResults').innerHTML=data.matches.length?data.matches.slice(0,30).map(m=>`<tr><td class="mono">${safe(m.source_id)}</td><td>${m.separation_arcsec.toFixed(3)}</td><td>${m.g_mag==null?'—':m.g_mag.toFixed(2)}</td><td>${m.pmra_mas_yr==null?'—':m.pmra_mas_yr.toFixed(2)}</td></tr>`).join(''):'<tr><td colspan="4" class="table-empty">لم تُعثر على مطابقات ضمن النطاق.</td></tr>';
      toast('اكتمل استعلام Gaia DR3.');
    } catch(e) { $('gaiaSummary').textContent=e.message; toast(e.message,'error'); }
    finally { busy(btn,false); }
  }

  async function compareSpectra() {
    const btn=$('compareSpectraBtn');
    try {
      if (!window.astroCubeId) throw new Error('حمّل مكعب SPHEREx أولًا من قسم المكعب الطيفي.');
      busy(btn,true,'استخراج الطيفين...');
      const payloadA={cube_id:window.astroCubeId,ra:Number($('spectrumRaA').value),dec:Number($('spectrumDecA').value)};
      const payloadB={cube_id:window.astroCubeId,ra:Number($('spectrumRaB').value),dec:Number($('spectrumDecB').value)};
      const [a,b]=await Promise.all([request('/api/cubes/spectrum',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payloadA)}),request('/api/cubes/spectrum',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payloadB)})]);
      cache.spectra={a,b};
      const labels=a.channels.map(c=>c.wavelength_um==null?String(c.channel):Number(c.wavelength_um).toFixed(3));
      const toVals=spec=>spec.channels.map(c=>c.flux_mjy_sr==null?null:c.flux_mjy_sr);
      $('spectrumCompareEmpty').hidden=true;
      if (window.Chart) {
        if (window.spectrumCompareChartObj) window.spectrumCompareChartObj.destroy();
        window.spectrumCompareChartObj=new Chart($('spectrumCompareChart').getContext('2d'),{type:'line',data:{labels,datasets:[{label:'Point A',data:toVals(a),borderColor:'#63d8f2',backgroundColor:'rgba(99,216,242,.08)',pointRadius:1.5,borderWidth:2,spanGaps:false},{label:'Point B',data:toVals(b),borderColor:'#ffbd67',backgroundColor:'rgba(255,189,103,.08)',pointRadius:1.5,borderWidth:2,spanGaps:false}]},options:{responsive:true,maintainAspectRatio:false,interaction:{mode:'index',intersect:false},plugins:{legend:{labels:{color:'#c8d6e9',font:{size:10}}}},scales:{x:{ticks:{color:'#8ba0b8',maxTicksLimit:8},grid:{color:'rgba(130,156,190,.08)'}},y:{ticks:{color:'#8ba0b8'},grid:{color:'rgba(130,156,190,.08)'}}}}});
      }
      $('spectrumCompareNote').textContent=`A: (${a.pixel_x.toFixed(1)}, ${a.pixel_y.toFixed(1)}) · B: (${b.pixel_x.toFixed(1)}, ${b.pixel_y.toFixed(1)}). ${a.note}`;
      toast('تم استخراج الطيفين للمقارنة.');
    } catch(e) { $('spectrumCompareNote').textContent=e.message; toast(e.message,'error'); }
    finally { busy(btn,false); }
  }

  function renderProjects() {
    const host=$('projectsList');
    if (!cache.projects.length) { host.innerHTML='<div class="table-empty">لا توجد مشاريع محفوظة. أنشئ أول مشروع للفريق.</div>'; return; }
    host.innerHTML=cache.projects.map(p=>`<div class="project-item ${p.id===cache.activeProjectId?'active':''}"><button class="project-pick" data-project-pick="${safe(p.id)}"><b>${safe(p.title)}</b><small>${safe(p.description||'بدون وصف')} · ${p.entries?.length||0} مدخل</small></button><button class="project-delete" title="حذف المشروع" data-project-delete="${safe(p.id)}"><i class="fa-solid fa-trash"></i></button></div>`).join('');
    host.querySelectorAll('[data-project-pick]').forEach(b=>b.addEventListener('click',()=>{cache.activeProjectId=b.dataset.projectPick;renderProjects();$('saveMeasurementToProject').disabled=!cache.photometry;toast('تم اختيار المشروع النشط.');}));
    host.querySelectorAll('[data-project-delete]').forEach(b=>b.addEventListener('click',async()=>{if(!confirm('حذف المشروع وكل مداخل سجله؟'))return;try{await request(`/api/projects/${encodeURIComponent(b.dataset.projectDelete)}`,{method:'DELETE'});cache.projects=cache.projects.filter(p=>p.id!==b.dataset.projectDelete);if(cache.activeProjectId===b.dataset.projectDelete)cache.activeProjectId=null;renderProjects();}catch(e){toast(e.message,'error');}}));
  }
  async function loadProjects() { try {const d=await request('/api/projects');cache.projects=d.projects||[];if(!cache.activeProjectId&&cache.projects[0])cache.activeProjectId=cache.projects[0].id;renderProjects();}catch(e){$('projectsList').textContent=e.message;} }
  async function createProject(ev) {
    ev.preventDefault(); const btn=$('projectForm').querySelector('button[type="submit"]');
    try {busy(btn,true,'إنشاء مساحة العمل...');const d=await request('/api/projects',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:$('projectTitle').value,description:$('projectDescription').value,...coordsFromInputs()})});cache.projects.unshift(d.project);cache.activeProjectId=d.project.id;$('projectForm').reset();renderProjects();$('saveMeasurementToProject').disabled=!cache.photometry;toast('تم إنشاء المشروع على الخادم.');}
    catch(e){toast(e.message,'error');}finally{busy(btn,false);}
  }
  async function saveMeasurementToProject() {
    if(!cache.activeProjectId||!cache.photometry)return;
    try {const p=cache.photometry;const d=await request(`/api/projects/${encodeURIComponent(cache.activeProjectId)}/entries`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind:'aperture_photometry',title:`Photometry · ${p.frame_id}`,content:p})});const existing=cache.projects.find(x=>x.id===cache.activeProjectId);if(existing)existing.entries=d.project.entries;renderProjects();toast('تم حفظ القياس في سجل المشروع.');}
    catch(e){toast(e.message,'error');}
  }
  function reportPayload() { return {generated_at:new Date().toISOString(),platform:'Astro Changers SPHEREx Research Workspace v0.5',current_target:{ra_deg:Number($('searchRa').value),dec_deg:Number($('searchDec').value)},frames:cache.frames.map(f=>({id:f.id,date:f.date,detector:f.detector,bandpass:f.bandpass})),source_detection:cache.detection,aperture_photometry:cache.photometry,gaia_crossmatch:cache.gaia,lightcurve:cache.lightcurve,spectral_comparison:cache.spectra,projects:cache.projects,scientific_notice:'النتائج الأولية ليست اكتشافًا مؤكدًا. راجع المعايرة وPSF وFLAGS وأخطاء القياس.'}; }
  function downloadBlob(name, content, type) { const url=URL.createObjectURL(new Blob([content],{type}));const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000); }
  function exportJSON() { downloadBlob('astro-changers-research-report.json',JSON.stringify(reportPayload(),null,2),'application/json;charset=utf-8'); }
  function exportHTML() {
    const p=reportPayload(); const sections=[['Source detection',p.source_detection],['Aperture photometry',p.aperture_photometry],['Gaia DR3 crossmatch',p.gaia_crossmatch],['Spectrum comparison',p.spectral_comparison]];
    const details=sections.map(([name,obj])=>`<h2>${name}</h2><pre>${safe(obj?JSON.stringify(obj,null,2):'No result recorded')}</pre>`).join('');
    const html=`<!doctype html><html lang="en"><meta charset="utf-8"><title>Astro Changers Research Report</title><style>body{font:14px Arial,sans-serif;max-width:980px;margin:40px auto;padding:0 24px;color:#172033;line-height:1.6}h1{color:#173e68}h2{border-bottom:1px solid #ccd5e0;padding-bottom:6px;margin-top:32px}pre{white-space:pre-wrap;word-break:break-word;background:#f3f6fa;border:1px solid #d9e1ea;border-radius:8px;padding:14px;font-size:11px}.warn{padding:12px;background:#fff3dc;border:1px solid #ecd29a;border-radius:8px}@media print{button{display:none}body{margin:0}}</style><body><h1>ASTRO CHANGERS</h1><h3>SPHEREx Research Report · v0.5</h3><p>Generated ${safe(p.generated_at)}</p><div class="warn">${safe(p.scientific_notice)}</div><h2>Observation frames</h2><pre>${safe(JSON.stringify(p.frames,null,2))}</pre>${details}<button onclick="window.print()">Print / Save as PDF</button></body></html>`;
    downloadBlob('astro-changers-research-report.html',html,'text/html;charset=utf-8');
  }

  // Original, user-activated synthesized ambience and UI pings; no third-party recording is bundled.
  const sound={enabled:false,ctx:null,osc:[],master:null};
  function ensureAudio() { if(!sound.ctx){const C=window.AudioContext||window.webkitAudioContext;if(!C)return false;sound.ctx=new C();sound.master=sound.ctx.createGain();sound.master.gain.value=.05;sound.master.connect(sound.ctx.destination);}return true; }
  function startAmbient() {
    if(!ensureAudio())return;const c=sound.ctx;c.resume();
    [110,164.81,220].forEach((freq,i)=>{const o=c.createOscillator(),g=c.createGain(),lfo=c.createOscillator(),lg=c.createGain();o.type='sine';o.frequency.value=freq;lfo.frequency.value=.06+i*.025;lg.gain.value=2+i*.7;lfo.connect(lg);lg.connect(o.frequency);g.gain.value=.018/(i+1);o.connect(g);g.connect(sound.master);o.start();lfo.start();sound.osc.push(o,lfo);});
    const button=$('soundToggle');button.innerHTML='<i class="fa-solid fa-volume-high"></i><span>الصوت: يعمل</span>';button.setAttribute('aria-pressed','true');
  }
  function stopAmbient() { sound.osc.forEach(o=>{try{o.stop();}catch(_){}});sound.osc=[];const b=$('soundToggle');b.innerHTML='<i class="fa-solid fa-volume-xmark"></i><span>الصوت: مغلق</span>';b.setAttribute('aria-pressed','false'); }
  function playTone(kind='click') {
    if(!sound.enabled||!ensureAudio())return;const c=sound.ctx,t=c.currentTime;
    const map={click:[520,640,.09,'sine'],success:[660,880,.2,'sine'],error:[180,120,.22,'sawtooth'],scan:[300,1100,.28,'triangle'],blip:[880,880,.06,'sine'],open:[400,800,.18,'triangle']};
    const [f0,f1,d,type]=map[kind]||map.click;const o=c.createOscillator(),g=c.createGain();o.type=type;
    o.frequency.setValueAtTime(f0,t);o.frequency.exponentialRampToValueAtTime(f1,t+d*.7);
    g.gain.setValueAtTime(.0001,t);g.gain.exponentialRampToValueAtTime(kind==='error'?.03:.05,t+.015);g.gain.exponentialRampToValueAtTime(.0001,t+d);
    o.connect(g);g.connect(sound.master);o.start(t);o.stop(t+d+.02);
  }
  function toggleSound(){sound.enabled=!sound.enabled;if(sound.enabled){startAmbient();playTone('success');}else stopAmbient();}

  function initSky() {
    const target='133.7588 -7.2422';
    try {
      if(window.A?.aladin){cache.sky=A.aladin('#aladinLite',{survey:'P/DSS2/color',fov:0.18,target,showReticle:true,showZoomControl:true,showFullscreenControl:false});}
      else $('aladinLite').innerHTML='<div class="sky-loading">تعذر تحميل خدمة الخريطة الخارجية. يمكنك استخدام أداة Gaia وIRSA بالإحداثيات.</div>';
    } catch(e) {$('aladinLite').innerHTML=`<div class="sky-loading">تعذر فتح الخريطة: ${safe(e.message)}</div>`;}
  }

  async function init() {
    try {const d=await request('/api/demo');cache.frames=d.frames||[];fillFrameSelect('detectFrame');fillFrameSelect('photometryFrame');}catch(e){toast(e.message,'error');}
    // Keep analysis selectors synchronized with every downloaded archive frame.
    window.addEventListener('astro-frames-updated', async (event) => {
      if (Array.isArray(event.detail?.frames)) cache.frames = event.detail.frames;
      else { try { const latest = await request('/api/frames'); cache.frames = latest.frames || []; } catch (_) {} }
      fillFrameSelect('detectFrame'); fillFrameSelect('photometryFrame');
    });
    window.addEventListener('astro-target-resolved', (event) => {
      const target = event.detail || {};
      if (!Number.isFinite(Number(target.ra)) || !Number.isFinite(Number(target.dec))) return;
      $('photometryRa').value = Number(target.ra).toFixed(8); $('photometryDec').value = Number(target.dec).toFixed(8);
      $('lightcurveRa').value = Number(target.ra).toFixed(8); $('lightcurveDec').value = Number(target.dec).toFixed(8);
      $('spectrumRaA').value = Number(target.ra).toFixed(8); $('spectrumDecA').value = Number(target.dec).toFixed(8);
      $('skyCoordsLabel').textContent = `RA ${Number(target.ra).toFixed(5)}° · Dec ${Number(target.dec).toFixed(5)}°`;
      if (cache.sky?.gotoRaDec) cache.sky.gotoRaDec(Number(target.ra), Number(target.dec));
    });
    await loadProjects();initSky();
    $('detectSourcesBtn').addEventListener('click',runDetection);
    $('runPhotometryBtn').addEventListener('click',runPhotometry);
    $('gaiaSearchBtn').addEventListener('click',runGaia);
    $('runLightcurveBtn').addEventListener('click',runLightcurve);
    $('compareSpectraBtn').addEventListener('click',compareSpectra);
    $('projectForm').addEventListener('submit',createProject);
    $('saveMeasurementToProject').addEventListener('click',saveMeasurementToProject);
    $('exportJsonReport').addEventListener('click',exportJSON);
    $('exportHtmlReport').addEventListener('click',exportHTML);
    $('soundToggle').addEventListener('click',toggleSound);
    $('syncSkyBtn').addEventListener('click',()=>{try{const c=coordsFromInputs();if(cache.sky?.gotoRaDec)cache.sky.gotoRaDec(c.ra,c.dec);$('skyCoordsLabel').textContent=`RA ${c.ra.toFixed(5)}° · Dec ${c.dec.toFixed(5)}°`;}catch(e){toast(e.message,'error');}});
    $('copyCoordsToGaia').addEventListener('click',()=>{try{coordsFromInputs();$('gaiaSummary').textContent=`سيتم البحث حول RA ${$('searchRa').value}°, Dec ${$('searchDec').value}°.`;}catch(e){toast(e.message,'error');}});
    $('searchRa').addEventListener('change',()=>{try{const c=coordsFromInputs();$('photometryRa').value=c.ra;$('photometryDec').value=c.dec;$('lightcurveRa').value=c.ra;$('lightcurveDec').value=c.dec;$('skyCoordsLabel').textContent=`RA ${c.ra.toFixed(5)}° · Dec ${c.dec.toFixed(5)}°`;if(cache.sky?.gotoRaDec)cache.sky.gotoRaDec(c.ra,c.dec);}catch(_){}});
    $('searchDec').addEventListener('change',()=>{try{const c=coordsFromInputs();$('photometryRa').value=c.ra;$('photometryDec').value=c.dec;$('lightcurveRa').value=c.ra;$('lightcurveDec').value=c.dec;$('skyCoordsLabel').textContent=`RA ${c.ra.toFixed(5)}° · Dec ${c.dec.toFixed(5)}°`;if(cache.sky?.gotoRaDec)cache.sky.gotoRaDec(c.ra,c.dec);}catch(_){}});
  }
  window.AstroSound={play:playTone,isOn:()=>sound.enabled};
  window.AstroEvidence=cache;
  document.addEventListener('DOMContentLoaded',init);
  window.addEventListener('astro-cube-loaded',e=>{window.astroCubeId=e.detail?.cubeId||window.astroCubeId;});
})();
