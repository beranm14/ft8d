# VOACAP predictor

VOACAP is the physics model behind most HF prediction tools (ionospheric maps from CCIR coefficients,
absorption, multi-hop modes, noise, day-to-day variability). ft8d uses the open-source Fortran port
`voacapl` (image `pburn-voacapl`, see `docker/voacap/`) only at build time. The station is a laptop
without docker, so the Forecast tab reads a precomputed table, `ft8d/data/voacap.json`, through
`ft8d/voacap_lookup.py`. The file lives in the repository and is deployed with the checkout (ft8d is
run from the git tree, there is no pip package or MANIFEST to update).

## Files

| file | purpose |
| --- | --- |
| `ft8d/voacap.py` | deck writer (`write_deck`), output parser (`parse_output`), container runner (`run_deck`, `run`), `available()` |
| `ft8d/voacap_table.py` | `python -m ft8d.voacap_table --lat LAT --lon LON --out ft8d/data/voacap.json` |
| `ft8d/voacap_lookup.py` | `load`, `lookup`, `lookup_day`, `interp_hour`, `cell_of`, `RINGS_KM`, `SECTORS_DEG` |
| `tests/test_voacap.py`, `tests/data/voacap_sample.out` | tests; the sample is a real voacapl output (2 circuits, 2 frequencies) |

## Deck

One deck is one month and one SSN, with many `CIRCUIT` cards sharing one `SYSTEM`/`ANTENNA`/`FREQUENCY`/
`METHOD` block (voacapl rejects those cards after the first `EXECUTE`; later circuits are just
`LABEL`, `CIRCUIT`, `EXECUTE`). All cards are fixed column; `tests/test_voacap.py` checks the writer against the
stock `voacapx.dat` sample line by line.

- `TIME 1 24 1 1`: VOACAP prints UT hours 1.0 to 24.0. Hour 24.0 is 00 UT; everything here uses
  `ut = hour % 24` (0..23, whole hours, instantaneous values at the hour).
- `COEFFS CCIR`, `METHOD 30` (complete system performance, monthly median), month and `SUNSPOT` (SSN, smoothed).
  The year on the `MONTH` card is only a label.
- `CIRCUIT` is short path, TX = the station, RX = the target. TX power 1 kW. Both antennas are
  `default/isotrope` (0 dBi, constant), so antenna gain is a plain dB offset.
- `SYSTEM`: man-made noise residential (-145 dBW/Hz at 3 MHz), minimum take-off angle 3 deg, required
  reliability 90 %, multipath power tolerance 3 dB, delay tolerance 0.1 ms. `FPROB` default.
- Required SNR on the `SYSTEM` card is 13 dB, which is the FT8 decode limit in the 1 Hz scale VOACAP uses
  (see below). So the `REL` row is the fraction of days on which the median-condition signal would be decodable
  by FT8, not the broadcast default of 73 dB.
- Frequencies are written with two decimals, at most 11 per deck, and echoed with one decimal (7.074 appears as 7.1).
  Parsed results are per frequency slot in deck order.

Parsed per circuit: `tx`, `rx`, `az_tx`, `az_rx`, `dist_km`, and per UT hour `muf` (circuit MUF, MHz) and
`freqs`, one dict per frequency with `freq`, `mode`, `tangle` (take-off angle), `delay`, `vhite`, `mufday`,
`loss`, `dbu`, `sdbw`, `ndbw`, `snr`, `rpwrg`, `rel`, `mprob`, `sprb`, `sig_lw`, `sig_up`, `snr_lw`, `snr_up`,
`tgain`, `rgain`, `snrxx`.

`voacap.run_deck` runs `nice -n 10 docker run --rm --network none --user UID:GID --name pburn-voacap-<pid>-<id>
-v <tmpdir>:/work pburn-voacapl`; a semaphore caps concurrency at 4 containers.

## Units: SNR and bandwidth

The `SNR` row is `S DBW - N DBW`, both per 1 Hz (checked on every cell of the sample; `N DBW` at 3 MHz equals the
-145 dBW/Hz of the SYSTEM card and agrees with the ITU residential man-made curve, about -163 dBW/Hz at 14 MHz).
So VOACAP's SNR is in a 1 Hz bandwidth (dB-Hz). WSJT-X reports SNR in 2500 Hz:

    snr_2500 = snr_1hz - 10 log10(2500) = snr_1hz - 33.98
    FT8 decode limit: -21 dB (2500 Hz)  =  +13 dB (1 Hz)

The table stores `snr_2500`, so it compares directly with decode reports and with -21. For another power or antenna:
`snr = table_snr + 10 log10(P_kW) + G_tx_dBi + G_rx_dBi` (gains at the take-off angle, about 3 to 15 deg).
`rel` is only valid for the reference setup (1 kW, isotropic); after adding an offset use `snr` against -21 plus
your own spread (VOACAP's day-to-day deviation is about 7 to 10 dB). Check of `rel` against `snr`, over all table
cells with MUFday >= 98 % (so MUF is not the limit): mean `rel` is 38 % for snr -25..-20, 61 % for -20..-15, 76 %
for -15..-10, 94 % for -5..0, i.e. about 50 % at the -21 dB limit as intended.

## Table

Built for the station at JO70CB (50.0625 N, 14.2083 E, from `qsos.my_grid` in the work database).

- Targets: 8 sectors (azimuth 0, 45, ..., 315) times 8 rings (500, 1000, 1500, 3000, 5000, 8000, 12000, 16000 km),
  64 great-circle points from the station (`voacap.destination`). RX targets over ocean are fine.
- Months 1..12, SSN 0, 25, 50, 75, 100, 150, UT hours 0..23.
- Bands 80m, 40m, 30m, 20m, 17m, 15m, 12m, 10m at the FT8 dial frequencies of `bands.FT8_DIAL`.
- Values per cell: `snr` (dB in 2500 Hz, 1 kW isotropic, rounded to 1 dB and clamped to -80..80), `rel` (percent),
  `mufday` (percent of days the frequency is below the MUF).
- JSON: metadata plus three base64 strings of zlib-compressed byte arrays, order
  band, month, ssn, sector, ring, hour (hour fastest). 663,552 cells; file size 1.6 MB. `Table.from_dict` inflates
  them to `bytes` on load (tens of ms).
- Rebuild (needs docker and the image, about 45 s with 4 containers, 72 decks of 64 circuits and 8 frequencies, about 2 s
  each plus container start-up):

      nice python -m ft8d.voacap_table --lat 50.0625 --lon 14.2083 --out ft8d/data/voacap.json

## Lookup

    from ft8d import voacap_lookup as L
    t = L.load()                                  # or L.default_table()
    snr, rel, mufday = L.lookup(t, "20m", 6, 87.3, 13.4, azimuth_deg, dist_km)

`lookup(table, band, month, ssn, ut_hour, azimuth_deg, dist_km)` interpolates linearly in SSN (clamped to 0..150),
between the two neighbouring sectors in azimuth (wraps through north), between rings in distance (clamped: closer than
500 km or farther than 16000 km uses the end ring), and between whole UT hours (`ut_hour` may be fractional, 23 wraps
to 0). About 16 us per call. `lookup_day` returns the 24 hourly tuples; `interp_hour(series, hour)` is the hourly
interpolation helper. `cell_of(az_deg, dist_km)` gives the `(sector_index, ring_index)` cell (sector = round(az / 45) % 8;
ring by the geometric mean of neighbouring ring distances: 707, 1225, 2121, 3873, 6325, 9798, 13856 km) so decodes can be
binned into the same cells.

Limits: the table is for this station's location (a different QTH needs a rebuild); the month is the monthly median
prediction for a smoothed SSN, not the current ionosphere; paths under 500 km are represented by the 500 km ring
(NVIS/skip-zone effects at shorter range are not modelled separately).

## Sanity checks

From the built table, TX JO70CB, 1 kW isotropic, SNR in 2500 Hz / reliability:

| path, month, SSN | result |
| --- | --- |
| 20m, 1500 km E, June, SSN 100 | open all day, 22 dB at 08 to 12 UT (rel 100 %), about -1 dB at 00 UT |
| 20m, 1500 km E, December, SSN 25 | 27 dB at 08 to 14 UT (rel 100 %), closed at night (rel 0 %) |
| 40m, 1500 km E, December, SSN 25 | 14 to 31 dB round the clock, always open |
| 80m, 1500 km E, June, SSN 100 | 16 dB at 00 UT, -80 (closed, absorbed) from 06 to 14 UT |
| 20m, 6500 km at azimuth 290 (US east coast), June, SSN 100 | 5 dB at 00 UT (rel 89 %), -10 to -22 dB by day (rel 43 to 66 %) |
| 40m, same path, June, SSN 100 | -7 to -4 dB (rel 72 to 86 %) at 00 to 04 UT, closed from about 10 to 18 UT |
| 20m, same path, December, SSN 25 | open about 12 to 16 UT only (-10 to 0 dB), closed at night |
| 10m, any path, SSN 0 or 25, winter | rel under 5 % |
| 40m, 500 km, December, SSN 25 | 34 to 41 dB by day, -33 dB (closed, below the foF2) at night; 80m takes over (29 to 39 dB) |

Stock check: VOACAP's `N DBW` equals the noise card at 3 MHz, `SNR = S DBW - N DBW` in every sample cell,
and the multi-circuit deck gives identical results to separate single-circuit decks.
