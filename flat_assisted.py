"""Attended, two-pass calibration. Never operate a panel, cap or rotator."""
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


class Assisted:
    def __init__(self, ex, config, session):
        self.ex = ex
        self.session = session
        self.train = config["ekos"]["optical_train"].strip()
        self.count = config["frames"]["flats_per_group"]
        self.wheel = config["panel"].get("filter_wheel", "").strip()
        require("target_adu" in config["panel"], "Run flatengine setup to configure assisted ADU")
        require(not any(c in self.wheel for c in "*?[]=\\\n"), "Expected an exact wheel name")
        self.target = float(config["panel"]["target_adu"])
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
        require(len(values) == 1, f"Cannot verify {name}")
        return values[0]

    def idle(self):
        status = ast.literal_eval(self.ex.dbus("getSequenceQueueStatus"))[0]
        require(status in ("Idle", "Complete", "Aborted", "Error", "Invalid"),
                f"Capture is not idle ({status})")

    def preflight(self):
        self.idle()
        # Even a manual ESQ can cause Ekos to operate an attached cap or light box.
        devices = self.ex.run(fc.indi_command("indi_getprop", "*.*.*"))
        require(devices.strip() and not re.search(
            r"\.(CAP_PARK|FLAT_LIGHT_CONTROL|FLAT_LIGHT_INTENSITY)\.", devices),
            "Use a dedicated Ekos profile without a cap or controllable panel")

    def select(self, name):
        self.preflight()
        if not self.wheel:
            if name != "NoFilter":
                confirm(f"Select and verify filter {name}.")
            return
        require(name != "NoFilter", "Science filter missing for configured wheel")
        prefix = self.wheel + ".FILTER_NAME.FILTER_SLOT_NAME_"
        slots = [line.split("=")[0][len(prefix):] for line in
                 self.ex.indi_get(self.wheel + ".FILTER_NAME.*").splitlines()
                 if line.startswith(prefix) and line.partition("=")[2].strip() == name]
        require(len(slots) == 1 and slots[0].isdigit(), f"Unknown or ambiguous filter {name}")
        slot = self.wheel + ".FILTER_SLOT.FILTER_SLOT_VALUE"
        if self.read(slot) != slots[0]:
            self.ex.indi_set(slot + "=" + slots[0])
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if self.selected(name):
                return
            time.sleep(0.5)
        raise RuntimeError(f"Filter did not settle on {name}")

    def selected(self, name):
        if not self.wheel:
            return True
        pos = self.read(self.wheel + ".FILTER_SLOT.FILTER_SLOT_VALUE")
        state = self.read(self.wheel + ".FILTER_SLOT._STATE")
        return state == "Ok" and self.read(self.wheel + ".FILTER_NAME.FILTER_SLOT_NAME_" + pos) == name

    def stationary(self, key):
        rotator = self.ex.get_active_rotator(key[1])
        if rotator or key[6] is not None:
            require(rotator and key[6] is not None and
                    self.ex.get_rotator_state(rotator) in ("Idle", "Ok") and
                    self.ex.get_rotator_position(rotator) == key[6],
                    "Rotator must already be stationary at the science position")

    def acquire(self, group, kind, duration, count):
        key, geometry, root = group
        self.preflight()
        self.stationary(key)
        require(self.selected(key[0]), "Filter changed")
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
        dark = kind == "dark"
        job.find("Calibration").clear()
        self.ex.set_manual_flat_duration(job, duration, dark=dark)
        job.find("Exposure").text = str(duration)
        for tag, value in {"Type": "Dark" if dark else "Flat", "Count": count,
                           "FITSDirectory": directory, "PlaceholderFormat": "/Calibration_%D",
                           "UploadMode": 0, "Encoding": "FITS"}.items():
            job.find(tag).text = str(value)
        if self.wheel:
            ET.SubElement(job, "Filter").text = key[0]
        queue = directory / "capture.esq"
        tree.write(queue, encoding="utf-8", xml_declaration=True)
        self.ex.dbus("clearSequenceQueue")
        result = self.ex.dbus("loadSequenceQueue", str(queue), self.train, "false", "FlatCalibration")
        require("true" in result.lower(), "Ekos refused the calibration queue")
        try:
            self.ex.dbus("start", self.train)
            self.ex.wait_for_completion()
        except BaseException:
            self.ex.dbus("stop")
            raise
        self.stationary(key)
        require(self.selected(key[0]), "Wheel readback changed during acquisition")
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
            require(fc.profile_from_header(hdr) == key[0] or
                    (dark and fc.profile_from_header(hdr) == "NoFilter"), f"Wrong filter in {path}")
            if key[6] is not None:
                require(hdr.get("ROTSTEPS") == key[6], "Rotator position mismatch")
            seconds = float(hdr["EXPTIME"])
            require(self.low <= seconds <= self.high, f"Exposure outside limits in {path}")
            adu = float(np.median(hdu.data))
            require(math.isfinite(adu), f"Invalid pixels in {path}")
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
                confirm("Panel too bright at minimum exposure. Dim it without moving the telescope.")
            elif adu < self.target and actual >= self.high:
                confirm("Panel too dim at maximum exposure. Increase illumination.")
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
        for path in paths:
            require(digest(path) == record["sha256"][str(path)], f"Changed file {path}")
            actual, adu = self.inspect(group, path, kind == "darkflats")
            require(actual == record["exposure"], f"Exposure mismatch in {path}")
            if kind == "flats":
                require(self.acceptable(adu), f"Production ADU out of tolerance in {path}")

    def run(self, groups, dry=False):
        pending = []
        for key, lights in groups.items():
            geometry = fc.frame_geometry(fits.getheader(lights[0]))
            if geometry["XORGSUBF"] is None:
                require(ET.parse(self.ex.TEMPLATE).find("Job/Frame") is not None,
                        "Missing science ROI origin. Supply a verified template Frame.")
            require(all(x is not None for x in key[1:6]), "Missing camera metadata")
            identity = json.dumps([key, geometry, self.train, digest(self.ex.TEMPLATE)], sort_keys=True).encode()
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
        require(len({(g[0][1], g[0][6]) for g, _ in pending}) == 1,
                "Separate cameras or rotator positions require separate stationary sessions")
        self.preflight()
        for group, _ in pending:
            self.read(group[0][1] + ".CCD_FRAME.WIDTH")
            self.stationary(group[0])
        if any(not record for _, record in pending):
            confirm("Secure the telescope. Position and illuminate the panel.")
        darks = []
        for group, record in pending:
            key, geometry, root = group
            if not record:
                root.mkdir(parents=True, exist_ok=True)
                self.select(key[0])
                seconds = self.probe(group)
                paths = self.acquire(group, "flat", seconds, self.count)
                accepted, _ = self.inspect(group, paths[0])
                record = dict(session=self.session, profile=key[0], camera=key[1], gain=key[2],
                              offset=key[3], binning=dict(x=key[4], y=key[5]), rotsteps=key[6],
                              geometry=geometry, exposure=accepted, flats=list(map(str, paths)),
                              sha256={str(p): digest(p) for p in paths}, status="flats_verified")
                self.verify(group, record, "flats")
                commit(root / "flats.json", record)
            darks.append((group, record))
        confirm("Remove the panel and confirm that the telescope is light-tight.")
        for group, record in darks:
            self.select(group[0][0])
            paths = self.acquire(group, "dark", record["exposure"], self.count)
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
