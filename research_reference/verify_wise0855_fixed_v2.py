"""WISE 0855: independent astrometric cross-check of a SPHEREx cutout.

Usage:
    python verify_wise0855.py output/<obs>_tracked_metadata.json
    python verify_wise0855.py output/timeline/<obs>.json

Requires: numpy, astropy, matplotlib (as in Astro Changers).
Reference: SIMBAD WISE J085510.83-071442.5, Kirkpatrick et al. (2021),
2021ApJS..253....7K. SIMBAD tabulates an ICRS J2000 position, PM and
parallax. Apparent direction here is *geocentric*, not exact SPHEREx satellite
astrometry; the observatory's small geocenter offset is neglected.

This verifies the geometric placement of a predicted position in the WCS.
It does not confirm that a source was detected.
"""
from pathlib import Path
import argparse
import json
import math
import sys

import numpy as np
import astropy.units as u
from astropy.coordinates import SkyCoord, get_body_barycentric
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS


# Independent catalog values from SIMBAD (2021ApJS..253....7K)
# J2000 ICRS reference position, proper motion mu_alpha*cos(dec), mu_delta,
# and annual parallax. These are NOT the 2015 HST values used by 2_tracked.py.
REFERENCE = SkyCoord(
    ra='08h55m16.53798s',
    dec='-07d14m49.3728s',
    distance=(1000.0 / 439.0) * u.pc,
    pm_ra_cosdec=-8123.7 * u.mas/u.yr,
    pm_dec=673.2 * u.mas/u.yr,
    obstime=Time('J2000'),
    frame='icrs',
)


def ephemeris(observation: Time):
    """Propagate motion and subtract Earth's barycentric displacement.

    Assumes negligible radial velocity; this has a tiny effect over ~26 yr.
    Uses Astropy's built-in solar-system ephemeris; no network request.
    """
    barycentric_target = REFERENCE.apply_space_motion(new_obstime=observation)
    earth = get_body_barycentric('earth', observation)
    xyz = (barycentric_target.cartesian.xyz - earth.xyz).to(u.au)
    # A Cartesian SkyCoord has x/y/z, but does not expose .ra/.dec.
    # Switch the *view* to spherical so the ICRS ra/dec fields are available.
    predicted = SkyCoord(x=xyz[0], y=xyz[1], z=xyz[2],
                         representation_type='cartesian', frame='icrs')
    predicted.representation_type = 'spherical'
    return predicted


def metadata_path(user_path):
    if user_path:
        candidate = Path(user_path).expanduser()
        if not candidate.is_file():
            raise FileNotFoundError(str(candidate))
        return candidate.resolve()
    base = Path(__file__).resolve().parent / 'output'
    paths = list(base.glob('*_tracked_metadata.json')) + list((base / 'timeline').glob('*.json'))
    if not paths:
        raise FileNotFoundError('No metadata JSON in output/. Pass its path as an argument.')
    return max(paths, key=lambda p: p.stat().st_mtime)


def fits_from_metadata(meta_path, meta):
    raw = meta.get('fits_path')
    if not raw:
        raise ValueError('Metadata has no fits_path')
    p = Path(raw)
    if p.is_file():
        return p
    candidates = [meta_path.parent / p.name,
                  meta_path.parent / 'original_fits' / p.name,
                  Path(__file__).resolve().parent / 'output' / p.name]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f'FITS not found: {raw}')


def scalar_float(value, label):
    """Convert a scalar or one-element Astropy/NumPy array to Python float."""
    arr = np.asarray(value)
    if arr.size != 1:
        raise ValueError(f'{label} should contain one value; got shape {arr.shape}')
    return float(arr.item())


def validate(meta_path):
    meta = json.loads(meta_path.read_text(encoding='utf-8'))
    mjd = meta.get('observation_start_mjd', meta.get('mjd'))
    if mjd is None:
        raise ValueError('Metadata missing observation_start_mjd/mjd')
    observation = Time(float(mjd), format='mjd', scale='utc')
    predicted = ephemeris(observation)
    predicted_ra = scalar_float(predicted.ra.deg, 'predicted RA')
    predicted_dec = scalar_float(predicted.dec.deg, 'predicted Dec')
    path = fits_from_metadata(meta_path, meta)

    with fits.open(path, memmap=False) as hdul:
        if 'IMAGE' not in hdul:
            raise ValueError('SPHEREx IMAGE extension not found')
        sci = hdul['IMAGE']
        image = np.asarray(sci.data, dtype=float).copy()
        if image.ndim != 2:
            raise ValueError('IMAGE is not two dimensional')
        wcs = WCS(sci.header).celestial
        x, y = wcs.world_to_pixel_values(predicted_ra, predicted_dec)
        # WCS can return one-element ndarrays; round(ndarray) raises TypeError.
        x = scalar_float(x, 'WCS x')
        y = scalar_float(y, 'WCS y')
        h, w = image.shape
        inside = all(map(math.isfinite, [x, y])) and 0 <= x < w and 0 <= y < h

        print('\n=== WISE 0855 INDEPENDENT ASTROMETRY CHECK ===')
        print('Source: SIMBAD (Kirkpatrick et al. 2021), not Astro Changers constants')
        print(f'FITS: {path}')
        print(f'Observation: {observation.isot} UTC | MJD {float(mjd):.6f}')
        print(f'Independent predicted RA/Dec: {predicted_ra:.8f}, {predicted_dec:.8f} deg')
        print('Included: proper motion and geocentric annual parallax')
        print('Caveat: exact SPHEREx spacecraft position not included')
        print(f'WCS pixel (zero-based): x={x:.3f}, y={y:.3f} | image={w}x{h}')
        print(f'Predicted position inside image: {inside}')

        saved_ra = meta.get('target_predicted_ra_deg')
        saved_dec = meta.get('target_predicted_dec_deg')
        if saved_ra is not None and saved_dec is not None:
            old = SkyCoord(float(saved_ra)*u.deg, float(saved_dec)*u.deg)
            d = scalar_float(predicted.separation(old).arcsec, 'angular separation')
            print(f'Angular separation from previous app prediction: {d:.3f} arcsec')
            if d > 5:
                print('WARNING: >5 arcsec disagreement. Investigate reference epoch and sky position.')
            else:
                print('Catalog prediction and saved marker are geometrically close.')

        if inside:
            px, py = int(round(x)), int(round(y))
            px, py = max(0, min(px, w-1)), max(0, min(py, h-1))
            val = image[py, px]
            print(f'Nearest IMAGE pixel: {val:.6g} MJy/sr (NOT a detected-source flux)')
            if 'VARIANCE' in hdul and hdul['VARIANCE'].data is not None:
                var = np.asarray(hdul['VARIANCE'].data)
                if var.shape == image.shape:
                    sigma = math.sqrt(float(var[py, px])) if np.isfinite(var[py, px]) and var[py, px]>=0 else float('nan')
                    print(f'Pixel std from VARIANCE: {sigma:.6g} MJy/sr (NOT a PSF-fit SNR)')
            if 'FLAGS' in hdul and hdul['FLAGS'].data is not None:
                flags = np.asarray(hdul['FLAGS'].data)
                if flags.shape == image.shape:
                    print(f'FLAGS at nearest pixel: {int(flags[py, px])} (decode bitmask before scientific use)')

            import matplotlib.pyplot as plt
            good = image[np.isfinite(image)]
            if good.size:
                lo, hi = np.percentile(good, [5, 99.5])
                if lo >= hi:
                    hi = lo + 1
                fig, ax = plt.subplots(figsize=(7, 7), subplot_kw={'projection': wcs})
                ax.imshow(np.ma.masked_invalid(image), origin='lower', cmap='inferno',
                          interpolation='nearest', vmin=lo, vmax=hi)
                # Mark world coordinates directly, independently of the previously
                # stored x/y pixel marker.
                ax.scatter([predicted_ra], [predicted_dec],
                           transform=ax.get_transform('world'), marker='+', s=350,
                           linewidths=2.4, c='cyan', label='SIMBAD 2021 + parallax')
                if saved_ra is not None and saved_dec is not None:
                    ax.scatter([float(saved_ra)], [float(saved_dec)],
                               transform=ax.get_transform('world'), marker='x', s=180,
                               linewidths=2, c='yellow', label='Previous app prediction')
                ax.set_xlim(max(0, x - 18), min(w - 1, x + 18))
                ax.set_ylim(max(0, y - 18), min(h - 1, y + 18))
                ax.set_xlabel('RA (ICRS)')
                ax.set_ylabel('Dec (ICRS)')
                ax.legend(loc='upper right', fontsize=8)
                ax.set_title('Astrometric sanity check — NOT detection')
                fig.tight_layout()
                out = meta_path.with_name(meta_path.stem + '_verification.png')
                fig.savefig(out, dpi=190)
                plt.close(fig)
                print(f'WCS verification image: {out}')

    print('\nVERDICT: This tests coordinate propagation and WCS geometry only.')
    print('For source identification, measure PSF-fit flux with background,')
    print('VARIANCE and FLAGS, compare off-target controls and independent epochs.\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('metadata_json', nargs='?', help='Path to tracked or timeline metadata JSON')
    args = parser.parse_args()
    try:
        validate(metadata_path(args.metadata_json))
    except Exception as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        sys.exit(1)
