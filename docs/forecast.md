# Signals and Forecast tabs

## Signals

History from the station's own decodes (`/api/signals`): SNR histogram per band (filters: band, continent,
distance), per hour the number of decodes, median and best SNR, longest distance and our transmit power, plus
Kp from the space-weather history. A date brush on the timeline (presets today / 7 days / everything).
Transmit power is stored per transmission (`tx.power_w`, `tx.power_src` = `radio` or `config`); history before the
migration has no power.

## Space-weather history

`spacewx.py` writes every fetch (SFI, Kp, MUF/foF2) to the `spacewx` table. `python -m ft8d.wxarchive --db ...`
backfills SFI/Kp/sunspots from the GFZ Potsdam nowcast file; `--giro PQ052` would add ionosonde foF2/MUF
(the GIRO endpoint answered 429, then 404, during the run, so that part has not been exercised on real data;
the parser is tested on a sample).

## Forecast

Models (`ft8d/forecast/models.py`), all producing decodes per cell of an 8 sector x 8 distance-ring grid, per hour:

- **empirical**: kernel regression over our own band x hour x SFI/Kp samples
- **physics**: VOACAP (`voacapl`, built in the `pburn-voacapl` image, `docker/voacap/`) run offline for the station's
  grid; the station reads the precomputed table `ft8d/data/voacap.json` (see `docs/voacap.md`)
- **blend**: VOACAP SNR per cell, offset by a per-band dB value fitted on our decodes
- **mix** (used): empirical weighted n/(n+3) by how much history the hour has, blend for the rest

Leave-one-day-out backtest (13 held-out days, 20 m and 40 m, 72 band-hours; rate = decodes per band-hour):

| model | rate MAE | rate corr | skill vs climatology | SNR-median MAE dB | cell AUC |
|---|---|---|---|---|---|
| climatology | 1441 | 0.00 | 0 | 5.2 | 0.866 |
| empirical | 1084 | 0.58 | 0.36 | 3.3 | 0.895 |
| physics (VOACAP alone) | 1497 | 0.11 | -0.02 | n/a | 0.814 |
| blend | 1110 | 0.71 | 0.42 | 4.3 | 0.898 |
| **mix** | **966** | 0.71 | **0.50** | 3.1 | **0.908** |

Re-run: `python -m ft8d.forecast.backtest --db ft8d.db --grid JO70CB --json out.json`.
The fit is refreshed at most once an hour (`ForecastService.refresh`); the station only does a regression and
a table lookup, no VOACAP run.

December 2026 check against 229,001 real decodes, with persistence baselines, direction/distance
breakdowns and a replay of the band checks: `docs/forecast-calibration.md`. It led to an optional model,
`[forecast] model = "calibrated"` (default `mix`): our transmit slots no longer counted as listening, and the rest of today
scaled by how today has gone so far (`TodayLevel` in `models.py`). Tools: `python -m ft8d.forecast.importcsv`,
`python -m ft8d.forecast.calibration`, `python -m ft8d.forecast.bandcheck`.

Caveat: 20 days of history, with the receiver listening only part of the time (`listened_hours`). The numbers
show that history beats climatology and that VOACAP alone is no better than climatology on our antenna
(it models an ideal station), but VOACAP as shape adds value where history is thin.

## Antenna profiles

`ft8d/forecast/antennas.py`: `endfed` (default), `dipole`, `fan`, `efhw`, `randomwire`, `windom`, `g5rv`,
`vertical`, `loop`, `hexbeam`, `yagi`: rough gain and efficiency per band plus a note. The forecast shows the
difference to the end-fed history as a dB shift on the band (and per compass sector for beams, `heading`).
The end-fed details form (wire length, 49:1/9:1/unknown, tuner, height, slope) adjusts the reference; the
history itself is the self-calibration (the empirical model is fitted on what this wire heard).

## Deploy (not done by this run)

On the station laptop (tinkatron), as the ft8d user, with the git checkout that the service runs from:

    cd <ft8d checkout> && git fetch <this repo/branch> signals-forecast && git merge --ff-only FETCH_HEAD   # or copy the tree
    ft8 restart

The database migrates itself at start (new `tx.power_w`, `tx.power_src` columns, `spacewx` table). Optionally
backfill: `python -m ft8d.wxarchive --db ~/.local/share/ft8d/ft8d.db`. numpy is already needed by ft8d.
`retention_days` now defaults to 120 so the forecast has history; a `retention_days` in the real config.toml still wins.

## Reading the great-circle map

The cross marks the station locator (returned as latitude and longitude in
`home`). North is up. Read the direction from the centre, then count rings
of 5,000 km on World or 1,000 km on Europe. Distance between two points
away from home is distorted, especially near the opposite side of Earth.

Play steps through UTC hours. The colour scale stays fixed across the day.
The SVG contains a locally rendered colour image interpolated between
sector and distance centres, blended towards the inner ring mean at home.
The pointer reads the original cell count. Continent names are available
for leading regions only. SNR percentiles describe the whole band in that
hour. The heat estimates incoming messages, not the chance of a contact.
The solar direction in `hours[].sun.vector` uses local up, north and east
components at half past the hour. Twilight spans ±6° of solar elevation.

`today.dots` uses the latest decode with grid and SNR for each call on
the selected band that UTC day. Shared locators can overlap. Pink diamonds
use the separate last-hour PSK Reporter lookup. Neither observation layer
is a replay. Toggle the layers to inspect the forecast underneath.

`web/land.json` contains public-domain Natural Earth 1:110m land rings
from world-atlas 2.0.2 land-110m.json, converted with topojson-client
to longitude/latitude pairs rounded to 0.01°. See world-atlas-LICENSE.
No external map service is used.
