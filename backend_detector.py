"""Astro Changers — Flask backend for the SPHEREx detective workspace.

This version builds on the team's existing IRSA/FITS workflow and the six-epoch
WISE 0855 validation bundle. It deliberately labels the WISE 0855 result as
exploratory, not a confirmed detection.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import numpy as np
import requests
from flask import Flask, jsonify, render_template, request, send_file, send_from_directory
from werkzeug.utils import secure_filename
from PIL import Image

ROOT = Path(__file__).resolve().parent
# On Vercel the project folder is read-only; only /tmp is writable (and it is not
# shared between function instances or kept forever). Locally everything stays in ./data.
IS_VERCEL = bool(os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"))
DEMO_ROOT = ROOT / "demo_data" / "wise0855"
DEMO_EPOCH_DIR = DEMO_ROOT / "epochs"
BUNDLED_DATA_ROOT = ROOT / "data"
_default_data_root = "/tmp/astro_changers_data" if IS_VERCEL else str(BUNDLED_DATA_ROOT)
DATA_ROOT = Path(os.environ.get("ASTRO_DATA_ROOT", _default_data_root)).expanduser().resolve()
DOWNLOAD_ROOT = DATA_ROOT / "downloads"
CUBE_ROOT = DATA_ROOT / "cubes"
DISCOVERY_FILE = DATA_ROOT / "discoveries" / "discoveries.json"
PROJECTS_FILE = DATA_ROOT / "projects" / "projects.json"
TEMP_ROOT = DATA_ROOT / "tmp"
for folder in (DOWNLOAD_ROOT, CUBE_ROOT, DISCOVERY_FILE.parent, TEMP_ROOT, PROJECTS_FILE.parent):
    folder.mkdir(parents=True, exist_ok=True)
if DATA_ROOT != BUNDLED_DATA_ROOT.resolve():
    # Seed the writable folder with the JSON files shipped in the repository (first run only).
    for _src, _dst in (
        (BUNDLED_DATA_ROOT / "discoveries" / "discoveries.json", DISCOVERY_FILE),
        (BUNDLED_DATA_ROOT / "projects" / "projects.json", PROJECTS_FILE),
    ):
        try:
            if _src.is_file() and not _dst.exists():
                shutil.copyfile(_src, _dst)
        except OSError:
            pass

# Vercel rejects request bodies above ~4.5 MB before they reach Flask, so keep the limit honest there.
MAX_UPLOAD_BYTES = (4 * 1024 * 1024) if IS_VERCEL else (350 * 1024 * 1024)
app = Flask(__name__, template_folder="templates", static_folder="static")
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES  # Allow a DR1 all-sky cube upload when run locally.
app.config["JSON_SORT_KEYS"] = False

ALLOWED_COLLECTIONS = {
    "spherex_dr1", "spherex_dr1_deep", "spherex_qr3", "spherex_qr3_deep"
}
CUBE_COLLECTION = "spherex_dr1_cube"
IRSA_HOST = "irsa.ipac.caltech.edu"
SEARCH_CACHE: dict[str, dict[str, Any]] = {}
FRAME_CACHE: dict[str, dict[str, Any]] = {}
CUBE_CACHE: dict[str, dict[str, Any]] = {}
LOCK = threading.Lock()


def read_json(path: Path, fallback: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return fallback


def write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


def safe_number(value: Any, default: float | None = None) -> float | None:
    try:
        x = float(value)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def load_demo_frames() -> list[dict[str, Any]]:
    frames = read_json(DEMO_ROOT / "epochs.json", [])
    for frame in frames:
        FRAME_CACHE[frame["id"]] = {
            **frame,
            "fits_path": str(DEMO_EPOCH_DIR / f"{frame['id']}.fits"),
            "preview_path": str(DEMO_EPOCH_DIR / f"{frame['id']}.png"),
        }
    return frames


DEMO_FRAMES = load_demo_frames()
DEMO_FRAME_IDS = {frame["id"] for frame in DEMO_FRAMES}
DEMO_RESULTS = read_json(DEMO_ROOT / "astrometry_results.json", {})


def load_saved_downloads() -> None:
    """Restore downloaded image cutouts from disk after a server restart."""
    for metadata_path in DOWNLOAD_ROOT.glob("*/metadata.json"):
        record = read_json(metadata_path, {})
        frame = record.get("frame") if isinstance(record, dict) else None
        if not isinstance(frame, dict) or not frame.get("id"):
            continue
        folder = metadata_path.parent
        fits_path, preview_path = folder / "image.fits", folder / "preview.png"
        if not fits_path.is_file() or not preview_path.is_file():
            continue
        try:  # skip previously saved blank/flat previews so they never mask valid frames
            with Image.open(preview_path) as im:
                if float(np.asarray(im.convert("L")).std()) < 2.0:
                    continue
        except Exception:
            continue
        FRAME_CACHE[str(frame["id"])] = {
            **frame, "fits_path": str(fits_path), "preview_path": str(preview_path)
        }


def available_frames() -> list[dict[str, Any]]:
    """Public frame metadata for the player (never expose local disk paths)."""
    frames = []
    for frame_id, cached in FRAME_CACHE.items():
        public = {k: v for k, v in cached.items() if k not in {"fits_path", "preview_path"}}
        frames.append(public)
    frames.sort(key=lambda item: str(item.get("date", "")))
    return frames


load_saved_downloads()


def error(message: str, status: int = 400, **extra: Any):
    return jsonify({"status": "error", "message": message, **extra}), status


def parse_coords(payload: dict[str, Any]) -> tuple[float, float]:
    ra = safe_number(payload.get("ra"))
    dec = safe_number(payload.get("dec"))
    if ra is None or dec is None or not (0 <= ra < 360) or not (-90 <= dec <= 90):
        raise ValueError("أدخل RA بين 0 و360 درجة وDec بين -90 و+90 درجة.")
    return ra, dec


def resolve_object_name(name: str) -> dict[str, Any]:
    """Name (M31, Barnard's Star, 'RA Dec' text...) -> ICRS RA/Dec.

    Local catalogue first (works offline), then CDS Sesame, then Astropy.
    Kept under the old name because /api/search and /api/cubes/search use it.
    """
    try:
        t = resolve_target_name(str(name or ""))
    except (TargetNotFound, TargetServiceUnavailable) as exc:
        raise ValueError(str(exc)) from exc
    return {**t, "resolver": t.get("source", "")}


def coords_or_name(data: dict[str, Any]):
    """Use target_name when given, otherwise RA/Dec. Returns (ra, dec, resolved_or_None)."""
    name = str(data.get("target_name", "")).strip()
    if name:
        t = resolve_object_name(name)
        return t["ra_deg"], t["dec_deg"], t
    ra, dec = parse_coords(data)
    return ra, dec, None


def irsa_search(ra: float, dec: float, radius_arcsec: float, collection: str, limit: int = 100):
    """Query SPHEREx SIA2 through Astroquery. No synthetic rows are generated."""
    try:
        import astropy.units as u
        from astropy.coordinates import SkyCoord
        from astroquery.ipac.irsa import Irsa
    except ImportError as exc:
        raise RuntimeError("ثبّت المتطلبات أولًا: python -m pip install -r requirements.txt") from exc

    coord = SkyCoord(ra=ra * u.deg, dec=dec * u.deg, frame="icrs")
    table = Irsa.query_sia(pos=(coord, radius_arcsec * u.arcsec), collection=collection)
    records: list[dict[str, Any]] = []
    wanted = (
        "obs_id", "s_ra", "s_dec", "s_region", "s_fov", "s_xel1", "s_xel2",
        "s_resolution", "s_pixel_scale", "energy_bandpassname", "em_min", "em_max",
        "t_min", "t_max", "t_exptime", "facility_name", "instrument_name",
        "access_url", "access_format", "obs_collection", "obs_publisher_did", "target_name",
    )
    colnames = set(table.colnames)
    from astropy.time import Time

    def clean(v):
        if v is None or np.ma.is_masked(v):
            return None
        if isinstance(v, bytes):
            return v.decode("utf-8", errors="replace")
        if isinstance(v, np.generic):
            v = v.item()
        if isinstance(v, float) and not math.isfinite(v):
            return None
        if isinstance(v, (str, int, float, bool)):
            return v
        return str(v)

    for row in table[:limit]:
        obj = {key: clean(row[key]) if key in colnames else None for key in wanted}
        mjd = safe_number(obj.get("t_min"))
        if mjd is not None:
            try:
                obj["observation_start_utc"] = Time(mjd, format="mjd", scale="utc").isot + "Z"
            except Exception:
                obj["observation_start_utc"] = None
        else:
            obj["observation_start_utc"] = None
        # Convert IVOA spectral bounds from metres to microns for readable display.
        obj["em_min_um"] = safe_number(obj.get("em_min")) * 1e6 if safe_number(obj.get("em_min")) is not None else None
        obj["em_max_um"] = safe_number(obj.get("em_max")) * 1e6 if safe_number(obj.get("em_max")) is not None else None
        records.append(obj)

    records.sort(key=lambda r: (r.get("t_min") is None, safe_number(r.get("t_min"), 1e99)))
    return records


def validate_irsa_url(url: str, allow_cube: bool = False) -> str:
    parsed = urlsplit(url)
    expected_path = "/ibe/data/spherex/"
    if parsed.scheme != "https" or parsed.hostname != IRSA_HOST or not parsed.path.startswith(expected_path):
        raise ValueError("رابط الملف ليس رابطًا مباشرًا موثوقًا من أرشيف IRSA الرسمي.")
    if not allow_cube and "hips5_cube" in parsed.path:
        raise ValueError("هذا رابط مكعب طيفي وليس صورة Spectral Image.")
    return url


def make_cutout_url(access_url: str, ra: float, dec: float, size_deg: float) -> str:
    validate_irsa_url(access_url)
    if not (0.003 <= size_deg <= 0.2):
        raise ValueError("حجم القصاصة يجب أن يكون بين 0.003 و0.2 درجة.")
    parsed = urlsplit(access_url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.update({"center": f"{ra:.8f},{dec:.8f}", "size": f"{size_deg:g}"})
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), ""))


def safe_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", value or "observation")[:72]
    return cleaned or "observation"


def get_frame(frame_id: str) -> dict[str, Any]:
    if frame_id in FRAME_CACHE:
        return FRAME_CACHE[frame_id]
    raise KeyError(frame_id)


def get_fits_components(path: str | Path, subtract_zodi: bool = False):
    """Return IMAGE data, celestial WCS and header metadata from a SPHEREx MEF."""
    try:
        from astropy.io import fits
        from astropy.wcs import WCS
    except ImportError as exc:
        raise RuntimeError("مكتبة Astropy غير مثبّتة. ثبّت requirements.txt أولًا.") from exc

    with fits.open(path, memmap=False) as hdul:
        if "IMAGE" not in hdul or hdul["IMAGE"].data is None:
            raise ValueError("ملف FITS لا يحتوي على امتداد IMAGE صالح.")
        image_hdu = hdul["IMAGE"]
        image = np.asarray(image_hdu.data, dtype=np.float64).copy()
        if image.ndim != 2:
            raise ValueError("ملف Spectral Image يجب أن يحتوي صورة ثنائية الأبعاد في IMAGE.")
        zodi_present = "ZODI" in hdul and hdul["ZODI"].data is not None
        if subtract_zodi and zodi_present:
            image -= np.asarray(hdul["ZODI"].data, dtype=np.float64)
        wcs = WCS(image_hdu.header).celestial
        header = image_hdu.header
        meta = {
            "bunit": str(header.get("BUNIT", "")),
            "detector": str(header.get("DETECTOR", "")),
            "obs_id": str(header.get("OBSID", "")),
            "finast": header.get("FINAST"),
            "zodi_available": zodi_present,
            "image_shape": list(image.shape),
        }
        return image, wcs, meta


def stretched_gray(array: np.ndarray, limits: tuple[float, float] | None = None) -> Image.Image:
    arr = np.asarray(array, dtype=np.float64)
    finite = np.isfinite(arr)
    if not finite.any():
        raise ValueError("لا توجد بكسلات صالحة لعرض هذه الصورة.")
    if limits is None:
        low, high = np.nanpercentile(arr[finite], [1, 99.5])
    else:
        low, high = limits
    if not math.isfinite(float(low)) or not math.isfinite(float(high)) or high <= low:
        low, high = float(np.nanmin(arr[finite])), float(np.nanmax(arr[finite]))
        if high <= low:
            high = low + 1
    scaled = np.zeros(arr.shape, dtype=np.float64)
    scaled[finite] = np.clip((arr[finite] - low) / (high - low), 0, 1)
    stretched = np.arcsinh(8 * scaled) / np.arcsinh(8)
    return Image.fromarray(np.flipud(np.rint(stretched * 255).astype(np.uint8)), mode="L")


def save_preview(array: np.ndarray, destination: Path, limits=None) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    stretched_gray(array, limits=limits).save(destination)


def find_approx_wavelength(path: str | Path, ra: float, dec: float) -> tuple[float | None, str]:
    """Read WCS-WAVE for display only. It is not a substitute for CWAVE/CBAND."""
    try:
        import astropy.units as u
        from astropy.coordinates import SkyCoord
        from astropy.io import fits
        from astropy.wcs import WCS
        with fits.open(path, memmap=False) as hdul:
            hdr = hdul["IMAGE"].header
            x, y = WCS(hdr).celestial.world_to_pixel(SkyCoord(ra * u.deg, dec * u.deg))
            swcs = WCS(hdr, fobj=hdul, key="W")
            swcs.sip = None
            wave, width = swcs.pixel_to_world(x, y)
            return float(wave.to_value(u.micron)), "WCS-WAVE approximate; use CWAVE/CBAND for calibrated spectral science"
    except Exception as exc:
        return None, f"Wavelength estimate unavailable: {exc}"


def extract_mef_info(path: str | Path, ra: float, dec: float) -> dict[str, Any]:
    try:
        import astropy.units as u
        from astropy.coordinates import SkyCoord
        from astropy.io import fits
        from astropy.wcs import WCS
        with fits.open(path, memmap=False) as hdul:
            hdu = hdul["IMAGE"]
            wcs = WCS(hdu.header).celestial
            x, y = wcs.world_to_pixel(SkyCoord(ra * u.deg, dec * u.deg, frame="icrs"))
            inside = bool(np.isfinite(x) and np.isfinite(y) and 0 <= x < hdu.data.shape[1] and 0 <= y < hdu.data.shape[0])
            wave, wave_note = find_approx_wavelength(path, ra, dec)
            return {
                "target_pixel_x": float(x) if np.isfinite(x) else None,
                "target_pixel_y_fits": float(y) if np.isfinite(y) else None,
                "target_inside_image": inside,
                "approx_wavelength_um": wave,
                "wavelength_note": wave_note,
                "bunit": str(hdu.header.get("BUNIT", "")),
                "detector": str(hdu.header.get("DETECTOR", "")),
                "finast": hdul[0].header.get("FINAST"),
                "image_shape": list(hdu.data.shape),
                "zodi_available": "ZODI" in hdul,
            }
    except Exception as exc:
        return {"metadata_warning": str(exc)}


def make_preview_frame(fits_path: Path, preview_path: Path, frame_meta: dict[str, Any], ra: float, dec: float):
    image, _, header_meta = get_fits_components(fits_path, subtract_zodi=False)
    finite_mask = np.isfinite(image)
    finite_fraction = float(finite_mask.mean()) if image.size else 0.0
    if finite_fraction < 0.2 or float(np.ptp(image[finite_mask])) == 0.0:
        raise ValueError("القصاصة المنزّلة فارغة أو خارج تغطية هذه المشاهدة (بكسلات صالحة أقل من 20٪). جرّب مشاهدة أخرى أو زد حجم القصاصة.")
    save_preview(image, preview_path)
    details = extract_mef_info(fits_path, ra, dec)
    frame_id = frame_meta.get("obs_id") or fits_path.stem
    frame = {
        "id": frame_id,
        "date": frame_meta.get("observation_start_utc") or frame_meta.get("date") or "Unknown date",
        "detector": frame_meta.get("energy_bandpassname") or header_meta.get("detector") or "Unknown",
        "bandpass": frame_meta.get("energy_bandpassname") or header_meta.get("detector"),
        "collection": frame_meta.get("obs_collection") or "unknown",
        "wavelength_zone_um": details.get("approx_wavelength_um"),
        "wavelength_quality": details.get("wavelength_note"),
        "target_pixel_x": details.get("target_pixel_x"),
        "target_pixel_y_fits": details.get("target_pixel_y_fits"),
        "width": int(image.shape[1]), "height": int(image.shape[0]),
        "bunit": details.get("bunit") or header_meta.get("bunit"),
        "finast": details.get("finast"),
        "target_inside_image": details.get("target_inside_image"),
        "preview_url": f"/api/frames/{frame_id}/preview",
        "fits_url": f"/api/frames/{frame_id}/fits",
        "is_demo": False,
        "marker_kind": "fixed_coordinates",
        "finite_fraction": finite_fraction,
        "access_url": frame_meta.get("access_url"),
    }
    return frame, details


# ---------------------------------------------------------------------------
# Target context: name resolution + coordinate-driven frame selection
# ---------------------------------------------------------------------------
DEMO_TARGET = {
    "name": "WISE 0855−0714",
    "ra_deg": 133.7588,
    "dec_deg": -7.2422,
    "classification": "known very cold brown dwarf; used here as an astrometric test case",
}
DEMO_MATCH_ARCSEC = 3.0

# Small offline catalogue so the name box works without internet for common
# targets. Positions are rounded J2000 values (about 0.4 arcsec) except WISE 0855,
# which uses the epoch-2026 position already used by the bundled test data.
LOCAL_TARGETS: list[dict[str, Any]] = [
    {"name": "WISE 0855−0714", "ra_deg": 133.7588, "dec_deg": -7.2422, "kind": "قزم بني بارد",
     "aliases": ["WISE 0855-0714", "WISE 0855", "WISEA J085510.83-071442.5", "W0855", "WISE J0855-0714"],
     "note": "الموضع بحدود عام 2026 (يشمل الحركة الذاتية الكبيرة) كما في بيانات الاختبار."},
    {"name": "Barnard's Star", "ra_deg": 269.4521, "dec_deg": 4.6934, "kind": "نجم قزم أحمر",
     "aliases": ["Barnard", "Barnards Star", "نجم بارنارد", "GJ 699"],
     "note": "إحداثيات J2000؛ حركته الذاتية كبيرة (~10 ثانية قوسية/سنة) فالموضع الحالي مزاح عنها."},
    {"name": "Proxima Centauri", "ra_deg": 217.4289, "dec_deg": -62.6795, "kind": "نجم قزم أحمر",
     "aliases": ["Proxima", "Alpha Centauri C", "قنطورس الأقرب", "GJ 551"],
     "note": "إحداثيات J2000؛ توجد حركة ذاتية ملحوظة."},
    {"name": "Luhman 16", "ra_deg": 162.3279, "dec_deg": -53.3194, "kind": "قزمان بنيان",
     "aliases": ["WISE 1049-5319", "Luhman16"],
     "note": "إحداثيات تقريبية؛ حركة ذاتية كبيرة."},
    {"name": "Sirius", "ra_deg": 101.2872, "dec_deg": -16.7161, "kind": "نجم", "aliases": ["الشعرى", "الشعرى اليمانية", "Alpha CMa"],
     "note": "إحداثيات J2000."},
    {"name": "Betelgeuse", "ra_deg": 88.7929, "dec_deg": 7.4071, "kind": "نجم عملاق أحمر", "aliases": ["منكب الجوزاء", "Alpha Ori"],
     "note": "إحداثيات J2000."},
    {"name": "Vega", "ra_deg": 279.2347, "dec_deg": 38.7837, "kind": "نجم", "aliases": ["النسر الواقع", "Alpha Lyr"],
     "note": "إحداثيات J2000."},
    {"name": "Polaris", "ra_deg": 37.9546, "dec_deg": 89.2641, "kind": "نجم", "aliases": ["النجم القطبي", "Alpha UMi"],
     "note": "إحداثيات J2000."},
    {"name": "M31 — Andromeda Galaxy", "ra_deg": 10.6847, "dec_deg": 41.2688, "kind": "مجرة",
     "aliases": ["M31", "Andromeda", "Andromeda Galaxy", "NGC 224", "أندروميدا", "مجرة المرأة المسلسلة"],
     "note": "إحداثيات J2000 لمركز المجرة."},
    {"name": "M42 — Orion Nebula", "ra_deg": 83.8221, "dec_deg": -5.3911, "kind": "سديم",
     "aliases": ["M42", "Orion Nebula", "NGC 1976", "سديم الجبار"], "note": "إحداثيات J2000."},
    {"name": "M1 — Crab Nebula", "ra_deg": 83.6331, "dec_deg": 22.0145, "kind": "بقايا مستعر أعظم",
     "aliases": ["M1", "Crab Nebula", "NGC 1952", "سديم السرطان"], "note": "إحداثيات J2000."},
    {"name": "M87", "ra_deg": 187.7059, "dec_deg": 12.3911, "kind": "مجرة إهليلجية",
     "aliases": ["NGC 4486", "Virgo A"], "note": "إحداثيات J2000."},
    {"name": "Sagittarius A*", "ra_deg": 266.4168, "dec_deg": -29.0078, "kind": "مركز المجرة",
     "aliases": ["Sgr A*", "Sgr A", "Sagittarius A", "مركز المجرة"], "note": "إحداثيات J2000."},
]


def norm_name(text: str) -> str:
    """Case/space/dash-insensitive key (keeps Arabic letters and digits)."""
    text = (text or "").casefold()
    for ch in "−–—":
        text = text.replace(ch, "-")
    return re.sub(r"[\W_]+", "", text)


_LOCAL_INDEX: list[tuple[str, dict[str, Any]]] = []
for _t in LOCAL_TARGETS:
    for _alias in [_t["name"], *_t["aliases"]]:
        _LOCAL_INDEX.append((norm_name(_alias), _t))


class TargetNotFound(Exception):
    pass


class TargetServiceUnavailable(Exception):
    pass


_DECIMAL_COORD_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*(?:,|;|\s)\s*([+-]?\d+(?:\.\d+)?)\s*$")


def parse_coordinate_text(text: str) -> tuple[float, float] | None:
    """Accept 'RA Dec' in decimal degrees or sexagesimal text; None if it is a name."""
    cleaned = text.strip().replace("−", "-").replace("–", "-")
    match = _DECIMAL_COORD_RE.match(cleaned)
    if match:
        ra, dec = float(match.group(1)), float(match.group(2))
        if not (0 <= ra < 360 and -90 <= dec <= 90):
            raise ValueError("الإحداثيات خارج المدى: RA بين 0 و360 وDec بين -90 و+90.")
        return ra, dec
    numbers = re.findall(r"[+-]?\d+(?:\.\d+)?", cleaned)
    looks_sexagesimal = re.fullmatch(r"[\d\s:.+\-hmsd°′″'\"]+", cleaned.lower()) is not None and len(numbers) in (4, 5, 6)
    if looks_sexagesimal or re.search(r":|\d\s*h\s*\d", cleaned.lower()):
        try:
            import astropy.units as u
            from astropy.coordinates import SkyCoord
            coord = SkyCoord(cleaned, unit=(u.hourangle, u.deg), frame="icrs")
            return float(coord.ra.deg) % 360.0, float(coord.dec.deg)
        except Exception:
            return None
    return None


def parse_sesame_text(text: str) -> dict[str, Any] | None:
    """Parse the CDS Sesame '-oI/SNV' plain-text answer."""
    source = None
    main_id = None
    labels = {"S": "SIMBAD", "N": "NED", "V": "VizieR"}
    for line in text.splitlines():
        line = line.strip()
        m_src = re.match(r"#=([SNV])=", line)
        if m_src:
            source = labels.get(m_src.group(1))
            continue
        if line.startswith("%I.0") and main_id is None:
            main_id = re.sub(r"^NAME\s+", "", line[4:].strip()) or None
            continue
        if line.startswith("%J"):
            m = re.match(r"%J\s+([+-]?\d+(?:\.\d+)?)\s+([+-]?\d+(?:\.\d+)?)", line)
            if m:
                ra, dec = float(m.group(1)) % 360.0, float(m.group(2))
                if -90 <= dec <= 90:
                    return {"ra_deg": ra, "dec_deg": dec, "main_id": main_id, "service": source or "Sesame"}
    return None


SESAME_URLS = (
    "https://cds.unistra.fr/cgi-bin/nph-sesame/-oI/SNV?",
    "https://cdsweb.u-strasbg.fr/cgi-bin/nph-sesame/-oI/SNV?",
    "https://vizier.cds.unistra.fr/viz-bin/nph-sesame/-oI/SNV?",
)


def sesame_lookup(name: str) -> dict[str, Any] | None:
    """Resolve any SIMBAD/NED/VizieR name. None = not found; raises when unreachable."""
    last_error: Exception | None = None
    for base in SESAME_URLS:
        try:
            resp = requests.get(base + quote(name, safe=""), timeout=(6, 12))
            resp.raise_for_status()
            return parse_sesame_text(resp.text)
        except requests.RequestException as exc:
            last_error = exc
    raise TargetServiceUnavailable(str(last_error))


def resolve_target_name(query: str) -> dict[str, Any]:
    q = (query or "").strip()
    if not q:
        raise ValueError("اكتب اسم الجرم أو الإحداثيات.")
    if len(q) > 120:
        raise ValueError("النص طويل جدًا.")

    coords = parse_coordinate_text(q)
    if coords:
        ra, dec = coords
        return {"name": f"RA {ra:.4f}° · Dec {dec:+.4f}°", "ra_deg": ra, "dec_deg": dec,
                "source": "coordinates", "kind": "إحداثيات مخصصة",
                "note": "إحداثيات أدخلها المستخدم مباشرة."}

    key = norm_name(q)
    matches: list[dict[str, Any]] = []
    for alias_key, target in _LOCAL_INDEX:
        if alias_key == key and target not in matches:
            matches.append(target)
    if not matches and len(key) >= 4:
        for alias_key, target in _LOCAL_INDEX:
            if alias_key.startswith(key) and target not in matches:
                matches.append(target)
    if matches:
        t = matches[0]
        return {"name": t["name"], "ra_deg": t["ra_deg"], "dec_deg": t["dec_deg"], "source": "local",
                "kind": t["kind"], "note": t["note"],
                "alternatives": [m["name"] for m in matches[1:]]}

    online_error: Exception | None = None
    try:
        found = sesame_lookup(q)
        if found:
            return {"name": found["main_id"] or q, "ra_deg": found["ra_deg"], "dec_deg": found["dec_deg"],
                    "source": found["service"], "kind": "نتيجة من خدمة الأسماء",
                    "note": "إحداثيات ICRS/J2000 من أرشيف CDS؛ الأجرام ذات الحركة الذاتية الكبيرة قد تنزاح عن موضعها وقت مشاهدات SPHEREx."}
    except TargetServiceUnavailable as exc:
        online_error = exc
    if online_error is not None:
        # Last chance: astropy's own resolver (uses a different client path).
        try:
            from astropy.coordinates import SkyCoord
            coord = SkyCoord.from_name(q)
            return {"name": q, "ra_deg": float(coord.ra.deg) % 360.0, "dec_deg": float(coord.dec.deg),
                    "source": "astropy", "kind": "نتيجة من خدمة الأسماء",
                    "note": "إحداثيات ICRS/J2000 عبر Astropy."}
        except Exception:
            raise TargetServiceUnavailable(
                "تعذر الاتصال بخدمة أسماء الأجرام. الاسم غير موجود في القائمة المحلية؛ "
                "تحقق من الإنترنت أو أدخل الإحداثيات (RA Dec) مباشرة."
            ) from online_error
    raise TargetNotFound(f"لم أجد جرمًا باسم «{q}». جرّب اسمًا كتالوجيًا (مثل M31 أو HD 189733) أو أدخل RA وDec.")


def angular_sep_arcsec(ra1: float, dec1: float, ra2: float, dec2: float) -> float:
    r1, d1, r2, d2 = map(math.radians, (ra1, dec1, ra2, dec2))
    a = math.sin((d2 - d1) / 2) ** 2 + math.cos(d1) * math.cos(d2) * math.sin((r2 - r1) / 2) ** 2
    return math.degrees(2 * math.asin(min(1.0, math.sqrt(a)))) * 3600.0


GEOM_CACHE: dict[str, dict[str, Any]] = {}


def frame_geometry(frame_id: str) -> dict[str, Any]:
    """Cached WCS + size of a frame, read from the FITS header only (cheap)."""
    cached = FRAME_CACHE.get(frame_id)
    if cached is None:
        raise KeyError(frame_id)
    path = Path(cached["fits_path"])
    mtime = path.stat().st_mtime
    geom = GEOM_CACHE.get(frame_id)
    if geom and geom["mtime"] == mtime:
        return geom
    from astropy.io import fits
    from astropy.wcs import WCS
    header = fits.getheader(path, extname="IMAGE")
    geom = {
        "mtime": mtime,
        "wcs": WCS(header).celestial,
        "width": int(header["NAXIS1"]),
        "height": int(header["NAXIS2"]),
    }
    GEOM_CACHE[frame_id] = geom
    return geom


def project_to_frame(frame_id: str, ra: float, dec: float) -> tuple[float, float, bool] | None:
    geom = frame_geometry(frame_id)
    x, y = geom["wcs"].world_to_pixel_values(ra, dec)
    x, y = float(x), float(y)
    if not (math.isfinite(x) and math.isfinite(y)):
        return None
    inside = -0.5 <= x <= geom["width"] - 0.5 and -0.5 <= y <= geom["height"] - 0.5
    return x, y, bool(inside)


def ensure_discovery_store():
    if not DISCOVERY_FILE.exists():
        write_json_atomic(DISCOVERY_FILE, [])


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/demo/wise0855/<path:filename>")
def demo_file(filename: str):
    return send_from_directory(DEMO_ROOT, filename, conditional=True)


@app.get("/api/health")
def health():
    return jsonify({
        "status": "ok",
        "app": "Astro Changers SPHEREx Detective Lab",
        "available_frames": len(FRAME_CACHE),
        "internet_archive_access": "available when this server's computer has internet access",
    })


@app.get("/api/demo")
def demo_data():
    return jsonify({
        "status": "success",
        "target": DEMO_TARGET,
        "frames": available_frames(),
        "astrometry": DEMO_RESULTS.get("analysis", {}),
        "validation_status": DEMO_RESULTS.get("status", "EXPLORATORY"),
        "warning": "Preliminary motion-consistency analysis only. This is not a confirmed new detection.",
    })


@app.get("/api/demo/fits/<frame_id>")
def demo_fits(frame_id: str):
    frame = FRAME_CACHE.get(frame_id)
    if not frame:
        return error("المشاهدة غير موجودة.", 404)
    return send_file(frame["fits_path"], as_attachment=True, download_name=f"{frame_id}.fits")


@app.get("/api/targets")
def list_targets():
    return jsonify({"status": "success", "targets": [
        {"name": t["name"], "ra_deg": t["ra_deg"], "dec_deg": t["dec_deg"], "kind": t["kind"], "aliases": t["aliases"]}
        for t in LOCAL_TARGETS
    ]})


@app.route("/api/resolve", methods=["GET", "POST"])
def resolve_target():
    """Search by object name (or 'RA Dec' text) and return sky coordinates."""
    payload = request.get_json(silent=True) or {}
    query = request.args.get("q") or payload.get("q") or payload.get("name") or ""
    try:
        result = resolve_target_name(str(query))
        result["is_demo_target"] = angular_sep_arcsec(
            result["ra_deg"], result["dec_deg"], DEMO_TARGET["ra_deg"], DEMO_TARGET["dec_deg"]
        ) <= DEMO_MATCH_ARCSEC
        return jsonify({"status": "success", "query": str(query).strip(), **result})
    except ValueError as exc:
        return error(str(exc), 400)
    except TargetNotFound as exc:
        return error(str(exc), 404)
    except TargetServiceUnavailable as exc:
        return error(str(exc), 502)


@app.post("/api/frames/locate")
def locate_frames():
    """Frames that actually cover the given sky position, with a fresh target pixel in each."""
    data = request.get_json(silent=True) or {}
    try:
        ra, dec = parse_coords(data)
    except ValueError as exc:
        return error(str(exc), 400)
    only_covering = bool(data.get("only_covering", True))
    demo_match = angular_sep_arcsec(ra, dec, DEMO_TARGET["ra_deg"], DEMO_TARGET["dec_deg"]) <= DEMO_MATCH_ARCSEC
    frames: list[dict[str, Any]] = []
    known = 0
    for public in available_frames():
        known += 1
        item = dict(public)
        stored_ok = demo_match and item.get("is_demo") and item.get("target_pixel_x") is not None \
            and item.get("target_pixel_y_fits") is not None
        try:
            projected = project_to_frame(item["id"], ra, dec)
        except Exception:
            projected = None
        if stored_ok:
            # Bundled test frames keep their per-epoch proper-motion-corrected marker.
            x, y = float(item["target_pixel_x"]), float(item["target_pixel_y_fits"])
            w, h = float(item.get("width") or 0), float(item.get("height") or 0)
            item["target_inside_image"] = bool(-0.5 <= x <= w - 0.5 and -0.5 <= y <= h - 0.5)
            item["marker_kind"] = "predicted_motion"
        elif projected is not None:
            item["target_pixel_x"], item["target_pixel_y_fits"], item["target_inside_image"] = projected
            item["marker_kind"] = "fixed_coordinates"
        else:
            item["target_pixel_x"] = item["target_pixel_y_fits"] = None
            item["target_inside_image"] = False
            item["marker_kind"] = "none"
        item["covers"] = bool(item["target_inside_image"])
        if only_covering and not item["covers"]:
            continue
        frames.append(item)
    return jsonify({
        "status": "success", "ra_deg": ra, "dec_deg": dec,
        "is_demo_target": demo_match, "frames": frames,
        "covering": len(frames) if only_covering else sum(1 for f in frames if f["covers"]),
        "known_frames": known,
    })


@app.post("/api/search")
@app.post("/api/query-nasa-irsa")
def query_nasa_irsa():
    data = request.get_json(silent=True) or {}
    try:
        ra, dec, resolved_target = coords_or_name(data)
        radius = safe_number(data.get("radius_arcsec", data.get("radius", 3.0)), 3.0)
        if radius is None or not 0.1 <= radius <= 600:
            raise ValueError("نصف قطر البحث يجب أن يكون بين 0.1 و600 ثانية قوسية.")
        collection = str(data.get("collection", "spherex_dr1"))
        if collection not in ALLOWED_COLLECTIONS:
            raise ValueError("اختر مجموعة SPHEREx DR1 أو QR3 من القائمة.")
        limit = int(data.get("limit", 100))
        limit = max(1, min(limit, 500))
        observations = irsa_search(ra, dec, radius, collection, limit)
        token = uuid.uuid4().hex[:12]
        SEARCH_CACHE[token] = {"ra": ra, "dec": dec, "collection": collection, "observations": observations}
        with LOCK:
            # Bound the in-memory search cache.
            if len(SEARCH_CACHE) > 25:
                for key in list(SEARCH_CACHE)[:10]:
                    SEARCH_CACHE.pop(key, None)
        return jsonify({
            "status": "success", "search_id": token,
            "total_observations": len(observations), "observations": observations,
            "query": {"ra": ra, "dec": dec, "radius_arcsec": radius, "collection": collection},
            "resolved_target": resolved_target,
            "note": "هذه سجلات أرشيف حقيقية. قد لا تحتوي كل النتائج على بيانات قابلة للتحميل أو تغطية كاملة للهدف.",
        })
    except ValueError as exc:
        return error(str(exc), 400)
    except Exception as exc:
        return error(f"تعذر الاستعلام من IRSA: {exc}", 502)


def _discard_failed_download(target: Path | None) -> None:
    """Remove a half-made/blank download so it can never appear in the timeline."""
    try:
        if target is not None and target.is_dir() and not (target / "metadata.json").exists():
            shutil.rmtree(target, ignore_errors=True)
    except OSError:
        pass


@app.delete("/api/frames/<frame_id>")
def delete_downloaded_frame(frame_id: str):
    cached = FRAME_CACHE.get(frame_id)
    if not cached or cached.get("is_demo"):
        return error("لا يمكن حذف بيانات الاختبار أو مشاهدة غير موجودة.", 404)
    FRAME_CACHE.pop(frame_id, None)
    folder = (DOWNLOAD_ROOT / safe_id(frame_id)).resolve()
    if DOWNLOAD_ROOT.resolve() in folder.parents:
        shutil.rmtree(folder, ignore_errors=True)
    return jsonify({"status": "success", "deleted": frame_id})


@app.post("/api/download")
def download_observation():
    data = request.get_json(silent=True) or {}
    target = None
    try:
        ra, dec = parse_coords(data)
        url = validate_irsa_url(str(data.get("access_url", "")))
        size_arcmin = safe_number(data.get("size_arcmin", 4.0), 4.0)
        if size_arcmin is None or not 0.5 <= size_arcmin <= 12:
            raise ValueError("حجم القصاصة يجب أن يكون بين 0.5 و12 دقيقة قوسية.")
        obs_id = safe_id(str(data.get("obs_id", "observation")))
        cutout_url = make_cutout_url(url, ra, dec, size_arcmin / 60.0)
        fingerprint = hashlib.sha256(cutout_url.encode("utf-8")).hexdigest()[:10]
        frame_id = f"{obs_id}_{fingerprint}"
        target = DOWNLOAD_ROOT / frame_id
        fits_path, preview_path = target / "image.fits", target / "preview.png"
        target.mkdir(parents=True, exist_ok=True)
        if not fits_path.exists():
            with requests.get(cutout_url, stream=True, timeout=(20, 180)) as resp:
                resp.raise_for_status()
                content_type = resp.headers.get("Content-Type", "").lower()
                tmp_path = fits_path.with_suffix(".fits.part")
                total = 0
                with tmp_path.open("wb") as out:
                    for chunk in resp.iter_content(1024 * 1024):
                        if chunk:
                            total += len(chunk)
                            if total > 120 * 1024 * 1024:
                                raise ValueError("حجم القصاصة تجاوز الحد الآمن 120 MB.")
                            out.write(chunk)
                with tmp_path.open("rb") as f:
                    if f.read(9) != b"SIMPLE  =":
                        raise ValueError(f"لم يُرجع IRSA ملف FITS صالحًا (Content-Type: {content_type}).")
                tmp_path.replace(fits_path)
        frame_meta = {
            "obs_id": obs_id,
            "observation_start_utc": data.get("observation_start_utc"),
            "energy_bandpassname": data.get("energy_bandpassname"),
            "obs_collection": data.get("obs_collection") or data.get("collection") or "unknown",
            "access_url": url,
        }
        frame, details = make_preview_frame(fits_path, preview_path, frame_meta, ra, dec)
        frame["id"] = frame_id
        frame["preview_url"] = f"/api/frames/{frame_id}/preview"
        frame["fits_url"] = f"/api/frames/{frame_id}/fits"
        frame["cutout_size_arcmin"] = size_arcmin
        frame["query_ra_deg"] = ra
        frame["query_dec_deg"] = dec
        FRAME_CACHE[frame_id] = {**frame, "fits_path": str(fits_path), "preview_path": str(preview_path)}
        write_json_atomic(target / "metadata.json", {"frame": frame, "details": details, "cutout_url": cutout_url})
        return jsonify({"status": "success", "frame": frame, "details": details})
    except ValueError as exc:
        _discard_failed_download(target)
        return error(str(exc), 400)
    except Exception as exc:
        _discard_failed_download(target)
        return error(f"تعذر تنزيل/تحضير المشاهدة: {exc}", 502)


@app.get("/api/frames/<frame_id>/preview")
def frame_preview(frame_id: str):
    try:
        frame = get_frame(frame_id)
        return send_file(frame["preview_path"], mimetype="image/png", conditional=True)
    except KeyError:
        return error("المعاينة غير موجودة.", 404)


@app.get("/api/frames/<frame_id>/fits")
def frame_fits(frame_id: str):
    try:
        frame = get_frame(frame_id)
        return send_file(frame["fits_path"], as_attachment=True, download_name=f"{frame_id}.fits")
    except KeyError:
        return error("ملف FITS غير موجود.", 404)


def resolve_pair(frame_a_id: str, frame_b_id: str):
    a = get_frame(frame_a_id)
    b = get_frame(frame_b_id)
    path_a, path_b = Path(a["fits_path"]), Path(b["fits_path"])
    if not path_a.exists() or not path_b.exists():
        raise FileNotFoundError("ملف FITS لإحدى المشاهدتين غير موجود.")
    return a, b, path_a, path_b


def reproject_pair(frame_a, frame_b, path_a: Path, path_b: Path, subtract_zodi=False):
    try:
        from reproject import reproject_interp
    except ImportError as exc:
        raise RuntimeError("تحتاج مكتبة reproject لمحاذاة الصور. ثبّت requirements.txt.") from exc
    img_a, wcs_a, meta_a = get_fits_components(path_a, subtract_zodi=subtract_zodi)
    img_b, wcs_b, meta_b = get_fits_components(path_b, subtract_zodi=subtract_zodi)
    aligned_b, footprint = reproject_interp((img_b, wcs_b), wcs_a, shape_out=img_a.shape, order="bilinear")
    valid = np.isfinite(img_a) & np.isfinite(aligned_b) & (footprint > 0.5)
    if valid.sum() < max(30, int(img_a.size * 0.1)):
        raise ValueError("التداخل بين الصورتين بعد محاذاة WCS أقل من الحد المطلوب.")
    return img_a, aligned_b, valid, meta_a, meta_b, float(valid.mean())


def pair_assessment(a: dict[str, Any], b: dict[str, Any], meta_a: dict[str, Any], meta_b: dict[str, Any]) -> dict[str, Any]:
    wa, wb = safe_number(a.get("wavelength_zone_um")), safe_number(b.get("wavelength_zone_um"))
    delta = abs(wa - wb) if wa is not None and wb is not None else None
    same_detector = (a.get("bandpass") or a.get("detector")) == (b.get("bandpass") or b.get("detector"))
    same_release = a.get("collection") == b.get("collection")
    same_units = bool(meta_a.get("bunit")) and meta_a.get("bunit") == meta_b.get("bunit")
    exact_wave_calibration = False  # CWAVE/CBAND products are not loaded in this MVP.
    psf_matched = False            # ePSF/PSF matching is not yet implemented in this UI version.
    flags_masked = False           # Raw flag maps are available in FITS, but no reviewed bit-mask policy is applied yet.
    basic_compatibility = same_detector and same_release and same_units and (delta is not None and delta <= 0.01)
    return {
        "same_detector": same_detector,
        "same_release": same_release,
        "same_units": same_units,
        "wavelength_a_um_approx": wa,
        "wavelength_b_um_approx": wb,
        "wavelength_delta_um_approx": delta,
        "basic_compatibility": basic_compatibility,
        "exact_cwave_cband_loaded": exact_wave_calibration,
        "psf_matched": psf_matched,
        "flags_policy_applied": flags_masked,
        "quantitative_science_ready": bool(basic_compatibility and exact_wave_calibration and psf_matched and flags_masked),
        "interpretation": "عرض بصري فقط في هذه النسخة؛ لا تستخدم فرق الصورة كقياس فيزيائي أو دليل اكتشاف.",
    }


@app.post("/api/align")
def align_images():
    data = request.get_json(silent=True) or {}
    try:
        a, b, pa, pb = resolve_pair(str(data.get("image_a", "")), str(data.get("image_b", "")))
        img_a, img_b, valid, ma, mb, overlap = reproject_pair(a, b, pa, pb, bool(data.get("subtract_zodi", False)))
        vals = np.concatenate([img_a[valid], img_b[valid]])
        limits = tuple(np.nanpercentile(vals, [1, 99.5]))
        token = uuid.uuid4().hex[:12]
        out_dir = TEMP_ROOT / token
        out_dir.mkdir(parents=True, exist_ok=True)
        save_preview(np.where(valid, img_a, np.nan), out_dir / "a.png", limits)
        save_preview(np.where(valid, img_b, np.nan), out_dir / "b_aligned.png", limits)
        assessment = pair_assessment(a, b, ma, mb)
        return jsonify({
            "status": "success", "aligned_a_url": f"/api/temp/{token}/a.png",
            "aligned_b_url": f"/api/temp/{token}/b_aligned.png",
            "overlap_fraction": overlap, "assessment": assessment,
            "note": "تمت إعادة إسقاط الصورة B إلى WCS الصورة A. المحاذاة المكانية لا تعني تطابق PSF أو الطيف.",
        })
    except KeyError:
        return error("اختر مشاهدتين موجودتين في عارض الصور.", 404)
    except Exception as exc:
        return error(f"تعذرت محاذاة الصورتين: {exc}", 400)


@app.post("/api/difference")
def image_difference():
    data = request.get_json(silent=True) or {}
    try:
        a, b, pa, pb = resolve_pair(str(data.get("image_a", "")), str(data.get("image_b", "")))
        img_a, img_b, valid, ma, mb, overlap = reproject_pair(a, b, pa, pb, bool(data.get("subtract_zodi", True)))
        assessment = pair_assessment(a, b, ma, mb)
        residual = np.full(img_a.shape, np.nan, dtype=np.float64)
        residual[valid] = img_a[valid] - img_b[valid]
        vals = residual[valid]
        median = float(np.nanmedian(vals))
        mad = float(np.nanmedian(np.abs(vals - median)))
        robust_sigma = 1.4826 * mad if mad > 0 else float(np.nanstd(vals))
        amplitude = float(np.nanpercentile(np.abs(vals - median), 99))
        amplitude = amplitude if amplitude > 0 and math.isfinite(amplitude) else 1.0
        norm = np.clip((residual - median) / amplitude, -1, 1)
        # Diverging residual map: blue negative, near-black neutral, amber positive.
        rgb = np.zeros((*norm.shape, 3), dtype=np.uint8)
        pos = np.isfinite(norm) & (norm >= 0)
        neg = np.isfinite(norm) & (norm < 0)
        rgb[pos, 0] = (220 * norm[pos]).astype(np.uint8)
        rgb[pos, 1] = (105 * norm[pos]).astype(np.uint8)
        rgb[pos, 2] = (30 * norm[pos]).astype(np.uint8)
        rgb[neg, 0] = (35 * (-norm[neg])).astype(np.uint8)
        rgb[neg, 1] = (120 * (-norm[neg])).astype(np.uint8)
        rgb[neg, 2] = (220 * (-norm[neg])).astype(np.uint8)
        rgb = np.flipud(rgb)
        token = uuid.uuid4().hex[:12]
        out_path = TEMP_ROOT / token / "difference.png"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        Image.fromarray(rgb, mode="RGB").save(out_path)
        warnings = [
            "الصورة ناتج طرح بعد محاذاة WCS، لكنها ليست قياسًا ضوئيًا معايرًا.",
            "لم تُطبّق مطابقة PSF/ePSF أو معايرة CWAVE/CBAND أو سياسة أقنعة FLAGS معتمدة.",
            "قد تظهر فروق طيفية أو اختلافات الخلفية كأنها تغير زمني.",
        ]
        if not assessment["same_detector"]:
            warnings.append("الكاشف مختلف بين المشاهدتين.")
        if assessment["wavelength_delta_um_approx"] is not None and assessment["wavelength_delta_um_approx"] > 0.01:
            warnings.append("التقدير التقريبي للطول الموجي مختلف؛ لا تفسّر الألوان كحركة أو تغير في السطوع.")
        if not assessment["same_release"]:
            warnings.append("إصدارا البيانات مختلفان.")
        return jsonify({
            "status": "success", "image_url": f"/api/temp/{token}/difference.png",
            "overlap_fraction": overlap, "median_residual": median,
            "robust_sigma": robust_sigma, "display_amplitude": amplitude,
            "assessment": assessment, "warnings": warnings,
            "quantitative_science_ready": False,
        })
    except KeyError:
        return error("اختر مشاهدتين موجودتين في عارض الصور.", 404)
    except Exception as exc:
        return error(f"تعذر طرح الصورتين: {exc}", 400)


@app.get("/api/temp/<token>/<filename>")
def temp_image(token: str, filename: str):
    if not re.fullmatch(r"[A-Fa-f0-9]{12}", token) or filename not in {"a.png", "b_aligned.png", "difference.png", "channel.png"}:
        return error("المسار المؤقت غير صالح.", 404)
    return send_from_directory(TEMP_ROOT / token, filename, conditional=True)


@app.post("/api/cubes/search")
def search_cubes():
    data = request.get_json(silent=True) or {}
    try:
        ra, dec, resolved_target = coords_or_name(data)
        radius = safe_number(data.get("radius_arcsec", 5), 5)
        if radius is None or not 0.1 <= radius <= 600:
            raise ValueError("نصف قطر بحث المكعب يجب أن يكون بين 0.1 و600 ثانية قوسية.")
        rows = irsa_search(ra, dec, radius, CUBE_COLLECTION, limit=20)
        search_id = uuid.uuid4().hex[:12]
        SEARCH_CACHE[search_id] = {"ra": ra, "dec": dec, "collection": CUBE_COLLECTION, "observations": rows}
        return jsonify({
            "status": "success", "search_id": search_id,
            "total_cubes": len(rows), "cubes": rows, "resolved_target": resolved_target,
            "note": "مكعبات DR1 تضم 102 قناة. تنزيل ملف FITS كامل قد يستهلك مساحة ونطاقًا كبيرين.",
        })
    except ValueError as exc:
        return error(str(exc), 400)
    except Exception as exc:
        return error(f"تعذر البحث عن مكعبات SPHEREx: {exc}", 502)


def download_large_fits(url: str, destination: Path, max_bytes: int = 320 * 1024 * 1024):
    validate_irsa_url(url, allow_cube=True)
    temp = destination.with_suffix(destination.suffix + ".part")
    total = 0
    with requests.get(url, stream=True, timeout=(25, 300)) as resp:
        resp.raise_for_status()
        with temp.open("wb") as out:
            for chunk in resp.iter_content(1024 * 1024):
                if chunk:
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"ملف المكعب تجاوز الحد الآمن {max_bytes // (1024*1024)} MB.")
                    out.write(chunk)
    with temp.open("rb") as f:
        if f.read(9) != b"SIMPLE  =":
            raise ValueError("الملف الذي أعاده الأرشيف ليس FITS صالحًا.")
    temp.replace(destination)


def extract_channel_wavelengths(hdul, nchan: int):
    """Read the channel-center wavelengths from SPECTRAL_CHANNELS where possible."""
    try:
        import astropy.units as u
    except ImportError:
        return [None] * nchan, "تعذر تحميل وحدات Astropy."
    for hdu in hdul:
        name = str(getattr(hdu, "name", "")).upper()
        if "SPECTRAL_CHANNELS" not in name and "SPECTRAL" not in name:
            continue
        data = getattr(hdu, "data", None)
        if data is None or not getattr(data, "dtype", None) or not data.dtype.names:
            continue
        cols = list(data.dtype.names)
        candidates = sorted(cols, key=lambda c: (0 if any(k in c.lower() for k in ("wave", "lambda", "lam")) else 1))
        for col in candidates:
            low = col.lower()
            if any(x in low for x in ("min", "max", "low", "high", "edge", "width", "resolution")):
                continue
            try:
                raw = np.asarray(data[col]).squeeze()
                if raw.size != nchan or raw.dtype.kind not in "fiu":
                    continue
                values = raw.astype(float).reshape(-1)
                unit_text = ""
                try:
                    idx = cols.index(col)
                    unit_text = getattr(hdu.columns[idx], "unit", None) or ""
                except Exception:
                    pass
                if unit_text:
                    try:
                        values = (values * u.Unit(unit_text)).to_value(u.micron)
                    except Exception:
                        continue
                else:
                    # Only accept numeric values plausibly expressed in microns.
                    if not (np.nanmin(values) > 0.05 and np.nanmax(values) < 20):
                        continue
                return [float(x) if np.isfinite(x) else None for x in values], f"Spectral channel wavelength table: {col} ({unit_text or 'micron inferred from table scale'})."
            except Exception:
                continue
    return [None] * nchan, "لم يُعثر على عمود مراكز أطوال موجية واضح داخل SPECTRAL_CHANNELS؛ لن نخترع قيمًا للقنوات."


def extract_cube_spectrum(cube_path: Path, ra: float, dec: float):
    try:
        import astropy.units as u
        from astropy.coordinates import SkyCoord
        from astropy.io import fits
        from astropy.wcs import WCS
    except ImportError as exc:
        raise RuntimeError("تحتاج Astropy لقراءة مكعب FITS.") from exc
    with fits.open(cube_path, memmap=True) as hdul:
        image_hdu = hdul["IMAGE"] if "IMAGE" in hdul else next((h for h in hdul if getattr(h.data, "ndim", 0) == 3), None)
        if image_hdu is None or image_hdu.data is None:
            raise ValueError("لم أجد امتداد IMAGE ثلاثي الأبعاد في ملف المكعب.")
        # Keep the large FITS cube memory-mapped. Cast only the 102 sampled
        # pixel values below instead of copying the full 512x512x102 cube.
        cube = image_hdu.data
        if cube.ndim != 3:
            raise ValueError(f"المكعب يجب أن يكون ثلاثي الأبعاد؛ الأبعاد الحالية {cube.shape}.")
        if cube.shape[0] == 102:
            nchan, height, width = cube.shape
            spectral_axis = 0
        elif cube.shape[-1] == 102:
            height, width, nchan = cube.shape
            spectral_axis = 2
        else:
            raise ValueError(f"لم أجد محورًا طيفيًا بطول 102 قناة. أبعاد الملف: {cube.shape}.")
        celestial = WCS(image_hdu.header).celestial
        x, y = celestial.world_to_pixel(SkyCoord(ra * u.deg, dec * u.deg, frame="icrs"))
        x, y = float(x), float(y)  # WCS returns 0-d arrays; round() needs plain floats
        if not (np.isfinite(x) and np.isfinite(y)):
            raise ValueError("تعذر تحويل الإحداثيات إلى بكسل عبر WCS.")
        ix, iy = int(round(x)), int(round(y))
        if not (0 <= ix < width and 0 <= iy < height):
            raise ValueError(f"الإحداثيات خارج المكعب. البكسل المحسوب ({x:.1f},{y:.1f}) وحجم الصورة {width}×{height}.")
        flux = np.asarray(cube[:, iy, ix] if spectral_axis == 0 else cube[iy, ix, :], dtype=np.float64)
        waves, wave_note = extract_channel_wavelengths(hdul, nchan)
        flags = None
        hits = None
        if "FLAGS" in hdul and hdul["FLAGS"].data is not None:
            farr = np.asarray(hdul["FLAGS"].data)
            if farr.shape == cube.shape:
                flags = np.asarray(farr[:, iy, ix] if spectral_axis == 0 else farr[iy, ix, :])
        if "NHITS" in hdul and hdul["NHITS"].data is not None:
            harr = np.asarray(hdul["NHITS"].data)
            if harr.shape == cube.shape:
                hits = np.asarray(harr[:, iy, ix] if spectral_axis == 0 else harr[iy, ix, :])
        channels = []
        for idx, value in enumerate(flux):
            channel_number = idx + 1
            blank = channel_number in (51, 52)
            valid = np.isfinite(value) and not blank
            channels.append({
                "channel": channel_number,
                "wavelength_um": waves[idx],
                "flux_mjy_sr": float(value) if valid else None,
                "flags_raw": int(flags[idx]) if flags is not None else None,
                "nhits": int(hits[idx]) if hits is not None else None,
                "blank_channel_documented": blank,
            })
        return {
            "status": "success", "cube_filename": cube_path.name,
            "ra_deg": ra, "dec_deg": dec, "pixel_x": float(x), "pixel_y": float(y),
            "image_width": width, "image_height": height,
            "bunit": str(image_hdu.header.get("BUNIT", "MJy/sr")),
            "channels": channels, "wavelength_note": wave_note,
            "note": "هذه قيمة طيفية من بكسل أقرب إحداثية سماوية، وليست قياسًا متكاملًا لمصدر. راجع NHITS وFLAGS وPSF واستخراج المصدر قبل تفسيرها.",
            "known_blank_channels": [51, 52],
        }


@app.post("/api/cubes/upload")
def upload_cube():
    if "file" not in request.files:
        return error("اختر ملف مكعب FITS أولًا.", 400)
    file = request.files["file"]
    try:
        ra, dec = parse_coords(request.form.to_dict())
        if not file.filename or not file.filename.lower().endswith((".fits", ".fit", ".fts")):
            raise ValueError("ارفع ملف FITS للمكعب الطيفي.")
        cube_id = uuid.uuid4().hex[:12]
        name = secure_filename(file.filename) or "spherex_cube.fits"
        cube_path = CUBE_ROOT / f"{cube_id}_{name}"
        file.save(cube_path)
        spectrum = extract_cube_spectrum(cube_path, ra, dec)
        CUBE_CACHE[cube_id] = {"path": str(cube_path), "filename": name}
        spectrum["cube_id"] = cube_id
        return jsonify(spectrum)
    except ValueError as exc:
        return error(str(exc), 400)
    except Exception as exc:
        return error(f"تعذر تحميل المكعب واستخراج الطيف: {exc}", 400)


@app.post("/api/cubes/download")
def download_cube():
    data = request.get_json(silent=True) or {}
    try:
        ra, dec = parse_coords(data)
        url = validate_irsa_url(str(data.get("access_url", "")), allow_cube=True)
        token = uuid.uuid4().hex[:12]
        name = safe_id(str(data.get("obs_id", "spherex_cube"))) + ".fits"
        path = CUBE_ROOT / f"{token}_{name}"
        download_large_fits(url, path)
        spectrum = extract_cube_spectrum(path, ra, dec)
        CUBE_CACHE[token] = {"path": str(path), "filename": name}
        spectrum["cube_id"] = token
        return jsonify(spectrum)
    except ValueError as exc:
        return error(str(exc), 400)
    except Exception as exc:
        return error(f"تعذر تنزيل المكعب الطيفي: {exc}", 502)


@app.post("/api/cubes/spectrum")
def cube_spectrum_at_coords():
    data = request.get_json(silent=True) or {}
    try:
        ra, dec = parse_coords(data)
        cube_id = str(data.get("cube_id", ""))
        item = CUBE_CACHE.get(cube_id)
        if not item:
            raise ValueError("المكعب غير محمّل. ارفعه أو نزّله من نتيجة بحث أولًا.")
        result = extract_cube_spectrum(Path(item["path"]), ra, dec)
        result["cube_id"] = cube_id
        return jsonify(result)
    except Exception as exc:
        return error(f"تعذر استخراج الطيف: {exc}", 400)


@app.get("/api/discoveries")
def list_discoveries():
    ensure_discovery_store()
    return jsonify({"status": "success", "discoveries": read_json(DISCOVERY_FILE, [])})


@app.get("/api/cubes/<cube_id>/channel/<int:channel_number>")
def cube_channel_image(cube_id: str, channel_number: int):
    """Render a single real spectral channel from the loaded DR1 cube."""
    item = CUBE_CACHE.get(cube_id)
    if not item:
        return error("المكعب غير محمّل على هذا الخادم. ارفعه أو نزّله من جديد.", 404)
    if not 1 <= channel_number <= 102:
        return error("رقم القناة يجب أن يكون بين 1 و102.", 400)
    try:
        from astropy.io import fits
        with fits.open(item["path"], memmap=True) as hdul:
            image_hdu = hdul["IMAGE"] if "IMAGE" in hdul else next((h for h in hdul if getattr(h.data, "ndim", 0) == 3), None)
            if image_hdu is None or image_hdu.data is None:
                raise ValueError("لا يوجد مكعب IMAGE في الملف.")
            cube = image_hdu.data
            if cube.ndim != 3:
                raise ValueError("بيانات IMAGE ليست ثلاثية الأبعاد.")
            idx = channel_number - 1
            if cube.shape[0] == 102:
                plane = np.asarray(cube[idx, :, :], dtype=np.float64)
            elif cube.shape[-1] == 102:
                plane = np.asarray(cube[:, :, idx], dtype=np.float64)
            else:
                raise ValueError(f"المحور الطيفي لا يحتوي 102 قناة: {cube.shape}")
            if channel_number in (51, 52):
                raise ValueError("القناتان 51 و52 موثّقتان كقناتين بلا بيانات في مكعب DR1.")
            token = uuid.uuid4().hex[:12]
            dest = TEMP_ROOT / token / "channel.png"
            dest.parent.mkdir(parents=True, exist_ok=True)
            save_preview(plane, dest)
        return jsonify({
            "status": "success", "channel": channel_number,
            "image_url": f"/api/temp/{token}/channel.png",
            "note": "صورة القناة من مكعب SPHEREx DR1. تذكّر أن قناتين (51 و52) بلا بيانات حسب وثائق الإصدار.",
        })
    except Exception as exc:
        return error(f"تعذر تجهيز صورة القناة: {exc}", 400)


@app.post("/api/discoveries")
def save_discovery():
    ensure_discovery_store()
    data = request.get_json(silent=True) or {}
    object_id = str(data.get("object_id", "")).strip()[:100]
    classification = str(data.get("classification", "غير مصنف")).strip()[:100]
    notes = str(data.get("notes", "")).strip()[:2000]
    if not object_id:
        return error("أدخل معرف المشاهدة أو الجرم.", 400)
    item = {
        "id": uuid.uuid4().hex[:12], "object_id": object_id,
        "classification": classification, "notes": notes,
        "status": "ملاحظة أولية — غير مؤكدة",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "evidence": data.get("evidence", {}) if isinstance(data.get("evidence", {}), dict) else {},
    }
    with LOCK:
        records = read_json(DISCOVERY_FILE, [])
        records.insert(0, item)
        write_json_atomic(DISCOVERY_FILE, records[:500])
    return jsonify({"status": "success", "discovery": item})


@app.delete("/api/discoveries/<discovery_id>")
def delete_discovery(discovery_id: str):
    ensure_discovery_store()
    with LOCK:
        records = read_json(DISCOVERY_FILE, [])
        updated = [row for row in records if row.get("id") != discovery_id]
        write_json_atomic(DISCOVERY_FILE, updated)
    return jsonify({"status": "success", "deleted": len(updated) != len(records)})


@app.post("/api/verify-discovery")
def verify_discovery():
    """A conservative evidence checklist, not an AI identification service."""
    data = request.get_json(silent=True) or {}
    shift = safe_number(data.get("measured_shift_arcsec"))
    sigma = safe_number(data.get("uncertainty_arcsec"))
    epochs = int(safe_number(data.get("epochs"), 0) or 0)
    refs = int(safe_number(data.get("reference_stars"), 0) or 0)
    independent = bool(data.get("independent_astrometry", False))
    matched = bool(data.get("spectral_compatible", False))
    significance = (abs(shift) / sigma) if shift is not None and sigma and sigma > 0 else None
    checks = {
        "at_least_three_epochs": epochs >= 3,
        "at_least_five_reference_sources": refs >= 5,
        "shift_at_least_three_sigma": significance is not None and significance >= 3,
        "independent_astrometry": independent,
        "spectral_compatibility_checked": matched,
    }
    candidate = all(checks.values())
    return jsonify({
        "status": "success", "verified": False,
        "review_label": "مرشح يستحق المراجعة" if candidate else "أدلة غير كافية",
        "preliminary_candidate": candidate,
        "significance_sigma": significance,
        "checks": checks,
        "message": "هذا الفحص لا يثبت هوية الجرم ولا يعلن اكتشافًا. يلزم تحقق مستقل ومراجعة بشرية وبيانات معايرة مناسبة.",
    })


@app.get("/api/frames")
def list_frames():
    return jsonify({"status": "success", "frames": available_frames(), "count": len(FRAME_CACHE)})


# ---------------------------------------------------------------------------
# Research workspace APIs and analysis modules
# These tools operate on real FITS data and intentionally return preliminary
# measurements with explicit calibration limitations.
# ---------------------------------------------------------------------------

def _frame_image_and_wcs(frame_id: str):
    """Load a cached SPHEREx image frame and return its primary science plane."""
    from astropy.io import fits
    from astropy.wcs import WCS
    frame = get_frame(frame_id)
    path = Path(frame["fits_path"])
    with fits.open(path, memmap=False) as hdul:
        if "IMAGE" not in hdul or hdul["IMAGE"].data is None:
            raise ValueError("المشاهدة لا تحتوي على امتداد IMAGE صالح.")
        image = np.asarray(hdul["IMAGE"].data, dtype=np.float64).copy()
        header = hdul["IMAGE"].header.copy()
        wcs = WCS(header).celestial
        flags = None
        variance = None
        if "FLAGS" in hdul and hdul["FLAGS"].data is not None:
            candidate = np.asarray(hdul["FLAGS"].data)
            if candidate.shape == image.shape:
                flags = candidate.copy()
        if "VARIANCE" in hdul and hdul["VARIANCE"].data is not None:
            candidate = np.asarray(hdul["VARIANCE"].data, dtype=np.float64)
            if candidate.shape == image.shape:
                variance = candidate.copy()
    return frame, image, wcs, header, flags, variance


def _robust_sigma(values: np.ndarray) -> float:
    finite = np.asarray(values, dtype=np.float64)
    finite = finite[np.isfinite(finite)]
    if finite.size < 10:
        return float("nan")
    med = float(np.median(finite))
    sigma = 1.4826 * float(np.median(np.abs(finite - med)))
    if not math.isfinite(sigma) or sigma <= 0:
        sigma = float(np.std(finite))
    return sigma


def _aperture_measurement(image: np.ndarray, x: float, y: float, radius: float,
                          flags: np.ndarray | None = None,
                          variance: np.ndarray | None = None):
    """Simple circular-aperture sum with a local annular background estimate."""
    yy, xx = np.indices(image.shape)
    rr = np.hypot(xx - x, yy - y)
    aperture = rr <= radius
    annulus = (rr >= radius + 2.0) & (rr <= radius + 5.0)
    finite = np.isfinite(image)
    if flags is not None:
        finite &= (flags == 0)
    aperture &= finite
    annulus &= finite
    if int(aperture.sum()) < 3 or int(annulus.sum()) < 10:
        raise ValueError("المصدر قريب من حافة الصورة أو لا توجد مساحة كافية لقياس الخلفية.")
    background = float(np.median(image[annulus]))
    background_sigma = _robust_sigma(image[annulus])
    if not math.isfinite(background_sigma):
        background_sigma = float(np.nanstd(image[annulus]))
    net = image[aperture] - background
    aperture_sum = float(np.sum(net))
    n_ap = int(aperture.sum())
    if variance is not None:
        v = variance[aperture]
        valid_v = np.isfinite(v) & (v >= 0)
        variance_sum = float(np.sum(v[valid_v])) if valid_v.any() else float("nan")
        noise = math.sqrt(variance_sum) if math.isfinite(variance_sum) else background_sigma * math.sqrt(n_ap)
        uncertainty_source = "VARIANCE extension" if math.isfinite(variance_sum) else "annular background scatter"
    else:
        noise = background_sigma * math.sqrt(n_ap)
        uncertainty_source = "annular background scatter"
    return {
        "aperture_sum": aperture_sum,
        "aperture_pixels": n_ap,
        "background_per_pixel": background,
        "background_sigma": float(background_sigma),
        "uncertainty": float(noise),
        "snr": float(aperture_sum / noise) if noise > 0 else None,
        "uncertainty_source": uncertainty_source,
    }


def _pixel_area_sr(wcs) -> float | None:
    try:
        matrix = np.asarray(wcs.pixel_scale_matrix, dtype=float)
        if matrix.shape != (2, 2) or not np.isfinite(matrix).all():
            return None
        return abs(float(np.linalg.det(matrix))) * (math.pi / 180.0) ** 2
    except Exception:
        return None


def ensure_projects_store():
    if not PROJECTS_FILE.exists():
        write_json_atomic(PROJECTS_FILE, [])


@app.post("/api/analysis/detect")
def detect_sources():
    """Find preliminary local maxima in a real SPHEREx IMAGE plane."""
    data = request.get_json(silent=True) or {}
    frame_id = str(data.get("frame_id", ""))
    threshold = safe_number(data.get("threshold_sigma"), 5.0)
    max_sources = int(safe_number(data.get("max_sources"), 40) or 40)
    if not frame_id:
        return error("اختر مشاهدة FITS أولًا.", 400)
    if threshold is None or not (2.5 <= threshold <= 20):
        return error("عتبة الكشف يجب أن تكون بين 2.5 و20 سيغما.", 400)
    max_sources = max(1, min(max_sources, 100))
    try:
        from scipy.ndimage import median_filter, maximum_filter
        frame, image, wcs, header, flags, variance = _frame_image_and_wcs(frame_id)
        finite = np.isfinite(image)
        if flags is not None:
            finite &= (flags == 0)
        if finite.sum() < 30:
            raise ValueError("عدد البكسلات الصالحة غير كافٍ.")
        fill = float(np.median(image[finite]))
        working = np.where(finite, image, fill)
        background = median_filter(working, size=15, mode="reflect")
        residual = working - background
        sigma = _robust_sigma(residual[finite])
        if not math.isfinite(sigma) or sigma <= 0:
            raise ValueError("تعذر تقدير ضوضاء الخلفية بصورة موثوقة.")
        local_max = residual == maximum_filter(residual, size=5, mode="nearest")
        candidate_mask = finite & local_max & (residual >= threshold * sigma)
        ys, xs = np.where(candidate_mask)
        candidates = sorted(zip(xs.tolist(), ys.tolist()), key=lambda xy: residual[xy[1], xy[0]], reverse=True)
        # Enforce a modest separation so one extended peak is not reported repeatedly.
        chosen = []
        min_sep2 = 5.0 ** 2
        for x, y in candidates:
            if all((x - px) ** 2 + (y - py) ** 2 >= min_sep2 for px, py in chosen):
                chosen.append((x, y))
            if len(chosen) >= max_sources:
                break
        sources = []
        for index, (x, y) in enumerate(chosen, start=1):
            try:
                measure = _aperture_measurement(image, x, y, 2.5, flags, variance)
                sky = wcs.pixel_to_world(float(x), float(y))
                sources.append({
                    "source_number": index, "x_pixel": float(x), "y_pixel": float(y),
                    "ra_deg": float(sky.ra.deg), "dec_deg": float(sky.dec.deg),
                    "peak_residual": float(residual[y, x]),
                    "peak_snr": float(residual[y, x] / sigma),
                    **measure,
                })
            except Exception:
                continue
        return jsonify({
            "status": "success", "frame_id": frame_id,
            "date": frame.get("date"), "detector": frame.get("detector", frame.get("bandpass")),
            "threshold_sigma": threshold, "background_sigma": sigma,
            "bunit": str(header.get("BUNIT", "")), "flags_extension_used": flags is not None,
            "sources": sources, "count": len(sources),
            "method": "median-filter background + robust MAD noise + 5x5 local maxima + 2.5-pixel aperture",
            "caveat": "اكتشاف أولي للمصادر وليس كتالوجًا معتمدًا. لا توجد هنا مطابقة PSF أو aperture correction أو معايرة CWAVE/CBAND؛ افحص FLAGS وPSF وVARIANCE قبل تفسير التدفق.",
        })
    except Exception as exc:
        return error(f"تعذر تنفيذ اكتشاف المصادر: {exc}", 400)


@app.post("/api/analysis/photometry")
def aperture_photometry():
    """Measure a coordinate in a real MEF image using a circular aperture."""
    data = request.get_json(silent=True) or {}
    frame_id = str(data.get("frame_id", ""))
    try:
        ra, dec = parse_coords(data)
        radius = safe_number(data.get("radius_pixels"), 3.0)
        if radius is None or not (1.0 <= radius <= 20.0):
            raise ValueError("نصف قطر الفتحة يجب أن يكون بين 1 و20 بكسل.")
        frame, image, wcs, header, flags, variance = _frame_image_and_wcs(frame_id)
        import astropy.units as u
        from astropy.coordinates import SkyCoord
        x, y = wcs.world_to_pixel(SkyCoord(ra * u.deg, dec * u.deg, frame="icrs"))
        if not np.isfinite(x) or not np.isfinite(y) or not (0 <= x < image.shape[1] and 0 <= y < image.shape[0]):
            raise ValueError("الإحداثيات خارج حدود صورة المشاهدة المختارة.")
        measurement = _aperture_measurement(image, float(x), float(y), float(radius), flags, variance)
        bunit = str(header.get("BUNIT", ""))
        pixel_area = _pixel_area_sr(wcs)
        flux_mjy = None
        if "MJy/sr" in bunit.replace(" ", "") and pixel_area is not None:
            flux_mjy = measurement["aperture_sum"] * pixel_area * 1e9
        return jsonify({
            "status": "success", "frame_id": frame_id, "date": frame.get("date"),
            "ra_deg": ra, "dec_deg": dec, "x_pixel": float(x), "y_pixel": float(y),
            "radius_pixels": float(radius), "bunit": bunit, "pixel_area_sr": pixel_area,
            **measurement, "flux_mjy_preliminary": flux_mjy,
            "caveat": "قياس فتحة أولي بخلفية annulus. لا يتضمن تصحيح الفتحة أو تصحيح PSF أو تحقق الاستجابة/المعايرة؛ قيمة mJy إن ظهرت تقديرية قبل هذه التصحيحات.",
        })
    except Exception as exc:
        return error(f"تعذر تنفيذ القياس الضوئي: {exc}", 400)


@app.post("/api/analysis/lightcurve")
def multi_epoch_lightcurve():
    """Measure a fixed ICRS coordinate in each selected FITS epoch."""
    data = request.get_json(silent=True) or {}
    try:
        ra, dec = parse_coords(data)
        radius = safe_number(data.get("radius_pixels"), 3.0)
        if radius is None or not (1.0 <= radius <= 20.0):
            raise ValueError("نصف قطر الفتحة يجب أن يكون بين 1 و20 بكسل.")
        requested = data.get("frame_ids")
        if isinstance(requested, list) and requested:
            frame_ids = [str(x) for x in requested[:30]]
        else:
            frame_ids = [str(f["id"]) for f in available_frames()]
        if not frame_ids:
            raise ValueError("لا توجد مشاهدات متاحة للتحليل.")
        import astropy.units as u
        from astropy.coordinates import SkyCoord
        coordinate = SkyCoord(ra * u.deg, dec * u.deg, frame="icrs")
        records, skipped = [], []
        for frame_id in frame_ids:
            try:
                frame, image, wcs, header, flags, variance = _frame_image_and_wcs(frame_id)
                x, y = wcs.world_to_pixel(coordinate)
                if not np.isfinite(x) or not np.isfinite(y) or not (0 <= x < image.shape[1] and 0 <= y < image.shape[0]):
                    skipped.append({"frame_id": frame_id, "reason": "الموضع خارج الصورة"})
                    continue
                measure = _aperture_measurement(image, float(x), float(y), float(radius), flags, variance)
                area = _pixel_area_sr(wcs)
                flux_mjy = None
                bunit = str(header.get("BUNIT", ""))
                if "MJy/sr" in bunit.replace(" ", "") and area is not None:
                    flux_mjy = measure["aperture_sum"] * area * 1e9
                records.append({
                    "frame_id": frame_id, "date": frame.get("date"),
                    "detector": frame.get("detector", frame.get("bandpass")),
                    "x_pixel": float(x), "y_pixel": float(y),
                    "aperture_sum": measure["aperture_sum"], "uncertainty": measure["uncertainty"],
                    "snr": measure["snr"], "flux_mjy_preliminary": flux_mjy, "bunit": bunit,
                })
            except Exception as exc:
                skipped.append({"frame_id": frame_id, "reason": str(exc)[:240]})
        records.sort(key=lambda row: str(row.get("date", "")))
        return jsonify({
            "status": "success", "ra_deg": ra, "dec_deg": dec, "radius_pixels": radius,
            "count": len(records), "records": records, "skipped": skipped,
            "metric": "flux_mjy_preliminary when BUNIT is MJy/sr; otherwise aperture_sum in image units",
            "caveat": "منحنى زمني عند إحداثية سماوية ثابتة، وليس تتبعًا تلقائيًا لجسم متحرك. يجب توحيد الاستجابة الطيفية ومطابقة PSF والتحقق من FLAGS والمعايرة قبل تفسير التغيرات الضوئية.",
        })
    except Exception as exc:
        return error(f"تعذر إنشاء المنحنى الزمني: {exc}", 400)


@app.post("/api/catalog/gaia")
def gaia_crossmatch():
    """Optional live Gaia DR3 cone search around supplied ICRS coordinates."""
    data = request.get_json(silent=True) or {}
    try:
        ra, dec = parse_coords(data)
        radius = safe_number(data.get("radius_arcsec"), 5.0)
        if radius is None or not (0.5 <= radius <= 120):
            raise ValueError("نصف قطر المطابقة يجب أن يكون بين 0.5 و120 ثانية قوسية.")
        import astropy.units as u
        from astropy.coordinates import SkyCoord
        from astroquery.gaia import Gaia
        Gaia.TIMEOUT = 45
        center = SkyCoord(ra=ra * u.deg, dec=dec * u.deg, frame="icrs")
        job = Gaia.cone_search_async(center, radius=radius * u.arcsec, table_name="gaiadr3.gaia_source", columns=["source_id", "ra", "dec", "parallax", "pmra", "pmdec", "phot_g_mean_mag"])
        table = job.get_results()
        matches = []
        for row in table[:100]:
            try:
                coord = SkyCoord(float(row["ra"]) * u.deg, float(row["dec"]) * u.deg)
                separation = float(center.separation(coord).arcsec)
                matches.append({
                    "source_id": str(row["source_id"]), "ra_deg": float(row["ra"]),
                    "dec_deg": float(row["dec"]), "separation_arcsec": separation,
                    "parallax_mas": safe_number(row["parallax"]),
                    "pmra_mas_yr": safe_number(row["pmra"]), "pmdec_mas_yr": safe_number(row["pmdec"]),
                    "g_mag": safe_number(row["phot_g_mean_mag"]),
                })
            except Exception:
                continue
        matches.sort(key=lambda item: item["separation_arcsec"])
        return jsonify({
            "status": "success", "catalog": "Gaia DR3", "center": {"ra_deg": ra, "dec_deg": dec},
            "radius_arcsec": radius, "count": len(matches), "matches": matches,
            "caveat": "التطابق الأقرب ليس إثبات هوية. يلزم مراعاة أخطاء الموضع وزمن المرجع والحركة الذاتية واختلاف النظام/الحقبة.",
        })
    except Exception as exc:
        return error(f"تعذر الاستعلام عن Gaia الآن: {exc}", 502)


@app.get("/api/projects")
def list_projects():
    ensure_projects_store()
    return jsonify({"status": "success", "projects": read_json(PROJECTS_FILE, [])})


@app.post("/api/projects")
def create_project():
    ensure_projects_store()
    data = request.get_json(silent=True) or {}
    title = str(data.get("title", "")).strip()[:120]
    description = str(data.get("description", "")).strip()[:1000]
    if not title:
        return error("اكتب اسمًا للمشروع.", 400)
    project = {
        "id": uuid.uuid4().hex[:12], "title": title, "description": description,
        "ra": safe_number(data.get("ra")), "dec": safe_number(data.get("dec")),
        "entries": [], "created_utc": datetime.now(timezone.utc).isoformat(),
        "updated_utc": datetime.now(timezone.utc).isoformat(),
    }
    with LOCK:
        projects = read_json(PROJECTS_FILE, [])
        projects.insert(0, project)
        write_json_atomic(PROJECTS_FILE, projects[:200])
    return jsonify({"status": "success", "project": project})


@app.post("/api/projects/<project_id>/entries")
def add_project_entry(project_id: str):
    ensure_projects_store()
    data = request.get_json(silent=True) or {}
    entry = {
        "id": uuid.uuid4().hex[:12], "kind": str(data.get("kind", "note"))[:40],
        "title": str(data.get("title", "ملاحظة بحثية"))[:120],
        "content": data.get("content", {}) if isinstance(data.get("content", {}), (dict, list, str, int, float, bool)) else {},
        "created_utc": datetime.now(timezone.utc).isoformat(),
    }
    with LOCK:
        projects = read_json(PROJECTS_FILE, [])
        project = next((p for p in projects if p.get("id") == project_id), None)
        if project is None:
            return error("المشروع غير موجود.", 404)
        project.setdefault("entries", []).insert(0, entry)
        project["entries"] = project["entries"][:500]
        project["updated_utc"] = datetime.now(timezone.utc).isoformat()
        write_json_atomic(PROJECTS_FILE, projects)
    return jsonify({"status": "success", "entry": entry, "project": project})


@app.delete("/api/projects/<project_id>")
def delete_project(project_id: str):
    ensure_projects_store()
    with LOCK:
        projects = read_json(PROJECTS_FILE, [])
        updated = [p for p in projects if p.get("id") != project_id]
        write_json_atomic(PROJECTS_FILE, updated)
    return jsonify({"status": "success", "deleted": len(updated) != len(projects)})


@app.errorhandler(413)
def too_large(_exc):
    if IS_VERCEL:
        return error(
            "الملف أكبر من حد الرفع على Vercel (حوالي 4 MB). استخدم تنزيل المكعب مباشرة من IRSA "
            "أو شغّل المشروع على جهازك لرفع ملفات كبيرة.", 413)
    return error(f"الملف أكبر من الحد المسموح به ({MAX_UPLOAD_BYTES // (1024 * 1024)} MB).", 413)


if __name__ == "__main__":
    print("Astro Changers Detective Lab → http://127.0.0.1:5000")
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=False)
