# FlatEngine on StellarMate — beta installation and configuration guide

> **BETA — not qualified on StellarMate or other third-party systems.**
>
> FlatEngine has been used on the author's Astroberry observatory. The Python 3.12 dependency installation and offline regression suite were also exercised in a separate Linux environment. This guide is based on source review and StellarMate's published package metadata; **it has not been run against a stock StellarMate installation or the ASI294MM Pro.** Treat the steps as a supervised compatibility test, not a production installation or assurance of unattended operation. Stop at any failed check and report the result.

FlatEngine is a standalone, user-local application that analyzes existing light-frame FITS headers and generates flat and dark-flat capture jobs for Ekos. No modified KStars or INDI driver is required by the intended architecture. KStars/Ekos and the required INDI devices must be connected for actual calibration.

This guide targets StellarMate OS 2.x (in particular the 2.5.x series), where KStars is delivered as a Flatpak. StellarMate also ships system INDI drivers. Other Linux distributions may use different paths and package managers. Do not use these StellarMate instructions to replace an existing KStars/INDI stack or disable the OS's atomic updates.

## 1. Check the existing installation

Use a terminal on the StellarMate desktop as the same normal user who runs KStars. Do not use sudo.

~~~bash
cat /etc/os-release
uname -m
flatpak list --app
flatpak info org.kde.kstars//stable

# Qt6 tools may not be on the default PATH.
export PATH="$HOME/.local/bin:/usr/lib/qt6/bin:$PATH"

for cmd in git python3 indi_getprop indi_setprop qdbus gdbus busctl curl; do
    printf "%-16s " "$cmd"
    command -v "$cmd" || echo "MISSING"
done
~~~

If a different KStars branch is installed, use the actual ref shown by Flatpak. Retain the version, commit, architecture and origin for the beta report.

The vendor's stable ARM64 and x86-64 libindi package file indexes contain both INDI utilities. The systemd and GLib packages are expected to provide busctl and gdbus. Arch's Qt6 tools package places qdbus under /usr/lib/qt6/bin. The current FlatEngine installer checks for qdbus even though the calibration code uses gdbus; it also relies on busctl, which is not currently checked by the installer.

If a required system tool is missing, report which one. Do not blindly install or replace INDI or KStars packages, change Flatpak permissions, or disable atomic updates. If only Git is missing, download and extract the [experimental beta ZIP](https://github.com/mads0100/flatengine/archive/refs/heads/feature/assisted-calibration.zip) using the desktop file manager and use the extracted repository rather than the clone commands below.

## 2. Install the Python dependencies locally

This uses the same type of isolated Python environment recommended by StellarMate for third-party Python applications such as MountWizzard4. It does not install packages into the system Python.

If uv is not already available, download its official installer and run it as your ordinary user. You may inspect the downloaded script first.

~~~bash
curl -fsSL https://astral.sh/uv/install.sh -o "$HOME/uv-install.sh"
sh "$HOME/uv-install.sh"
~~~

Then create a Python 3.12 environment and install the packages:

~~~bash
export PATH="$HOME/.local/bin:/usr/lib/qt6/bin:$PATH"
mkdir -p "$HOME/.local/share/flatengine"

uv venv --python 3.12 "$HOME/.local/share/flatengine/venv"
source "$HOME/.local/share/flatengine/venv/bin/activate"

uv pip install --only-binary :all: astropy numpy

python -c "import astropy, numpy; print('Astropy:', astropy.__version__, 'NumPy:', numpy.__version__)"
~~~

Run the commands in order and stop if one fails. Binary-only installation avoids attempting a source compilation on the appliance. No sudo pip, system Python modification or additional INDI installation should be needed. If there is no compatible Python wheel, report the architecture and error instead of changing the operating system.

## 3. Install FlatEngine and run the offline regression

### Experimental assisted calibration trial

Read the [simulator evidence and limitations](ASSISTED-BETA.md). Use the experimental beta archive supplied for this trial, or fetch the PR branch shown below. Check the revision against the review link. Use a separate test account if you already have a working FlatEngine installation. The installer writes to the current user's FlatEngine directories.

For a new installation:

~~~bash
cd "$HOME"
git clone --single-branch --branch feature/assisted-calibration https://github.com/mads0100/flatengine.git
cd flatengine
git rev-parse HEAD

export PATH="$HOME/.local/bin:/usr/lib/qt6/bin:$PATH"
source "$HOME/.local/share/flatengine/venv/bin/activate"

bash install.sh
flatengine help
python -m unittest -v test_assisted
flatengine regression
~~~

If you downloaded the ZIP, change into its extracted source directory and omit the Git commands. If you already have a FlatEngine checkout, do not replace it: check which version is installed before updating.

The regression should finish with:

~~~text
REGRESSION COMPLETE
All tested checks passed.
Synthetic regression data cleaned up.
~~~

The installer copies scripts and a sequence template into user-local directories. The regression creates temporary synthetic data; no connected equipment, exposure or motion is needed. Successful regression does not establish hardware or Flatpak compatibility.

Whenever you open a new terminal for FlatEngine, repeat:

~~~bash
export PATH="$HOME/.local/bin:/usr/lib/qt6/bin:$PATH"
source "$HOME/.local/share/flatengine/venv/bin/activate"
~~~

## 4. Prepare Ekos and the equipment

In KStars:

1. Connect the imaging camera and any wheel and rotator. For the assisted trial, leave controllable light boxes disconnected. Connect the automated panel only for the Flip-Flat workflow.
2. Open Optical Trains and record the **exact name** of the imaging train.
3. Open INDI Control Panel and record the **exact device name** of the flat panel.
4. Confirm that the imaging camera saves local FITS files. Check panel placement and any mechanical clearance before using the panel.
5. Save your existing science capture sequence (.esq) before calibration. FlatEngine stops and clears the current Capture queue when loading its calibration queue. Ensure Scheduler and Capture are both idle; do not run two capture controllers at once.

### Assisted trial with a tracing tablet

For an LED tracing tablet or similar panel, follow the [assisted setup and recovery instructions](../README.md#assisted-calibration-with-a-manual-panel) instead of the automated panel steps below.

Use the same desktop session as KStars and confirm that Flatpak can access the template, queues and output directory. Select the main Capture train. Disconnect controllable light boxes. A standalone cap can open before placement and close after removal. Secure the telescope and verify clearance before any movement. Save any existing Capture queue before proceeding.

In `flatengine setup`, choose **manual**, set a median target in the camera's stored ADU, enable dark-flats and choose `auto` for Capture wheel and standalone cap discovery. Enter exact device names to require them or `-` for absent devices. Configure a blackout filter only after verifying opacity. Keep rotation with the panel installed disabled unless physically safe. Verify the exposure limits and template Frame. Preview with `flatengine nightly --session YYYYMMDD --dry-run`. Then run without `--dry-run` in the terminal. Stay present to position the panel, adjust brightness if requested and confirm panel removal before automatic darkening or manually confirm light-tight closure. Never schedule assisted runs. Inspect filter, ROI, gain, offset and matching exposure in both sets before using the calibration.

**First trial**

1. Copy one or two representative lights per filter to a separate folder. Set `FLATENGINE_PICTURES` to that folder before setup and every run, pick an empty output root and start with two flats per group. Keep a single fixed orientation. Use the exact science gain, offset, binning and verified Frame. If your driver omits gain or offset in FITS, report the missing field. Do not guess a value.
2. Take known light-tight reference dark-flats in Ekos at the same settings and intended range of exposure lengths. Use the stored pixel values, since ADC depth and FITS scaling vary. For each reference, check the frame median and the brightest tile median using an 8 by 8 grid. Choose a limit just above normal variation. Never use a generic percentage of the flat signal. A limit of zero keeps acquisition disabled.
3. Stabilize sensor temperature. Choose an acceptable total spread across the flats and dark-flats. The default is 1 °C. The manifest records the available measurements. Empty lists mean temperature could not be verified.
4. Select the correct shutter setting in Ekos. Acknowledge **Flat Frame** only with illumination ready and **Dark Exposure** only when light-tight. If using an automatic cap, remove the tablet and clear its path before confirming. No rotator movement is needed for dark-flats.
5. Check each group's manifest and images. Record the application versions, requested and measured exposures, filter names, dark medians, temperature spread and any extra prompts. If interrupted, confirm Capture is idle and rerun the same session. Keep rejected files for diagnosis. Skip the automated panel learning and Scheduler sections for this trial.

**Measure the limit** with one or more known covered reference files. Replace the example paths. This reads the files without modifying them.

~~~bash
python - reference1.fits reference2.fits <<'PYTHON'
import sys
import numpy as np
from astropy.io import fits

for path in sys.argv[1:]:
    data = fits.getdata(path, memmap=False)
    assert data.ndim == 2 and min(data.shape) >= 8 and np.isfinite(data).all()
    tiles = [np.median(tile) for row in np.array_split(data, 8)
             for tile in np.array_split(row, 8, axis=1)]
    print(path, "frame median", np.median(data), "highest tile median", max(tiles))
PYTHON
~~~

If groups have substantially different normal dark levels, test them separately with limits appropriate to each setup. Inspect any unexpectedly bright reference before trusting it. The check can miss faint leaks or small bright areas.

### Automated panel procedure

The remaining panel instructions assume a controllable Flip-Flat with verified cap and brightness properties. Fixed panels remain unqualified.

With the profile connected, inspect the named panel (replace the example name):

~~~bash
PANEL="Flip Flat"
indi_getprop "$PANEL.CAP_PARK.*"
indi_getprop "$PANEL.Status.*"
indi_getprop "$PANEL.FLAT_LIGHT_CONTROL.*"
indi_getprop "$PANEL.FLAT_LIGHT_INTENSITY.*"
~~~

These queries are read-only. The current implementation requires CAP_PARK.PARK, Status.Cover (Closed after cap movement), Status.Motor (Stopped after movement), FLAT_LIGHT_CONTROL (on/off) and FLAT_LIGHT_INTENSITY.FLAT_LIGHT_INTENSITY_VALUE. Do not proceed to capture if the expected properties are absent or if the cap/rotator cannot operate safely. A different panel may need a driver-specific adapter. The standalone panel-learning routine currently uses a hard-coded 0–255 brightness range quantized in steps of 10; the setup brightness range does not override that routine. Do not use it on a panel with different brightness semantics until the implementation is adapted.

## 5. Configure FlatEngine

Use a small test dataset (ideally copies of a few existing, locally saved light frames from one filter, one gain/offset, one binning and one rotation). Keep the original science images and calibration products unchanged. For example, use a folder named FlatEngine-beta-lights inside Pictures and copy the test lights there through the file manager.

~~~bash
mkdir -p "$HOME/Pictures/FlatEngine-beta-lights"
mkdir -p "$HOME/Pictures/Calibration-beta"

export FLATENGINE_PICTURES="$HOME/Pictures/FlatEngine-beta-lights"
flatengine setup
~~~

If instead using an existing science folder, change FLATENGINE_PICTURES to its absolute path. Set this variable before setup, planning, calibration and execution, and again in any later launcher. The default is ~/Pictures.

Suggested **initial attended test** settings for the ASI294MM Pro (examples, not mandatory defaults):

| Setup prompt | Suggested test selection |
| --- | --- |
| Ekos optical train | Exact name from Ekos |
| Calibration output root | Absolute path to the new Calibration-beta directory |
| Flats per group | 5; increase after validating results |
| Capture matching dark-flats? | Yes |
| Target fraction of full scale | 0.50 |
| ADU tolerance fraction | 0.05 |
| Preferred flat exposure | 4 seconds |
| Minimum acceptable flat exposure | 3 seconds |
| Maximum preferred flat exposure | 5 seconds |
| Flat panel type | Controllable, if the driver is compatible |
| INDI panel device name | Exact name from INDI Control Panel |
| Minimum / maximum brightness | Actual supported driver range |
| Use FILTER metadata when present? | Yes |
| Use ROTSTEPS metadata when present? | Yes only where the rotator and metadata have been qualified |

For a first test without rotation, select a fixed-orientation science group; do not disable rotation metadata merely to combine lights taken at different orientations. Use the real optical configuration.

Save the configuration when prompted. It is stored in ~/.config/flatengine/flat-config.json. The setup command can be rerun to change options.

## 6. Check communication and shared paths

With only the intended KStars instance running and its Ekos profile connected, run:

~~~bash
busctl --user list | grep -i kstars

gdbus introspect --session \
    --dest org.kde.kstars \
    --object-path /KStars/Ekos/Capture

flatengine doctor
~~~

The Capture interface must be available for FlatEngine. If the well-known service name is not found, it may be necessary to identify the live unique D-Bus destination. Report the error; do not start a second copy of KStars to fix it.

A new installation may report a missing flat-filters.json before the first successful filter calibration. That is expected. Resolve other errors before hardware testing. The current doctor only checks some paths, device visibility and configuration; a passing result alone is not proof that the real Capture API, panel or optical train works.

Because KStars is sandboxed, it must also be able to access the generated queue files and the capture destinations using the same absolute paths as FlatEngine. Check the installed template, queue directory and output directory using the running Flatpak, for example:

~~~bash
flatpak ps
flatpak enter org.kde.kstars sh -c '
    test -r "$1" && test -r "$2" && test -x "$2" && test -w "$3" && test -w "$4"
' sh "$HOME/.local/share/flatengine/templates/flat-calibration.esq" \
     "$HOME/.local/state/flatengine/queues" \
     "$HOME/Pictures/Calibration-beta" \
     "$FLATENGINE_PICTURES"
echo "Shared-path check exit status: $?"
~~~

Use the actual calibration output directory if different. A zero exit status is a useful prerequisite check, not proof that a capture will be saved successfully. For remote/nonstandard INDI connections, set INDI_HOST and/or INDI_PORT to the same endpoint used by the profile. For a local system INDI server the usual port is 7624.

If testing rotator verification, confirm the active KStars configuration path. In Flatpak installations it may differ from ~/.config/kstarsrc. Set FLATENGINE_KSTARSRC to the actual readable kstarsrc file if necessary; do not point it at an unrelated settings file.

## 7. Learn the panel settings for one filter

**Hardware test: this commands the panel and takes actual exposures.** Do not proceed until Sections 4–6 are reviewed, the telescope and enclosure are safe for calibration (including cap and rotator clearance), and the camera is cooled and no other imaging is underway.

Select the intended filter in Ekos. Use its exact FITS FILTER name. Ensure the intended camera gain, offset, binning, sensor mode and frame region are selected. The generic installed .esq template is an example with binning 1x1, empty gain/offset fields and no explicit filter. Do not assume that it selects the correct sensor mode or region. Inspect the template and verify the actual probe FITS metadata. If using a custom Ekos template, keep the required FlatEngine XML elements and verify the capture directory and filename layout. The standalone calibrator currently looks for fresh probes under FLATENGINE_PICTURES/FlatCalibration/Flat; if it cannot find the probe, stop and report the location and the Ekos log.

Example for a luminance filter using a verified 16-bit ADU reporting scale:

~~~bash
flatengine calibrate L \
    --bits 16 \
    --target-fraction 0.50 \
    --adu-tolerance-fraction 0.05 \
    --exposure 4 \
    --min-exposure 3 \
    --max-exposure 5
~~~

The ASI294MM Pro supports different sensor modes and ADC depths. The --bits setting must correspond to the ADU range used by Ekos for the actual data, not simply the FITS storage bit depth or the manufacturer's advertised ADC depth. The 16-bit example is not a universal choice. Confirm the ADU reporting scale first. If uncertain, report the mode and observed ADU range before running calibration.

FlatEngine will attempt to adjust brightness, acquire an ADU probe and learn a brightness/exposure combination. The profile is saved in ~/.config/flatengine/flat-filters.json only after successful calibration. Inspect the resulting probe, verify the filter and camera state, and confirm the panel light is off afterward. If an operation fails, stop, make the equipment safe in Ekos and preserve the log.

Repeat for other filters individually only after the first filter passes. A different camera mode or optical configuration may require relearning. The automated panel learning procedure does not explicitly select each slot of a motorized filter wheel; it verifies the resulting FITS FILTER header. For now, manually select the requested filter in Ekos and treat each filter as a separate attended test.

## 8. Plan and execute a single supervised calibration group

~~~bash
flatengine doctor
flatengine plan
flatengine nightly --dry-run
~~~

Review the reported session ID, filter, gain, offset, binning, rotation and output paths. Session identifiers are derived from the supplied SESSION keyword or a DATE-OBS minus 12-hour rule; use the actual session ID reported by the planner, not an assumed calendar date.

Start with one group (replace the example session and filter with those shown by the planner):

~~~bash
flatengine execute --session 20261215 --profile L
~~~

If that group has ROTSTEPS metadata, supply the exact reported value using --rotsteps, and verify the rotator and its clearance beforehand. A profile name alone may be ambiguous across several gain/offset/binning/rotation groups. If the executor refuses to resolve one unique group, isolate a suitable test dataset instead of guessing.

FlatEngine asks for confirmation and, on successful execution, generates a probe, fixed-exposure production flats, matching dark-flats and a completion manifest. In this first test, manually verify:

- The required filter is selected; the correct optical train, camera, mode, binning, gain, offset and sensor geometry are used.
- The panel closes safely, illuminates the flats and is off during dark-flats.
- ADU and actual exposure are appropriate for the camera. **The current nightly executor does not strictly enforce the configured minimum exposure; inspect the real production exposures.**
- The flat and dark-flat counts, exposure values, FITS headers, illumination, edge behavior and file paths are correct. A passing internal check is not proof of good calibration.
- The original lights and existing calibration products remain untouched.
- Panel, camera, rotator and mount are in safe states on completion or failure.

The same group should be recognized on a repeat dry-run after a valid completion manifest is written. Do not delete a manifest or overwrite its products to force another test; use a new calibration output root if reacquisition is needed.

Once each filter and camera/rotator configuration has been independently verified, the normal attended command is:

~~~bash
flatengine nightly --session 20261215
~~~

Use the actual session ID. Do not use a complete multi-filter run until motorized filter selection or a deliberate attended filter-change workflow has been verified.

## 9. Ekos Scheduler integration — proposed, not yet qualified

**Use this section for supervised dry-run qualification only. Do not add a live calibration command to a production startup/shutdown or weather-protection queue.**

Scheduler must be able to launch FlatEngine with the same paths, interpreter, permissions and session bus as the terminal test. Create a dry-run-only host launcher:

~~~bash
nano "$HOME/.local/bin/flatengine-nightly-beta"
~~~

Example contents (replace the path and session ID with the test dataset and planner output):

~~~sh
#!/bin/sh
export PATH="$HOME/.local/share/flatengine/venv/bin:$HOME/.local/bin:/usr/lib/qt6/bin:/usr/bin:/bin"
export FLATENGINE_PICTURES="$HOME/Pictures/FlatEngine-beta-lights"

exec "$HOME/.local/bin/flatengine" nightly --session 20261215 --dry-run
~~~

Save, make it executable and run it from the host terminal:

~~~bash
chmod +x "$HOME/.local/bin/flatengine-nightly-beta"
"$HOME/.local/bin/flatengine-nightly-beta"
~~~

Be aware that Ekos inside the Flatpak may not be able to use the host virtual environment directly. If existing Flatpak permissions allow host execution, a read-only diagnostic from the running sandbox can establish whether a host bridge is available:

~~~bash
flatpak enter org.kde.kstars flatpak-spawn --host \
    "$HOME/.local/bin/flatengine-nightly-beta"
~~~

Do not grant broader sandbox or host permissions to work around a failed check. Report the error instead. A successful dry-run through this bridge still does not prove that the host D-Bus interface is accessible to real calibration execution.

For a later supervised Scheduler qualification, select an executable script by its full path in an isolated test Scheduler workflow. If a host bridge is verified, a tiny executable script inside a path the Flatpak can read can use flatpak-spawn --host to launch the dry-run-only host script. Confirm the script's output and exit status appear in Ekos and the same D-Bus interface is available from that execution context. Do not replace a working safety or shutdown script to perform this check.

The intended eventual normal-completion order is:

1. End science imaging.
2. Park the mount and secure the enclosure independently of calibration success.
3. Run supervised/qualified calibration while the required camera, wheel, panel and INDI connection remain available and the camera is cooled.
4. Warm up/shut down camera cooling according to the equipment procedure.
5. Disconnect equipment and finish shutdown.

A Post-Shutdown Queue may run after Ekos disconnects, which is too late for FlatEngine. A Pre-Shutdown Queue can also run on unsafe weather, aborts or preemptive shutdown. **Do not attach FlatEngine to a general protective shutdown queue simply because Ekos is still connected.** Automatic integration needs a normal-completion-only trigger (or an independently verified event guard) so calibration never delays weather protection, restarts old work or interferes with physical safety. The live unattended command would eventually use nightly --yes with a verified session selection and guard; that deployment is explicitly out of scope for this beta. The default nightly command without --session selects the latest session containing lights, which can be an older night when no new lights were captured.

## 10. Optional Ekos Capture post-capture hook

FlatEngine ships ~/.local/share/flatengine/scripts/session-postcapture.py, intended for the Post-Capture script of a light-frame Capture job in Ekos. It reads a JSON payload from stdin and stamps a SESSION keyword into the just-captured FITS header.

**Leave this disabled for the initial StellarMate beta.** It changes the FITS header in place and depends on the actual Ekos post-capture JSON format and a Python environment with Astropy. Both need separate qualification in the Flatpak. FlatEngine already falls back to DATE-OBS, so stamping is not a prerequisite.

## Reporting beta results

Please report the following on the relevant GitHub issue or [INDI forum thread](https://forum.indilib.org/t/flatengine-automated-calibration-frames/14112):

- StellarMate OS version, CPU architecture, KStars version, Flatpak ref/commit/origin, and FlatEngine source commit.
- Camera and sensor mode, optical train, panel model/INDI driver, filter wheel and rotator (if any).
- Dependency-check output, regression outcome, and any relevant doctor or D-Bus error.
- Last successful step, expected vs observed behavior, and the smallest relevant Ekos/INDI log excerpt.
- For a successful calibration, the verified filter, gain, offset, binning, exposure, counts and ADU, and whether the dark-flats match.

Do not post credentials, complete unredacted INDI property dumps, private network identifiers or sensitive paths. Stop at failed gates rather than attempting additional hardware operations. A successful beta on one configuration does not certify another system.

### References

- [FlatEngine README](../README.md) and the current repository sources.
- [StellarMate stable package repositories (ARM64 and x86-64)](https://ppa.stellarmate.com/repos/pacman/stable/)
- [StellarMate manual: connecting devices and driver sources](https://stellarmate.com/help/manual/stellarmate-app/setup/connecting.html)
- [StellarMate FAQ: third-party Python tools and external software installation](https://stellarmate.com/support/faq/stellarmate)
- [Arch Qt6 tools package file list](https://archlinux.org/packages/extra/x86_64/qt6-tools/files/)
- [uv documentation](https://docs.astral.sh/uv/)
- [KStars Handbook: Scheduler and startup/shutdown queues](https://kstars-docs.kde.org/en/user_manual/ekos-scheduler.html)
- [Flatpak command reference](https://docs.flatpak.org/en/latest/flatpak-command-reference.html)
- [ZWO ASI294 series camera specifications](https://us.zwoastro.com/collections/dso_cooled_cameras/products/asi294)
