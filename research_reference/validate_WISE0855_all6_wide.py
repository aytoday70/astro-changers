#!/usr/bin/env python3
"""Astro Changers | six-epoch wide-field relative astrometry (research QC).

Usage:
  python -m pip install numpy scipy matplotlib
  python validate_WISE0855_all6_wide.py --zip WISE0855_all_D6_wide_cutouts.zip

Keep this script alongside wise0855_timeline_motion.py,
WISE0855_astrometric_validation.py, and validate_WISE0855_wide.py.

CAUTION: target PSF fits are initiated near the predicted moving-object track,
none of the field references are Gaia-identified, the spacecraft parallax is
not included, and chromatic blends/systematics are not modeled. This test is
NOT an independent source-identification confirmation.
"""
from __future__ import annotations
import argparse, csv, json, math, tempfile, zipfile
from pathlib import Path
import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from wise0855_timeline_motion import load_hdus, image_from, pixel_to_sky, analyze_epoch
from WISE0855_astrometric_validation import psf_fit_control, sky_offset, simbad_geocentric
from validate_WISE0855_wide import candidate_peaks


def load_archive(p:Path, work:Path):
    with zipfile.ZipFile(p) as z:
        names={}
        for member in z.infolist():
            name=Path(member.filename).name
            if name != member.filename or not name or name in names:
                raise ValueError('Unsafe or duplicate file in ZIP')
            names[name]=member
            if name.endswith(('.fits', '.json')):
                (work/name).write_bytes(z.read(member))
        if 'manifest.json' not in names:
            raise ValueError('Missing manifest.json')
        manifest=json.loads((work/'manifest.json').read_text(encoding='utf-8'))
        if not manifest.get('complete') or manifest.get('successful_observations') != 6:
            raise ValueError('Manifest does not confirm six successful downloads')
    fitsfiles=sorted(work.glob('*_D6_*arcmin.fits'), key=lambda q: json.loads(q.with_suffix('.json').read_text())['mjd'])
    if len(fitsfiles)!=6:raise ValueError(f'Expected exactly six D6 FITS: found {len(fitsfiles)}')
    data=[];seen=set()
    for q in fitsfiles:
        meta=json.loads(q.with_suffix('.json').read_text(encoding='utf-8'))
        if meta['obs_id'] in seen:raise ValueError('Duplicate obs_id')
        seen.add(meta['obs_id'])
        hdus=load_hdus(q)
        im,h=image_from(q,hdus,'IMAGE')
        var,_=image_from(q,hdus,'VARIANCE')
        flags,_=image_from(q,hdus,'FLAGS')
        zodi,_=image_from(q,hdus,'ZODI')
        assert im.shape==var.shape==flags.shape==zodi.shape
        if h.get('FINAST') != 0 or meta['detector'] != 'SPHEREx-D6':
            raise ValueError('FINAST nonzero or detector mismatch')
        x,y=map(float,meta['target_native_pixel_xy'])
        if not (4<x<im.shape[1]-5 and 4<y<im.shape[0]-5):
            raise ValueError('Predicted target too close to edge')
        data.append(dict(path=q,meta=meta,header=h,image=im,variance=var,flags=flags,zodi=zodi))
    return data


def measure_references(data):
    peaks=candidate_peaks(data[0])
    allrefs=[]
    for j,(px,py) in enumerate(peaks,1):
        ra,dec=pixel_to_sky(data[0]['header'],px,py)
        ra,dec=float(ra),float(dec)
        entry=dict(id=f'C{j:02}', pixel_first=[int(px),int(py)],ra_deg=ra,dec_deg=dec,per_epoch=[])
        for d in data:
            try:
                fit=psf_fit_control(d['path'],ra,dec)
                obs=dict(snr=float(fit['snr']),chi2red=float(fit['chi2red']),
                    measured_ra=float(fit['ra']), measured_dec=float(fit['dec']),
                    centroid_error_east_north_arcsec=np.sqrt(np.diag(fit['cov_arcsec2'])).tolist())
            except Exception as exc:
                obs={'error':str(exc)}
            entry['per_epoch'].append(obs)
        allrefs.append(entry)
    base_good=[]
    for r in allrefs:
        v=r['per_epoch'][0]
        # Baseline needs clean confident centroids, but χ² 4 allows slight ePSF mismatch.
        if 'error' not in v and v['snr']>=8 and v['chi2red']<4:
            base_good.append(r)
    if len(base_good)<6:raise RuntimeError('Too few strong reference candidates')
    for r in allrefs:
        for i in range(6):
            vi=r['per_epoch'][i];v0=r['per_epoch'][0]
            if 'error' in vi or 'error' in v0:continue
            vi['shift_from_first_arcsec']=sky_offset(vi['measured_ra'],vi['measured_dec'],v0['measured_ra'],v0['measured_dec']).tolist()
    registration=[]
    for i,d in enumerate(data):
        c=[]
        for r in base_good:
            v=r['per_epoch'][i]
            if 'error' in v or v['snr']<7 or v['chi2red']>=4:continue
            c.append((r,v,np.asarray(v['shift_from_first_arcsec'],float)))
        if len(c)<5:raise RuntimeError(f'Not enough references in {d["meta"]["obs_id"]}: {len(c)}')
        shifts=np.array([z[2] for z in c])
        median=np.median(shifts,axis=0)
        keep=np.linalg.norm(shifts-median,axis=1)<2.0
        accepted=[c[j] for j in range(len(c)) if keep[j]]
        if len(accepted)<5:raise RuntimeError(f'Not enough inlier references in {d["meta"]["obs_id"]}: {len(accepted)}')
        for r,_,_ in accepted:
            r['per_epoch'][i]['accepted_for_registration']=True
        accepted_shifts=np.array([z[2] for z in accepted])
        shift=np.median(accepted_shifts,axis=0)
        scatter=np.std(accepted_shifts-shift,axis=0,ddof=1) if i else np.zeros(2)
        # Scatter as a conservative registration diagnostic; it is NOT an absolute astrometric uncertainty.
        X=np.array([[1,(r['pixel_first'][0]-58)/58,(r['pixel_first'][1]-58)/58] for r,_,_ in accepted],float)
        if len(accepted)>=6:
            aff=np.linalg.lstsq(X,accepted_shifts,rcond=None)[0]
            x0,y0=data[0]['meta']['target_native_pixel_xy']
            a=np.array([1,(x0-58)/58,(y0-58)/58])@aff
        else:a=shift.copy()
        registration.append(dict(date=d['meta']['observation_utc'][:10],obs_id=d['meta']['obs_id'],
            n_seeded=len(c),n_good=len(accepted),reference_ids=[r['id'] for r,_,_ in accepted],
            median_shift_arcsec=shift.tolist(),scatter_arcsec=scatter.tolist(),
            affine_at_target_arcsec=a.tolist(),affine_minus_median_arcsec=float(np.linalg.norm(a-shift))))
    return allrefs,registration


def model_stats(measured,pred,variances,floor):
    cov=variances+float(floor)**2*np.eye(2)[None,:,:]
    inv=np.linalg.inv(cov)
    def calc(template):
        u=np.linalg.solve(inv.sum(axis=0),np.einsum('nij,nj->i',inv,measured-template))
        res=measured-template-u
        return dict(chi2=float(np.einsum('ni,nij,nj->',res,inv,res)),mean_offset_arcsec=u.tolist(),
                    residual_arcsec=res.tolist())
    move=calc(pred)
    stat=calc(np.zeros_like(pred))
    # Fit a continuous multiplier of the expected 2D track; for diagnostics only.
    Sinv=inv.sum(axis=0);from_z=np.linalg.solve(Sinv,np.einsum('nij,nj->i',inv,measured))
    pred_z=np.linalg.solve(Sinv,np.einsum('nij,nj->i',inv,pred))
    Y=measured-from_z;P=pred-pred_z
    den=float(np.einsum('ni,nij,nj->',P,inv,P))
    slope=float(np.einsum('ni,nij,nj->',P,inv,Y)/den)
    slope_sigma=math.sqrt(1/den)
    return {'floor_arcsec':floor,'static_chi2':stat['chi2'],'moving_chi2':move['chi2'],
            'delta_chi2_static_minus_moving':stat['chi2']-move['chi2'],
            'dof_each':2*len(measured)-2,'motion_multiplier':slope,'motion_multiplier_formal_sigma':slope_sigma,
            'moving_model_residuals_east_north_arcsec':move['residual_arcsec']}


def analyze(data,reg):
    target=[analyze_epoch(d['path']) for d in data]
    predcoords=np.array([simbad_geocentric(t['mjd']) for t in target])
    pra,pdec=predcoords[0]
    observed=np.array([sky_offset(t['free_ra_deg'],t['free_dec_deg'],pra,pdec) for t in target]);
    predicted=np.array([sky_offset(r,d,pra,pdec) for r,d in predcoords]);
    shift=np.array([r['median_shift_arcsec'] for r in reg]);
    corrected=observed-shift
    # Covariance is conditional PSF-fit uncertainty, plus per-epoch field-reference scatter.
    # Does NOT capture wavelength-dependent blends, reference proper motions, or exact spacecraft parallax.
    formal=np.array([t['formal_sky_covariance_arcsec2'] for t in target]);
    scatter=np.array([r['scatter_arcsec'] for r in reg]);
    cov=formal+np.array([np.diag(s*s) for s in scatter]);
    stats=[model_stats(corrected,predicted,cov,floor) for floor in (0,0.5,1.0,2.0)];
    actual=corrected[-1]-corrected[0];estimated=predicted[-1]-predicted[0]
    rows=[]
    for i,t in enumerate(target):
        rows.append(dict(date=t['date'][:10],obs_id=t['obs_id'],fits=data[i]['path'].name,
            size_px=f'{data[i]["image"].shape[1]}x{data[i]["image"].shape[0]}',
            wavelength_zone_um=t['cwave_zone_um'],forced_snr_nominal=t['forced_snr'],
            free_chi2red=t['free_chi2red'],reference_count=reg[i]['n_good'],
            shift_E_arcsec=shift[i,0],shift_N_arcsec=shift[i,1],ref_scatter_E_arcsec=scatter[i,0],ref_scatter_N_arcsec=scatter[i,1],
            observed_registered_E_arcsec=corrected[i,0],observed_registered_N_arcsec=corrected[i,1],
            predicted_E_arcsec=predicted[i,0],predicted_N_arcsec=predicted[i,1],
            position_offset_E_arcsec=corrected[i,0]-predicted[i,0],position_offset_N_arcsec=corrected[i,1]-predicted[i,1],
            formal_sigma_E_arcsec=t['formal_east_1s_arcsec'],formal_sigma_N_arcsec=t['formal_north_1s_arcsec']))
    return {'rows':rows,'references_registration':reg,'reference_seed_count':len(set(x for regrow in reg for x in regrow['reference_ids'])),
        'first_last':{'observed_registered_E_N_arcsec':actual.tolist(),
                      'predicted_geocentric_E_N_arcsec':estimated.tolist(),
                      'residual_E_N_arcsec':(actual-estimated).tolist(),
                      'observed_magnitude_arcsec':float(np.linalg.norm(actual)),
                      'predicted_magnitude_arcsec':float(np.linalg.norm(estimated))},
        'hypotheses':stats,'prediction':{'method':'SIMBAD J2000 + linear proper motion + approximate geocentric parallax',
          'spacecraft_parallax_included':False},
        'caveats':['Prediction-centered fits; not independent blind detection',
                   'Field stars unverified against Gaia; reference sources may have their own motion',
                   'Different wavelengths and blending bias target centroid',
                   'Uncalibrated systematic uncertainties, geometric distortions and spacecraft parallax',
                   'Reference scatter used as conservative diagnostic, not a complete uncertainty model']}


def create_plot(out,analysis):
    rows=analysis['rows'];dates=[r['date'] for r in rows]
    obs=np.array([[r['observed_registered_E_arcsec'],r['observed_registered_N_arcsec']] for r in rows]);
    pre=np.array([[r['predicted_E_arcsec'],r['predicted_N_arcsec']] for r in rows]);
    fig,(ax,bx,cx)=plt.subplots(1,3,figsize=(17,5.5),gridspec_kw=dict(width_ratios=[1.4,1.1,1.1]))
    colors=plt.cm.viridis(np.linspace(0,1,6))
    ax.plot(pre[:,0],pre[:,1],'k--',alpha=.6,label='Catalog model (geocentric approx.)')
    for i,(o,p,r) in enumerate(zip(obs,pre,rows)):
        ax.plot(p[0],p[1],marker='+',ms=12,mew=2,color=colors[i]);ax.plot(o[0],o[1],'o',color=colors[i],ms=7)
        ax.plot([o[0],p[0]],[o[1],p[1]],color=colors[i],alpha=.5)
        ax.annotate(dates[i][2:],o,xytext=(5,7),textcoords='offset points',fontsize=8)
    ax.plot([],[],'k+',label='Predicted');ax.plot([],[],'ko',label='PSF-fit (prediction seeded)')
    ax.set(title='Relative sky positions',xlabel='East (arcsec)',ylabel='North (arcsec)');ax.grid(alpha=.2);ax.axis('equal');ax.legend(fontsize=8)
    tt=np.arange(len(rows));res=obs-pre;center=np.median(res,axis=0)
    bx.plot(tt,res[:,0]-center[0],'o-',label='East residual');bx.plot(tt,res[:,1]-center[1],'s-',label='North residual')
    bx.axhline(0,color='grey',lw=.7);bx.set_xticks(tt, [d[5:] for d in dates],rotation=45,ha='right');bx.set(ylabel='Residual to model, common offset removed (arcsec)',title='Epoch-by-epoch residuals');bx.legend(fontsize=8);bx.grid(alpha=.2)
    for i,r in enumerate(rows):
        cx.scatter(i,r['reference_count'],marker='o',color=colors[i]);
    cx.plot(tt,[r['reference_count'] for r in rows],color='grey',lw=1)
    cx.set_xticks(tt,[d[5:] for d in dates],rotation=45,ha='right');cx.set_ylim(0,13)
    cx.set(ylabel='Inlier reference count',title='Registration reference coverage');cx.grid(alpha=.2)
    fig.suptitle('Astro Changers | SPHEREx DR1 D6 wide-field 6-epoch QC — NOT confirmed ID',fontsize=13)
    fig.tight_layout();fig.savefig(out,dpi=180);plt.close(fig)


def write_outputs(result,refs,outdir):
    outdir.mkdir(parents=True,exist_ok=True)
    rows=result['rows'];cols=list(rows[0]);
    with (outdir/'WISE0855_all6_epochs.csv').open('w',newline='',encoding='utf-8-sig') as f:
        w=csv.DictWriter(f,fieldnames=cols);w.writeheader();w.writerows(rows)
    with (outdir/'WISE0855_all6_references.csv').open('w',newline='',encoding='utf-8-sig') as f:
        cols2=['reference_id','reference_ra_deg','reference_dec_deg','date','snr','chi2red','accepted','shift_east_arcsec','shift_north_arcsec']
        w=csv.DictWriter(f,fieldnames=cols2);w.writeheader()
        for r in refs:
            for row,rr in zip(rows,r['per_epoch']):
                off=rr.get('shift_from_first_arcsec',[None,None]);w.writerow(dict(reference_id=r['id'],reference_ra_deg=r['ra_deg'],reference_dec_deg=r['dec_deg'],date=row['date'],snr=rr.get('snr'),chi2red=rr.get('chi2red'),accepted=rr.get('accepted_for_registration',False),shift_east_arcsec=off[0],shift_north_arcsec=off[1]))
    (outdir/'WISE0855_all6_results.json').write_text(json.dumps({'status':'EXPLORATORY, WISE 0855 identification NOT independently confirmed','analysis':result,'reference_fits':refs},indent=2,ensure_ascii=False),encoding='utf-8')
    create_plot(outdir/'WISE0855_all6_astrometry.png',result)
    f=result['first_last'];s=result['hypotheses'];
    table='\n'.join(f"| {r['date']} | {r['wavelength_zone_um']:.3f} | {r['forced_snr_nominal']:.2f} | {r['reference_count']} | {r['position_offset_E_arcsec']:+.2f} | {r['position_offset_N_arcsec']:+.2f} |" for r in rows)
    text=f'''# WISE 0855 — SPHEREx DR1 D6 six-epoch wide-field astrometry QC

**Status: EXPLORATORY, not a confirmed source identification.**

## Input
Six publicly released DR1 D6 FITS cutouts (2025-05-05 through 2026-05-08). Five 117×117-pixel frames and one 97×97-pixel frame (2026-04-30). All six have `FINAST = 0`.

## Method
- Source candidate peaks selected from first wide image, outside an 8-pixel exclusion circle around WISE 0855's projected position.
- Fit local effective PSF centroids independently in each epoch at the same fixed sky locations; accept reference matches with baseline SNR≥8 and reduced χ² < 4 and epoch SNR≥7 and reduced χ² < 4; reject reference shifts >2 arcsec from epoch median.
- Correct relative WISE candidate centroids using robust per-epoch median of field-reference displacements.
- Compare target positions with linear proper motion and **approximate geocentric** annual parallax from catalog astrometry, and also a stationary model. Fits to the target are initialized near predicted track (not blind).
- PSF fitting uses `IMAGE - ZODI` with a fitted local background, per-pixel variance, and masks; no deblending / CWAVE/CBAND / official flux inference.

## Data and relative positions

| Epoch | Approx zone wavelength µm | Nominal forced SNR | Inlier refs | Relative E-pred (arcsec) | Relative N-pred (arcsec) |
|---|---:|---:|---:|---:|---:|
{table}

## First-to-last displacement
- Measured after registration: East **{f['observed_registered_E_N_arcsec'][0]:+.3f}**, North **{f['observed_registered_E_N_arcsec'][1]:+.3f}** arcsec, magnitude **{f['observed_magnitude_arcsec']:.3f}** arcsec.
- Expected approximate geocentric catalog track: East **{f['predicted_geocentric_E_N_arcsec'][0]:+.3f}**, North **{f['predicted_geocentric_E_N_arcsec'][1]:+.3f}** arcsec, magnitude **{f['predicted_magnitude_arcsec']:.3f}** arcsec.
- Difference measured minus expected: East **{f['residual_E_N_arcsec'][0]:+.3f}**, North **{f['residual_E_N_arcsec'][1]:+.3f}** arcsec.

## Motion vs stationary fits (illustrative, **not calibrated discovery significance**)

| Added per-axis uncertainty floor | Stationary χ² | Predicted motion χ² | Δχ² (static − moving) | Motion-track multiplier (formal ± 1σ) |
|---|---:|---:|---:|---:|
''' + '\n'.join(f"| {v['floor_arcsec']:.1f} arcsec | {v['static_chi2']:.2f} | {v['moving_chi2']:.2f} | {v['delta_chi2_static_minus_moving']:.2f} | {v['motion_multiplier']:.2f} ± {v['motion_multiplier_formal_sigma']:.2f} |" for v in s) + '''

## Scientific cautions
1. Target ePSF fits are **seeded with the catalog moving-object prediction**, so motion preference is not an independent blind measurement. This analysis cannot establish that the source is WISE 0855.
2. Reference stars are image-matched source candidates, **not Gaia-identified** and do not include their proper motions.
3. Target cutouts sample **different wavelengths** even within D6. Blended neighbors can move apparent centroids with wavelength; wavelengths in the table are zone approximations and not CWAVE/CBAND science calibrations.
4. Parallax assumes observer at Earth's center; **SPHEREx spacecraft location** is not accounted for. Field-source proper motions, PSF-model error, background error, and correlated systematics are not fully propagated.
5. Flag bit 21 (SOURCE) is not a unique source ID. Formal SNR/chi-square estimates are conditional on model assumptions and not confirmed detections.

**Recommended next scientific check:** matched-wavelength or joint multi-source fitting with external Gaia references and spacecraft ephemerides, plus control-field false-positive estimates. In a demo, label these results **Preliminary motion-consistent candidate**.
'''
    (outdir/'WISE0855_all6_report.md').write_text(text,encoding='utf-8')


def main():
    pa=argparse.ArgumentParser(description=__doc__)
    pa.add_argument('--zip',type=Path,default=Path('WISE0855_all_D6_wide_cutouts.zip'))
    pa.add_argument('--outdir',type=Path,default=Path('WISE0855_all6_validation'))
    args=pa.parse_args()
    with tempfile.TemporaryDirectory(prefix='spherex_all6_') as dirname:
        data=load_archive(args.zip,Path(dirname))
        refs,registration=measure_references(data)
        results=analyze(data,registration)
        write_outputs(results,refs,args.outdir)
    print('SPHEREx D6 six-epoch wide-field QC: exploratory only')
    for r in results['rows']:
        print(f"{r['date']} | λ≈{r['wavelength_zone_um']:.3f} µm | SNR={r['forced_snr_nominal']:.2f} | references={r['reference_count']} | residual E={r['position_offset_E_arcsec']:+.2f}, N={r['position_offset_N_arcsec']:+.2f} arcsec")
    print('First-last displacement:',results['first_last'])
    for k in results['hypotheses']:print('uncertainty floor',k['floor_arcsec'],'stationary χ²',round(k['static_chi2'],2),'moving χ²',round(k['moving_chi2'],2))
    print('NOT independent source detection. Output:',args.outdir.resolve())

if __name__=='__main__':main()
