# FlatEngine

FlatEngine automates nightly astrophotography flat-field calibration around KStars/Ekos and INDI.

It discovers the light frames captured during an observing session, groups them by camera state, filter, binning, gain, offset, and rotator position, then captures flats and dark-flats with an automated Flip-Flat or an operator-positioned panel.

## Assisted calibration with a manual panel (experimental beta)

Use an evenly illuminated panel such as a dimmable LED tracing tablet. Stay at the telescope throughout. The automated Flip-Flat instructions below use a separate mode.

1. Secure the telescope, stabilize the camera temperature and disable competing automation. Use an idle Ekos Capture queue that can be cleared. Select the main Capture train and connect its devices on the same INDI server as FlatEngine. Disconnect controllable light boxes, including combined cap/light devices, because Ekos can activate them when preparing a flat. Use the existing automated workflow for a Flip-Flat.
2. Run `flatengine setup`. Choose **manual**, specify the exact optical train and enter the target median in stored FITS ADU appropriate to the camera. Keep dark-flats enabled. Set the preferred exposure between the minimum and maximum preferred values. Both limits are enforced in this mode.
3. Configure each device independently. The live run checks the Capture train, camera, INDI connections and available properties. The dry run only previews files and checkpoints.
   - **Filters.** Use `auto` for the Capture wheel or enter its exact name to require it. Names must match the science headers. Electronic wheels need FILTER_NAME and FILTER_SLOT. The INDI Manual Filter driver waits for operator selection. Use `-` for no wheel. Confirm any hand changes and verify named filters appear in the flat headers.
   - **Darkness.** Use `auto` for one standalone CAP_PARK cap, its exact name to require it, or `-` to require no cap. Confirm the device and clearance. It opens before panel placement and closes only after confirmed removal. An optional blackout filter must be explicitly named and physically verified opaque. No filter name implies opacity. Without a cap or configured blackout, cover the telescope yourself.
   - **Rotation.** Leave `allow_panel_rotation` off unless you have verified clearance for the panel, cables and full motion. By default, one position can be set before placing the panel. Multiple flat positions require explicit permission or separate runs. The active rotator must report mechanical position matching ROTSTEPS. Where ROTATANG is available the KStars angular tolerance also applies.
4. Set a camera-specific darkness limit and temperature tolerance as described below. Preview the groups, then run from an interactive terminal. Substitute the science session date.

```sh
flatengine nightly --session 20261220 --dry-run
flatengine nightly --session 20261220
```

Position and illuminate the panel once. Type YES when ready. FlatEngine probes each group and requests a brightness adjustment if the exposure limits prevent convergence. After all flats pass, remove the panel once. Confirm clearance for automatic darkening or confirm a light-tight manual cover. Each dark-flat set uses its group's measured production exposure. Respond to any separate Ekos cover prompts. Do not use Scheduler, redirected input, `--yes`, `--force`, or the automated profile learning and execution commands.

**Dark-flat checks.** Dark-flats use the accepted flat exposure and camera settings. FlatEngine leaves the rotator where it is during the dark pass and ignores dark-frame orientation. The group name still identifies the corresponding flats.

- Measure the maximum acceptable median in stored FITS ADU from known light-tight dark-flats taken with the same camera, gain, offset, readout, binning, temperature and exposure range. Include normal spatial variation and a small margin for noise. Set `panel.dark_max_adu` below the flat target. Zero leaves assisted acquisition disabled. Every dark-flat must pass both the full-frame median and each median in an 8 by 8 grid. This screens for broad and localized illumination. Faint leaks and defects smaller than a tile can escape detection. Inspect the images.
- Set `panel.temperature_tolerance_c` to the maximum allowed spread in degrees Celsius (default 1). Checks use FITS CCD-TEMP and INDI CCD_TEMPERATURE readbacks before and after production batches when available. If neither set has measurements, temperature is unverified. Partial or mismatched readings block completion. Stabilize the sensor before starting.
- A rejected set stays on disk without a new completion manifest. Correct the conditions before retrying. If verified flats were taken at a different temperature, restore that temperature or reacquire in a new output root.

Use one camera per run. Separate incompatible sets into different science directories with `FLATENGINE_PICTURES`. Verify the template Frame when origin metadata is absent. FlatEngine checks live CCD_FRAME and captured FITS geometry.

**Recovery.** Decline a prompt or press Ctrl-C. Verify Capture has stopped. Check the actual cap, wheel and rotator positions before handling the panel. Cancellation does not command a return move. Rerun the same command with unchanged settings. Under the output root, `<session>/assisted/<group>/` keeps separate attempt directories. A verified `flats.json` checkpoint permits dark-only recovery. A group receives `manifest.json` after both sets pass. The next run rechecks hashes and frame contents. Incomplete sets are retried in fresh directories. Preserve failed attempts for inspection and use a fresh output root if a checkpoint fails verification.

The [beta qualification notes](docs/ASSISTED-BETA.md) cover the disconnected Ekos rehearsal. The [StellarMate guide](docs/STELLARMATE-BETA.md) includes a measurement example. Offline unit tests use synthetic FITS files and simulated device responses. Run `python3 -m unittest -v test_assisted` and `python3 flats-regression.py` from the checkout. Physical operation remains unverified.

## Known Limitations

- **ROI and subframe calibration.** Equal image dimensions can describe different areas of a sensor. When science FITS headers lack reliable sensor-origin metadata (`XORGSUBF` and `YORGSUBF`), FlatEngine cannot independently establish that a calibration frame covers the same pixels. Supply and verify a calibration template with an explicit Ekos `Frame` (`X`, `Y`, `W`, `H` in unbinned pixels). Check the applied camera frame and binning against the science setup. The generic template alone cannot establish a missing origin. If the original region is unknown, compatibility remains unverified.
- **Mixed geometries.** FlatEngine rejects incompatible geometries within a calibration group. Separate the science sets before running calibration and use distinct output destinations.
- **Edge-row checks.** These checks flag certain abnormal pixel patterns. A passing frame can still contain sensor defects, light leaks, gradients or clipping. Inspect calibration frames before using them.
- **Historical completion manifests.** Older manifests without geometry or edge-validation metadata require review before reuse. Preserve the original files and compare them with the science setup. FlatEngine protects existing calibration products by refusing to write into an occupied group or replace an existing manifest. To reacquire, select a fresh calibration output root and run one writer at a time.

## Features

- Nightly light-frame discovery
- Session-aware grouping
- Filter-aware calibration groups
- Manual filter handling
- Automatic filter compatibility
- ADU-targeted flat probing
- Production flats at one exposure and the level of the ADU probe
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

**StellarMate OS 2.x (beta; not yet tested on StellarMate or other third-party systems):** see the [StellarMate beta installation and Ekos configuration guide](docs/STELLARMATE-BETA.md) for dependency setup, supervised calibration, known limitations, and compatibility reporting. Unattended Scheduler integration is not yet qualified.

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

Enter the exact Ekos optical train and panel device names from your
profile. Run setup again to change them. Planning and offline regression
checks do not need a connected device.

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
5. Sets panel brightness
6. Runs an ADU probe
7. Captures flats at the same ADU target, all with one exposure, and compares their level with the probe
8. Captures matching dark-flats
9. Verifies FITS metadata
10. Writes a completion manifest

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

No rotator command is sent when the rotator already stands at `ROTSTEPS` (the same step).

INDI 2.2.6 saves `ROTSTEPS` with one digit (-52462 steps becomes `-5E+04`). FlatEngine never uses such a value as a target. The run goes on only if the rotator already agrees with the lights: its position rounds to the saved value and its angle matches the `ROTATANG` of every light within the KStars tolerance, and it is at rest. Otherwise it stops and asks you to set the rotator by hand.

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

The suite creates synthetic FITS headers and completion manifests in a
temporary directory. It needs no observing history, configured equipment
or existing calibration files. Cleanup removes only that temporary directory.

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

For a remote INDI server or a nonstandard port, set `INDI_HOST` and/or
`INDI_PORT` in the environment that launches FlatEngine. Calibration,
execution and `flatengine doctor` pass these settings to the INDI tools
using `-h` and `-p`. Each unset or empty option keeps the tool's default.
These settings do not change the Ekos connection profile.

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


## Level report

After the probe, the flats and the dark flats, a run reads the raw colour cells of each frame and prints the
level, how high the brightest colour stands at the frame centre, and its 99.9th percentile, as shares of the
camera's full scale. It warns when a value is outside a limit. Warnings never stop a run. The numbers, the
warnings and each panel brightness seen while the jobs ran are written to `manifest.json` under `levels`.

Why it exists: KStars controls a flat by the average of the three colours after colour conversion. With a light
source that is stronger in one colour, that colour stands much higher in the raw frame than the controlled value
says, and can come close to the limit while KStars reports the target as reached.

The level equals what KStars measures only while KStars converts colour frames (FITS setting "auto debayer", on by
default on most machines). With that off, KStars compares the raw mean with the target and the level warning does
not apply.

The limits can be changed in `flat-config.json`. All are shares between 0 and 1; these are the defaults:

    "level_report": {
        "centre_limit": 0.85,
        "percentile_limit": 0.90,
        "spread_limit": 0.05,
        "near_limit_margin": 0.00001
    }
