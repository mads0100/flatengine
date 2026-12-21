"""Attended, two-pass calibration. Keep illumination independent of device control."""
import ast
import fcntl
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from astropy.io import fits

import flat_common as fc


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def confirm(message):
    require(input(message + " Type YES to continue: ").strip() == "YES", "Cancelled")


def commit(path, record):
    # Publish only complete JSON, without replacing even a competing writer.
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
        json.dump(record, out, indent=2, allow_nan=False)
        out.flush()
        os.fsync(out.fileno())
    os.link(out.name, path)
    Path(out.name).unlink()


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


class MissingReadback(RuntimeError):
    """INDI returned no matching element."""


class ManualIllumination:
    """Illumination providers own setup, probe limits and teardown only."""

    def begin(self):
        confirm("Secure the telescope. Position and illuminate the panel.")

    def adjust(self, bright):
        confirm("Panel too bright at minimum exposure. Dim it without moving the telescope."
                if bright else "Panel too dim at maximum exposure. Increase illumination.")

    def finish(self, automatic_dark):
        if automatic_dark:
            confirm("Remove the panel and confirm the cap and rotator paths are clear.")
        else:
            confirm("Remove the panel and confirm that the telescope is light-tight.")


def capture_property(ex, name):
    reply = ex.run(["gdbus", "call", "--session", "--dest", ex.get_kstars_dest(),
                    "--object-path", ex.CAPTURE_PATH, "--method",
                    "org.freedesktop.DBus.Properties.Get", ex.CAPTURE_IFACE, name])
    match = re.fullmatch(r"\(<(.+)>,\)", reply.strip())
    require(match, f"Cannot read Ekos {name}")
    return ast.literal_eval(match[1])


class Assisted:
    def __init__(self, ex, config, session, illumination=None):
        self.ex = ex
        self.session = session
        self.train = config["ekos"]["optical_train"].strip()
        self.count = config["frames"]["flats_per_group"]
        panel = config["panel"]
        self.light = illumination if illumination is not None else ManualIllumination()
        self.requested_wheel = panel.get("filter_wheel", "auto").strip()
        self.requested_cap = panel.get("cap_device", "auto").strip()
        self.blackout = panel.get("blackout_filter", "").strip()
        self.allow_rotation = panel.get("allow_panel_rotation") is True
        self.hardware = None
        self.angles = {}
        require("target_adu" in panel, "Run flatengine setup to configure assisted ADU")
        self.target = float(config["panel"]["target_adu"])
        self.dark_limit = float(panel.get("dark_max_adu", 0))
        self.temp_limit = float(panel.get("temperature_tolerance_c", 1.0))
        require(0 < self.dark_limit < self.target and 0 <= self.temp_limit < math.inf,
                "Run setup with a measured dark_max_adu below the flat target and a temperature tolerance")
        self.tolerance = config["flat_target"]["tolerance_fraction"]
        policy = config["exposure_policy"]
        self.low = float(policy["minimum_seconds"])
        self.high = float(policy["maximum_preferred_seconds"])
        self.start = float(policy["preferred_seconds"])
        require(self.train and self.count > 0 and config["frames"]["darkflats_enabled"],
                "Assisted mode requires an optical train, flats and matching dark-flats")
        require(0 < self.low <= self.start <= self.high < math.inf and
                0 < self.target < math.inf and 0 < self.tolerance < 1, "Invalid exposure or ADU limits")
        require(re.fullmatch(r"[0-9]{8}", session), "Expected session YYYYMMDD")
        self.root = Path(config["output"]["root"]).expanduser().resolve() / session / "assisted"

    def read(self, name):
        lines = self.ex.indi_get(name).splitlines()
        values = [x[len(name)+1:].strip() for x in lines if x.startswith(name + "=")]
        if not values:
            raise MissingReadback(f"Cannot verify {name}")
        require(len(set(values)) == 1, f"Cannot verify {name}")
        return values[0]

    def idle(self):
        status = ast.literal_eval(self.ex.dbus("getSequenceQueueStatus"))[0]
        require(status in ("Idle", "Complete", "Aborted", "Error", "Invalid"),
                f"Capture is not idle ({status})")

    def preflight(self):
        self.idle()
        devices = self.ex.run(fc.indi_command("indi_getprop", "*.*.*"))

        def available(prop):
            suffix = "." + prop + "."
            return {line.partition(suffix)[0] for line in devices.splitlines()
                    if suffix in line.partition("=")[0]}

        # Ekos can energize a light box implicitly during a Flat job.
        require(not (available("FLAT_LIGHT_CONTROL") or available("FLAT_LIGHT_INTENSITY")),
                "Disconnect automatic light boxes before using manual illumination")
        require(capture_property(self.ex, "camera") == self.camera and
                capture_property(self.ex, "opticalTrain") == self.train,
                "Select the configured camera and optical train in Capture")
        require(self.camera in available("CCD_FRAME"), "Camera frame unavailable")
        wheel = capture_property(self.ex, "filterWheel")
        wheels = available("FILTER_SLOT") | available("FILTER_NAME")
        require((not wheels and not wheel) or
                (wheel in available("FILTER_SLOT") and wheel in available("FILTER_NAME")),
                "Missing or ambiguous Capture wheel")
        require(self.requested_wheel in ("auto", wheel), "Configured wheel differs from Capture")
        require(not self.blackout or wheel, "Blackout requires a verified wheel")
        caps = available("CAP_PARK")
        require(len(caps) <= 1, "Ambiguous dust caps")
        cap = next(iter(caps), "")
        require(self.requested_cap in ("auto", cap), "Configured dust cap missing or different")
        motor_status = bool(cap and cap in available("Status") and
                            any(line.startswith((cap + ".Status.Cover=", cap + ".Status.Motor="))
                                for line in devices.splitlines()))
        rotator = self.ex.get_active_rotator(self.camera)
        rotators = available("ABS_ROTATOR_POSITION") | available("ABS_ROTATOR_ANGLE")
        require((not rotators and not rotator) or rotator in available("ABS_ROTATOR_POSITION"),
                "Missing or ambiguous active rotator")
        hardware = (wheel, cap, rotator, motor_status)
        require(self.hardware in (None, hardware), "Hardware changed during calibration")
        for device in {wheel, cap, rotator, self.camera} - {"", None}:
            require(not any(c in device for c in "*?[]=\n"), "Invalid INDI device name")
            require(self.read(device + ".CONNECTION.CONNECT") == "On", f"{device} disconnected")
        self.live_temperature = self.camera in available("CCD_TEMPERATURE")
        self.hardware = hardware
        self.wheel, self.cap, self.rotator, self.motor_status = hardware

    def cover(self, closed, move=False):
        if not self.cap:
            return
        prop = self.cap + ".CAP_PARK."
        target, other = ("PARK", "UNPARK") if closed else ("UNPARK", "PARK")
        deadline = time.monotonic() + 30
        sent = False
        while True:
            state = self.read(prop + "_STATE")
            require(state in ("Idle", "Ok", "Busy"), "Cap state invalid")
            if state != "Busy":
                on = self.read(prop + target)
                off = self.read(prop + other)
                require({on, off} == {"On", "Off"}, "Ambiguous cap position")
                snapshot = self.ex.indi_get(self.cap + ".*.*")
                if (on == "On" and state == "Ok" and
                        self.ex.cover_confirmed(self.cap, snapshot, closed, self.motor_status)):
                    return
                if move and not sent and off == "On":
                    require(self.ex.cover_confirmed(self.cap, snapshot, not closed, self.motor_status),
                            "Cap motor or position unverified")
                    self.ex.request_cover(self.cap, closed)
                    sent = True
            require(move and time.monotonic() < deadline, "Cap position unverified")
            time.sleep(0.5)

    def slot_for(self, name):
        require(name != "NoFilter", "Science filter missing for configured wheel")
        prefix = self.wheel + ".FILTER_NAME.FILTER_SLOT_NAME_"
        names = {}
        for line in self.ex.indi_get(self.wheel + ".FILTER_NAME.*").splitlines():
            if line.startswith(prefix):
                slot, _, value = line[len(prefix):].partition("=")
                require(slot.isdigit() and names.setdefault(slot, value.strip()) == value.strip(),
                        "Conflicting filter slot readback")
        slots = [slot for slot, value in names.items() if value == name]
        require(len(slots) == 1, f"Unknown or ambiguous filter {name}")
        return slots[0]

    def select(self, name):
        self.preflight()
        if not self.wheel:
            if name != "NoFilter":
                confirm(f"Select and verify filter {name}.")
            return
        if self.wheel == "Manual Filter":
            self.ex.wait_for_manual_filter(name)
            require(self.selected(name), "Manual filter selection unverified")
            return
        wanted = self.slot_for(name)
        require(self.read(self.wheel + ".FILTER_SLOT._STATE") in ("Idle", "Ok"), "Wheel unavailable")
        slot = self.wheel + ".FILTER_SLOT.FILTER_SLOT_VALUE"
        if self.read(slot) != wanted:
            self.ex.indi_set(slot + "=" + wanted)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            # Some wheels briefly stop responding while the slot changes.
            # Retry readback only. Never repeat a command or accept a conflict.
            try:
                if self.selected(name):
                    return
            except MissingReadback:
                pass
            time.sleep(0.5)
        raise RuntimeError(f"Filter did not settle on {name}")

    def selected(self, name):
        if not self.wheel:
            return True
        state = self.read(self.wheel + ".FILTER_SLOT._STATE")
        if state == "Busy":
            return False
        require(state in ("Idle", "Ok"), "Wheel state invalid")
        pos = self.read(self.wheel + ".FILTER_SLOT.FILTER_SLOT_VALUE")
        return self.read(self.wheel + ".FILTER_NAME.FILTER_SLOT_NAME_" + pos) == name

    def position(self, key, move=False):
        if not self.rotator:
            require(key[6] is None, "Science rotator unavailable")
            return
        require(key[6] is not None and self.ex.get_rotator_state(self.rotator) in ("Idle", "Ok"),
                "Missing science position or unstable rotator")
        current = self.ex.get_rotator_position(self.rotator)
        require(current is not None and math.isfinite(current), "Unknown rotator position")
        require(math.isfinite(key[6]), "Invalid science rotator position")
        if current != key[6]:
            require(move, "Rotator movement requires clearance")
            self.ex.move_rotator_to_light_state(self.camera, key[6], self.angles[key])
            self.position(key)
        elif self.angles[key] is not None:
            angle = self.ex.get_rotator_angle(self.rotator)
            limit, _ = self.ex.get_kstars_rotator_threshold()
            require(angle is not None and self.ex.circular_angle_difference(
                angle, self.angles[key]) <= limit / 60, "Rotator angle mismatch")

    def prepare(self, key, dark):
        self.preflight()
        self.cover(dark)
        if not dark:
            self.position(key, move=self.allow_rotation)
        self.select(self.blackout if dark and self.blackout else key[0])

    def acquire(self, group, kind, duration, count):
        key, geometry, root = group
        dark = kind == "dark"
        selected = self.blackout if dark and self.blackout else key[0]
        self.preflight()
        if not dark:
            self.position(key)
        self.cover(dark)
        require(self.selected(selected), "Filter changed")
        directory = Path(tempfile.mkdtemp(prefix=kind + "-", dir=root))
        tree = ET.parse(self.ex.TEMPLATE)
        job = tree.find("Job")
        require(len(tree.getroot()) == 1 and job is not None and
                all(e.tag in {"Exposure", "Encoding", "Binning", "Frame", "Type", "Count", "Delay",
                              "TargetName", "FITSDirectory", "PlaceholderFormat", "PlaceholderSuffix",
                              "UploadMode", "Properties", "Calibration"} for e in job),
                "Use the single-job calibration template without scripts or motion")
        require(len(job.findall("Calibration")) == 1 and
                all(v.get("name") in {"CCD_CONTROLS", "CCD_OFFSET", "CCD_GAIN"}
                    for v in job.findall("Properties/PropertyVector")),
                "Unexpected calibration template settings")
        for gain in job.findall("Properties/PropertyVector[@name='CCD_GAIN']/OneElement[@name='GAIN']"):
            gain.text = str(key[2])
        self.ex.apply_frame(job, geometry)
        frame = job.find("Frame")
        require(frame is not None, "Missing science ROI origin. Supply a verified template Frame.")
        self.ex.apply_common_job_settings(job, *key[2:6])
        job.find("Calibration").clear()
        self.ex.set_manual_flat_duration(job, duration, dark=dark)
        job.find("Exposure").text = str(duration)
        for tag, value in {"Type": "Dark" if dark else "Flat", "Count": count,
                           "FITSDirectory": directory, "PlaceholderFormat": "/Calibration_%D",
                           "UploadMode": 0, "Encoding": "FITS"}.items():
            job.find(tag).text = str(value)
        if self.wheel:
            ET.SubElement(job, "Filter").text = selected
        queue = directory / "capture.esq"
        tree.write(queue, encoding="utf-8", xml_declaration=True)
        self.samples = []
        self.sample_temperature()
        self.ex.dbus("clearSequenceQueue")
        result = self.ex.dbus("loadSequenceQueue", str(queue), self.train, "false", "FlatCalibration")
        require("true" in result.lower(), "Ekos refused the calibration queue")
        try:
            self.ex.dbus("start", self.train)
            self.ex.wait_for_completion()
        except BaseException:
            self.ex.dbus("stop")
            raise
        self.preflight()
        if not dark:
            self.position(key)
        self.cover(dark)
        require(self.selected(selected), "Wheel readback changed during acquisition")
        self.sample_temperature()
        for item, tag in zip(("X", "Y", "WIDTH", "HEIGHT"), "XYWH"):
            value = self.read(f"{key[1]}.CCD_FRAME.{item}")
            require(float(value) == int(frame.findtext(tag)), f"CCD_FRAME {item} mismatch")
        paths = sorted(p for p in directory.rglob("*") if p.suffix.lower() in (".fits", ".fit", ".fts"))
        require(len(paths) == count, f"Expected {count} new frames in {directory}")
        for path in paths:
            require(not path.is_symlink() and path.resolve().is_relative_to(directory),
                    "Unexpected output path")
            with fits.open(path, mode="update", memmap=False) as hdus:
                hdus[0].header["SESSION"] = self.session
        return paths

    def sample_temperature(self):
        if self.live_temperature:
            prop = self.camera + ".CCD_TEMPERATURE."
            require(self.read(prop + "_STATE") in ("Ok", "Idle", "Busy"), "Invalid temperature state")
            value = float(self.read(prop + "CCD_TEMPERATURE_VALUE"))
            require(math.isfinite(value), "Invalid sensor temperature")
            self.samples.append(value)

    def inspect(self, group, path, dark=False):
        key, geometry, root = group
        require(path.resolve().is_relative_to(root), "Frame outside calibration group")
        with fits.open(path, memmap=False) as hdus:
            hdu = hdus[0]
            hdr = hdu.header
            fc.require_geometry(hdr, geometry)
            fc.require_clean_edges(hdu)
            require(str(hdr.get("IMAGETYP", "")).lower().startswith("dark" if dark else "flat"),
                    f"Incorrect frame type in {path}")
            expected = self.blackout if dark and self.blackout else key[0]
            require(fc.profile_from_header(hdr) == expected or
                    (dark and fc.profile_from_header(hdr) == "NoFilter"), f"Wrong filter in {path}")
            if not dark and key[6] is not None:
                require(hdr.get("ROTSTEPS") == key[6], "Rotator position mismatch")
            seconds = float(hdr["EXPTIME"])
            require(self.low <= seconds <= self.high, f"Exposure outside limits in {path}")
            adu = float(np.median(hdu.data))
            require(math.isfinite(adu), f"Invalid pixels in {path}")
            if dark:
                # Local medians catch partial illumination and tolerate isolated hot pixels.
                tiles = (tile for row in np.array_split(hdu.data, 8)
                         for tile in np.array_split(row, 8, axis=1))
                require(adu <= self.dark_limit and
                        all(float(np.median(tile)) <= self.dark_limit for tile in tiles),
                        f"Possible light contamination in {path} (limit {self.dark_limit} ADU)")
            return seconds, adu

    def acceptable(self, adu):
        return abs(adu - self.target) <= self.target * self.tolerance

    def probe(self, group):
        seconds = self.start
        for _ in range(20):
            path, = self.acquire(group, "probe", seconds, 1)
            actual, adu = self.inspect(group, path)
            if self.acceptable(adu):
                return actual
            if adu > self.target and actual <= self.low:
                self.light.adjust(True)
            elif adu < self.target and actual >= self.high:
                self.light.adjust(False)
            else:
                estimate = actual * self.target / adu if adu > 0 else self.high
                seconds = min(self.high, max(self.low, estimate))
        raise RuntimeError("ADU did not converge after 20 probes")

    def verify(self, group, record, kind):
        paths = [Path(p) for p in record[kind]]
        key = group[0]
        require(record["session"] == self.session and record["profile"] == key[0] and
                record["rotsteps"] == key[6], "Checkpoint belongs to another group")
        require(len(set(paths)) == len(paths) == self.count and record["geometry"] == group[1],
                "Calibration checkpoint mismatch")
        temperatures = []
        for path in paths:
            require(digest(path) == record["sha256"][str(path)], f"Changed file {path}")
            actual, adu = self.inspect(group, path, kind == "darkflats")
            require(actual == record["exposure"], f"Exposure mismatch in {path}")
            temp = fits.getheader(path).get("CCD-TEMP")
            if temp is not None:
                temperatures.append(float(temp))
            if kind == "flats":
                require(self.acceptable(adu), f"Production ADU out of tolerance in {path}")

        require(len(temperatures) in (0, self.count), "Partial FITS temperature data")
        live = record.get(kind + "_live_c", [])
        require(len(live) in (0, 2), "Incomplete temperature readback")
        samples = temperatures + live
        require(all(math.isfinite(t) for t in samples), "Invalid sensor temperature")
        record[kind + "_temperature_c"] = samples
        if kind == "darkflats":
            flats = record["flats_temperature_c"]
            require(bool(samples) == bool(flats), "Missing matching temperature data")
            samples = flats + samples
        if samples:
            require(max(samples) - min(samples) <= self.temp_limit, "Sensor temperature mismatch")
        elif kind == "darkflats":
            print("No sensor temperature telemetry. Temperature match unverified.")

    def run(self, groups, dry=False):
        pending = []
        for key, lights in groups.items():
            geometry = fc.frame_geometry(fits.getheader(lights[0]))
            if geometry["XORGSUBF"] is None:
                require(ET.parse(self.ex.TEMPLATE).find("Job/Frame") is not None,
                        "Missing science ROI origin. Supply a verified template Frame.")
            require(all(x is not None for x in key[1:6]), "Missing camera metadata")
            self.angles[key] = fc.group_rotatang(lights)
            identity_fields = [key, geometry, self.train, digest(self.ex.TEMPLATE)]
            if self.blackout:
                identity_fields.append(self.blackout)
            identity = json.dumps(identity_fields, sort_keys=True).encode()
            root = self.root / hashlib.sha256(identity).hexdigest()[:20]
            group = key, geometry, root
            record = None
            for filename in ("manifest.json", "flats.json"):
                if (root / filename).exists():
                    record = json.loads((root / filename).read_text())
                    expected_status = "complete" if filename == "manifest.json" else "flats_verified"
                    require(record["status"] == expected_status, "Invalid checkpoint status")
                    self.verify(group, record, "flats")
                    if filename == "manifest.json":
                        self.verify(group, record, "darkflats")
                    break
            print(key, root, filename if record else "pending")
            if not (root / "manifest.json").exists():
                pending.append((group, record))
        if dry or not pending:
            return
        cameras = {group[0][1] for group, _ in pending}
        require(len(cameras) == 1, "Separate cameras require separate sessions")
        self.camera = cameras.pop()
        self.preflight()
        print(f"Wheel {self.wheel or 'manual'}, cap {self.cap or 'none'}, "
              f"rotator {self.rotator or 'none'}, blackout {self.blackout or 'none'}")
        flats_pending = [group[0] for group, record in pending if not record]
        if not self.allow_rotation:
            require(len({key[6] for key in flats_pending}) <= 1,
                    "Multiple positions require explicit panel rotation clearance")
        for (key, _, _), record in pending:
            require(bool(self.rotator) == (key[6] is not None), "Missing rotator or science position")
            if self.wheel:
                self.slot_for(key[0])
            if self.blackout:
                require(self.blackout != key[0], "Blackout filter cannot be a science filter")
                self.slot_for(self.blackout)
        if self.cap:
            confirm(f"Verify {self.cap} belongs to this train and its path is clear with the panel removed.")
            self.preflight()
        if flats_pending:
            if self.rotator and not self.allow_rotation:
                first = flats_pending[0]
                reposition = self.ex.get_rotator_position(self.rotator) != first[6]
                if reposition:
                    confirm("Confirm the panel is removed and the rotator is clear for initial positioning.")
                    self.preflight()
                self.position(first, move=reposition)
            if self.cap:
                self.cover(False, move=True)
            self.light.begin()
        darks = []
        for group, record in pending:
            key, geometry, root = group
            if not record:
                root.mkdir(parents=True, exist_ok=True)
                self.prepare(key, False)
                seconds = self.probe(group)
                paths = self.acquire(group, "flat", seconds, self.count)
                accepted, _ = self.inspect(group, paths[0])
                record = dict(session=self.session, profile=key[0], camera=key[1], gain=key[2],
                              offset=key[3], binning=dict(x=key[4], y=key[5]), rotsteps=key[6],
                              geometry=geometry, flats_live_c=self.samples, exposure=accepted, flats=list(map(str, paths)),
                              sha256={str(p): digest(p) for p in paths}, status="flats_verified")
                self.verify(group, record, "flats")
                commit(root / "flats.json", record)
            darks.append((group, record))
        self.light.finish(bool(self.cap or self.blackout))
        self.preflight()
        if self.cap:
            self.cover(True, move=True)
        for group, record in darks:
            self.prepare(group[0], True)
            record["blackout_filter"] = self.blackout
            paths = self.acquire(group, "dark", record["exposure"], self.count)
            record["darkflats_live_c"] = self.samples
            record["dark_max_adu"] = self.dark_limit
            record["temperature_tolerance_c"] = self.temp_limit
            record["darkflats"] = list(map(str, paths))
            record["sha256"].update({str(p): digest(p) for p in paths})
            self.verify(group, record, "flats")
            self.verify(group, record, "darkflats")
            record["status"] = "complete"
            commit(group[2] / "manifest.json", record)


def nightly(ex, config, session, args):
    require(not args.yes and not args.force, "Assisted calibration requires operator confirmation")
    require(args.dry_run or (sys.stdin.isatty() and sys.stdout.isatty()), "Interactive terminal required")
    groups = fc.find_session_groups(fc.PICTURES, session, use_rotsteps=True)
    require(groups, "No science groups found")
    workflow = Assisted(ex, config, session)
    if args.dry_run:
        return workflow.run(groups, dry=True)
    fc.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with (fc.STATE_DIR / "assisted.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        workflow.run(groups)
