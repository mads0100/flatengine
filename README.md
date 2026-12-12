# FlatEngine

FlatEngine automates nightly astrophotography flat-field calibration around KStars/Ekos and INDI.

It discovers the light frames captured during an observing session, groups them by camera state, filter, binning, gain, offset, and rotator position, then creates matching flats and dark-flats using an automated flat panel.

It is designed to be safe, repeatable, and idempotent.

## Features

- Nightly light-frame discovery
- Session-aware grouping
- Filter-aware calibration groups
- Manual filter handling
- Automatic filter compatibility
- ADU-targeted flat probing
- Fixed-exposure production flats
- Matching dark-flats
- Manifest-based completion tracking
- Safe reruns without duplicate work
- ROTSTEPS-aware grouping
- ROTATANG verification
- KStars rotator tolerance integration
- Nightly completion summaries
- Regression test suite
- Installation diagnostics with `flatengine doctor`

## Requirements

FlatEngine expects:

- Python 3
- Astropy
- KStars / Ekos
- INDI
- `indi_getprop`
- `indi_setprop`
- `qdbus`
- `gdbus`

The installer checks these automatically.

## Installation

From the FlatEngine source directory:

    ./install.sh

Default installation layout:

    ~/.local/bin/flatengine

    ~/.local/share/flatengine/
        scripts/
        templates/

    ~/.config/flatengine/
        flat-config.json
        flat-filters.json

    ~/.local/state/flatengine/
        queues/

The installer supplies a generic calibration template from the repository.
An installed template takes precedence, followed by an existing
`~/observatory-queues/flat-calibration.esq`. Reinstalling preserves configuration files.

If `~/.local/bin` is not already on your PATH:

    export PATH="$HOME/.local/bin:$PATH"

Add that line to `~/.bashrc` to make it permanent.

## First-Time Setup

Run:

    flatengine setup

FlatEngine stores its main configuration in:

    ~/.config/flatengine/flat-config.json

After setup, add `ekos.optical_train` to the JSON if missing and verify
`panel.device`. Use the exact names from your own profile.

For example:

    "ekos": {
      "optical_train": "My Imaging Train"
    },

    "panel": {
      "device": "Flip Flat"
    }

The setup tool also controls:

- calibration output root
- flat target fraction
- ADU tolerance
- preferred exposure
- exposure limits
- flat count
- dark-flat behavior
- panel brightness range
- ROTSTEPS behavior
- filename patterns

## Filter Profiles

Filter-specific panel calibration data is stored in:

    ~/.config/flatengine/flat-filters.json

Profiles may contain values such as:

- target ADU
- panel brightness
- last successful flat exposure
- camera bit depth

## Normal Nightly Workflow

### 1. Inspect the plan

    flatengine plan

Or choose a specific observing session:

    flatengine plan --session 20261003

The planner shows:

- discovered light frames
- required calibration groups
- gain
- offset
- binning
- filter profile
- ROTSTEPS
- target ADU
- output paths

No hardware is moved during planning.

### 2. Dry-run the nightly execution plan

    flatengine nightly --session 20261003 --dry-run

This shows:

- groups requiring calibration
- groups already complete
- filter ordering
- rotation groups
- manifest paths

No hardware is changed.

### 3. Run nightly calibration

    flatengine nightly --session 20261003

For each required group, FlatEngine:

1. Confirms the required filter
2. Moves the rotator if ROTSTEPS metadata exists
3. Verifies rotation using ROTATANG
4. Closes the flat panel
5. Tunes panel brightness with fixed-exposure probes
6. Captures fixed-exposure flats
7. Reuses or builds a dark-flat library for that exposure
8. Verifies FITS metadata
9. Writes a completion manifest

## Fixed-Exposure Flats

Flats are shot at a fixed exposure from a short ladder of standard
steps (`exposure_policy.ladder_seconds`, default 1, 2, 3, 5, 10, 20,
30, 60 s). FlatEngine adjusts the panel brightness, not the
exposure, to hit the target.

    probe at learned brightness and ladder exposure
        ->
    measure the brightest Bayer channel
        ->
    adjust brightness proportionally (damped for LED nonlinearity)
        ->
    panel at maximum and still too dim? step up the ladder
        ->
    shortest exposure the panel can serve is always preferred

Why:

- Exposures never drop below `exposure_policy.minimum_seconds`
  (default 1.0 s), avoiding rolling-shutter banding.
- Standard steps keep dark-flats reusable across sessions.
- Broadband filters land on 1 s; narrowband filters such as an
  L-Extreme step up the ladder automatically.

The target is the median of the brightest 2x2 Bayer position
(`flat_target.brightest_channel_fraction`, default 0.64 of full
scale, about 10,500 ADU on a 14-bit camera), measured over the
central 80% of the frame. It does not depend on BAYERPAT, which
some drivers write incorrectly. A saturation cap
(`saturation_cap_fraction`, default 0.80) is enforced, and a
warning is printed when the weakest channel falls under
`weakest_channel_min_adu` (default 1000).

When the panel is already at full brightness and the brightest
channel is below target but at least `min_brightest_fraction` of
full scale (default 0.25, about 4,100 ADU at 14-bit), FlatEngine
accepts that level and keeps the shorter exposure instead of
stepping up the ladder, so most filters stay at 1 s with one
dark-flat library. The weakest channel must still clear
`weakest_channel_min_adu` (default 1000) above the pedestal; through
a dual-band filter, whose red or blue is very weak, that keeps the
full target and the normal ladder. Each run prints a flat level analysis, including
how large a 2 ADU calibration error would be relative to the
weakest channel, and warns above 0.2%. Set the fraction to 0 to
always reach the full target.

The flat count adapts to the weakest Bayer channel. Master-flat
signal-to-noise grows with the square root of the electrons
collected, so FlatEngine shoots

    frames = flat_min_snr^2 / (weakest ADU x e_per_adu)

clamped between `frames.flats_per_group` (minimum, default 30) and
`frames.flats_max_per_group` (default 100). With the default SNR of
200 and 0.91 e-/ADU, a broadband flat stays at 30 frames while a
dual-band flat whose red channel sits near 1,000 ADU gets about 44.
Set `e_per_adu` and `pedestal_adu` for your camera.

The tuned brightness and exposure are saved to the filter profile
(`brightness`, `flat_exposure`), so the next session's first probe
usually lands in tolerance. A profile is no longer required before
the first run: tuning starts at mid-range brightness.

## Dark-Flat Library

Dark-flats depend only on exposure and camera state, not on the
optics, so FlatEngine keeps them in a library instead of shooting a
set for every group:

    <output root>/DarkFlatLibrary/
        <camera>_G<gain>_O<offset>_B<x>x<y>_LN<lownoise>_T<temp>C_E<exp>s/
            *_DarkFlat_*.fits
            library.json

The key includes CCD temperature rounded to
`darkflat_library.temperature_step_c` (default 5 C) and the
LOWNOISE header value when the driver writes one. A complete library
is reused; a missing one is captured once.

Every new capture is checked for light leaks: Bayer channels that
differ, or a center brighter than the corners, by more than
`darkflat_library.leak_threshold_adu` (default 5 ADU). A suspected
leak aborts the run and the frames are NOT registered. Build
libraries after dark, with the front end covered.

Set `darkflat_library.enabled` to false to restore per-group
dark-flats.

### Missing libraries: notify instead of capture

By default (`darkflat_library.on_missing: "notify"`) a nightly run
does **not** shoot a missing library unattended. It finishes the
flats, records the request, and sends a Pushover message such as:

    FlatEngine: dark-flats needed
    Shoot 30 x 30 s  G100 O40 B1x1  LowNoise ON  ~-10 C.
    After dark, front end covered: flatengine darks --build

The group's manifest records `darkflats_pending: true`. Set
`on_missing: "capture"` to shoot missing libraries immediately.

Manage the library with:

    flatengine darks                        # list pending
    flatengine darks --build                # capture all pending
    flatengine darks --build --exposure 30  # just one
    flatengine darks --add 1 2 30 --like some_flat.fits
                                                # pre-request libraries
    flatengine darks --test-notify          # check Pushover

`--build` asks for confirmation that it is dark and the front end
is covered, verifies the captured frames match the requested camera
state (gain, offset, LOWNOISE, temperature band), runs the leak
check, and registers the library only if everything passes.

## Calibration Catalog

A capture computer usually hands its calibration files to a
processing machine, so FlatEngine does not rely on finding dark
files on disk. It keeps a catalog of which dark sets exist:

    ~/.config/flatengine/calibration-catalog.json

Each entry records camera, gain, offset, binning, LOWNOISE,
temperature band, exposure, frame count, build date, firmware and
where the files went. Darks for lights and dark-flats share the
catalog, because a dark-flat is simply a dark at the flat exposure.

- Sets built by `flatengine darks --build` are cataloged
  automatically.
- Darks shot another way (Ekos, another computer): run
  `flatengine catalog scan DIR` before moving them. It reads the
  FITS headers, counts frames (a stacked master counts as its
  NCOMBINE), and registers each set.
- Or register one by hand:
  `flatengine catalog add --like frame.fits --exposure 120 --count 50`.

Every nightly run checks each light group's dark needs (exposure,
gain, offset, binning, low noise, temperature band) and each flat
exposure against the catalog. A set that is missing, has too few
frames, is older than `calibration_catalog.max_age_days` (default
365), or was shot on different camera firmware is recorded as
pending and announced by Pushover, e.g.:

    FlatEngine: darks needed for lights
    [light dark] 30 x 120 s  G100 O40 B1x1  LowNoise ON  ~-10 C (missing)

Requirements are read from the FITS headers of the lights (and of
that night's flat probe for dark-flats), and compared against the
headers recorded for each cataloged set. When no set matches, the
message names how the closest set differs, for example:

    missing; closest cataloged set differs: OFFSET 0 -> 40, LOWNOISE OFF -> ON

If your driver records more camera state (a readout or
conversion-gain mode), add those keywords to
`calibration_catalog.extra_match_keywords` and they become part of
the match.

Useful commands:

    flatengine catalog                 # list sets and their status
    flatengine catalog check           # latest session's lights vs catalog
    flatengine darks                   # pending sets
    flatengine darks --build           # shoot pending sets (after dark)

### Pushover

Add credentials to `flat-config.json`:

    "notify": {
      "pushover": {
        "user_key": "<your user key>",
        "app_token": "<your application token>"
      },
      "repeat_hours": 24
    }

or set `FLATENGINE_PUSHOVER_USER` and `FLATENGINE_PUSHOVER_TOKEN`.
Without credentials, notifications are printed instead. Pending
reminders repeat at most every `repeat_hours`. FlatEngine also
notifies on a light-leak rejection, on a nightly abort, and when
libraries finish building. A failed notification never stops a run.

## Manual Filters

FlatEngine supports the Ekos Manual Filter driver.

When a filter change is required, FlatEngine waits until the Manual Filter driver reports the requested filter state before continuing.

Example:

    Current filter: L-eNh

    MANUAL FILTER CHANGE REQUIRED

    Required filter: L-Xtreme
    Current filter:  L-eNh

    Select L-Xtreme in Ekos and confirm the physical filter change.
    Waiting for the Manual Filter driver to report the requested state...

    Filter confirmed: L-Xtreme

If the required filter is already selected, no manual intervention is requested.

## Rotation-Aware Flats

FlatEngine supports the FITS keywords:

    ROTSTEPS
    ROTATANG

`ROTSTEPS` is treated as the mechanical rotator position.

`ROTATANG` is treated as angular verification metadata.

The calibration group identity uses ROTSTEPS, not ROTATANG. This avoids creating duplicate flat groups when the reported angle differs only by tiny floating-point amounts.

When rotation metadata exists, FlatEngine:

    reads recorded ROTSTEPS
        ->
    commands ABS_ROTATOR_POSITION
        ->
    waits for INDI motion completion
        ->
    reads ABS_ROTATOR_ANGLE
        ->
    compares against recorded ROTATANG
        ->
    accepts the result if it is within the KStars rotator threshold

FlatEngine reads the KStars setting:

    AstrometryRotatorThreshold

from the first applicable location:

1. `FLATENGINE_KSTARSRC` selects an exact file, for example
   `export FLATENGINE_KSTARSRC="$HOME/profiles/imaging/kstarsrc"`.
   An unreadable file or invalid numeric setting stops angular verification
   before the rotator move.
2. An absolute `XDG_CONFIG_HOME` selects `$XDG_CONFIG_HOME/kstarsrc`.
3. Otherwise the standard location is `~/.config/kstarsrc`.

Set the override in the process launching FlatEngine, including any Scheduler
script. This setting only selects the KStars file for reading.

If no user override exists, FlatEngine uses the KStars default of 30 arcminutes.

Circular angle math is used, so the 0 / 360 degree boundary is handled correctly.

## Test a Rotator Position Only

To test the rotator without taking flats:

    flatengine execute \
      --session 20261003 \
      --profile L-eNh \
      --rotsteps -4 \
      --rotator-only

This will:

- move the rotator
- wait for completion
- verify ROTATANG
- exit without capturing frames

## Completion Manifests

Each completed calibration group receives:

    manifest.json

Example:

    ~/Pictures/Calibration/
        20261003/
            L-eNh/
                manifest.json

Rotation-specific groups are stored under:

    ROT_<steps>

For example:

    ~/Pictures/Calibration/
        20261003/
            L-eNh/
                ROT_-4/
                    flats/
                    darkflats/
                    manifest.json

Manifests allow FlatEngine to safely skip already-completed work.

## Nightly Summary

After execution, FlatEngine prints a compact summary containing:

- profile
- ROTSTEPS
- production exposure
- number of flats
- number of dark-flats
- completion state
- manifest location

Example:

    NIGHTLY CALIBRATION SUMMARY

    Session: 20261003

    Profile:       L-eNh
    ROTSTEPS:      ignored
    Exposure:      0.8772838 s
    Flats:         30
    Dark-flats:    30
    Result:        COMPLETE

## Diagnostics

Run:

    flatengine doctor

This checks:

- config file
- filter-profile file
- capture template
- Pictures root
- queue directory
- required command-line tools
- Astropy
- configured optical train
- configured flat-panel device
- calibration output path
- write permissions
- INDI server visibility
- configured flat-panel visibility

A healthy installation ends with:

    DOCTOR RESULT: ALL CHECKS PASSED

## Regression Testing

Run:

    flatengine regression

The regression suite checks:

- Python syntax
- completed-session idempotence
- manifest recognition
- planner session selection
- ROTSTEPS CLI support
- rotator-only mode
- synthetic multi-rotation grouping
- planner ROTSTEPS handling
- cleanup of synthetic test data

Regression tests do not move hardware.

## Useful Commands

    flatengine help
    flatengine setup
    flatengine plan
    flatengine nightly --dry-run
    flatengine nightly
    flatengine execute --help
    flatengine calibrate --help
    flatengine regression
    flatengine doctor
    flatengine stamp --help

## Custom FITS Keywords

INDI drivers decide which camera state reaches the FITS header, and
many controls (conversion gain, readout modes) never do. FlatEngine
lets you build your own: `stamp_keywords` in `flat-config.json` maps
FITS keywords to a source, and every frame gets them.

    "stamp_keywords": {
      "CONVGAIN": {
        "indi_switch": "ToupTek SkyEye45AC-plus.TC_CONVERSION_GAIN",
        "map": {"GAIN_HIGH": "HCG", "GAIN_LOW": "LCG"},
        "comment": "Conversion gain mode"
      }
    }

Sources:

- `"value"`: a constant
- `"indi"`: one INDI element, `Device.PROPERTY.ELEMENT`
- `"indi_switch"`: an INDI switch property, `Device.PROPERTY`; the
  element that is On, optionally renamed through `"map"`
- `"command"`: first line of a command's output

`session-postcapture.py` stamps them into each frame Ekos captures,
and FlatEngine stamps the same values into the probes, flats and
dark sets it captures. A source that cannot be read is skipped with
a warning; it never blocks capture. To make a stamped keyword part
of dark matching, add it to `calibration_catalog.extra_match_keywords`:

    "calibration_catalog": {
      "extra_match_keywords": ["CONVGAIN"]
    }

Keywords are limited to 8 characters (FITS standard).

## Ekos Post-Capture Integration

FlatEngine includes:

    session-postcapture.py

This script is intended to be configured as the Ekos Capture
post-capture script for light frames.

Its job is only to stamp the observing-night `SESSION` keyword
into each newly captured FITS file.

It does not run flats or perform calibration during imaging.

The observing-night ID uses the same noon-rollover convention
as FlatEngine, so images captured after midnight remain part of
the previous evening's session.

Typical workflow:

    Ekos captures light
        ->
    session-postcapture.py stamps SESSION
        ->
    imaging continues normally
        ->
    shutdown queue runs the executable below

If `SESSION` is absent, FlatEngine can fall back to `DATE-OBS`,
but using the post-capture script is preferred.

## Ekos Scheduler shutdown script

Complete setup and panel calibration first. Run `flatengine doctor` and
check `flatengine nightly --dry-run` as the same user who runs KStars.
The default is the **latest session with lights**, which can be an earlier
night if no new lights were acquired. Use `--session YYYYMMDD` for a fixed
session.

Save this file as `~/.local/bin/flatengine-nightly`:

    #!/bin/sh
    exec "$HOME/.local/bin/flatengine" nightly --yes

Run `chmod +x "$HOME/.local/bin/flatengine-nightly"`. In the Scheduler
shutdown queue, add a Script action and select the executable by its full
path. The field takes a file, with no command-line arguments. The script
inherits the Scheduler environment, so ensure Python, Astropy and the
required utilities are available there. Put any profile export before
`exec`. The `--yes` flag skips interactive confirmation and `exec` passes
the command exit status to Scheduler.

Use this action only when the equipment is safe for calibration, with
Ekos and the required devices still connected. Allow enough time for the
full sequence. Keep protective shutdown and weather actions independent
of calibration success. The Capture post-capture hook only stamps frames.

## Session Handling

FlatEngine prefers the FITS keyword:

    SESSION

when it is present.

For older files without SESSION, FlatEngine derives the observing-night session from DATE-OBS using a noon rollover rule so post-midnight frames remain associated with the prior evening.

## Configuration Overrides

The shared path layer supports these environment variables:

    FLATENGINE_CONFIG_DIR
    FLATENGINE_STATE_DIR
    FLATENGINE_DATA_DIR
    FLATENGINE_PICTURES

This allows non-standard installations without modifying source code.

## Safety Philosophy

FlatEngine intentionally refuses to guess when calibration state is ambiguous.

Examples:

- multiple matching rotation groups require explicit ROTSTEPS
- wrong FILTER metadata aborts the group
- missing configured optical train aborts execution
- missing panel device aborts execution
- failed rotator verification aborts capture
- failed manifests stop nightly processing

The goal is to fail loudly rather than quietly produce bad calibration data.

## Development Workflow

Before making changes:

    flatengine regression

After making changes:

    flatengine regression
    flatengine doctor

Only proceed to hardware testing after both pass.

## Current Status

FlatEngine currently supports:

- session-aware light discovery
- manual and automatic filter workflows
- filter-specific panel calibration
- ADU-targeted flat probing
- production flats
- matching dark-flats
- manifest-based reruns
- ROTSTEPS-aware grouping
- ROTATANG verification
- KStars-derived rotator tolerance
- portable configuration paths
- installable command-line tooling
- diagnostics
- regression testing

