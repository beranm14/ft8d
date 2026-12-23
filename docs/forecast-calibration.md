# Forecast against reality, December 2026

What the station's own decodes say about the Forecast tab, and what was changed because of it.

**Data.** 229,001 decodes from 3 to 23 Dec 2026 (16 days with data, G90 with the end-fed wire, JO70),
20 m and 40 m, almost all between 06 and 20 UTC. The station ran in `hop_mode = "best"`: about 30 minutes
on one band, then a 2-minute check of the other. That leaves 81 band-hours with at least 9 minutes of
listening (92 when transmit slots count as listening). Space weather from the GFZ Potsdam file: the solar
flux fell from 137 to 82 over the month, Kp stayed quiet (0–4.7).

**Method.** Every forecast is made only from data before it. *Day ahead*: fitted at midnight, as the
Forecast tab shows the day. *Hour ahead*: refitted every hour with everything up to then, as the station
does (`ForecastService.refresh`). Parameters of the new model were chosen on the forecasts for 6–13 Dec;
all numbers below are for the held-out days 15–23 Dec (44 band-hours, 8 days) unless they say otherwise.
"Skill" is 1 − (squared error ÷ squared error of the band's plain average): 0 = no better than the
average, 1 = perfect. The naive forecasts are *same as yesterday* (same band and UTC hour the day before),
*same hour last week* (6–8 days before), *same as last time* (the latest earlier day with that band-hour)
and *same as last hour* (the previous hour on the same band and day; hour ahead only).

Re-run everything: `python -m ft8d.forecast.importcsv decodes.csv.gz --db copy.db`, then
`python -m ft8d.wxarchive --db copy.db`, then
`python -m ft8d.forecast.calibration --db copy.db --grid JO70CB --cty cty.dat --origin hour --exposure rx --test-from 2026-12-15`,
`python -m ft8d.forecast.bandcheck --db copy.db` and `python docs/calibration/make_charts.py --db copy.db --cty cty.dat --out docs/calibration`.

## 1. How many decodes per hour

![hourly](calibration/fig1-hourly-forecast-vs-observed.png)

In daytime both bands are full: 25–37 decodes in every received slot, close to what the decoder finds in
a crowded 3 kHz. The hour-to-hour and day-to-day differences are mostly about activity, not propagation,
so they are hard to forecast from the hour of day and the solar flux alone.

**Listening time was counted wrongly for this purpose.** The station does not record when it listens, so
ft8d counts each decoded slot as listening until the next one (up to 5 minutes). While it transmits every
other slot, the transmit slots count as listening too, and the "decodes per hour" then depends on how much
it transmitted. Counted per received slot instead (15 s per slot with decodes), the numbers become
forecastable: day ahead, the current model's typical miss drops from a factor 1.29 to 1.13 and its skill
from 0.01 to 0.38.

![errors day ahead](calibration/fig2a-error-day-ahead.png)

Day ahead (listening per received slot), held-out days:

| forecast | band-hours | error, decodes/h | typical miss (×) | skill | cell AUC |
|---|---|---|---|---|---|
| band average | 44 | 1161 | 1.20 | 0 | 0.948 |
| own history (empirical) | 44 | 1055 | 1.18 | 0.07 | 0.954 |
| VOACAP alone | 44 | 865 | 1.14 | 0.38 | 0.894 |
| **mix (what ft8d uses)** | 44 | **812** | 1.13 | **0.38** | **0.958** |
| same as yesterday | 9 | 1391 | 1.26 | −0.25 | 0.881 |
| same hour last week | 28 | 1301 | 1.22 | −0.76 | 0.910 |
| same as last time | 41 | 1196 | 1.20 | −0.26 | 0.906 |

On the band-hours each naive forecast can answer, the mix beats it: 1037 vs 1392 decodes/h against
yesterday (9 band-hours), 778 vs 1301 against last week (28), 788 vs 1196 against last time (41).
The naive forecasts are worse than the plain band average: yesterday's hour is a noisy sample.

**The day itself matters most.** A busy morning is followed by a busy afternoon. Scaling the forecast for
the rest of today by how today has gone so far on the band (decodes heard ÷ decodes forecast in the
earlier hours, trusted more the longer we listened) gives, hour ahead:

![errors hour ahead](calibration/fig2b-error-hour-ahead.png)

| forecast (hour ahead) | band-hours | error, decodes/h | typical miss (×) | skill | SNR median error dB |
|---|---|---|---|---|---|
| mix (what ft8d uses) | 44 | 773 | 1.13 | 0.42 | 1.4 |
| **calibrated (new)** | 44 | **643** | 1.11 | **0.55** | **1.2** |
| on the 29 band-hours that have a previous hour: mix | 29 | 768 | 1.12 | 0.34 | 1.5 |
| calibrated | 29 | **570** | 1.09 | **0.59** | 1.1 |
| same as last hour | 29 | 624 | 1.10 | 0.58 | 1.1 |

![scatter](calibration/fig1b-hour-ahead-scatter.png)

The calibrated forecast is as good as "same as last hour" on the totals, while keeping the model's
direction and distance picture (cell AUC 0.961 against 0.928 for last hour's map). Per band, hour ahead:
20 m 655 → 570 decodes/h (skill 0.57 → 0.64), 40 m 893 → 718 (0.26 → 0.46). With the old way of counting
listening the same correction still helps (skill 0.07 → 0.35, error 954 → 761).

One surprise: on 20 m, VOACAP alone (one scale factor) forecasts the day-ahead totals best
(skill 0.70 against 0.58 for the mix). The solar flux fell all month, and VOACAP knows what lower flux does
to 20 m, while the history has not seen such low flux yet. On 40 m VOACAP alone has no skill (0.04).
Its map is poor on both bands (next section), so this was not used.

## 2. Direction and distance

![direction and distance](calibration/fig3-direction-distance-bias.png)

Summed over all forecasts (day ahead, 6–23 Dec), raw VOACAP expects 2–6× too many decodes from
3,000–12,000 km and 39× too many from the farthest ring, and only half the decodes within 500 km and
from 1,500 km. By direction it overrates north (2.9×, mostly empty sea and Scandinavia) and underrates
west (0.5×, the busy Western Europe). It models an ideal station and an even spread of stations; our
end-fed and the real map of FT8 activity are neither. The mix corrects this: no ring or sector is off by
more than 15 %, except the farthest ring (16,000 km), which it underrates by half (50 decodes in total).

![distance timing](calibration/fig4-distance-timing.png)

Whether the forecast knows *when* each distance opens (correlation over band-hours, hour ahead,
6–23 Dec): near Europe it does (r 0.7–0.8 under 1,000 km), and on 40 m the calibrated VOACAP shape
knows best when 1,000–2,000 km and 4,000–10,000 km open (r 0.81 and 0.74, against 0.72 and 0.56
for the mix).
On 20 m 2,000–4,000 km and over 10,000 km are barely predictable by anything (r ≤ 0.35); these are
the openings that only a live look (PSK Reporter, the waterfall) can tell. Per-ring weights between
history and VOACAP were tried (Poisson deviance per cell, choices 0–1 in steps of 0.25): on 6–13 Dec the
mix's n/(n+4) weight was within a few percent of the best fixed weight in every ring, so it was left alone.

## 3. What changed in ft8d (behind a setting)

```toml
[forecast]
model = "mix"         # default, unchanged
# model = "calibrated"
```

`calibrated` = the same mix, with two changes:
1. listening counted per received slot (`data.load_samples(..., exposure="rx")`), also for the
   "today so far" comparison, so the numbers mean "decodes per hour of listening";
2. `TodayLevel`: for today's hours the forecast is multiplied by
   ((decodes heard + 50) ÷ (decodes forecast + 50)) ^ (h ÷ (h + 0.25)), h = hours listened today on the
   band, capped at 3× either way; the SNR quantiles move by the same share of today's median-SNR error.
   Other days are untouched. The 0.25 h and the prior of 50 decodes were chosen on 6–13 Dec
   (the results hardly depend on the prior; the shorter the half-trust time, the better).

Consequences to know: with `calibrated` the "today so far vs forecast" ratio is close to 1 by design
(the forecast already follows today), and the numbers are about twice those of `mix` while the station
transmits every other slot (they count only listening time). Nothing else changes: the map, regions,
antenna and power scaling and the hunt filter read the same Prediction.

## 4. Band choice ("stations not worked yet in 8 slots")

`python -m ft8d.forecast.bandcheck` finds the band checks in the decode history (a long stay followed
by 8+ consecutive slots on the other band): 84 checks (29 moved the station), 70 half-hour intervals
between consecutive checks on 11 days. A rule decides from what was known at a check; it is scored by
the count of the band it picked at the *next* check, against an oracle that always picks the better band.
The export has no QSO log, so "not worked yet" is every station ("stations") or, closer to hunting,
calls never decoded on that band on an earlier day ("new").

**The comparison inside a check is lopsided.** While the station sits on a band and transmits every other
slot, its last 8 decoded slots hear only the stations of one parity (even or odd) over 4 minutes. The
check listens to 8 consecutive slots and hears both. In the same band-hour, 8 consecutive slots hear
1.43× the stations of 8 alternating ones (40 band-hours; 1.46× for new calls). The current 1.2× + 2 margin
only partly makes up for that. Below, "fair count" multiplies a count from alternating slots by 1.43, and
every rule is scored on fair counts.

![band rules](calibration/fig5-band-choice-rules.png)

| rule | stations, % of oracle | new stations, % of oracle | moves | vs current (90 % interval, stations) |
|---|---|---|---|---|
| **current** (raw 8-slot counts, 1.2× + 2 margin) | 92.7 | **93.0** | 32 | — |
| fair count, margin | 93.8 | 91.9 | 15 | −1.2 … +3.1 % |
| fair count, no margin | **94.3** | 92.6 | 27 | +0.3 … +3.1 % |
| history at this hour (no check needed) | 92.8 | 89.6 | 26 | −2.5 … +2.7 % |
| fair count + history | 92.3 | 91.0 | 7 | −2.2 … +1.2 % |
| never move | 89.4 | 89.9 | 0 | −6.8 … −0.5 % |
| always 40 m | 94.4 | 87.5 | — | −1.8 … +5.0 % |
| always 20 m | 78.6 | 81.3 | — | −21.6 … −7.5 % |

**Answer: no.** No tested rule finds clearly more *new* stations than the current one; the current rule
gets 93 % of what a perfect choice would. For all stations, a parity-fair count without the margin finds
about 1.6 % more (the only interval above zero), which is about 1.5 stations per half hour: not worth a
change on its own. Two smaller lessons: the band ahead at one check is still ahead at the next only 70 %
(stations) and 63 % (new) of the time, so an 8-slot snapshot is a weak predictor and more cleverness
there has little to work with; and 20 m in December daytime is rarely the better band at JO70 for
numbers (40 m is, 64 % of the time), but it brings different, new stations, which is why the "new"
column favours checking over sitting on 40 m.

## Caveats

- Three weeks, 8 held-out days, 44 held-out band-hours: differences of a few percent are noise; the
  improvements claimed above (calibrated vs mix hour ahead, listening per received slot) are large and
  hold on both bands and in both halves of the month.
- The decodes are what *this* station heard with *this* antenna; the export has no transmit log, so
  transmit slots are inferred from gaps between decoded slots.
- Slots without any decode are invisible: a dead band looks like no listening, not like zero decodes.
  In daytime on 20 m and 40 m this hardly happens (25–37 decodes per slot).
- The band-choice replay values the unchosen band only from the 8-slot snapshots at the checks.
