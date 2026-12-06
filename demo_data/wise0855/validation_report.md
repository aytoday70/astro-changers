# WISE 0855 — SPHEREx DR1 D6 six-epoch wide-field astrometry QC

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
| 2025-05-05 | 4.841 | 3.16 | 12 | -0.13 | -0.74 |
| 2025-11-10 | 4.661 | 3.13 | 10 | -0.11 | +1.58 |
| 2025-12-12 | 4.690 | 6.02 | 10 | -0.23 | +0.14 |
| 2026-04-21 | 4.472 | 6.92 | 10 | -1.31 | +1.99 |
| 2026-04-30 | 4.812 | 4.93 | 7 | -0.63 | +3.10 |
| 2026-05-08 | 4.812 | 4.14 | 10 | +0.33 | +2.26 |

## First-to-last displacement
- Measured after registration: East **-7.729**, North **+3.682** arcsec, magnitude **8.561** arcsec.
- Expected approximate geocentric catalog track: East **-8.187**, North **+0.687** arcsec, magnitude **8.215** arcsec.
- Difference measured minus expected: East **+0.457**, North **+2.995** arcsec.

## Motion vs stationary fits (illustrative, **not calibrated discovery significance**)

| Added per-axis uncertainty floor | Stationary χ² | Predicted motion χ² | Δχ² (static − moving) | Motion-track multiplier (formal ± 1σ) |
|---|---:|---:|---:|---:|
| 0.0 arcsec | 48.70 | 10.34 | 38.36 | 1.09 ± 0.18 |
| 0.5 arcsec | 40.92 | 8.30 | 32.63 | 1.09 ± 0.19 |
| 1.0 arcsec | 28.45 | 5.31 | 23.14 | 1.09 ± 0.23 |
| 2.0 arcsec | 13.32 | 2.23 | 11.09 | 1.09 ± 0.33 |

## Scientific cautions
1. Target ePSF fits are **seeded with the catalog moving-object prediction**, so motion preference is not an independent blind measurement. This analysis cannot establish that the source is WISE 0855.
2. Reference stars are image-matched source candidates, **not Gaia-identified** and do not include their proper motions.
3. Target cutouts sample **different wavelengths** even within D6. Blended neighbors can move apparent centroids with wavelength; wavelengths in the table are zone approximations and not CWAVE/CBAND science calibrations.
4. Parallax assumes observer at Earth's center; **SPHEREx spacecraft location** is not accounted for. Field-source proper motions, PSF-model error, background error, and correlated systematics are not fully propagated.
5. Flag bit 21 (SOURCE) is not a unique source ID. Formal SNR/chi-square estimates are conditional on model assumptions and not confirmed detections.

**Recommended next scientific check:** matched-wavelength or joint multi-source fitting with external Gaia references and spacecraft ephemerides, plus control-field false-positive estimates. In a demo, label these results **Preliminary motion-consistent candidate**.
