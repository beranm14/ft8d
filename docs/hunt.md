# Choosing a CQ

In Settings, start with **Hunt → Order → Most distant first**. Leave the SNR
box alone to keep the usual threshold. Tick **Ignore minimum SNR** to include
weaker signals. Both distance options require a grid in the CQ. Distance is
rounded to kilometres from the configured station grid.

**Answer CQs from** is a hard filter. **Give priority to** ranks candidates
and still allows familiar stations when no new ones qualify. The order of
tie breaks is new entity, square or station (whichever you selected), preferred
continent, current forecast cell activity, distance if enabled, then the
usual score. That score already rewards new contacts, signal and distance.
For strictly farthest first, leave other priorities off.

The log includes ADIF imports. New squares use four characters across all
bands. The new-grid hard filter remains band-specific. Daily limits use
the contact start time in UTC across bands and group countries by DXCC
prefix. Rows without a prefix cannot count toward an entity quota.

Direct callers still take precedence over CQs. In Hunt mode they also
respect region exclusions, daily limits, skip-today and the busy check.
The SNR, distance, band duplicate and novelty filters apply to CQs.
Manual contacts, CQ mode and contacts in progress are unaffected.

- Empty lists are inactive. Active geographic restrictions and country
  quotas skip unresolved calls. See [country data and updates](cty.md).
- CQ DX already requires another continent. Continent CQs already require
  ours. Strict directed mode accepts only these matches, plain CQs and
  the station's primary DXCC prefix. It excludes activity modifiers like
  POTA even when normally configured.
- Busy means the same slot also contains a standard transmission from
  that call to another station. Late deep decodes miss the decision.
- Forecast priority uses expected decodes in the current band and UTC
  hour by bearing and distance. Missing predictions give no bonus. Allow
  a polling interval of 15 seconds plus computation after a band change.
- Live rows show the sequencer decision. Chosen means selected for a plan.
  TX interlocks can still prevent transmission. Reasons stay in recent
  slots and are not written to historical decode records.

## API

GET /api/countries lists the available names. POST /api/control accepts
partial updates like this one. Changes last until restart. The same keys
work in the TOML auto section.

```json
{"action":"settings","values":{"hunt_order":"farthest","hunt_min_km":2500,"hunt_continents":["AS","OC"],"hunt_continent_mode":"prefer"}}
```

| Key | Choices or range | Default |
|---|---|---|
| hunt_order | normal, farthest | normal |
| hunt_min_km | 0–20040 | 0 |
| hunt_ignore_snr | boolean, farthest only | false |
| hunt_first | normal, dxcc, grid, band | normal |
| hunt_country_mode | block, only | block |
| hunt_countries | array of country names | [] |
| hunt_continent_mode | avoid, only, prefer | avoid |
| hunt_continents | array from EU, NA, SA, AF, AS, OC, AN | [] |
| hunt_daily_limit | 0–999 | 0 (unlimited) |
| hunt_dupes | allow same-band repeats | false |
| hunt_skip_today, hunt_directed, hunt_busy, hunt_open | independent booleans | false |
