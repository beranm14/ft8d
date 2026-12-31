# ft8d: a headless FT8 station with a web client

> **Vibe-coded.** The code, tests, web client and this README were written by an AI,
> Claude (Anthropic's Claude Opus 5.5, working in Claude Code), from a conversation
> with the repository owner. Read the code before you let it key your transmitter.
> See [Acknowledgment](#acknowledgment).

ft8d runs on the computer next to the radio and does the whole FT8 job by itself:
it decodes every 15 s slot, calls CQ or answers CQs, sequences each QSO to the end,
and logs it. You check on it, or take over, from any browser (phone, laptop) through
the built-in web client.

```
 QMX ──USB audio──► parecord ─► ring buffer (UTC-aligned) ─► jt9 (WSJT-X decoder)
  ▲                                                             │ decodes
  │ CAT (TX;/RX;, FA, Q10)                                      ▼
  └──── radio ◄── pacat ◄── GFSK synth ◄── ft8code ◄── sequencer (QSO brain) ──► SQLite + ADIF
                                                                │
                                         aiohttp: REST + WebSocket + web client
                                                                │
                                         browser anywhere (Tailscale / LAN)
```

* **Decoding** uses WSJT-X's own `jt9`, so sensitivity matches WSJT-X, including
  a-priori decoding of messages addressed to you. Each slot is decoded twice in
  parallel (depth 3, plus a quicker depth 2). The TX decision uses the deep result if
  it is back in time, otherwise the quick one, and anything only the deep pass found
  is added afterwards.
* **Encoding** uses WSJT-X's `ft8code` for the bits and a GFSK modulator that is a
  line-for-line port of WSJT-X `gen_ft8wave` (BT = 2, cosine ramps).
* **Sequencing** follows the WSJT-X Tx1–Tx6 conventions: report/R-report/RR73/73,
  log on sending RR73 or on receiving RR73/RRR, and a resend when the other side
  repeats itself.

## Modes

| Mode | What it does |
|---|---|
| **Monitor** | Decode and log what it hears. Nothing is transmitted unless you tap a station and **Call** it. That QSO is then completed automatically. |
| [**Hunt**](docs/hunt.md) | Answers CQs automatically (default: stations not yet worked on this band, SNR ≥ −20), and also answers anyone calling you. Respects `CQ DX`, `CQ NA`/`EU`/…, and only answers the CQ modifiers you list (POTA, SOTA, …). |
| **CQ** | Calls CQ on a clear frequency and works the best caller: new DXCC first, then new on the band, then new grid, then distance and SNR. Then the next caller, then CQ again. Pauses after 20 unanswered CQs. |

**TX arm** is the master switch, and **HALT** stops the transmission immediately
and disarms TX. TX is never armed after a restart unless `arm_on_start = true`.

## Quick start

Requirements: WSJT-X installed (`apt install wsjtx`, which provides `jt9` and
`ft8code`), Python ≥ 3.11 with numpy and aiohttp, and PipeWire/PulseAudio
(`parecord`, `pacat`, `pactl`) or ALSA (`arecord`, `aplay`).

```bash
git clone <this repository> ft8d && cd ft8d
python3 -m venv --system-site-packages .venv && .venv/bin/pip install aiohttp
cp config.example.toml config.toml        # set callsign, grid, and a token:
python3 -c "import secrets; print(secrets.token_urlsafe(18))"

# 1. Try it with no radio: a simulated band full of virtual stations
.venv/bin/python -m ft8d -c config.toml --sim --port 8099
#    open http://localhost:8099/#token=<token from config.toml>

# 2. The real station: close WSJT-X first (it holds the CAT port and the audio)
.venv/bin/python -m ft8d -c config.toml
#    open http://<station computer>:8073/#token=<token>
```

`config.toml` is git-ignored, so your token and station details stay out of the
repository.

Opening the link with `#token=…` once stores the token in that browser. After
that the plain URL works. On Android, "Add to Home screen" gives you an app icon.

## The client

* **Header**: UTC clock, slot progress bar (blue = even, purple = odd, red = we are
  transmitting), TX state, connection dot. Tap the band to change it.
* **Listen** (speaker button in the header): plays the receiver audio in the browser,
  from anywhere. It is compressed to 8-bit μ-law at 12 kHz, about 12 kB/s (≈ 45 MB
  per hour), with automatic volume, and is only sent while the button is on. jt9
  still decodes the same messages from the listener's copy, so what you hear is what
  the decoder hears.
* **Waterfall**: live, 0–3000 Hz. The red line is the TX frequency and the dashed
  green line is the station you are working. Tap anywhere to pin the TX frequency
  there, or go back to automatic. Once a slot is decoded, each signal gets its
  callsign: red calls you, green is a CQ or your QSO partner. On a crowded band the
  weakest ones stay unlabelled where there is no room. Scroll down (wheel, swipe or arrow keys) for
  older signals; the button in the corner returns to live. The station keeps the last
  2 hours in memory, so the history starts again when ft8d restarts.
* **In / Gain / Out** under the waterfall: the receiver input over the last second
  (RMS in dBFS, the tick is the peak, red when it reaches full scale), the radio's
  receive gain with −/+ (QDX `AG`, QMX `RG`; remembered per band and set again after
  a band change or a reconnect, since the radios forget it at power-off), and the
  output power. The QDX and QMX always send full power, which only the supply voltage
  sets, so ft8d shows `radio.power_w` (default 5 W); the QMX also reports the watts and
  SWR it measures during each transmission. Through hamlib the power can be set in
  10 % steps.
* **Band**: decodes per slot. Green rows are CQs, red rows are addressed to you, and
  dimmed rows are stations already worked. Badges mark a new DXCC or new-on-band.
  Tap a row for details and **Call**.
* **Log**: every QSO, searchable, with **Export ADIF** (LoTW, QRZ, Club Log; only the
  QSOs this station made) and **Import ADIF**. A copy of each QSO is also appended
  live to `~/.local/share/ft8d/ft8d_log.adi`.
* **Map**: stations heard, QSOs, who heard you (PSK Reporter) and the greyline.
* **Stats & QSL**: the QSL confirmations come first (QSOs and DXCC confirmed, the latest
  confirmed QSOs, **Import QSLs**), then log totals, decodes per hour and countries heard.
  See [QSL confirmations](#qsl-confirmations).
* **Activity** (what the station decided and why, e.g. "Answering
  JA1XYZ (Japan, 8 900 km)") and **Settings**.

### Band hopping: take turns, or stay on the best band

Tick the bands under **Settings → Band hopping** (or `bands.hop` in `config.toml`):

* **Take turns** (`hop_mode = "rotate"`): switch to the next band every `hop_minutes`.
* **Stay on the best one** (`hop_mode = "best"`) combines the space weather with what
  is actually heard:
  1. **Which bands are open**: every 10 minutes ft8d reads MUF(3000) from the nearest
     ionosonde with fresh data ([prop.kc2g.com](https://prop.kc2g.com), fed by the GIRO
     network). A band above that frequency
     counts as closed (it opens again 0.5 MHz above it, so a wobbling MUF does not
     flap). When the band you are on closes and only one other is open, ft8d moves
     there straight away; when one opens, it checks it at once. 6 m and up are left
     alone, their openings are sporadic E, which the MUF does not see.
  2. **Which open band is busiest**: every `hop_minutes` it listens to each other open
     band for `check_slots` decoded slots (8, about 2 minutes), counts the stations
     there not worked on that band yet, compares that with the last 8 slots on the
     current band, and moves only for a clear win (20 % and 2 stations more).
  3. **Storms**: at Kp ≥ `spacewx.storm_kp` (5) bands from 20 m up count 30 % less.

  The Kp index and solar flux come from [NOAA SWPC](https://www.swpc.noaa.gov). If
  there is no ionosonde data (no internet, or none within `spacewx.max_km`), every band
  counts as open and the station counts alone decide. The meter row shows
  `Prop MUF 12.9 · Kp 3.3 · SFI 127`, closed hop bands struck through; tap for the source
  and times. `spacewx.enabled = false` turns the lookups off.

Either way a hop waits for the QSO in progress, and picking a band by hand pauses
hopping for an hour.

## QSL confirmations

Everything about QSLs is at the top of the **Stats & QSL** tab. **Import QSLs** (there and in the
**Log** toolbar) takes an ADIF of confirmations and marks the QSOs they confirm with a green
**QSL** badge (hover it for the service and date). It reads `QSL_RCVD`, `EQSL_QSL_RCVD` and
`LOTW_QSL_RCVD` = `Y`, so a LoTW "QSLs" download, an eQSL inbox download (every record counts),
another logger's export, or ham-qsl's `out/qsl_cards.adi` (cards received by e-mail) all work:

```bash
curl -H "Authorization: Bearer <token>" -F "file=@qsl_cards.adi" http://<host>:8073/api/import/qsl
```

Card images can come along: select them together with the ADIF (or add more `-F "file=@card.jpg"`)
and name each one in its record as `APP_HAMQSL_CARD` (ham-qsl does). They are kept in
`<data_dir>/qsl-cards/`, and the badge then reads **QSL ▸** and opens the card.

A confirmation is matched to a QSO with the same home call (`/P` and prefixes ignored), the same
band and a start within 20 minutes. Confirmations are kept on their own, so one that has no QSO yet
is listed under the Log toolbar and is linked as soon as the QSO turns up (for example from an ADIF
import). **QSL received first** sorts the log by it, Stats counts confirmed QSOs and entities, and
**Export ADIF** writes the QSL fields. **Remove QSLs** drops the confirmations and keeps the QSOs.

## Importing your old logs (worked before)

Upload one or more `.adi` files from qFT8, WSJT-X, fldigi, a logbook program and so on.
Use **Log → Import ADIF**, or:

```bash
curl -H "Authorization: Bearer <token>" -F "file=@wsjtx_log.adi" http://<host>:8073/api/import/adif
```

Imported QSOs count as **worked before**:
* Hunt mode skips them according to its filter. The default `new_band` skips anyone
  already worked on that band; `new_call` never calls a worked station again on any
  band.
* The Band tab marks those stations WKD.
* The DXCC, grid and "new" badges include them.

They are tagged *imported*, never exported again (so nothing is uploaded twice to
LoTW), and re-importing the same file adds nothing: a duplicate is the same call and
band within 2 minutes. **Remove imported** in the Log tab undoes all imports. Any
mode counts (an SSB QSO makes the station "worked"). In CQ mode a station that calls
you is still answered, even if worked before.

## Running it unattended

```bash
mkdir -p ~/.config/systemd/user
cp systemd/ft8d.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now ft8d
loginctl enable-linger $USER          # keep running while nobody is logged in
journalctl --user -u ft8d -f          # its log
```

### On a Raspberry Pi (Ansible)

`ansible/` has a role that installs ft8d as a system service on Raspberry Pi OS or
Debian 12 (bookworm) or newer, 32- or 64-bit. Use the **Lite** image: on the
desktop image PipeWire holds the radio's sound card, and ft8d talks to ALSA directly.

```bash
cd ansible
cp inventory.example.yml inventory.yml    # host, SSH user, callsign, grid
ansible-playbook -i inventory.yml site.yml
```

The role:
* installs WSJT-X, Debian's `python3-numpy` and `python3-aiohttp` (nothing is
  compiled on the Pi), and ft8d from git into `/opt/ft8d`;
* runs it as user `ft8d` (groups `dialout`, `audio`), with config in `/etc/ft8d` and
  data in `/var/lib/ft8d`;
* adds the ModemManager udev rule and enables `ft8d.service`;
* runs a self-test against the Pi's own WSJT-X, then `python -m ft8d.bench`, which
  times jt9 on a busy slot and prints the `[decoder]` settings for that machine;
* prints the client URL with its access token. The token is generated once and kept
  in `ansible/credentials/<host>/ft8d_token`, which is git-ignored.

Put the benchmark's suggestion into the inventory and run the playbook again:

```yaml
      ft8d_config:
        decoder: {depth: 2, fast_depth: 1, decode_at_s: 12.6}
        auto: {mode: hunt}
```

A Pi 3 or newer should keep up. A Pi 1 or Zero is too slow to reply in the next
slot; the benchmark says so, and Monitor mode still works there. The Pi has no
clock battery, so ft8d refuses to transmit until NTP has synchronised after boot.
Re-run the playbook to update. `ansible/test/run.sh` tests the role against a
Debian container.

### Reaching it from anywhere

The simplest way is **Tailscale**: `sudo tailscale up` on the station computer and
on the phone, then open
`http://<tailscale-name>:8073/`. Do **not** forward port 8073 to the internet
directly. It is plain HTTP and the token travels in clear. If you need a public URL,
put it behind a TLS reverse proxy (Caddy, nginx) and set `listen = "127.0.0.1"`.

## Safety rails

* TX only on the bands in `bands.tx` (default 40 m and 20 m). List only the bands
  your antenna is matched for. The client greys out ARM elsewhere and the server
  refuses anyway.
* TX is refused while the system clock is not NTP-synchronised (`require_ntp`).
* Each QSO step is tried at most `max_tries` (5) times, then the station is left
  alone for 15 minutes. CQ pauses after 20 unanswered calls.
* If the radio drops off USB, TX is disarmed and PTT is released (retried three
  times).
* `operator_timeout_min`: if set, TX disarms when no client has been connected for
  that long.

**Licence conditions.** Most administrations require a
control operator who can stop the transmitter, and many limit fully unattended
automatic operation on HF. Monitor mode, receive-only with PSK Reporter upload, is
unrestricted. For automatic TX, keep the client reachable (HALT works from the phone)
and consider `operator_timeout_min`. Check what your licence allows.

## QMX / QDX specifics (handled automatically)

`radio.backend = "qmx"` drives both the QMX and the QDX. The model is read from
`VN;` (`VN1_04_007QMX;` and `VN1_10;` respectively).

* **No CR/LF ever** on the CAT port. A CR drops the radio into its terminal menu.
* **Sideband (QMX only)**: after every frequency change ft8d sends `MD6;` and
  asserts `Q1;` = `Q10;` (USB). An LSB QMX hears nothing on FT8 while looking
  healthy. The QDX's Q-parameters mean other things, so the QDX only ever gets
  `FA`, `TX`/`RX`, `AG` and the `FA`/`TQ`/`VN`/`AG` queries.
* **Receive gain**: `AG` on the QDX (careful: `AG0;` *sets* 0 dB there, it is not the
  Kenwood read), `RG` on the QMX, whose `AG` is the headphone volume.
* **Stuck TX guard**: the 10 s radio poll also reads `TQ;`. If the radio is keyed
  while ft8d is not transmitting, ft8d sends `RX;` and reports it.
* **ALSA `Digital In` capture switch** resets to off on every replug, which gives
  all-zero audio. ft8d re-arms it at start and whenever capture reads all zeros.
* **TX level**: the QMX needs near-full-scale audio to key (otherwise it shows `E`).
  The sink is forced to 100 % and unmuted before each transmission, and the
  waveform is 0.95 FS.
* **DC offset**: the QMX audio has a large DC bias. Every slot is DC-removed and
  level-normalised before quantising for jt9.
* **Unplugged or re-enumerated radio**: PipeWire/PulseAudio would quietly move a stream
  whose device vanished to the default one, i.e. the laptop's microphone or speakers.
  ft8d opens its streams with `node.dont-reconnect` and checks every 10 s which device
  the capture is really on, so it waits for the radio instead, re-opens the CAT port
  and sets the RX gain again. TX stays disarmed after a radio drop until you arm it.
* The audio and serial devices are found by name (`match:QRP_Labs`,
  `/dev/serial/by-id/*QRP_Labs*`), so PipeWire's `.3`-suffix renames after a replug
  don't matter.
* **ModemManager** probes the port with AT commands that end in CR. Install the rule:
  `sudo cp udev/99-qmx.rules /etc/udev/rules.d/ && sudo udevadm control --reload-rules`.

Other rigs: `radio.backend = "hamlib"` talks to `rigctld` (or starts it with
`rigctld_args`). Use `backend = "none"` plus `ptt = "vox"` for a VOX-only setup.

## Data and API

`~/.local/share/ft8d/ft8d.db` (SQLite) holds every decode (pruned after 120 days; the Signals and Forecast tabs learn from that history),
QSO, transmission and activity entry. The `--sim` mode uses a separate `…-sim`
directory, so simulated QSOs never mix with real ones.

All `/api/*` endpoints need `Authorization: Bearer <token>` (or `?token=`):

| | |
|---|---|
| `GET /api/state` | status, recent slots, activity |
| `GET /api/ws` | WebSocket: `status`, `decodes`, `tx`, `event`, `qso_logged`, `heard_by`, `level` (once a second); binary waterfall rows (type 1) and, after `{"type":"listen","on":true}`, receiver audio (type 2) |
| `GET /api/qsos?q=&limit=` · `DELETE /api/qsos/{id}` | the log |
| `GET /api/log.adi` | ADIF export |
| `GET /api/signals?from=&to=&band=&continent=&dist=` · `/api/signals/timeline` | Signals tab: SNR histogram, per-hour decodes, median/best SNR, longest distance, our power |
| `GET /api/forecast?band=&sfi=&kp=&muf=&power=&profile=&heading=&limit=&details=` · `/api/antennas` | Forecast tab: 24 hours for today, antenna profiles |
| `GET /api/waterfall?before=&after=&limit=` | kept waterfall rows (last 2 h), oldest first, in the WebSocket's binary format |
| `GET /api/decodes?minutes=` (or `from=&to=`) · `/api/heard?minutes=` · `/api/stats?hours=` · `/api/events` · `/api/tx` | history |
| `POST /api/control` | `{"action": "arm", "on": true}`, `halt`, `mode`, `band`, `call`, `tx_freq`, `skip`, `cq_resume`, `settings`, `rx_gain` (`db`), `tx_power` (`pct`) |

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v   # unit tests (uses the real jt9/ft8code)
.venv/bin/python -m tests.sim_qso_run cq 40          # 40 slots of CQ against the simulator
.venv/bin/python -m tests.sim_qso_run hunt 40
```

## What has been tested on the air

On a QRP Labs QDX (firmware 1_10), on 20 m and 40 m:

| | |
|---|---|
| Receive | 25–33 decodes per slot on a busy 20 m band, median DT +0.1 s |
| Manual call, CQ mode, Hunt mode | QSOs completed and logged, the automatic ones unattended |
| Hunt etiquette | gives up after 5 tries; drops a CQer who picks another caller |
| Compound callsigns | a `<...>` reply from a portable partner is matched by frequency |
| HALT | stops TX in about 0.1 s; the radio reads back unkeyed (`TQ0`) |
| Band change / hop | via the API and on schedule; a due hop waits for the QSO in progress |
| TX band guard | arming on a band outside `bands.tx` is refused |
| PSK Reporter | uploads accepted by the live service |
| systemd | runs as a user unit; SIGTERM shutdown is clean |

Not tested yet: recovery from the radio being unplugged mid-session, and the QMX on
the air (its CAT handling is covered by tests against a simulated radio).
PSK Reporter upload is off by default (`pskreporter.upload`).

## Acknowledgment

ft8d was vibe-coded. Claude (Anthropic's Claude Opus 5.5, in Claude Code) wrote all
of it in a single long conversation, starting from the owner's description of what
they wanted: "like the qFT8 Android app, but as a server I can leave running, with a
client I can read from anywhere". The human part was the idea, the feature requests
(ADIF import came mid-session), plugging in the radio, and watching the on-air test
runs.

Several bugs only showed up on the air and were fixed during those runs:
* a portable station's reply arriving as an unresolved `<...>` hash,
* band hopping that never happened because a busy band always had a QSO in progress,
* a transmit frequency chosen too low for many receivers.

The hard signal work is done by WSJT-X: its `jt9` decoder and `ft8code` encoder, by
Joe Taylor K1JT and the WSJT development group. ft8d's GFSK modulator follows WSJT-X's
`gen_ft8wave`. It also relies on aiohttp, NumPy, Leaflet, OpenStreetMap tiles, and
PSK Reporter.
