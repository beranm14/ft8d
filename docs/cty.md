# Country data for hunting

ft8d reads the local WSJT-X-style `cty.dat` from `/usr/share/wsjtx/cty.dat`
or, as a fallback, `/usr/local/share/wsjtx/cty.dat`. With neither file
available, the country selector has no entries and lookup returns no entity.
The small hand-written file in tests/data is for offline tests only.

For updates, use the normal WSJT-X data update or replace the active file
atomically with a complete copy from [Country Files](https://www.country-files.com/).
The station checks for local changes at most once an hour. It keeps the
previous tables if the file disappears or fails parsing. A syntactically valid
but incomplete list can still replace the tables. No data downloads run in ft8d.

## Licence check

The publisher's site blocked automated access. A [third-party credits page](https://tj1gd.com/qso-radar/licencje.html)
attributes the data to Jim Reisert AD1C and quotes MIT terms for cty.dat.
We could not confirm the terms directly with the publisher, so no upstream
data is bundled. Check the terms supplied with your copy before redistributing.
