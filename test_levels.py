"""The level report on colour frames like the real camera's: green-heavy and vignetted.

The numbers come from the first real flat run with KStars 3.8.6 on 23 December 2026. KStars
reached its target of 8192 exactly, and green stood at 85% of full scale at the frame centre.
A frame without a colour pattern, as the simulated camera delivers it, cannot show that.
"""
import json
import runpy
import tempfile
import unittest
from pathlib import Path

import numpy as np
from astropy.io import fits

import flat_levels

ROOT = Path(__file__).resolve().parent
FULL = 16383
PEDESTAL = 100.0
# Mean of each colour above the pedestal when KStars read 8180: green, blue, red.
REAL = {"G": 12002.6, "B": 7595.0, "R": 4643.4}
REAL_LEVEL = 8180.3


def frame(path, level, pattern="GBRG", shape=(600, 900), vignette=0.40, hot=0, seed=1):
    """A raw frame whose three-colour level is `level`. Corners are `vignette` darker than the centre."""
    rows, columns = shape
    y, x = np.mgrid[0:rows, 0:columns]
    radius = np.hypot((y - rows / 2) / (rows / 2), (x - columns / 2) / (columns / 2)) / np.sqrt(2)
    fall = 1 - vignette * radius ** 2
    fall /= fall.mean()
    scale = (level - PEDESTAL) / (REAL_LEVEL - PEDESTAL)
    data = np.empty(shape)
    for (row, column), colour in zip(((0, 0), (0, 1), (1, 0), (1, 1)), pattern or "GBRG"):
        data[row::2, column::2] = PEDESTAL + REAL[colour] * scale * fall[row::2, column::2]
    data += np.random.default_rng(seed).normal(0, 20, shape)
    data = np.clip(np.rint(data), 0, FULL).astype(np.uint16)
    if hot:
        data.flat[:hot] = FULL
    header = fits.Header()
    if pattern:
        header["BAYERPAT"] = pattern
    fits.PrimaryHDU(data, header).writeto(path, overwrite=True)
    return path


def dark(path, hot=0):
    data = np.full((600, 900), PEDESTAL, dtype=np.uint16)
    if hot:
        data.flat[:hot] = FULL
    fits.PrimaryHDU(data).writeto(path, overwrite=True)
    return path


class Levels(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)

    def test_real_target_is_reached_yet_green_is_too_high(self):
        levels = flat_levels.measure(frame(self.base / "p.fits", 8180), 14)
        self.assertEqual(levels["pattern"], "GBRG")
        self.assertAlmostEqual(levels["level"], 8180, delta=15)
        self.assertGreater(levels["raw_mean"], 1.10 * levels["level"])      # the raw mean misleads
        self.assertTrue(levels["brightest"].endswith("(G)"))
        self.assertGreater(levels["centre_share"], 0.80)
        warnings = flat_levels.judge_frame(levels, 8192, 0.05, "probe")
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("frame centre", warnings[0])

    def test_frame_at_top_of_band_is_reported_too(self):
        levels = flat_levels.measure(frame(self.base / "p.fits", 8192 * 1.05), 14)
        warnings = flat_levels.judge_frame(levels, 8192, 0.051, "flat")
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("frame centre", warnings[0])

    def test_percentile_limit(self):
        levels = flat_levels.measure(frame(self.base / "p.fits", 8192 * 1.10), 14)
        self.assertIn("99.9th percentile", " ".join(flat_levels.judge_frame(levels, 8192 * 1.10, 0.05, "flat")))

    def test_lowered_target_is_quiet(self):
        for level in (6258, 6258 * 1.05, 6258 * 0.95):
            levels = flat_levels.measure(frame(self.base / "p.fits", level), 14)
            self.assertEqual(flat_levels.judge_frame(levels, 6258, 0.051, "probe"), [], level)
        self.assertLess(flat_levels.measure(frame(self.base / "p.fits", 6258), 14)["centre_share"], 0.70)

    def test_level_missed_is_reported(self):
        levels = flat_levels.measure(frame(self.base / "p.fits", 7000), 14)
        self.assertIn("outside", flat_levels.judge_frame(levels, 6258, 0.05, "probe")[0])

    def test_every_pattern_gives_the_same_level(self):
        for pattern in ("GBRG", "GRBG", "RGGB", "BGGR"):
            levels = flat_levels.measure(frame(self.base / "p.fits", 6258, pattern), 14)
            self.assertAlmostEqual(levels["level"], 6258, delta=15, msg=pattern)
            self.assertTrue(levels["brightest"].endswith("(G)"), pattern)

    def test_frame_without_pattern_uses_the_raw_mean(self):
        path = self.base / "m.fits"
        fits.PrimaryHDU(np.full((100, 100), 6258, dtype=np.uint16)).writeto(path)
        levels = flat_levels.measure(path, 14)
        self.assertIsNone(levels["pattern"])
        self.assertEqual(levels["level"], 6258)
        self.assertEqual(flat_levels.judge_frame(levels, 6258, 0.05, "probe"), [])

    def test_pattern_with_an_offset_is_shifted(self):
        path = frame(self.base / "p.fits", 6258, "GBRG")
        with fits.open(path, mode="update") as hdul:
            hdul[0].header["BAYERPAT"] = "RGGB"         # the same pixels, described with a row offset
            hdul[0].header["YBAYROFF"] = 1
        levels = flat_levels.measure(path, 14)
        self.assertEqual(levels["pattern"], "GBRG")
        self.assertAlmostEqual(levels["level"], 6258, delta=15)

    def test_limits_come_from_the_settings(self):
        chosen = flat_levels.limits({"centre_limit": 0.60, "percentile_limit": "high", "unknown": 1})
        self.assertEqual(chosen["centre_limit"], 0.60)
        self.assertEqual(chosen["percentile_limit"], flat_levels.DEFAULTS["percentile_limit"])
        self.assertNotIn("unknown", chosen)
        for wrong in (None, [], "strict", 3):
            self.assertEqual(flat_levels.limits(wrong), flat_levels.DEFAULTS)
        levels = flat_levels.measure(frame(self.base / "p.fits", 6258), 14)
        self.assertIn("above 60%", flat_levels.judge_frame(levels, 6258, 0.05, "probe", chosen)[0])

    def test_set_spread_and_pixels_near_the_limit(self):
        flats = [flat_levels.measure(frame(self.base / f"{i}.fits", level, seed=i), 14)
                 for i, level in enumerate((6258, 6300, 6700))]
        darks = [flat_levels.measure(dark(self.base / "d.fits", hot=3), 14)]
        self.assertIn("from the set's middle", " ".join(flat_levels.judge_set(flats, darks)))
        same = [flat_levels.measure(frame(self.base / "h.fits", 6258, hot=3), 14)]
        self.assertEqual(flat_levels.judge_set(same, darks), [])            # hot pixels only
        one_more = [flat_levels.measure(frame(self.base / "h.fits", 6258, hot=4), 14)]
        self.assertEqual(flat_levels.judge_set(one_more, darks), [])        # one pixel more is no warning
        more = [flat_levels.measure(frame(self.base / "h.fits", 6258, hot=300), 14)]
        self.assertIn("near the limit", " ".join(flat_levels.judge_set(more, darks)))


class InTheRun(unittest.TestCase):
    """The run's own helper: it reports and never stops the run, and the manifest keeps the numbers."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.ex = runpy.run_path(str(ROOT / "flats-execute.py"))

    def test_unreadable_frame_is_a_warning(self):
        bad = self.base / "bad.fits"
        bad.write_text("not a FITS file")
        frames, warnings = self.ex["measure_levels"]([bad], 14, 8192.0, 0.05, "probe")
        self.assertEqual(frames, [])
        self.assertIn("levels not measured", warnings[0])

    def test_panel_brightness_is_collected_while_the_job_runs(self):
        world = self.ex["wait_for_completion"].__globals__
        prefix = "Flip Flat.FLAT_LIGHT_INTENSITY.FLAT_LIGHT_INTENSITY_VALUE="
        answers = iter([prefix + "70", prefix + "82", "", prefix + "78", prefix + "78"])
        commands = []

        def fake_run(command, **options):
            commands.append((command, options))
            text = next(answers)
            if not text:
                raise world["subprocess"].TimeoutExpired(command, options["timeout"])
            return type("Result", (), {"stdout": text + "\n"})()

        clock = iter(range(0, 1000, 10))                # every look at the clock is 10 seconds later
        states = iter(["Running"] * 4 + ["Complete"])
        world.update(value=lambda method: next(states), verify_job=lambda claim: None,
                     check_capture=lambda *claim: None, FLAT_DEVICE="Flip Flat")
        world["subprocess"] = type("Sub", (), {"run": staticmethod(fake_run),
                                               "TimeoutExpired": world["subprocess"].TimeoutExpired,
                                               "SubprocessError": world["subprocess"].SubprocessError})
        world["time"] = type("Clock", (), {"monotonic": staticmethod(lambda: float(next(clock))),
                                           "sleep": staticmethod(lambda seconds: None)})
        seen = []
        self.ex["wait_for_completion"](("camera", "train", {}), seen=seen)
        self.assertEqual(seen, [70.0, 82.0, 78.0])      # a read that timed out is skipped
        command, options = commands[0]
        self.assertEqual(command[:3], ["indi_getprop", "-t", "1"])
        self.assertLessEqual(options["timeout"], 3)

    def test_panel_is_not_read_more_often_than_every_ten_seconds(self):
        world = self.ex["wait_for_completion"].__globals__
        reads = []
        clock = iter(x * 0.5 for x in range(10000))     # the loop turns quickly
        states = iter(["Running"] * 30 + ["Complete"])
        world.update(value=lambda method: next(states), verify_job=lambda claim: None,
                     check_capture=lambda *claim: None, panel_brightness=lambda: reads.append(1) or 70.0)
        world["time"] = type("Clock", (), {"monotonic": staticmethod(lambda: next(clock)),
                                           "sleep": staticmethod(lambda seconds: None)})
        self.ex["wait_for_completion"](("camera", "train", {}), seen=[])
        self.assertLessEqual(len(reads), 5)

    def test_manifest_carries_the_levels(self):
        frames, warnings = self.ex["measure_levels"]([frame(self.base / "p.fits", 8180)], 14, 8192.0, 0.05, "probe")
        self.ex["write_run_manifest"](
            geometry={}, group_root=self.base, session="20990101", profile="NoFilter", camera="Sim",
            gain=100, offset=50, xbin=1, ybin=1, rotsteps=None, brightness=70, exposure=1.0,
            flat_files=[], darkflat_files=[],
            levels={"target": 8192.0, "probe": frames[0], "warnings": warnings,
                    "panel_brightness_seen": {"probe": [70.0, 82.0, 78.0], "flats": []}})
        saved = json.loads((self.base / "manifest.json").read_text())["levels"]
        self.assertEqual(saved["panel_brightness_seen"]["probe"][-1], 78.0)
        self.assertEqual(len(saved["warnings"]), 1)
        self.assertGreater(saved["probe"]["centre_share"], 0.80)

    def test_old_call_without_levels_still_works(self):
        self.ex["write_run_manifest"](
            geometry={}, group_root=self.base, session="20990101", profile="NoFilter", camera="Sim",
            gain=100, offset=50, xbin=1, ybin=1, rotsteps=None, brightness=70, exposure=1.0,
            flat_files=[], darkflat_files=[])
        self.assertNotIn("levels", json.loads((self.base / "manifest.json").read_text()))


if __name__ == "__main__":
    unittest.main()
