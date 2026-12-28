# Lessons

Every entry below cost real debugging time on the actual frame. They are written as
rules with the reason attached, because the reason is the part that transfers.

## Browser and front end

**A page can be new while the code running it is days old.** The uploader was
deployed correctly and the menu still did nothing on the phone: the HTML was fresh,
`app.js` and `style.css` came out of Safari's cache, and the server sent no cache
headers at all, so Safari was free to reuse them indefinitely. *Rule:* serve the
page with `Cache-Control: no-store` and `/static/*` with `no-cache,
must-revalidate`, and put a `?v=N` on the asset URLs. Two mechanisms, because
either alone can be defeated.

**Blame the client's cache before the server's logic.** The symptom was "buttons
are green and do nothing", which reads like broken JavaScript. It was broken
*deployment plus caching*: the click handlers did not exist in the script the phone
was running. *Rule:* when a UI change appears not to apply, compare the served
bytes with the intended bytes (`curl | sha256sum` against the file on disk) before
reading any code.

**`inputmode="numeric"` is not a keyboard hint for "text with digits in it".** It
removes the letter keys on iOS, so a field whose placeholder was `ROWSxCOLS, e.g.
3x4` could never contain an `x`. *Rule:* `type="text"` with `inputmode="text"`,
`autocapitalize="none"`, `spellcheck="false"` for anything structured but not
purely numeric.

**iOS Safari reports almost no upload progress for one large multipart body.**
The bar sat at zero and jumped at the end; the same code was fine on desktop.
*Rule:* post one photo per request and compute progress from completed files plus
the bytes of the file in flight. Progress then means something on every browser,
and a failure names the file that failed while the earlier ones stay saved.

**A progress bar that stops at 99% is telling the truth.** The remaining time is
the Pi converting a 48-megapixel image, not transfer. Do not "fix" it by animating
a fake percentage; say what the pause is.

## Process management

**`nohup` is not a supervisor.** It survives a dropped SSH session (it ignores
`SIGHUP`) and nothing else. After a reboot there is no record anywhere that the
process should exist, so nothing starts it. Neither the frame nor the phone shows
any sign of what is missing until you look. *Rule:* anything that must run after a
reboot is a unit, and the proof is a reboot, not a service start.

**Name the unit, the journal tag and the `journalctl` argument the same word.**
With `SyslogIdentifier=photo-mosaic` on `photo-frame-mosaic.service`,
`journalctl -u photo-mosaic` prints nothing while the logs sit under another name —
which reads exactly like a silent service. *Rule:* one word per service:
`photo-drop`, `photo-mosaic`, `photo-pir`.

**A unit ordered after the target that pulls it in is an ordering cycle, and
systemd resolves it by deleting a job.** `WantedBy=graphical.target` plus
`After=graphical.target` is a loop; with a third unit ordered in between, systemd
deleted the presence monitor's start job at boot and the sensor never ran. *Rule:*
never order a unit after its own parent target. Wait for the concrete thing you
need (a socket, an output) inside the unit instead.

**A Wayland socket is not a screen.** The mosaic started when
`/run/user/1000/wayland-0` existed but the compositor had not configured an output
yet, so Qt logged `Creating a fake screen in order for Qt not to crash` and the
window went nowhere. *Rule:* wait for `wlr-randr` to report an **enabled output**,
inside the same 60-second budget.

**Under systemd, `print()` is block-buffered and your diagnostics vanish.** The
kiosk's journal held Qt warnings and nothing else for hours; "Found 100 images"
would have explained a blank screen instantly. *Rule:* `Environment=PYTHONUNBUFFERED=1`
on any unit whose program reports with `print`.

**`Restart=always` restarts a process the instant you kill it.** The installer
killed the old unit's process and disabled the unit; systemd scheduled a restart,
and the frame ran two presence monitors fighting over `wlr-randr`. *Rule:* stop the
unit first — stopping is what cancels the restart job — then disable, then remove
the file, then `reset-failed`.

**A re-run that kills processes does not deliver new code.** The same sweep killed
each unit's process and systemd restarted it from the old in-memory job, so the
service came back on the old code and looked fine. *Rule:* the installer stops the
current units explicitly, sweeps only hand-started copies, proves it with `pgrep`,
then starts the units itself.

**journald drop-ins apply in filename order, and Raspberry Pi OS ships one that
sets `Storage=volatile`.** Our first drop-in was `photo-frame.conf`, which sorted
*differently* from the `40-` prefix the vendor uses — persistence held only because
`p` happens to sort after `4`. That is luck, not design. *Rule:* prefix appliance
drop-ins with a number high enough to always win — `99-photo-frame.conf` — and
verify with `systemd-analyze cat-config systemd/journald.conf`, which prints the
merged result in application order.

**A control on the settings page must take effect without a restart.** The
sensitivity level was read once at startup: changing it on the page wrote the file,
logged nothing, and left the sensor on the old registers until someone restarted the
service — which nobody can do from a phone. Every setting the page exposes is read
from the shared file by a poll, and the poll applies it. *Rule:* if it is editable
from the page, it is live; a setting that needs a restart belongs in a unit file,
not in the UI.

**A destructive action needs proof of presence, not identity.** Deleting a photo,
shutting down and restarting all ask for a four-digit code that only appears on the
frame's screen. The code never travels over HTTP: the uploader writes it to a
directory no route serves, and the kiosk paints it. *Rule:* for an appliance in a
room, "can you see the screen" is a stronger and simpler gate than a password — and
it makes the failure mode (no remote deletion) a stated decision rather than a
surprise.


**A panel that sleeps by dropping its link takes the kiosk's output with it.** The
presence monitor's wakes were firing on time (0.1–0.2 s after presence) and the
screen still stayed dark. `wlr-randr --off` does not blank the panel, it removes the
output from the compositor; `wlopm --off` uses DPMS and is better, but this monitor
drops its HDMI link on power-off anyway, at which point labwc marks `HDMI-A-1`
disabled and substitutes a headless `NOOP-1` that the kiosk happily draws into. Touch
the mouse and the compositor re-maps the window, which is why input appeared to fix
it. *Rule:* waking from sleep is two steps — re-enable the output with
`wlr-randr --output <name> --on`, then clear the DPMS state with `wlopm --on` — and
when a screen is dark, check `wlr-randr` for `Enabled: no` and a `NOOP` output before
suspecting the sensor.

**The register named "sensitivity" is not the sensitivity control.** Raising the
level made detection *worse*, which was the first honest clue. On the STHS34PF80:
"SENS_DATA" is a factory ambient-compensation calibration (±3 on this unit), and
"wide gain" is a gain *reduction* by 8 that also makes the embedded presence and
motion algorithms unavailable. Both had been written by the earlier code, so the
frame was 8× deafer with its detection algorithm switched off. The real knob is
`PRESENCE_THS`/`MOTION_THS` (default 200 LSB) plus `SEL_ABS`, and changing them needs
the AN5867 sequence: power-down → write the embedded register → reset the algorithms
→ back to continuous. *Rule:* before tuning a sensor, read its register map and find
which register the algorithm actually compares against; a register whose name matches
your goal can mean the opposite. Then measure: empty room, still person, walking
person, in raw counts.

**Half the signal is on the negative side.** A walking person at 10 ft produced
`TPRESENCE` swings from −2582 to +5393. The presence algorithm compares
`TPRESENCE > THRESHOLD`, so without `SEL_ABS` every negative swing is invisible.
*Rule:* for a signal that oscillates around zero, set the absolute-value mode, or you
are detecting only half the motion.

**A flag that is read and not used is worse than a flag that is absent.** The monitor
read both `sensor.presence` and `sensor.motion` every sample, but the unit passed
`--detection presence`, so motion — the responsive one for a walking person — was
discarded. *Rule:* when a sensor offers several detection flags, check which one the
deployed argument actually selects, not just whether the code reads it.

**A detector with no release margin re-fires forever.** The QR gesture first shipped with
a 2000 LSB trip point and re-armed the moment the value fell below that same number. With
an empty room it fired six times in twenty minutes. The log gave it away: every fire sat
inside a single `activity_started` … `activity_ended` window that lasted 29 minutes, and
the fires were exactly 60 s apart — the cooldown. While the sensor has presence latched it
freezes its filter (AN5867), so the raw value stays elevated for minutes; the detector saw
one continuous "hold" and re-armed as soon as it dipped a little. *Rules:* a gesture needs
a trip point well above anything a person produces at distance (12000 against a hand's
22,000 and a walker's 5,400), a separate release point far below it (600), and the peak
value of every fire recorded in the event so the next occurrence is attributable instead of
inferred.

**A sensor can be "working" while its compensation is switched off.** Three days of data on
this frame: `object` and `compensated` read *identical in every record* (difference exactly
0), the raw object reading tracked chip temperature at **−2023 LSB/°C** (the datasheet's own
SENSITIVITY is 2000 LSB/°C), and the presence signal sat pinned at −4,500 against a 120 LSB
trip point. Latches lasted 3 h, 8 h 22 m, 2 h 41 m, 10 h 54 m and 4 h 04 m, day and night.

Cause: the datasheet says `ALGO_CONFIG` bit 2 (`COMP_TYPE`) "enables the embedded linear
algorithm for compensating ambient temperature variations in the object temperature", and
**defaults to disabled**. The code that turned on `SEL_ABS` wrote `ALGO_CONFIG = 0x02` — the
ABS bit alone — and never set bit 2, so nothing ever cancelled the ambient coupling. The
sensor chip sits above the SoC inside a case, so it moves 3–4 °C with the Pi's workload and
the panel's backlight; at 2000 LSB/°C that is ~7000 LSB of drift, 57× the threshold.

*Rules:* (1) when a part has a compensation path, prove it is *on* before blaming the
algorithm — compare raw against compensated, they must differ; (2) a constant offset that
scales with a physical quantity is a missing term, not noise, and no threshold tweak will
fix it; (3) plot the raw series against the physical driver (here chip temperature) before
theorising about time of day — the correlation (−0.87) named the cause faster than any
theory.

## Deployment

**A deploy is a push, not a pull.** The frame's `~/PhotoFrame` is a copy, not a git
checkout, so committing on the development box changes nothing on the frame.
Correct-looking code plus a stale copy equals a bug report about code you already
fixed. *Rule:* copy the tree (excluding `.venv`, `.git`, `__pycache__`, `logs`),
run the installer, then verify the **served bytes** and the **unit state**, not the
working tree.

**Verify by rebooting.** Three faults in this appliance — the ordering cycle, the
fake screen, and the buffered logs — were invisible in every interactive test and
obvious after a reboot. *Rule:* an appliance is done when it comes back by itself,
unattended, with its logs and its layout intact.

**Measure memory limits, do not guess them.** The units cap the uploader at 400 MB
and the mosaic at 200 MB on a 415 MB board; measured use is 5.5 MB, 64 MB and
4.6 MB. The caps are a safety valve against a 48-megapixel conversion, not
housekeeping. *Rule:* set the limit from an observed peak, then confirm the process
runs well under it.

**An import that works on the machine you built on is not a dependency declaration.** The
second unit's kiosk crash-looped (18 restarts) on "Could not find the Qt platform plugin
wayland" because `python3-pyqt5` was installed but `qtwayland5` was not — the reference unit
had it by accident, from its desktop image. Same shape of failure with the sensor:
`install.sh` refreshed `adafruit-blinka`, whose runtime check rejects the venv's older
`gpiod`, so `photo-pir` died at import and the frame silently stopped seeing people. Both are
now explicit: the package is in `provision-os.sh`'s list, `gpiod` has a pinned range in
`pir/requirements.txt`, and the verification block imports the sensor stack and looks for the
Qt platform plugin — because a file copied into place is not a service that starts.

**A restart loop looks like a running service from outside.** `systemctl is-active` reported
`activating`, and the units were "enabled"; the only things that showed the truth were
`NRestarts` and the journal. When verifying a build, check the restart counter and the last
log lines, not just the state word.

## Repository and secrets

**The frame's SSH password lives in the tree and must never be committed.**
`box_login.txt` is in `.gitignore`, and the whole history was searched for its value
(0 matches) before the first push; the private half of that knowledge stays on the
Pi. *Rule:* a credentials file the user drops into a project is an emergency —
ignore it, `chmod 600`, and prove with `git log --all -- <file>` that it was never
committed.
