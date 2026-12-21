"""Offline tests of the real ESQ builders, FITS validation and nightly state."""
import json
import runpy
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from astropy.io import fits

import flat_assisted as assisted
import flat_common as fc

ROOT = Path(__file__).resolve().parent


class AssistedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.session = "20261220"
        self.config = runpy.run_path(str(ROOT / "flat-setup.py"))["DEFAULTS"]
        self.config.update(ekos={"optical_train": "Example"})
        self.config["panel"] = {"mode": "manual", "filter_wheel": "Wheel", "target_adu": 10000, "dark_max_adu": 250}
        self.config["frames"]["flats_per_group"] = 2
        self.config["output"]["root"] = str(self.root / "output")
        self.ex = runpy.run_path(str(ROOT / "flats-nightly.py"))["load_executor"]()
        self.ex.TEMPLATE = ROOT / "templates/flat-calibration.esq"
        self.ex.get_kstars_dest = lambda: "org.kde.kstars"
        self.ex.run = self.inventory
        self.extra = ""
        self.closed = True
        self.steps = None
        self.slots = ["R", "G", "Opaque"]
        self.ekos_wheel = "Wheel"
        self.ex.indi_get = self.read
        self.ex.indi_set = self.write
        self.ex.dbus = self.bus
        self.ex.wait_for_completion = lambda claim: None
        self.ex.discover_kstars_capture_dest = self.ex.get_kstars_dest
        self.job = None
        self.complete = False
        self.slot = "1"
        self.calls = []
        self.writes = []
        self.prompts = []
        self.level = [40000, 5000]
        self.interrupt = False
        self.bad = {}
        self.temps = {}
        self.leak = False
        self.shift = 0
        for name in ("R", "G"):
            self.image(self.root / (name + ".fits"), name, "Light", 120, 1000)
        self.groups = fc.find_session_groups(self.root, self.session)

    def image(self, path, name, kind, seconds, level):
        header = fits.Header(dict(SESSION=self.session, INSTRUME="Camera", FILTER=name,
                                  GAIN=90, OFFSET=50, XBINNING=1, YBINNING=1, XORGSUBF=0,
                                  YORGSUBF=2, IMAGETYP=kind + " Frame", EXPTIME=seconds))
        if self.steps is not None:
            header["ROTSTEPS"] = self.steps
        if kind in self.temps:
            header["CCD-TEMP"] = self.temps[kind]
        header.update(self.bad)
        pixels = np.full((16, 16), level, dtype=np.uint16)
        if self.leak and kind == "Dark":
            pixels[4:10, 4:10] = 1200
        fits.writeto(path, pixels, header)

    def inventory(self, cmd):
        if cmd[0] == "gdbus":
            value = {"camera": "Camera", "opticalTrain": "Example", "filterWheel": self.ekos_wheel}[cmd[-1]]
            return f"(<{value!r}>,)"
        result = "Camera.CCD_FRAME.X=0\n" + self.extra
        if self.ekos_wheel:
            result += "\nWheel.FILTER_SLOT.FILTER_SLOT_VALUE=1\nWheel.FILTER_NAME.FILTER_SLOT_NAME_1=R"
        return result

    def read(self, key):
        if key.endswith(".CCD_EXPOSURE._STATE"):
            return key + "=Ok"
        if key.endswith(".CONNECTION.CONNECT"):
            return key + "=On"
        if key == "Wheel.FILTER_NAME.*":
            return "\n".join(f"Wheel.FILTER_NAME.FILTER_SLOT_NAME_{i}={name}"
                             for i, name in enumerate(self.slots, 1))
        if key == "Cap.*.*":
            action = "PARK" if self.closed else "UNPARK"
            return f"Cap.CAP_PARK.{action}=On"
        if key.startswith("Cap.CAP_PARK."):
            value = {"PARK": "On" if self.closed else "Off", "UNPARK": "Off" if self.closed else "On",
                     "_STATE": "Ok"}[key.split(".")[-1]]
            return f"{key}={value}"
        if key == "Wheel.FILTER_NAME.FILTER_SLOT_NAME_3":
            return f"{key}=Opaque"
        value = {"Wheel.FILTER_SLOT.FILTER_SLOT_VALUE": self.slot,
                 "Wheel.FILTER_SLOT._STATE": "Ok", "Wheel.FILTER_NAME.FILTER_SLOT_NAME_1": "R",
                 "Wheel.FILTER_NAME.FILTER_SLOT_NAME_2": "G",
                 "Camera.CCD_FRAME.X": 0, "Camera.CCD_FRAME.Y": 2,
                 "Camera.CCD_FRAME.WIDTH": 16, "Camera.CCD_FRAME.HEIGHT": 16}.get(key)
        return "" if value is None else f"{key}={value}"

    def write(self, command):
        if command in ("Cap.CAP_PARK.PARK=On", "Cap.CAP_PARK.UNPARK=On"):
            self.closed = command == "Cap.CAP_PARK.PARK=On"
            self.writes.append(command)
            return
        self.assertTrue(command.startswith("Wheel.FILTER_SLOT.FILTER_SLOT_VALUE="))
        self.writes.append(command)
        self.slot = command.split("=")[1]

    def bus(self, method, *args):
        if method == "getSequenceQueueStatus":
            return repr(("Complete" if self.complete else "Idle",))
        values = dict(getJobCount=int(self.job is not None), getActiveJobID=-1,
                      mainCameraDeviceName="Camera", findCameraPosition=0)
        if self.job is not None:
            job = self.job
            values.update(getJobImageCount=int(job.findtext("Count")),
                          getPicturesDirectory=job.findtext("FITSDirectory"),
                          getJobExposureDuration=float(job.findtext("Exposure")),
                          getJobFrameType=2 if job.findtext("Type") == "Dark" else 3,
                          getJobPlaceholderFormat=job.findtext("PlaceholderFormat"))
        if method in values:
            return repr((values[method],))
        if method == "loadSequenceQueue":
            self.complete = False
            self.job = ET.parse(args[0]).find("Job")
            return "(true,)"
        if method != "start":
            self.assertIn(method, ("clearSequenceQueue", "stop"))
            return
        job = self.job
        name = job.findtext("Filter")
        if not self.ekos_wheel:
            self.assertIsNone(name)
            name = self.slots[int(self.slot)-1]
        self.assertEqual(name, self.slots[int(self.slot)-1])
        kind = job.findtext("Type")
        duration = float(job.findtext("Exposure"))
        self.assertTrue(0.5 <= duration <= 5)
        self.assertEqual(job.findtext("Frame/Y"), "2")
        self.assertEqual(job.findtext("Calibration/FlatDuration/Type"), "Manual")
        self.calls.append((kind, name, duration))
        if kind == "Flat" and int(job.findtext("Count")) > 1:
            duration += self.shift
        level = self.level[int(self.slot)-1] * duration if kind == "Flat" else 200
        for i in range(int(job.findtext("Count"))):
            self.image(Path(job.findtext("FITSDirectory")) / f"{i}.fits", name, kind, duration, level)
            if self.interrupt and kind == "Dark":
                raise KeyboardInterrupt
        self.complete = True
        return repr(("Example",))

    def answer(self, prompt):
        self.prompts.append(prompt)
        if "Dim" in prompt:
            self.level[0] = 20000
        if "Increase" in prompt:
            self.level[1] = 2000
        return "YES"

    def execute(self, answer=None):
        with patch("builtins.input", side_effect=answer or self.answer):
            assisted.Assisted(self.ex, self.config, self.session).run(self.groups)

    def manifests(self):
        return [json.loads(p.read_text()) for p in self.root.rglob("manifest.json")]

    def test_two_pass(self):
        self.execute()
        self.assertEqual(len(self.prompts), 3)
        self.assertTrue(self.writes)
        self.assertTrue(all(c[0] == "Flat" for c in self.calls[:-2]))
        self.assertEqual(set(self.calls[-2:]), {("Dark", "R", .5), ("Dark", "G", 2)})
        self.assertEqual(len(self.manifests()), 2)
        count = len(self.calls)
        self.execute()
        self.assertEqual(len(self.calls), count)

    def test_too_dim(self):
        self.level[1] = 500
        self.execute()
        self.assertIn(("Dark", "G", 5), self.calls)

    def test_interrupt_and_recover(self):
        self.interrupt = True
        with self.assertRaises(KeyboardInterrupt):
            self.execute()
        self.assertFalse(self.manifests())
        previous = {p: assisted.digest(p) for p in self.root.rglob("*.fits")}
        self.calls.clear()
        self.job = None  # Operator has reconciled the interrupted queue.
        self.interrupt = False
        self.execute()
        self.assertTrue(all(k == "Dark" for k, _, _ in self.calls))
        self.assertEqual(len(self.manifests()), 2)
        self.assertTrue(all(assisted.digest(p) == h for p, h in previous.items()))

    def test_cancel(self):
        with self.assertRaises(RuntimeError):
            self.execute(lambda _: "NO")
        self.assertFalse(self.calls)
        with self.assertRaises(RuntimeError):
            self.execute(lambda q: "NO" if "light-tight" in q else self.answer(q))
        self.assertFalse(self.manifests())
        self.assertFalse(any(k == "Dark" for k, _, _ in self.calls))

    def test_reject_header(self):
        for field, value in (("FILTER", "X"), ("YORGSUBF", 10), ("GAIN", 0), ("EXPTIME", .01)):
            self.bad = {field: value}
            with self.assertRaises(RuntimeError):
                self.execute()
        self.assertFalse(self.manifests())

    def test_interlocks(self):
        self.ex.get_active_rotator = lambda camera: "Rotator"
        with self.assertRaises(RuntimeError):
            self.execute()
        self.extra = "Panel.FLAT_LIGHT_CONTROL.FLAT_LIGHT_ON=Off"
        with self.assertRaisesRegex(RuntimeError, "light boxes"):
            self.execute()
        self.assertFalse(self.calls)

    def test_unknown_filter(self):
        self.ex.indi_get = lambda k: "" if k.endswith("FILTER_NAME.*") else self.read(k)
        with self.assertRaisesRegex(RuntimeError, "Unknown or ambiguous"):
            self.execute()
        self.assertFalse(self.calls)
        self.assertFalse(self.writes)

    def test_no_wheel(self):
        self.config["panel"]["filter_wheel"] = ""
        self.ekos_wheel = ""
        def respond(prompt):
            for slot, name in enumerate(("R", "G"), 1):
                if f"verify filter {name}." in prompt:
                    self.slot = str(slot)
            return self.answer(prompt)
        self.execute(respond)
        self.assertFalse(self.writes)
        self.assertEqual(len(self.manifests()), 2)

    def test_automatic_wheel_and_cap(self):
        self.config["panel"]["filter_wheel"] = "auto"
        self.extra = "Cap.CAP_PARK.PARK=On"
        with patch("flat_assisted.time.sleep"):
            self.execute()
        self.assertEqual([x for x in self.writes if "CAP_PARK" in x],
                         ["Cap.CAP_PARK.UNPARK=On", "Cap.CAP_PARK.PARK=On"])
        self.assertTrue(self.closed)
        self.assertEqual(len(self.manifests()), 2)

    def test_manual_driver(self):
        self.ekos_wheel = "Manual Filter"
        self.config["panel"]["filter_wheel"] = "auto"
        self.ex.run = lambda cmd: (self.inventory(cmd) if cmd[0] == "gdbus" else
                                   self.inventory(cmd).replace("Wheel.", "Manual Filter."))
        self.ex.indi_get = lambda k: self.read(k.replace("Manual Filter.", "Wheel.")).replace(
            "Wheel.", "Manual Filter.")
        self.ex.wait_for_manual_filter = lambda name: setattr(self, "slot", str(self.slots.index(name)+1))
        self.execute()
        self.assertFalse(self.writes)
        self.assertEqual(len(self.manifests()), 2)

    def test_required_cap_missing(self):
        self.config["panel"]["cap_device"] = "Cap"
        with self.assertRaisesRegex(RuntimeError, "dust cap"):
            self.execute()
        self.assertFalse(self.calls or self.writes)

    def test_blackout(self):
        self.config["panel"]["blackout_filter"] = "Opaque"
        self.execute()
        self.assertEqual({name for kind, name, _ in self.calls if kind == "Dark"}, {"Opaque"})
        self.assertEqual({m["profile"] for m in self.manifests()}, {"R", "G"})

    def test_missing_blackout(self):
        self.config["panel"]["blackout_filter"] = "Missing"
        with self.assertRaisesRegex(RuntimeError, "Unknown"):
            self.execute()
        self.assertFalse(self.calls or self.writes)

    def test_ambiguous_caps(self):
        self.extra = "Cap.CAP_PARK.PARK=On\nSecond.CAP_PARK.PARK=Off"
        with self.assertRaisesRegex(RuntimeError, "Ambiguous"):
            self.execute()
        self.assertFalse(self.calls or self.writes)

    def test_cap_alert(self):
        self.extra = "Cap.CAP_PARK.PARK=On"
        self.ex.indi_get = lambda k: k+"=Alert" if k.endswith("CAP_PARK._STATE") else self.read(k)
        with self.assertRaisesRegex(RuntimeError, "Cap state"):
            self.execute()
        self.assertFalse(self.calls or self.writes)

    def test_motor_feedback_required(self):
        self.extra = "Cap.CAP_PARK.PARK=On\nCap.Status.Motor=Moving"
        with self.assertRaisesRegex(RuntimeError, "motor"):
            self.execute()
        self.assertFalse(self.calls or self.writes)

    def test_automated_cover_contract(self):
        status = "Panel.CAP_PARK.PARK=On\nPanel.Status.Cover=Closed\nPanel.Status.Motor=Stopped"
        self.assertTrue(self.ex.cover_confirmed("Panel", status, True))
        for line in status.splitlines():
            self.assertFalse(self.ex.cover_confirmed("Panel", status.replace(line, ""), True))

    def test_lost_wheel(self):
        self.ekos_wheel = ""
        with self.assertRaisesRegex(RuntimeError, "wheel"):
            self.execute()
        self.assertFalse(self.calls or self.writes)

    def test_lost_cap_at_transition(self):
        self.extra = "Cap.CAP_PARK.PARK=On"
        def answer(prompt):
            if "Remove" in prompt:
                self.extra = ""
            return self.answer(prompt)
        with patch("flat_assisted.time.sleep"), self.assertRaisesRegex(RuntimeError, "Hardware changed"):
            self.execute(answer)
        self.assertFalse(self.manifests())
        self.assertTrue(all(k == "Flat" for k, _, _ in self.calls))

    def test_rotator_permission_and_readback(self):
        self.extra = "Rot.ABS_ROTATOR_POSITION.ROTATOR_ABSOLUTE_POSITION=0"
        self.steps = 0
        for i, name in enumerate(("R", "G"), 1):
            fits.setval(self.root / (name + ".fits"), "ROTSTEPS", value=i)
        self.groups = fc.find_session_groups(self.root, self.session)
        self.ex.get_active_rotator = lambda camera: "Rot"
        self.ex.get_rotator_state = lambda device: "Ok"
        self.ex.get_rotator_position = lambda device: self.steps
        self.ex.move_rotator_to_light_state = lambda *args: None
        with self.assertRaisesRegex(RuntimeError, "clearance"):
            self.execute()
        self.config["panel"]["allow_panel_rotation"] = True
        with self.assertRaisesRegex(RuntimeError, "clearance"):
            self.execute()
        self.assertFalse(self.calls)
        moves = []
        def move(camera, steps, angle):
            moves.append(steps)
            self.steps = steps
        self.ex.move_rotator_to_light_state = move
        self.execute()
        self.assertEqual(len(moves), 2)
        self.assertEqual({m["rotsteps"] for m in self.manifests()}, {1, 2})

    def test_local_leak(self):
        self.leak = True
        with self.assertRaisesRegex(RuntimeError, "contamination"):
            self.execute()
        self.assertFalse(self.manifests())

    def test_blackout_bright_dark(self):
        self.config["panel"].update(blackout_filter="Opaque", dark_max_adu=180)
        with self.assertRaisesRegex(RuntimeError, "contamination"):
            self.execute()
        self.assertFalse(self.manifests())

    def test_cap_bright_dark(self):
        self.extra = "Cap.CAP_PARK.PARK=On"
        self.config["panel"]["dark_max_adu"] = 180
        with patch("flat_assisted.time.sleep"), self.assertRaisesRegex(RuntimeError, "contamination"):
            self.execute()
        self.assertFalse(self.manifests())

    def test_live_temperature_only(self):
        self.extra = "Camera.CCD_TEMPERATURE.CCD_TEMPERATURE_VALUE=-10"
        def telemetry(key):
            if key.endswith("CCD_TEMPERATURE._STATE"):
                return key + "=Ok"
            if key.endswith("CCD_TEMPERATURE_VALUE"):
                return key + ("=-7" if any(k == "Dark" for k, _, _ in self.calls) else "=-10")
            return self.read(key)
        self.ex.indi_get = telemetry
        with self.assertRaisesRegex(RuntimeError, "temperature"):
            self.execute()
        self.assertFalse(self.manifests())

    def test_slot_readback_after_move(self):
        missing = []
        def read(key):
            if self.writes and not missing and key.endswith("FILTER_SLOT._STATE"):
                missing.append(key)
                return ""
            value = self.read(key)
            return value + "\n" + value
        self.ex.indi_get = read
        with patch("flat_assisted.time.sleep"):
            self.execute()
        self.assertTrue(missing)
        self.assertEqual(len(self.manifests()), 2)
        self.assertTrue(all(a != b for a, b in zip(self.writes, self.writes[1:])))

    def test_conflicting_slots(self):
        self.ex.indi_get = lambda k: (self.read(k) + "\nWheel.FILTER_NAME.FILTER_SLOT_NAME_1=Green"
                                      if k.endswith("FILTER_NAME.*") else self.read(k))
        with self.assertRaisesRegex(RuntimeError, "Conflicting"):
            self.execute()
        self.assertFalse(self.calls or self.writes)

    def test_temperature(self):
        self.temps = {"Flat": -10, "Dark": -8}
        with self.assertRaisesRegex(RuntimeError, "temperature"):
            self.execute()
        self.assertFalse(self.manifests())
        self.temps["Dark"] = -9
        self.execute()
        self.assertEqual(len(self.manifests()), 2)

    def test_missing_dark_temperature(self):
        self.temps = {"Flat": -10}
        with self.assertRaisesRegex(RuntimeError, "temperature"):
            self.execute()

    def test_actual_duration(self):
        self.shift = 0.001
        self.execute()
        self.assertEqual(set(self.calls[-2:]), {("Dark", "R", .501), ("Dark", "G", 2.001)})

    def test_changed_checkpoint(self):
        self.execute()
        path = Path(self.manifests()[0]["flats"][0])
        with path.open("ab") as stream:
            stream.write(b"modified")
        with self.assertRaisesRegex(RuntimeError, "Changed file"):
            self.execute()

    def test_frame_readback(self):
        self.ex.indi_get = lambda k: k+"=5" if k.endswith("CCD_FRAME.X") else self.read(k)
        with self.assertRaisesRegex(RuntimeError, "CCD_FRAME"):
            self.execute()
        self.assertFalse(self.manifests())

    def test_unattended(self):
        for yes in (True, False):
            with patch("sys.stdin.isatty", return_value=False), self.assertRaises(RuntimeError):
                assisted.nightly(self.ex, self.config, self.session,
                                 SimpleNamespace(yes=yes, force=False, dry_run=False))
        self.assertFalse(self.calls)


if __name__ == "__main__":
    unittest.main()
