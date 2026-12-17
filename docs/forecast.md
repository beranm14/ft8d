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
