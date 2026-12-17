# Solar usage dashboard

A small web page that reads your inverter over your home network, records what you
draw from and send to the grid every minute, and shows what this billing month is
costing you: the total so far, an estimate for the month, and a bar per day.

Built for a **Sigenergy SigenStor** in New Zealand. Other inverters that speak Modbus
TCP should work once you find their registers, and there's a tool for that in Settings.

Everything runs on your own machine. The only thing ever sent anywhere is your
location, rounded to about a kilometre, to [Open-Meteo](https://open-meteo.com) for
the weather outlook - and only if you fill it in.

<p>
  <img src="docs/screenshot-desktop.png" alt="The dashboard on a computer: the total owing so far, the estimated monthly bill, and a bar per day of cost and credit" width="620">
  <img src="docs/screenshot-phone.png" alt="The same dashboard on a phone" width="200">
</p>
<p>
  <img src="docs/screenshot-live.png" alt="The Live panel: needle dials for solar, to battery, to grid, from grid and the house, and a bar for the battery's charge" width="620">
</p>

> **Shared as-is.** This was written for one house and is shared in case it helps
> yours. There is no support, no warranty, and no promise it is right for your
> inverter or your tariff - check its figures against a real bill before trusting
> them. Fork it, change it, do whatever you like with it.

## Sigenergy registers

Found on a SigenStor, and confirmed by the six counters balancing to within 0.01 kWh
over 4,877 kWh. Device (unit) id **247**, holding registers, unsigned 64-bit,
multiply by **0.01** for kWh:

| Register | What it counts, since installation |
|---|---|
| **30216** | drawn from the grid |
| **30220** | sent to the grid |
| 30236 | solar generated |
| 30228 | used by the house |
| 30200 | battery charged |
| 30204 | battery discharged |

Grid power right now is **30005**: signed 32-bit, watts (multiply by 0.001 for kW),
positive when drawing from the grid.

The Live panel reads four more, each checked against the counters above:

| Register | What it reads now | Words | Multiply by |
|---|---|---|---|
| 30035 | solar power, kW | 2, signed | 0.001 |
| 30037 | battery power, kW, positive when charging | 2, signed | 0.001 |
| 30014 | battery charge, % | 1 | 0.1 |
| 30010 | inverter rating, kW (sets the dials' range) | 2 | 0.001 |

The bill comes from the two grid counters. The other four are recorded too, if set,
for the outlook to learn from - nothing is billed from them.

**The gateway refuses any read narrower than a whole value.** Read one register at a
time and every address comes back as "illegal data address", which makes the whole
device look empty. Read the 64-bit values four registers at a time.

These are the defaults in `config.example.json`, so a SigenStor should work with only
its address filled in. Firmware differs, so if yours doesn't, see
*Finding your energy counters automatically* below.

## Running it

**On an always-on Linux box or Raspberry Pi, with Docker** (the easiest way to keep
it recording):

```
git clone <this repository> solar-dashboard
cd solar-dashboard
mkdir -p data
printf 'HOST_UID=%s\nHOST_GID=%s\n' "$(id -u)" "$(id -g)" > .env
docker compose up -d --build
```

The `.env` line makes the container run as you, so it can write to `data/`.

Then open `http://<the-box's-address>:5050/`. It starts on the Settings page. Fill in
your inverter's address and your tariff, then save.

**On Windows:**

```
pip install -r requirements.txt
python server.py
```

Then open <http://localhost:5000/>. `Start_Dashboard.bat` does both steps and opens a
browser. From a phone or tablet on the same network, use `http://<the-pc's-ip>:5000/`.

**On a Mac:**

It needs Python 3.10 or newer. The `python3` that comes with macOS is 3.9, which is too
old for pymodbus, so install the current one from python.org or with `brew install python`.
With the python.org installer, also double-click *Install Certificates.command* in its
folder under Applications, or the weather forecast cannot download.
Keep the folder out of Desktop, Documents and Downloads: macOS stops a background
program reading those, which matters if you later keep it running (below).

```
cd ~
git clone <this repository> solar-dashboard
cd solar-dashboard
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
PORT=5050 .venv/bin/python server.py
```

Then open <http://localhost:5050/>. Or double-click `Start_Dashboard.command` in Finder:
it does all of that and opens a browser. It uses 5050 because macOS's AirPlay Receiver
already has port 5000. When macOS asks whether Python may accept incoming connections,
allow it if you want to open it from a phone at `http://<the-mac's-ip>:5050/`.

That copy stops when you close the Terminal window. To have it start at login and
restart if it crashes, run this from the same folder:

```
mkdir -p data
cat > ~/Library/LaunchAgents/local.solar-dashboard.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>local.solar-dashboard</string>
  <key>ProgramArguments</key><array>
    <string>$PWD/.venv/bin/python</string><string>$PWD/server.py</string>
  </array>
  <key>WorkingDirectory</key><string>$PWD</string>
  <key>EnvironmentVariables</key><dict><key>PORT</key><string>5050</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$PWD/data/mac.log</string>
  <key>StandardErrorPath</key><string>$PWD/data/mac.log</string>
</dict></plist>
EOF
launchctl load ~/Library/LaunchAgents/local.solar-dashboard.plist
```

To remove it again (settings and readings are kept):

```
launchctl unload ~/Library/LaunchAgents/local.solar-dashboard.plist
rm ~/Library/LaunchAgents/local.solar-dashboard.plist
```

Docker Desktop for Mac also works: use the Linux steps above unchanged.

Either way it only records while the Mac is awake. Turn on *Prevent automatic sleeping
when the display is off* in System Settings, under Energy (or Battery, then Options, on
a laptop). With lifetime counters nothing is lost while it sleeps: the next reading
picks up the total. Reading grid power, the time asleep is not counted.

## Deploying from Windows to a Linux box

`deploy-linux.ps1` builds it into a Docker container on a Linux box and checks it from
Windows afterwards. Tell it where the box is:

```
powershell -ExecutionPolicy Bypass -File .\deploy-linux.ps1 -LinuxHost 192.168.1.50 -LinuxUser pi
```

Or put the box's details in `deploy-linux.local.ps1` beside it once (see the top of
the script). That file is in `.gitignore`, so your address never gets published.

**The first time**, from an *administrator* PowerShell:

```
powershell -ExecutionPolicy Bypass -File .\deploy-linux.ps1 -Migrate
```

It stops recording here, takes a checked snapshot of the database with all its
history, copies it and your settings across, builds and starts the container, and
then confirms from this PC that it is answering, reading the inverter, recording, and
on the right clock. Only then does it disable the Windows service. If any check
fails, it restarts the Windows service, so nothing is ever left not recording.

**After a code change**, from an ordinary PowerShell:

```
powershell -ExecutionPolicy Bypass -File .\deploy-linux.ps1
```

This ships the code only. It never touches the database or settings on the server,
and if a copy of them did arrive it would be ignored rather than allowed to roll the
live data back.

With an SSH key set up it runs without prompting. Without one, you are asked for
your Linux password twice: once to copy, once to build.

Things that matter on Linux:

- **Time zone.** Which day a reading belongs to, and whether it was peak or off-peak,
  is decided in local time. A container left on UTC is thirteen hours out, and every
  bill is wrong while looking fine. The image runs on `Pacific/Auckland`, and the
  build fails if the time zone is being ignored. Elsewhere, set `TZ=Your/Zone` in
  `.env` beside `docker-compose.yml` on the server.
- **The test suite runs inside the build.** If anything breaks on Linux, the build
  stops and whatever was already running carries on.
- **Port 5050**. Change it in `docker-compose.yml` if something else uses it.
- **Data** lives in `data/` beside the compose file, outside the image, and survives
  every rebuild.

## Running it permanently on Windows

`Start_Dashboard.bat` is fine for trying it out, but it stops when you close the
window or log off. To have it record continuously, install it as a Windows service -
right-click **install-service.bat** and choose *Run as administrator*:

- starts with Windows, whether or not anyone logs in
- no console window
- writes what it would have printed to `data\service.log`

**uninstall-service.bat**, also as administrator, removes it again and leaves your
settings and recorded readings alone.

The service runs as LocalSystem, like most services do, so files it writes under
`data\` are owned by SYSTEM. If you later want to move or delete that folder you may
have to take ownership of it first. Running it as your own account instead would mean
storing your Windows password, which is why it is not set up that way.

Only one copy can run at a time. Start a second and it says so and stops, rather than
having two copies recording into the same database - which in power mode would count
the same energy twice.

## First run

There is no `config.json` to begin with, so the dashboard sends you to **Settings**.
Fill in:

- **Your retailer** — the name shown at the top, your currency symbol, and the day of
  the month your billing cycle starts (1–28).
- **Your inverter** — its address on your network, the Modbus TCP port (usually 502),
  and the device/unit id.
- **Which registers hold your grid totals** — see below.
- **Your tariff** — the daily fixed charge, your peak and off-peak rates for both
  import and export, and the hours that count as peak.
- **Your location** — optional, for the *Next 7 days* outlook. Latitude and longitude
  to two decimal places: right-click your house in Google Maps and the first line of
  the menu is both.
- **How often to read the meter** — 60 seconds is plenty.

Press Save. The dashboard starts recording immediately, and the daily chart fills in
as the days pass. A day only has figures for the time the dashboard was running.

### Copying your rates from a bill

The dashboard has one rate per band, so add up every line that bill charges per kWh
in that band. On a New Zealand bill that usually means:

- **Import:** lines/network charge + energy charge × (1 + losses) + Electricity
  Authority levy. Losses show up as extra kWh on the energy line - 0.84 kWh of losses
  on 16.84 kWh is 5%.
- **Export:** the retailer's buy-back rate **plus** any network export credit. These are
  easy to miss: a 21c buy-back with a 7c network credit is 28c.
- **Daily charge:** every per-day line added together - network, metering, admin.
- **Then add GST (× 1.15)** to the import rates and the daily charge. Exports get GST
  only if you are registered for GST - a household is not, so leave them as they are.
  The dashboard never adds GST itself.

A worked example, before GST: peak import 20.95c network + 18c energy × 1.05 + 0.2c
levy = 40.05c, so 46.06c with GST. Peak export 7c + 21c = 28c, with no GST on top.

Some retailers have added GST to household export payments by mistake - one wrote to
its customers about it in November 2026. If your bill shows GST on your credits,
match what the bill pays, and add a rate change for the day they stop.

### When your rates change

Add a **rate change** in Settings: the date it starts, and the daily charge and the
four rates from that day on. Days before it keep the rates they were billed at, so
past months and the running total do not move. Add one each time your retailer
changes its prices.

Your inverter's meter can read a few percent differently from the retailer's, so
expect the dashboard to land close to the bill, not on the cent.

## Two ways of reading your usage

**Lifetime kWh counters** (preferred). Your inverter keeps running totals of everything
drawn from and sent to the grid since it was installed. Each day is the difference
between two readings, so energy used while this app was switched off is still counted
the next time it reads — nothing is lost.

**Grid power, added up here.** Some inverters report what is flowing right now but keep
no running total. In this mode the app reads grid power every sampling interval and
adds up the energy itself, averaging each pair of readings over the gap between them.
When a reading straddles zero — you were importing, now you are exporting — the
interval is split at the moment the flow reversed, so a solar house flipping back and
forth is not quietly rounded to nothing.

Its limitations, which are real:

- **Only what it sees is counted.** Nothing is recorded while the app is not running,
  and nothing is added across a gap longer than six sampling intervals. Assuming the
  last reading held for eight hours would invent the entire night.
- **Accurate to about a sampling interval.** A kettle that boils between two readings
  is averaged in, not counted exactly. Shorter sampling closes the gap at the cost of
  more traffic to the inverter.
- **The direction setting matters.** Vendors disagree about whether positive means
  drawing from the grid or sending to it. Get it the wrong way round and every kWh is
  filed backwards. "Test this register" says which way it reads — check it at a time
  when you know which way the power is going, such as after dark.

Pick the mode in Settings. Both sets of register addresses are kept when you switch, so
nothing you worked out is lost.

## Finding your energy counters automatically

If your inverter keeps lifetime kWh totals but you cannot tell which register is
which, Settings has **Find my energy counters**. Give it the block of registers to
watch; it records them alongside grid power on every reading and works out which one
climbs while energy comes *from* the grid and which climbs while it goes *to* it.

It will not guess. While your grid sits at zero — which is what a battery doing
self-consumption does all day — every grid counter is flat and nothing can be told
apart from nothing. It says so, and keeps watching. The answer usually arrives after
dark, or whenever the battery runs low enough to draw from the grid.

When it is sure, press **Use these registers**: it fills in the import and export
addresses and switches to counter mode. Then press Save.

A counter is only named if it moved by the right amount *and* sat still while energy
went the other way. A register that climbs whichever way power flows — a total
throughput meter — is rejected rather than mistaken for one of them.

## Finding your registers

Register maps differ by brand, model and firmware, so there is no list that is right
for everyone. Settings has a **Find my registers** panel:

1. **Scan a range** — lists every register your inverter will actually let you read,
   with its 16-bit and 32-bit values.
2. **Tick some and Watch** — reads them again a minute later and shows which ones
   moved. Your grid import and export totals are the two that climb while you are
   drawing from, or sending to, the grid.
3. Put the addresses into the two register boxes above and press **Test this
   register** — it shows the value it decodes, so you can check it against the figure
   in your inverter's own app.

They must be the **running lifetime totals in kWh**, not instantaneous power. Every
daily and cycle figure comes from the difference between two readings.

Scanning stops after about 75 seconds and tells you the address it got to, so a range
full of unimplemented registers reports back instead of appearing to hang. Scan again
from that address to carry on. The meter sampler is paused while a scan, watch or
register test is running, because inverters accept only a few Modbus connections at
once and the two would otherwise take turns being refused.

If the numbers are wildly wrong — a clock register reads as a number too — the
dashboard refuses to show a bill at all and tells you to check the registers, rather
than presenting a confident wrong figure. The threshold is **Most power this place
could ever draw** in Settings; 30 kW suits a normal house, raise it for three-phase or
an EV charger.

### After you correct the registers

Readings already stored were taken with the wrong map, and they keep the dashboard
flagged until they age out of the cycle. **Clear stored readings** in Settings saves
your corrected settings first, then copies the whole database to
`data/samples-<timestamp>.backup.db`, re-opens that copy and counts its rows, and only
then deletes anything. If the copy does not hold every reading, nothing is deleted.
Nothing removes those backups for you — delete them by hand when you no longer want
them.

## Live panel

**Live**, next to Settings, slides out a dial for each flow right now: solar, into the
battery, out to the grid, in from the grid, and the house. The house has no register
of its own, so it is worked out: solar + from grid + from battery, less what goes to
the grid and the battery. Under them is a bar for the battery's charge.

It reads every 5 seconds while open and not at all when closed. Several open browsers
share one reading, so the inverter is not asked more than once every 4 seconds. A
register left blank in Settings shows as "Not set" rather than a zero.

## Next 7 days

What each of the coming week's days is likely to cost or earn, from its weather
forecast. For each day it finds the seven recorded days with the most similar sunshine
and temperature and takes what the house did on those - so it needs nothing about your
panels or battery, and it gets better simply by seeing more kinds of day.

It needs a location in Settings and 14 recorded days before it says anything. Under
it, *Usually within* is measured, not claimed: each recorded day is predicted from all
the others and compared with what really happened. A **~** marks a day whose weather
is unlike any recorded yet - the first winter, after a spring of readings - and is a
rough guess.

Today's own estimate moves to the Today tile, as *Expected*, under what the day has
come to so far.

In peak time a glowing arrow on the Today tile shows the grid flowing at the peak
rate: up, green, while selling; down, red, while buying. It stays off while the battery
covers the house: it needs two readings in a row over 0.1 kW the same way, so it
shows a minute after a flow starts. It needs the grid power register.

Weather is from [Open-Meteo](https://open-meteo.com), free for non-commercial use, and
fetched every three hours.

## The daily chart

Cost sits above the axis, export credit below it, and a line across shows the net for
each day. The two dropdowns switch between dollars and kWh, and between every
**billing cycle** since the first reading (your cycle day to the day before it comes
round again) - plus this or last **calendar month** if your cycle does not start on
the 1st. **All time** shows one bar per cycle, and the table's total row is what the
whole history came to, including everything exporting has earned.

Under the bill, **Since** is the running total from the first reading to now.

Each day is priced at the rates in force on that day - see *When your rates change*.
Editing the tariff itself reprices every day before your first rate change, which is
right for correcting a mistake and wrong for a price rise.

## Records

Under the chart: the best credit and highest cost of any day, the most and least solar,
and the most exported, each with its date. Only whole days count, so a day still going,
the day recording began, or a day with gaps in its readings cannot set a record. Solar
records need the *Solar generated* counter in Settings, and start from when it was set up.

A record set in the last three days is tagged **New**, unless it is the first day on
record and so has beaten nothing.

## How a day is worked out

Readings are stored raw. Days, peak/off-peak split and money are all worked out when
you look at them, so correcting a rate or a peak window in Settings re-prices the
history instead of leaving old days wrong.

- Energy between two readings is spread over the days and rate bands it actually
  spanned, in proportion to the time in each — so an interval crossing 7am is not
  charged entirely at one rate.
- A counter that goes backwards means the inverter reset its totals; that step counts
  as zero rather than a large negative.
- Local time jumps an hour twice a year at the daylight-saving changes. Durations come
  from real elapsed time, so no energy is invented or lost — the affected day is just
  marked as estimated.
- Days marked `*` in the table are partly estimated: the dashboard was not running for
  some of it, or the counters reset.
- A day with no readings at all is left out of the totals rather than billed as a
  standing charge, so a cycle from before you installed this does not show a plausible
  bill made entirely of daily charges.

## Configuration file

Settings writes `config.json`. It is a plain file you can also edit by hand, and
`config.example.json` shows every field. `config.json` is not committed, so sharing
this folder shares the app and not your address or your rates.

## Tests

```
python -m unittest discover -s tests
```

Covers the band and day splitting, counter resets, the daylight-saving cases, the
pricing, billing-cycle boundaries and config validation.

## The Earth behind the page

The background is the Earth seen from above your location, lit where the Sun really is:
daylight on one side, city lights on the other, redrawn every minute. Without a location
it centres on your time zone. The pictures are NASA's Blue Marble (December 2004) and
Black Marble (2012), from NASA Earth Observatory, shrunk to 2048 x 1024.

The telescope, top right, hides the page and leaves just the globe. Drag it, or use
the arrow keys, to turn it; the sunlight stays where it really is. Pinch, scroll, or
press + and - to zoom. Press the telescope again, or Escape, to bring the page back
and the view home.

<img src="docs/screenshot-globe.png" alt="Only the globe: Australia and New Zealand in daylight, the night side to the east, and stars" width="620">

## Licence

MIT - see [LICENSE](LICENSE). Use it, change it, share it.
