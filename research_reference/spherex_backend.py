"""SPHEREx -> IRSA SIA2 metadata -> FITS cutout -> PNG + scientific JSON.

Uses the public Astroquery IRSA service, following the official IRSA tutorials:
https://caltech-ipac.github.io/irsa-tutorials/spherex-intro/
https://caltech-ipac.github.io/irsa-tutorials/spherex-cutouts/

PNG is for display ONLY. Keep the original FITS for quantitative analysis.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path
from urllib.parse import urlparse, urlsplit, urlunsplit, parse_qsl, urlencode

import numpy as np
import requests
from PIL import Image
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

import astropy.units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.time import Time
from astropy.wcs import WCS
from astroquery.ipac.irsa import Irsa


ALLOWED_COLLECTIONS = (
    'spherex_qr3', 'spherex_qr3_deep', 'spherex_qr2', 'spherex_qr2_deep'
)
OBS_FIELDS = (
    'obs_id', 's_ra', 's_dec', 's_region', 's_fov',
    's_xel1', 's_xel2', 's_resolution', 's_pixel_scale',
    'energy_bandpassname', 'em_min', 'em_max',
    't_min', 't_max', 't_exptime', 'facility_name', 'instrument_name',
    'access_url', 'access_format', 'obs_collection', 'obs_publisher_did'
)
FIELD_UNITS = {
    's_ra': 'degrees', 's_dec': 'degrees', 's_fov': 'degrees',
    's_resolution': 'arcsec', 's_pixel_scale': 'arcsec/pixel',
    't_min': 'MJD (days)', 't_max': 'MJD (days)', 't_exptime': 'seconds',
    'em_min': 'meters', 'em_max': 'meters',
}


def clean(value):
    """Convert Astropy/numpy table values to JSON-safe Python values."""
    if value is None or np.ma.is_masked(value):
        return None
    if isinstance(value, bytes):
        return value.decode('utf-8', errors='replace')
    if isinstance(value, np.ndarray):
        return [clean(v) for v in value.tolist()]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        x = float(value)
        return x if math.isfinite(x) else None
    if isinstance(value, (np.bool_, bool)):
        return bool(value)
    if isinstance(value, (str, int)):
        return value
    return str(value)


def iso_mjd(value):
    if value is None:
        return None
    try:
        return Time(float(value), format='mjd', scale='utc').isot + 'Z'
    except (ValueError, TypeError):
        return None


def observation_as_dict(row, collection):
    cols = row.colnames
    out = {name: clean(row[name]) if name in cols else None for name in OBS_FIELDS}
    out['collection_queried'] = collection
    out['observation_start_utc'] = iso_mjd(out.get('t_min'))
    out['observation_end_utc'] = iso_mjd(out.get('t_max'))
    return out


def search_observations(ra, dec, *, collection='spherex_qr3', radius_arcsec=1.0,
                        detector=None):
    """Search released SPHEREx MEFs whose footprint intersects a small sky circle.

    RA/Dec are in degrees. The query position is NOT the image center.
    """
    if collection not in ALLOWED_COLLECTIONS:
        raise ValueError(f'Unsupported SPHEREx collection: {collection}')
    if not (0 <= float(ra) < 360 and -90 <= float(dec) <= 90):
        raise ValueError('RA must be in [0,360) degrees; Dec in [-90,90].')
    if radius_arcsec <= 0:
        raise ValueError('radius_arcsec must be positive.')
    coord = SkyCoord(ra=float(ra)*u.deg, dec=float(dec)*u.deg, frame='icrs')
    table = Irsa.query_sia(pos=(coord, radius_arcsec*u.arcsec), collection=collection)
    records = [observation_as_dict(row, collection) for row in table]
    if detector:
        records = [r for r in records if r['energy_bandpassname'] == detector]
    records.sort(key=lambda r: (r['t_min'] is None,
                                float(r['t_min']) if r['t_min'] is not None else float('inf')))
    return records


def make_cutout_url(access_url, ra, dec, size_deg=0.05):
    """IRSA IBE cutout query; size in degrees. Restrict to official host."""
    parsed = urlsplit(access_url)
    if parsed.scheme != 'https' or parsed.netloc != 'irsa.ipac.caltech.edu' \
            or not parsed.path.startswith('/ibe/data/spherex/'):
        raise ValueError('Unexpected SPHEREx URL host/path in archive record.')
    if not (0 < size_deg <= 1.0):
        raise ValueError('Cutout size must be >0 and <=1 degree for this demo.')
    query = dict(parse_qsl(parsed.query))
    query.update({'center': f'{ra:.8f},{dec:.8f}d', 'size': f'{size_deg:g}'})
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                       urlencode(query), ''))


def download_fits(url, destination: Path):
    """Download and validate FITS file, with retry of transient HTTP failures."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        with destination.open('rb') as f:
            if f.read(9) == b'SIMPLE  =':
                return destination
        destination.unlink()

    retry = Retry(total=3, connect=3, read=3, backoff_factor=1,
                  status_forcelist=[429, 500, 502, 503, 504])
    session = requests.Session()
    session.mount('https://', HTTPAdapter(max_retries=retry))
    temp = destination.with_suffix('.fits.partial')
    try:
        with session.get(url, timeout=(20, 180), stream=True) as response:
            response.raise_for_status()
            with temp.open('wb') as out:
                for block in response.iter_content(chunk_size=1024 * 1024):
                    if block:
                        out.write(block)
        with temp.open('rb') as f:
            if f.read(9) != b'SIMPLE  =':
                raise ValueError('Server did not return a FITS file.')
        temp.replace(destination)
    finally:
        session.close()
        if temp.exists():
            temp.unlink()
    return destination


def normalize_png(image_data):
    """Make an 8-bit display preview; not appropriate for photometry.

    Flip vertically to match astronomical origin='lower' visualization.
    """
    arr = np.asarray(image_data, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError('IMAGE extension must be a 2D image.')
    finite = np.isfinite(arr)
    if not np.any(finite):
        raise ValueError('No finite image pixels for PNG preview.')
    vmin, vmax = np.percentile(arr[finite], [1, 99.5])
    if vmax <= vmin:
        vmax = vmin + 1.0
    scaled = np.zeros(arr.shape, dtype=np.float64)
    scaled[finite] = np.clip((arr[finite] - vmin)/(vmax - vmin), 0, 1)
    # Asinh stretch improves visibility of faint sources without interpreting values.
    stretched = np.arcsinh(8 * scaled) / np.arcsinh(8)
    png_pixels = np.flipud(np.rint(stretched * 255).astype(np.uint8))
    return png_pixels, {'algorithm': 'percentile_1_99.5_asinh',
                        'vmin_MJy_per_sr': clean(vmin),
                        'vmax_MJy_per_sr': clean(vmax),
                        'note': 'Per-image display scaling; do not compare PNG brightness numerically.',
                        'png_y_orientation': 'FITS y=0 is at bottom of PNG'}


def sample_pixel(hdul, ra, dec):
    """Pixel at the REQUESTED coordinates, not a measured object centroid."""
    header = hdul['IMAGE'].header
    flux = hdul['IMAGE'].data
    wcs = WCS(header)
    coord = SkyCoord(ra* u.deg, dec*u.deg, frame='icrs')
    x, y = wcs.world_to_pixel(coord)
    result = {'requested_ra_deg': ra, 'requested_dec_deg': dec,
              'x_pixel_zero_based': clean(x), 'y_pixel_zero_based': clean(y),
              'inside_cutout': False,
              'scientific_note': ('These are values for one pixel at the queried sky '
                                  'position, NOT source photometry or motion detection.')}
    if not (np.isfinite(x) and np.isfinite(y) and
            0 <= x < flux.shape[1] and 0 <= y < flux.shape[0]):
        return result
    ix = int(round(x))
    iy = int(round(y))
    ix = max(0, min(flux.shape[1]-1, ix))
    iy = max(0, min(flux.shape[0]-1, iy))
    result['inside_cutout'] = True
    result['nearest_pixel_indices'] = {'x': ix, 'y': iy}
    result['surface_brightness_MJy_per_sr'] = clean(flux[iy, ix])
    if 'FLAGS' in hdul:
        result['flags_raw_bitmask'] = clean(hdul['FLAGS'].data[iy, ix])
    if 'VARIANCE' in hdul:
        variance = clean(hdul['VARIANCE'].data[iy, ix])
        result['variance_(MJy_per_sr)^2'] = variance
        result['sigma_MJy_per_sr'] = math.sqrt(variance) if variance is not None and variance >= 0 else None
    if 'ZODI' in hdul:
        result['zodi_model_MJy_per_sr'] = clean(hdul['ZODI'].data[iy, ix])
    # Approximate wavelength at the queried location FOR VISUALIZATION ONLY.
    try:
        spectral_wcs = WCS(header, fobj=hdul, key='W')
        spectral_wcs.sip = None  # Per IRSA tutorial for alternate spectral WCS.
        wavelength, bandwidth = spectral_wcs.pixel_to_world(x, y)
        result['approx_wavelength_microns'] = clean(wavelength.to_value(u.micrometer))
        result['approx_bandwidth_microns'] = clean(bandwidth.to_value(u.micrometer))
        result['spectral_note'] = ('WCS-WAVE is approximate. Use CWAVE/CBAND calibration '
                                   'products for rigorous spectral analysis.')
    except Exception as exc:
        result['spectral_note'] = f'Spectral WCS could not be evaluated: {exc}'
    return result


def process_cutout(fits_path, png_path, requested_ra, requested_dec):
    """Convert one FITS IMAGE extension to PNG, extract sample values and headers."""
    with fits.open(fits_path, memmap=False) as hdul:
        if 'IMAGE' not in hdul:
            raise ValueError('SPHEREx FITS does not contain IMAGE extension.')
        image = hdul['IMAGE'].data
        if image is None:
            raise ValueError('IMAGE extension is empty.')
        pixels, preview_info = normalize_png(image)
        png_path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(pixels, mode='L').save(png_path)
        h0 = hdul[0].header
        hdr = hdul['IMAGE'].header
        header_fields = ('DATE', 'OBSID', 'DETECTOR', 'BUNIT', 'PSF_FWHM',
                         'CRVAL1', 'CRVAL2', 'NAXIS1', 'NAXIS2')
        return {
            'fits_primary': {'VERSION': clean(h0.get('VERSION'))},
            'fits_image_header': {name: clean(hdr.get(name)) for name in header_fields},
            'fits_hdu_names': [hdu.name for hdu in hdul],
            'image_shape_yx': list(np.shape(image)),
            'queried_sky_pixel': sample_pixel(hdul, requested_ra, requested_dec),
            'png_preview_scaling': preview_info,
        }


def pick_spread(records, limit):
    """Select a few observations across list chronology, NOT scientific matches."""
    if not records or limit <= 0:
        return []
    if len(records) <= limit:
        return records
    idx = np.linspace(0, len(records)-1, limit, dtype=int)
    return [records[i] for i in idx]


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2,
                               allow_nan=False), encoding='utf-8')


def run_pipeline(ra=133.795, dec=-7.245, collection='spherex_qr3',
                 detector=None, radius_arcsec=1, size_deg=0.05,
                 max_files=3, output_dir='artifacts/WISE0855',
                 metadata_only=False):
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    rows = search_observations(ra, dec, collection=collection,
                               radius_arcsec=radius_arcsec, detector=detector)
    catalog = {'query': {'ra_deg': ra, 'dec_deg': dec,
                         'search_radius_arcsec': radius_arcsec,
                         'collection': collection, 'detector_filter': detector},
               'field_units': FIELD_UNITS, 'count': len(rows), 'observations': rows}
    write_json(folder / 'catalog.json', catalog)
    selected = pick_spread(rows, int(max_files))
    prepared = []
    errors = []
    if not metadata_only:
        for i, obs in enumerate(selected, 1):
            obs_id = re.sub(r'[^A-Za-z0-9_.-]', '_', str(obs.get('obs_id') or i))[:80]
            try:
                if not obs.get('access_url'):
                    raise ValueError('This observation has no access_url.')
                cutout = make_cutout_url(obs['access_url'], ra, dec, size_deg)
                # Cache identity depends on exact URL, coordinates, cutout size and release.
                fingerprint = hashlib.sha256(cutout.encode('utf-8')).hexdigest()[:10]
                target = folder / f'{i:03d}_{obs_id}_{fingerprint}'
                fits_file = target / 'image.fits'
                png_file = target / 'preview.png'
                download_fits(cutout, fits_file)
                extracted = process_cutout(fits_file, png_file, ra, dec)
                detail = {'sia_metadata': obs, 'cutout_url': cutout,
                          'local_fits': str(fits_file.resolve()),
                          'local_png': str(png_file.resolve()),
                          'scientific_data': extracted}
                write_json(target / 'metadata.json', detail)
                prepared.append({'obs_id': obs.get('obs_id'),
                                 'date': obs.get('observation_start_utc'),
                                 'bandpass': obs.get('energy_bandpassname'),
                                 'folder': str(target.resolve()),
                                 'png': str(png_file.resolve()),
                                 'fits': str(fits_file.resolve()),
                                 'json': str((target / 'metadata.json').resolve())})
            except Exception as exc:
                errors.append({'obs_id': obs.get('obs_id'), 'error': str(exc)})
    manifest = {'query': catalog['query'], 'total_observations': len(rows),
                'selected': len(selected), 'prepared': prepared, 'errors': errors,
                'warnings': [
                    'Chronological samples may differ by wavelength and cannot automatically be compared scientifically.',
                    'PNG uses an independent visualization stretch per image; use FITS for measurements.',
                    'The requested RA/Dec is not a verified object location at every epoch.',
                ]}
    write_json(folder / 'manifest.json', manifest)
    return manifest


def main():
    parser = argparse.ArgumentParser(description='IRSA SPHEREx FITS/PNG/JSON starter')
    parser.add_argument('--ra', type=float, default=133.795)
    parser.add_argument('--dec', type=float, default=-7.245)
    parser.add_argument('--collection', choices=ALLOWED_COLLECTIONS, default='spherex_qr3')
    parser.add_argument('--detector', default=None, help='e.g. SPHEREx-D2')
    parser.add_argument('--radius-arcsec', type=float, default=1)
    parser.add_argument('--size-deg', type=float, default=0.05)
    parser.add_argument('--max-files', type=int, default=3)
    parser.add_argument('--output', default='artifacts/WISE0855')
    parser.add_argument('--metadata-only', action='store_true')
    args = parser.parse_args()
    if args.max_files < 0 or args.max_files > 10:
        parser.error('--max-files must be 0..10 for this demo')
    out = run_pipeline(ra=args.ra, dec=args.dec, collection=args.collection,
                       detector=args.detector, radius_arcsec=args.radius_arcsec,
                       size_deg=args.size_deg, max_files=args.max_files,
                       output_dir=args.output, metadata_only=args.metadata_only)
    print(f'Found: {out["total_observations"]} archive records')
    print(f'Converted: {len(out["prepared"])} cutouts')
    print(f'Errors: {len(out["errors"])}')
    print(f'Output: {Path(args.output).resolve()}')
    if out['errors']:
        for error in out['errors']:
            print('ERROR:', error['obs_id'], error['error'])


if __name__ == '__main__':
    main()
