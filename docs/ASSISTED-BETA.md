# Assisted calibration experimental beta

This trial covers attended manual illumination. The existing automated Flip-Flat workflow remains available. Twilight flats are outside this beta.

## Reproduce the offline checks

Run from the checkout in a Python environment with Astropy and NumPy.

```sh
python -m py_compile *.py
bash -n install.sh
python -m unittest -v test_assisted
python flats-regression.py
```

The 32 assisted tests and 13 existing checks passed. The installed launcher passed 13 regression checks in a temporary home. Six new tests failed against the earlier behavior and passed after the corrections. They cover unnecessary rotation, bright dark-flats with a cap or blackout filter, local illumination under a manual cover, missing temperature and excessive temperature spread. Additional checks exercise live-only temperature drift, repeated filter messages, conflicting names and a temporarily unavailable wheel.

## Disconnected Ekos rehearsal

The test used KStars 3.8.7 Beta on x86-64 Linux with Qt 6.10.2. KStars executable SHA-256 was `abdd5871081952cafc90ff53173d47019949d7aa7dd85e69a893315d3b5da00c`. The INDI simulators ran under ARM64 emulation. Each profile used an isolated home, PID and network namespaces, loopback, a private D-Bus session and Xvfb with Openbox. No physical equipment was connected.

1. Install with `bash install.sh`. Start a remote simulator profile with a telescope, CCD Simulator and Filter Simulator. Select the Primary train with the CCD Simulator's built-in wheel. Clear its stale reference to an absent Rotator Simulator. Configure a shutterless CCD. Repeat with Dust Cover Simulator. The test used a one-second INDI query timeout.
2. Use two synthetic science headers, Green and Red, at 1280 × 1024, bin 1, gain 90, offset 0 and top-down row order. Use an explicit full Frame at (0, 0) with CCD_GAIN and CCD_OFFSET in the template. The simulator omitted OFFSET, so the fixture supplied 0 through INDI FITS_HEADER after verifying CCD_OFFSET. Origin keywords were absent. This tests explicit Frame and live readback, without proving origin discovery or native OFFSET publication.
3. Set SIM_SKYGLOW to 58. For this simulator only, use a target of 18,570 stored ADU, dark ceiling 100 ADU, 1 °C tolerance, 1 s preferred exposure and two frames per set. Run `flatengine nightly --session 20261220` in a terminal. The harness supplied operator responses through a pseudo-terminal and acknowledged native Flat Frame and Dark Exposure dialogs on the virtual desktop.
4. Verify the filter changes, frame types, settings, temperature and SHA-256 checksums against the files and per-group manifests. Both profiles produced two complete groups with matched 1 s exposures and 0 °C readbacks. The manual-cover dark medians were 4–5 ADU. The cap simulator reported successful parking and reopening.
5. Interrupt the launcher after the first Green dark-flat. In the first attempt the background test runner had inherited an ignored SIGINT and acquisition completed normally. Restoring normal foreground signal handling in the fixture produced exit 130 and Capture returned to idle. No completion manifest was present and both flat checkpoints remained. Rerunning the session captured only dark-flats, preserved the two probes, four flats and interrupted dark-flat byte-for-byte, and produced two complete manifests. The cap reported PARK=On.

The installed assisted module matched the tested source at commit `fd9664c0a2c50db4c01ac1311abcee0f094ea5ca` (SHA-256 `85777a1c83d7d3b412cdf80a59f4ad57736e2165abc90f1336a531828ad59826`). The integration runs used simulated illumination and no rotator. Rotation, blackout filters, light leakage and temperature drift were exercised with synthetic tests. This evidence does not establish physical light-tightness, StellarMate compatibility or suitability for unattended use. See [the supervised trial guide](STELLARMATE-BETA.md).
