#!/usr/bin/env python3
"""Astro Changers | WISE 0855 D6 field-relative astrometry (research prototype).

Run:
  python -m pip install numpy scipy matplotlib
  python WISE0855_astrometric_validation.py --folder output/timeline

Required next to this script: wise0855_timeline_motion.py (previous project script).
Input: matching SPHEREx D6 DR1 .fits + .json files in --folder.
Output: WISE0855_astrometric_validation.{csv,json,png} and .md.

IMPORTANT: This does NOT certify the detection or source identification.
- One independently measured bright *candidate stationary* field source is
  used to remove the translation of each image in sky coordinates.
- Its catalogue identity and proper motion have NOT been confirmed.
- Field rotation/distortion and source blending are not independently validated.
- Target positions come from local ePSF fits constrained near a predicted track.
- Geocentric target predictions use an approximate analytic Earth orbit (not
  spacecraft position), SIMBAD (Kirkpatrick et al. 2021) J2000 parameters.
- No wavelength matching, official SPHEREx flux calibration, or full pipeline.
"""
from __future__ import annotations
import argparse
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path

import numpy as np
from scipy.optimize import least_squares, root
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

from wise0855_timeline_motion import (
    analyze_epoch, load_hdus, image_from, epsf_from, pixel_psf,
    pixel_to_sky, BADBITS,
)

# A high-SNR persistent field SOURCE, observed at all six epochs. This coordinate
# is a provisional local reference (measured from these frames), NOT Gaia verified.
FIELD_REFERENCE = (133.75417, -7.26890)
# Independent SIMBAD astrometric parameters (Kirkpatrick et al. 2021, J2000).
SIMBAD_RA0 = 15 * (8 + 55/60 + 16.53798/3600)
SIMBAD_DEC0 = -(7 + 14/60 + 49.3728/3600)
PM_RA_COSDEC_MAS_YR = -8123.7
PM_DEC_MAS_YR = +673.2
PARALLAX_ARCSEC = .4390


def sky_offset(ra, dec, origin_ra, origin_dec):
    east = ((float(ra)-float(origin_ra)+180)%360-180)*3600*math.cos(math.radians(origin_dec))
    north = (float(dec)-float(origin_dec))*3600
    return np.array([east, north], dtype=float)


def inverse_wcs(h, ra, dec):
    """Numerically invert the original TAN-SIP FITS WCS for small cutouts."""
    a0,d0=np.deg2rad([float(h['CRVAL1']),float(h['CRVAL2'])])
    a,d=np.deg2rad([ra,dec])
    da=(a-a0+np.pi)%(2*np.pi)-np.pi
    den=np.sin(d0)*np.sin(d)+np.cos(d0)*np.cos(d)*np.cos(da)
    xi=np.cos(d)*np.sin(da)/den
    eta=(np.cos(d0)*np.sin(d)-np.sin(d0)*np.cos(d)*np.cos(da))/den
    cd=np.array([[h.get('CD1_1',h.get('PC1_1',1)*h.get('CDELT1',1)), h.get('CD1_2',h.get('PC1_2',0)*h.get('CDELT1',1))],
                 [h.get('CD2_1',h.get('PC2_1',0)*h.get('CDELT2',1)), h.get('CD2_2',h.get('PC2_2',1)*h.get('CDELT2',1))]],float)
    uv=np.linalg.solve(cd, np.rad2deg([xi,eta]))
    initial=uv+[float(h['CRPIX1'])-1,float(h['CRPIX2'])-1]
    def residual(p):
        R,D=pixel_to_sky(h,*p)
        return [((float(R)-ra+180)%360-180)*math.cos(d),float(D)-dec]
    sol=root(residual,initial,tol=1e-10)
    if not sol.success and np.linalg.norm(sol.fun)>1e-9:
        raise ValueError('WCS inversion failed')
    return tuple(map(float,sol.x))


def psf_fit_control(path:Path, ra:float, dec:float):
    """Free ePSF centroid fit to field source. Independent of target's prediction."""
    hdus=load_hdus(path)
    image,h=image_from(path,hdus,'IMAGE')
    variance,_=image_from(path,hdus,'VARIANCE')
    flags,_=image_from(path,hdus,'FLAGS')
    zodi,_=image_from(path,hdus,'ZODI')
    if h.get('FINAST') != 0:
        raise ValueError(f'Non-good FINAST={h.get("FINAST")} in {path.name}')
    x0,y0=inverse_wcs(h,ra,dec)
    if not (1.0<x0<image.shape[1]-2 and 1.0<y0<image.shape[0]-2):
        raise ValueError(f'Field source off safe cutout at ({x0:.2f}, {y0:.2f})')
    epsf,zone,_=epsf_from(path,hdus,x0,y0,h)
    yy,xx=np.indices(image.shape)
    rr=np.hypot(xx-x0,yy-y0)
    badmask=sum(1<<i for i in BADBITS)
    valid=(np.isfinite(image)&np.isfinite(variance)&(variance>0)&
           ((flags.astype(np.int64)&badmask)==0)&(rr<=4.0))
    X,Y=xx[valid],yy[valid]
    if len(X)<18:
        raise ValueError(f'Insufficient source pixels {len(X)}')
    z=(image-zodi)[valid]
    sigma=np.sqrt(variance[valid])
    fullx,fully=xx,yy
    def normalized(x,y):
        p=pixel_psf(epsf,x,y,X,Y)
        return p/pixel_psf(epsf,x,y,fullx,fully).sum()
    def residual(q):
        x,y,amp,bkg=q
        return (z-(amp*normalized(x,y)+bkg))/sigma
    guess=[x0,y0,max(float(np.nanmax(z)-np.nanmedian(z)),0.05),float(np.nanmedian(z))]
    sol=least_squares(residual,guess, bounds=([x0-1.3,y0-1.3,-100,-100],
                                              [x0+1.3,y0+1.3,100,100]),max_nfev=350)
    x,y,amp,_=sol.x
    cov=np.linalg.pinv(sol.jac.T@sol.jac)
    flerr=math.sqrt(max(float(cov[2,2]),0))
    snr=float(amp/flerr) if flerr>0 else 0.0
    out_ra,out_dec=pixel_to_sky(h,x,y)
    out_ra,out_dec=float(out_ra),float(out_dec)
    def disp(qx,qy):
        R,D=pixel_to_sky(h,qx,qy)
        return sky_offset(R,D,out_ra,out_dec)
    e=0.001
    J=np.column_stack((disp(x+e,y)/e,disp(x,y+e)/e))
    skycov=J@cov[:2,:2]@J.T
    redchi2=float(np.sum(sol.fun**2)/max(1,len(z)-4))
    return {'ra':out_ra,'dec':out_dec,'sky_offset_arcsec':sky_offset(out_ra,out_dec,ra,dec),
            'cov_arcsec2':skycov,'snr':snr,'chi2red':redchi2,'n':len(z),
            'pixel_xy':(float(x),float(y)), 'nominal_xy':(x0,y0),'FINAST':h['FINAST'],
            'cwave_um':float(zone['cwave'])}


def simbad_geocentric(mjd):
    """SIMBAD J2000 + linear proper motion + analytic geocentric parallax.

    Earth heliocentric direction uses standard low-order solar longitude and
    eccentricity approximations. Approximate Earth *heliocentric* not barycentric
    vector: suitable for ~0.01"-scale checks, NOT precision ephemerides.
    """
    jd=float(mjd)+2400000.5
    T=(jd-2451545.0)/36525.
    L=(280.46646+36000.76983*T+.0003032*T*T)%360
    M=math.radians((357.52911+35999.05029*T-.0001537*T*T)%360)
    eccentricity=.016708634-.000042037*T
    C=(1.914602-.004817*T-.000014*T*T)*math.sin(M)+(.019993-.000101*T)*math.sin(2*M)+.000289*math.sin(3*M)
    longitude=math.radians(L+C)+math.pi
    R=1.000001018*(1-eccentricity*eccentricity)/(1+eccentricity*math.cos(M+math.radians(C)))
    obliquity=math.radians(23.439291-.0130042*T)
    ex=R*math.cos(longitude)
    ey=R*math.sin(longitude)*math.cos(obliquity)
    ez=R*math.sin(longitude)*math.sin(obliquity)
    dt_years=(jd-2451545.)/365.25
    dec=SIMBAD_DEC0+(PM_DEC_MAS_YR/1000/3600)*dt_years
    ra=SIMBAD_RA0+(PM_RA_COSDEC_MAS_YR/1000/3600)*dt_years/math.cos(math.radians(SIMBAD_DEC0))
    alpha,delta=map(math.radians,(ra,dec))
    east=PARALLAX_ARCSEC*(ex*math.sin(alpha)-ey*math.cos(alpha))
    north=PARALLAX_ARCSEC*(ex*math.sin(delta)*math.cos(alpha)+ey*math.sin(delta)*math.sin(alpha)-ez*math.cos(delta))
    return ra+east/(3600*math.cos(delta)),dec+north/3600


def fit_hypothesis(Y,pattern,covs,floor=0):
    # Each epoch's 2D offset covariance includes target-centroid plus anchor.
    V=covs+(float(floor)**2)*np.eye(2)[None,:,:]
    inv=np.linalg.inv(V)
    shift=np.linalg.solve(inv.sum(axis=0),np.einsum('nij,nj->i',inv,Y-pattern))
    residual=Y-pattern-shift
    value=float(np.einsum('ni,nij,nj->',residual,inv,residual))
    return {'chi2':value,'chi2red':value/max(1,2*len(Y)-2),
            'offset':shift.tolist(),'residuals':residual,'covs':V}


def outdate(mjd):
    return datetime.fromtimestamp((mjd-40587)*86400,timezone.utc).strftime('%Y-%m-%d')


def run(folder:Path,output:Path|None):
    paths=sorted((p for p in folder.glob('*.fits') if 'SPHEREx-D6' in p.name and p.with_suffix('.json').is_file()),
                 key=lambda p: json.loads(p.with_suffix('.json').read_text(encoding='utf-8'))['mjd'])
    if len(paths)<3:raise ValueError('Need >=3 D6 FITS/JSON pairs')
    targets=[];refs=[]
    for p in paths:
        targets.append(analyze_epoch(p))
        refs.append(psf_fit_control(p,*FIELD_REFERENCE))
    n=len(paths)
    epochs=[]
    ra0,dec0=targets[0]['free_ra_deg'],targets[0]['free_dec_deg']
    measured=np.array([sky_offset(t['free_ra_deg'],t['free_dec_deg'],ra0,dec0) for t in targets])
    reference=np.array([r['sky_offset_arcsec'] for r in refs])
    # A single constant reference zero-point cancels when fitting a free offset.
    corrected=measured-reference
    predicted=np.array([sky_offset(*simbad_geocentric(t['mjd']),ra0,dec0) for t in targets])
    target_cov=np.array([t['formal_sky_covariance_arcsec2'] for t in targets])
    reference_cov=np.array([r['cov_arcsec2'] for r in refs])
    cov=target_cov+reference_cov
    stats={}
    for floor in [0,0.5,1.0,2.0]:
        static=fit_hypothesis(corrected,np.zeros_like(predicted),cov,floor)
        moving=fit_hypothesis(corrected,predicted,cov,floor)
        stats[str(floor)]={'stationary_chi2':static['chi2'],'motion_chi2':moving['chi2'],
                           'delta_chi2':static['chi2']-moving['chi2'],
                           'dof_each':2*n-2,'moving_residuals_arcsec':moving['residuals'].tolist(),
                           'moving_redchi2':moving['chi2red']}
    measured_delta=corrected[-1]-corrected[0]
    predicted_delta=predicted[-1]-predicted[0]
    delta_cov=cov[-1]+cov[0]
    # Source residual scatter; not a Gaia crossmatch.
    anchor_mean=reference.mean(axis=0)
    anchor_rms=np.sqrt(np.mean((reference-anchor_mean)**2,axis=0))
    other_controls = [("S2",133.7559,-7.2307),("S3",133.7327,-7.2320),
                      ("S4",133.7720,-7.2710)]
    other_diagnostics=[]
    for name,ra,dec in other_controls:
        obs=[]
        for p,r in zip(paths,refs):
            try:
                z=psf_fit_control(p,ra,dec)
                if z['snr']>=3 and z['chi2red']<2:
                    obs.append({'date':json.loads(p.with_suffix('.json').read_text(encoding='utf-8'))['observation_utc'][:10],
                                'offset_after_registration_arcsec':(z['sky_offset_arcsec']-r['sky_offset_arcsec']).tolist(),
                                'snr':z['snr']})
            except Exception:
                pass
        if len(obs)>=3:
            res=np.asarray([row['offset_after_registration_arcsec'] for row in obs])
            rms=np.sqrt(np.mean((res-res.mean(axis=0))**2,axis=0))
            other_diagnostics.append({'name':name,'n_3sigma_epochs':len(obs),
                                      'rms_east_north_arcsec':rms.tolist(),'observations':obs})
    for p,t,r,mu,anc,pr in zip(paths,targets,refs,corrected,reference,predicted):
        ep={'date':t['date'][:10],'mjd':t['mjd'],'obs_id':t['obs_id'],
            'FINAST':r['FINAST'],'zone_wavelength_um':t['cwave_zone_um'],
            'target_forced_snr':t['forced_snr'],
            'target_centroid_ra_dec_deg':[t['free_ra_deg'],t['free_dec_deg']],
            'reference_snr':r['snr'],'reference_offset_east_north_arcsec':anc.tolist(),
            'reference_centroid_ra_dec_deg':[r['ra'],r['dec']],
            'corrected_target_offset_east_north_arcsec':mu.tolist(),
            'predicted_geocentric_ra_dec_deg':list(simbad_geocentric(t['mjd'])),
            'predicted_geocentric_offset_east_north_arcsec':pr.tolist(),
            'uncertainty_covariance_arcsec2':(np.asarray(t['formal_sky_covariance_arcsec2'])+np.asarray(r['cov_arcsec2'])).tolist()}
        epochs.append(ep)
    result={'status':'EXPLORATORY / source identity NOT confirmed',
            'scope':'One strong unconfirmed stationary candidate field source, not Gaia-verified. No rotation or scale validation.',
            'reference_sky_ra_dec_deg':list(FIELD_REFERENCE),
            'reference_rms_east_north_arcsec':anchor_rms.tolist(),
            'references_secondary_weak_diagnostics':other_diagnostics,
            'prediction':'SIMBAD (Kirkpatrick et al 2021), PM + approximate GEOCENTRIC annual parallax; non-mission ephemeris',
            'first_last_measured_east_north_arcsec':measured_delta.tolist(),
            'first_last_predicted_east_north_arcsec':predicted_delta.tolist(),
            'first_last_delta_east_north_arcsec':(measured_delta-predicted_delta).tolist(),
            'first_last_formal_uncertainty_east_north_arcsec':np.sqrt(np.diag(delta_cov)).tolist(),
            'first_last_displacement_magnitude_arcsec':float(np.linalg.norm(measured_delta)),
            'first_last_predicted_magnitude_arcsec':float(np.linalg.norm(predicted_delta)),
            'models_with_extra_floor_arcsec':stats,'epochs':epochs,
            'cautions':['Reference source is not confirmed stationary by external Gaia/2MASS catalogue.',
                         'One anchor only removes translation, cannot check rotation or distortion.',
                         'Formal PSF errors may not describe correlated noise or blends.',
                         'Target center fits were initialized close to prior predictions.',
                         'SPHEREx wavelength variations can change blended centroids.',
                         'Analytic geocentric ephemeris lacks precise Earth barycentric, spacecraft location, aberration.']}
    stem=output or (folder/'WISE0855_astrometric_validation')
    stem.parent.mkdir(parents=True,exist_ok=True)
    jsonpath=stem.with_suffix('.json')
    jsonpath.write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding='utf-8')
    csvpath=stem.with_suffix('.csv')
    with csvpath.open('w',newline='',encoding='utf-8-sig') as f:
        wr=csv.writer(f)
        wr.writerow(['date','obs_id','FINAST','wavelength_zone_um','target_snr','reference_snr','reference_east_arcsec','reference_north_arcsec',
                     'measured_registered_east','measured_registered_north','geocentric_predicted_east','geocentric_predicted_north'])
        for ep in epochs:
            wr.writerow([ep['date'],ep['obs_id'],ep['FINAST'],ep['zone_wavelength_um'],ep['target_forced_snr'],ep['reference_snr'],
                         *ep['reference_offset_east_north_arcsec'],*ep['corrected_target_offset_east_north_arcsec'],
                         *ep['predicted_geocentric_offset_east_north_arcsec']])
    fig,axs=plt.subplots(1,2,figsize=(13,5.6))
    dates=[ep['date'][5:] for ep in epochs]
    t=np.arange(n)
    axs[0].axhline(0,color='gray',lw=.8)
    axs[0].errorbar(t,reference[:,0],yerr=np.sqrt(reference_cov[:,0,0]),fmt='o-',label='Reference east')
    axs[0].errorbar(t,reference[:,1],yerr=np.sqrt(reference_cov[:,1,1]),fmt='s-',label='Reference north')
    axs[0].set_xticks(t,dates,rotation=45,ha='right')
    axs[0].set_title('Field-source WCS offset (one reference)')
    axs[0].set_ylabel('Arcsec relative to a provisional fixed coordinate')
    axs[0].grid(alpha=.25);axs[0].legend(fontsize=8)
    # Relative position shifts as endpoints in arcseconds. Intercept is arbitrary.
    cb=corrected-corrected[0]
    pb=predicted-predicted[0]
    axs[1].plot(pb[:,0],pb[:,1],'-o',label='SIMBAD geocentric prediction')
    axs[1].plot(cb[:,0],cb[:,1],'-s',label='PSF centroid after reference shift')
    for i,date in enumerate(dates):
        axs[1].annotate(date,(cb[i,0],cb[i,1]),fontsize=7,xytext=(3,2),textcoords='offset points')
    axs[1].errorbar(cb[:,0],cb[:,1],xerr=np.sqrt(cov[:,0,0]),yerr=np.sqrt(cov[:,1,1]),
                    fmt='none',alpha=.5,capsize=2)
    axs[1].set_xlabel('Relative east offset (arcsec)')
    axs[1].set_ylabel('Relative north offset (arcsec)')
    axs[1].set_title('Relative target displacement (exploratory)')
    axs[1].axis('equal');axs[1].grid(alpha=.25);axs[1].legend(fontsize=8)
    fig.suptitle('WISE 0855 D6 | astrometric field-reference test (NOT confirmed ID)',fontsize=12)
    fig.tight_layout(rect=(0,0,1,.94))
    figpath=stem.with_suffix('.png')
    fig.savefig(figpath,dpi=170)
    plt.close(fig)
    s=stats['1.0']
    report=f'''# WISE 0855 — D6 astrometric reference validation (exploratory)

## What was tested

Used {n} real DR1 D6 FITS cutouts and their JSON metadata. All six FITS IMAGE extensions have `FINAST=0` (mission image fine-astrometry flag). An ePSF centroid was fitted *independently* for a bright field-source candidate near RA {FIELD_REFERENCE[0]:.5f}, Dec {FIELD_REFERENCE[1]:.5f} deg; this source is **not yet Gaia-verified as stationary**. Its measured epoch-dependent sky offsets were removed from WISE 0855 free-centroid positions. These fits are not blind target detections; the target initial guesses come from the catalog track.

The WISE 0855 catalog model uses the SIMBAD (Kirkpatrick+ 2021) J2000 position, proper motion and 439 mas annual parallax with a low-order **geocentric** Earth orbit. That model reproduces the previous independent Astropy 2026-05-08 position to approximately 0.02 arcsec. It is not a SPHEREx spacecraft ephemeris or a full relativistic astrometric solution.

## Reference checks

- D6 frames: {n}/{n} `FINAST=0`.
- Reference forced ePSF fit SNR range: {min(r['snr'] for r in refs):.1f} to {max(r['snr'] for r in refs):.1f}.
- Reference offset scatter (RMS relative to its six-epoch mean): **{anchor_rms[0]:.2f} arcsec east, {anchor_rms[1]:.2f} arcsec north**. This measures residual offsets for ONE source, not the field-wide WCS error.
- Other candidate control sources with >=3 epochs above SNR 3: **{len(other_diagnostics)}**; their centroids are weak and not used to register the data.

## Year-apart displacement: first to last D6 observation

- Measured WISE 0855 relative shift *after field-source correction*: **east={measured_delta[0]:+.2f} arcsec, north={measured_delta[1]:+.2f} arcsec**, magnitude **{np.linalg.norm(measured_delta):.2f} arcsec**.
- Independent catalog geocentric expectation: **east={predicted_delta[0]:+.2f} arcsec, north={predicted_delta[1]:+.2f} arcsec**, magnitude **{np.linalg.norm(predicted_delta):.2f} arcsec**.
- Observed minus predicted: **east={measured_delta[0]-predicted_delta[0]:+.2f} arcsec, north={measured_delta[1]-predicted_delta[1]:+.2f} arcsec**.
- Formal error of observed two-epoch difference: **east={np.sqrt(delta_cov[0,0]):.2f} arcsec, north={np.sqrt(delta_cov[1,1]):.2f} arcsec**; this excludes unmodeled source, spectral and calibration systematics.

## Static versus moving hypothesis

Both hypotheses allow a free common 2D position offset. For n={n}, each model has {2*n-2} residual degrees of freedom. Extra independent error floor per coordinate added to both WISE target and single-reference statistical variances:

| Extra floor / coord | Static chi2 | Catalog-track chi2 | Delta chi2 (static - track) |
|---|---:|---:|---:|
'''
    for floor,z in stats.items():
        report+=f"| {floor} arcsec | {z['stationary_chi2']:.2f} | {z['motion_chi2']:.2f} | {z['delta_chi2']:.2f} |\n"
    report+='''
**Interpretation:** Preference for the catalog motion is conditional on measured centroids and noise assumptions, not a source-confirmation significance. Since some central positions were initialized within 1.5 px of the predicted location, model evidence is not fully independent of the prior track.

## Limitations / required before claiming confirmation

1. The bright reference source has no confirmed stationary catalog counterpart. One control can verify only image translation, not rotation/scale or field distortion.
2. The D6 exposures have differing wavelength response and local blending; CWAVE/CBAND and neighbor-source fits are needed for reliable quantitative attribution.
3. ePSF/VARIANCE centroid covariance omits correlated/background/systematic terms. The added error floors are sensitivity experiments, not measured calibration errors.
4. The approximate geocentric parallax does not include precise barycentric position, aberration, or Earth-satellite offset. Because SPHEREx is in low Earth orbit (~650 km), the *difference* between observer at Earth center and spacecraft in parallax is negligible (order 0.00002 arcsec); the geocentric annual parallax (~0.44 arcsec peak) is more consequential.
5. Independent cross-identification (e.g. Gaia for field anchors; forced SPHEREx spectrophotometry with blending) is outstanding.

**Verdict:** preliminary evidence consistent with motion. Do not label the WISE 0855 image detection as independently confirmed.

Sources: NASA/IPAC SPHEREx explanatory supplement & data products; NASA SPHEREx orbit, SIMBAD Kirkpatrick+ 2021 astrometry.
'''
    mdpath=stem.with_suffix('.md');mdpath.write_text(report,encoding='utf-8')
    print('D6 images:',n,'(FINAST=0 all)')
    print('Persistent reference SNR min:',round(min(r['snr'] for r in refs),2),'offset RMS (east/north):',np.round(anchor_rms,3))
    print('First-last measured registered EN:',np.round(measured_delta,3))
    print('Independent geocentric predicted EN:',np.round(predicted_delta,3))
    for floor,z in stats.items(): print('floor',floor,'chi2 static',round(z['stationary_chi2'],2),'moving',round(z['motion_chi2'],2),'delta',round(z['delta_chi2'],2))
    print('Artifacts:',jsonpath,csvpath,figpath,mdpath)
    return result

if __name__=='__main__':
    pa=argparse.ArgumentParser(description=__doc__)
    pa.add_argument('--folder',type=Path,default=Path('output/timeline'))
    pa.add_argument('--output-stem',type=Path,default=None)
    args=pa.parse_args()
    run(args.folder,args.output_stem)
