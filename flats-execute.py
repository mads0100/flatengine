#!/usr/bin/env python3

from pathlib import Path
from datetime import datetime, timedelta
from collections import defaultdict
import ast
import re
import argparse
import json
import math
import os
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

import numpy as np
from astropy.io import fits

import flat_common as fc
import flat_levels


CONFIG = fc.CONFIG_FILE

PROFILES = fc.PROFILE_FILE

PICTURES = fc.PICTURES

TEMPLATE = fc.TEMPLATE_FILE

PROBE_QUEUE = fc.PROBE_QUEUE

EXEC_QUEUE = fc.EXEC_QUEUE

DARKFLAT_QUEUE = fc.DARKFLAT_QUEUE

CAPTURE_IFACE = "org.kde.kstars.Ekos.Capture"
CAPTURE_PATH = "/KStars/Ekos/Capture"
TRAIN = None

FLAT_DEVICE = None

KSTARS_DEST = None


def run(cmd, check=True):
    result = subprocess.run(
        cmd,
        text=True,
        capture_output=True,
    )

    if check and result.returncode != 0:
        raise RuntimeError(
            "Command failed:\n"
            + " ".join(cmd)
            + "\n\n"
            + result.stderr.strip()
        )

    return result.stdout.strip()


def configure_runtime(config):
    """
    Resolve site-specific Ekos/INDI names from configuration
    and ensure runtime directories exist.
    """
    if config.get("panel", {}).get("mode") == "manual":
        raise RuntimeError("Use flatengine nightly for attended manual panel calibration.")
    global TRAIN
    global FLAT_DEVICE

    fc.QUEUE_DIR.mkdir(
        parents=True,
        exist_ok=True,
    )

    try:
        TRAIN = str(
            config["ekos"]["optical_train"]
        ).strip()
    except (
        KeyError,
        TypeError,
    ):
        TRAIN = ""

    try:
        FLAT_DEVICE = str(
            config["panel"]["device"]
        ).strip()
    except (
        KeyError,
        TypeError,
    ):
        FLAT_DEVICE = ""

    if not TRAIN:
        raise RuntimeError(
            "CONFIGURATION ERROR\n"
            "Missing ekos.optical_train in flat-config.json."
        )

    if not FLAT_DEVICE:
        raise RuntimeError(
            "CONFIGURATION ERROR\n"
            "Missing panel.device in flat-config.json."
        )


def load_json(path):
    return json.loads(path.read_text())


def observing_session_id(date_obs):
    dt = datetime.fromisoformat(
        str(date_obs).replace("Z", "+00:00")
    )
    return (
        dt - timedelta(hours=12)
    ).strftime("%Y%m%d")


def header_value(hdr, key, default=None):
    value = hdr.get(key, default)

    if isinstance(value, str):
        value = value.strip()

    return value


def profile_from_header(hdr):
    filt = header_value(hdr, "FILTER")

    if filt in (None, "", "--", "None"):
        return "NoFilter"

    return str(filt)


def discover_kstars_capture_dest():
    listing = run([
        "busctl",
        "--user",
        "list",
    ])

    candidates = []

    for line in listing.splitlines():
        parts = line.split()

        if parts and parts[0].startswith(":"):
            candidates.append(parts[0])

    owners = set()

    for dest in candidates:
        probe = subprocess.run(
            [
                "gdbus",
                "introspect",
                "--session",
                "--dest",
                dest,
                "--object-path",
                CAPTURE_PATH,
            ],
            text=True,
            capture_output=True,
        )

        if (
            probe.returncode == 0
            and CAPTURE_IFACE in probe.stdout
        ):
            owners.add(dest)

    if len(owners) == 1:
        return owners.pop()

    raise RuntimeError(
        "Expected exactly one Ekos Capture instance."
    )


def get_kstars_dest():
    global KSTARS_DEST

    if KSTARS_DEST is None:
        KSTARS_DEST = (
            discover_kstars_capture_dest()
        )

        print(
            "Using KStars D-Bus destination:",
            KSTARS_DEST,
        )

    return KSTARS_DEST


def dbus(method, *args):
    cmd = [
        "gdbus",
        "call",
        "--session",
        "--dest",
        get_kstars_dest(),
        "--object-path",
        CAPTURE_PATH,
        "--method",
        f"{CAPTURE_IFACE}.{method}",
    ]

    cmd.extend(str(x) for x in args)

    return run(cmd)


def indi_get(pattern):
    return run(
        fc.indi_command("indi_getprop", pattern),
        check=False,
    )


def indi_set(expression):
    return run(
        fc.indi_command("indi_setprop", expression)
    )


def get_kstars_rotator_threshold():
    """
    Return the effective KStars rotator tolerance in arcminutes.

    Read AstrometryRotatorThreshold from the selected KStars profile.
    """
    kstarsrc = fc.kstars_config_file()
    explicit = bool(os.environ.get("FLATENGINE_KSTARSRC"))

    default_arcmin = 30.0

    if explicit or kstarsrc.exists():
        try:
            for raw_line in kstarsrc.read_text().splitlines():
                line = raw_line.strip()

                if not line.startswith(
                    "AstrometryRotatorThreshold="
                ):
                    continue

                _, value = line.split(
                    "=",
                    1,
                )

                arcmin = float(
                    value.strip()
                )
                if explicit and (not math.isfinite(arcmin) or arcmin < 0):
                    raise ValueError("expected a finite, non-negative tolerance")

                return (
                    arcmin,
                    "KStars user setting"
                )

        except (
            OSError,
            ValueError,
        ) as exc:
            if explicit:
                raise RuntimeError(
                    f"Cannot read KStars rotator tolerance from {kstarsrc}: {exc}"
                ) from exc

    return (
        default_arcmin,
        "KStars default"
    )


def get_active_rotator(camera):
    text = indi_get(
        f"{camera}.ACTIVE_DEVICES.ACTIVE_ROTATOR"
    )

    prefix = (
        f"{camera}.ACTIVE_DEVICES.ACTIVE_ROTATOR="
    )

    for line in text.splitlines():
        if line.startswith(prefix):
            value = line.split("=", 1)[1].strip()
            return value or None

    return None


def get_rotator_state(device):
    text = indi_get(
        f"{device}.ABS_ROTATOR_POSITION._STATE"
    )

    prefix = (
        f"{device}.ABS_ROTATOR_POSITION._STATE="
    )

    for line in text.splitlines():
        if line.startswith(prefix):
            return line.split("=", 1)[1].strip()

    return None


def get_rotator_position(device):
    text = indi_get(
        f"{device}.ABS_ROTATOR_POSITION."
        "ROTATOR_ABSOLUTE_POSITION"
    )

    prefix = (
        f"{device}.ABS_ROTATOR_POSITION."
        "ROTATOR_ABSOLUTE_POSITION="
    )

    for line in text.splitlines():
        if line.startswith(prefix):
            return float(
                line.split("=", 1)[1].strip()
            )

    return None


def get_rotator_angle(device):
    text = indi_get(
        f"{device}.ABS_ROTATOR_ANGLE.ANGLE"
    )

    prefix = (
        f"{device}.ABS_ROTATOR_ANGLE.ANGLE="
    )

    for line in text.splitlines():
        if line.startswith(prefix):
            return float(
                line.split("=", 1)[1].strip()
            )

    return None


def circular_angle_difference(a, b):
    delta = abs(float(a) - float(b)) % 360.0
    return min(
        delta,
        360.0 - delta
    )


def require_rotator_at_rest(device):
    state = get_rotator_state(device)

    if state not in ("Idle", "Ok"):
        raise RuntimeError(
            "ROTATOR NOT AT REST\n"
            f"Device: {device}\n"
            f"State:  {state}\n"
            "No command was sent."
        )

    return state


# Steps. The rotator counts whole steps, so this means "the same step".
ROTATOR_STEP_TOLERANCE = 0.5


def move_rotator_to_light_state(
    camera,
    rotsteps,
    rotatang,
    timeout=180,
    rounded=False,
    light_angles=None,
):
    """
    Put the rotator where the lights were taken, then check the angle.

    No command is sent when the rotator already stands at ROTSTEPS
    (within ROTATOR_STEP_TOLERANCE steps).

    A rounded ROTSTEPS (see flat_common.rotsteps_card_is_rounded) is never
    used as a target. The run goes on only if the rotator already agrees
    with the lights: its position rounds to the same card value and its
    angle matches the ROTATANG of every light (light_angles: file name and
    angle) within the KStars tolerance. Otherwise it stops.

    A rotator that is not at rest (Idle or Ok) is not in place.
    """
    if rotsteps is None:
        print(
            "ROTSTEPS unavailable; rotator move skipped."
        )
        return

    if rotatang is not None:
        threshold_arcmin, source = get_kstars_rotator_threshold()

    device = get_active_rotator(camera)

    if not device:
        raise RuntimeError(
            "ROTATOR NOT FOUND\n"
            f"Camera: {camera}"
        )

    current_steps = get_rotator_position(
        device
    )

    current_angle = get_rotator_angle(
        device
    )

    print()
    print("=" * 72)
    print("ROTATOR POSITIONING")
    print("=" * 72)
    print(
        f"Rotator:        {device}"
    )
    print(
        f"Current steps:  {current_steps}"
    )
    print(
        f"Target steps:   {rotsteps}"
    )

    if current_angle is not None:
        print(
            f"Current angle:  "
            f"{current_angle:.6f} deg"
        )

    if rotatang is not None:
        print(
            f"Target angle:   "
            f"{float(rotatang):.6f} deg"
        )

    in_position = (
        current_steps is not None
        and abs(current_steps - float(rotsteps)) <= ROTATOR_STEP_TOLERANCE
    )

    if rounded:
        problem = None

        if current_steps is None or current_angle is None:
            problem = "The rotator position or angle cannot be read."
        elif rotatang is None:
            problem = "The lights carry no ROTATANG to compare with."
        elif fc.round_like_card(current_steps) != float(rotsteps):
            problem = "The rotator position does not round to the saved value."
        else:
            # Positions that round alike share one group: every light must agree, not their mean.
            angles = light_angles if light_angles is not None else [("lights", rotatang)]
            off = [
                f"{name} ({'no ROTATANG' if angle is None else angle})"
                for name, angle in angles
                if angle is None
                or circular_angle_difference(current_angle, angle) > threshold_arcmin / 60.0
            ]
            if off:
                problem = (
                    f"The rotator angle differs from the ROTATANG of {len(off)} of {len(angles)} lights: "
                    + ", ".join(off[:10])
                    + (" ..." if len(off) > 10 else "")
                )

        if problem:
            raise RuntimeError(
                "ROTSTEPS IS ROUNDED IN THE LIGHTS; ROTATOR NOT MOVED\n"
                f"Saved ROTSTEPS:  {rotsteps} (one digit kept by INDI 2.2.6)\n"
                f"Saved ROTATANG:  {rotatang}\n"
                f"Current steps:   {current_steps}\n"
                f"Current angle:   {current_angle}\n"
                f"{problem}\n"
                "Set the rotator to the lights' angle by hand, then run again."
            )

        print(
            "ROTSTEPS is rounded in the lights. The rotator agrees with "
            "them; no command sent."
        )
        state = require_rotator_at_rest(device)
    elif in_position:
        print(
            "Rotator already at the target; no command sent."
        )
        state = require_rotator_at_rest(device)
    else:
        indi_set(
            f"{device}.ABS_ROTATOR_POSITION."
            f"ROTATOR_ABSOLUTE_POSITION={rotsteps}"
        )

        started = time.time()

        while time.time() - started <= timeout:
            state = get_rotator_state(
                device
            )

            current_steps = get_rotator_position(
                device
            )

            if state == "Alert":
                raise RuntimeError(
                    "ROTATOR MOVE FAILED\n"
                    f"Device: {device}\n"
                    f"Target steps: {rotsteps}"
                )

            if state != "Busy":
                break

            time.sleep(0.5)

        else:
            raise RuntimeError(
                "ROTATOR MOVE TIMED OUT\n"
                f"Device: {device}\n"
                f"Target steps: {rotsteps}\n"
                f"Last steps: {current_steps}"
            )

    current_angle = get_rotator_angle(
        device
    )

    print(
        f"Rotator state:  {state}"
    )
    print(
        f"Final steps:    {current_steps}"
    )

    if current_angle is not None:
        print(
            f"Final angle:    "
            f"{current_angle:.6f} deg"
        )

    if rotatang is None:
        print(
            "ROTATANG unavailable; mechanical move "
            "completed, angular verification skipped."
        )
        print("=" * 72)
        return

    if current_angle is None:
        raise RuntimeError(
            "ROTATOR ANGLE UNAVAILABLE\n"
            f"Device: {device}\n"
            "Cannot verify ROTATANG."
        )

    threshold_deg = (
        threshold_arcmin / 60.0
    )

    diff = circular_angle_difference(
        current_angle,
        rotatang,
    )

    print(
        f"Angle error:    "
        f"{diff:.6f} deg"
    )
    print(
        f"Tolerance:      "
        f"{threshold_arcmin:g} arcmin "
        f"({threshold_deg:.6f} deg)"
    )
    print(
        f"Tolerance source: {source}"
    )

    if diff > threshold_deg:
        raise RuntimeError(
            "ROTATOR VERIFICATION FAILED\n"
            f"Target ROTSTEPS: {rotsteps}\n"
            f"Target ROTATANG: {rotatang}\n"
            f"Actual angle:    {current_angle}\n"
            f"Angular error:   {diff:.6f} deg\n"
            f"Allowed error:   {threshold_deg:.6f} deg"
        )

    print(
        "Rotator position verified."
    )
    print("=" * 72)


def request_cover(device, closed):
    action = "PARK" if closed else "UNPARK"
    indi_set(f"{device}.CAP_PARK.{action}=On")


def cover_confirmed(device, snapshot, closed, require_motor=True):
    action, position = ("PARK", "Closed") if closed else ("UNPARK", "Open")
    lines = snapshot.splitlines()
    if f"{device}.CAP_PARK.{action}=On" not in lines:
        return False
    if require_motor or any(line.startswith((f"{device}.Status.Cover=", f"{device}.Status.Motor="))
                            for line in lines):
        return (f"{device}.Status.Cover={position}" in lines
                and f"{device}.Status.Motor=Stopped" in lines)
    return True


def ensure_cover_closed(timeout=30):
    request_cover(FLAT_DEVICE, True)

    start = time.time()

    while time.time() - start <= timeout:
        snapshot = indi_get(
            f"{FLAT_DEVICE}.*.*"
        )

        if cover_confirmed(FLAT_DEVICE, snapshot, True):
            print(
                "Flip-Flat cover: confirmed closed"
            )
            return

        time.sleep(1)

    raise RuntimeError(
        "Timed out waiting for Flip-Flat "
        "cover to close."
    )


def set_brightness(value):
    indi_set(
        f"{FLAT_DEVICE}."
        "FLAT_LIGHT_INTENSITY."
        f"FLAT_LIGHT_INTENSITY_VALUE={value}"
    )


def light_on():
    indi_set(
        f"{FLAT_DEVICE}."
        "FLAT_LIGHT_CONTROL."
        "FLAT_LIGHT_ON=On"
    )


def light_off():
    indi_set(
        f"{FLAT_DEVICE}."
        "FLAT_LIGHT_CONTROL."
        "FLAT_LIGHT_OFF=On"
    )


def find_session_groups(session):
    groups = defaultdict(list)

    for path in PICTURES.rglob("*.fits"):
        try:
            with fits.open(
                path,
                memmap=False
            ) as hdul:
                hdr = hdul[0].header
        except Exception:
            continue

        if (
            "light"
            not in str(
                hdr.get("IMAGETYP", "")
            ).lower()
        ):
            continue

        file_session = hdr.get("SESSION")

        if not file_session:
            date_obs = hdr.get("DATE-OBS")

            if not date_obs:
                continue

            file_session = (
                observing_session_id(
                    date_obs
                )
            )

        if str(file_session) != session:
            continue

        profile = profile_from_header(hdr)

        rotsteps = hdr.get("ROTSTEPS")
        rotatang = hdr.get("ROTATANG")

        key = (
            profile,
            hdr.get("INSTRUME"),
            hdr.get("GAIN"),
            hdr.get("OFFSET"),
            hdr.get("XBINNING", 1),
            hdr.get("YBINNING", 1),
            rotsteps,
            rotatang,
        )

        groups[key].append(path)

    return groups


def fmt_number(value):
    n = float(value)

    if n.is_integer():
        return str(int(n))

    return str(n)


def get_manual_filter_state():
    """
    Return (slot, filter_name) from the INDI Manual Filter driver.

    Returns (None, None) if that driver is not available.
    """
    slot_text = indi_get(
        "Manual Filter.FILTER_SLOT.*"
    )

    slot = None

    for line in slot_text.splitlines():
        prefix = (
            "Manual Filter.FILTER_SLOT."
            "FILTER_SLOT_VALUE="
        )

        if line.startswith(prefix):
            slot = line.split("=", 1)[1].strip()
            break

    if slot is None:
        return None, None

    names_text = indi_get(
        "Manual Filter.FILTER_NAME.*"
    )

    wanted = (
        "Manual Filter.FILTER_NAME."
        f"FILTER_SLOT_NAME_{slot}="
    )

    for line in names_text.splitlines():
        if line.startswith(wanted):
            name = line.split("=", 1)[1].strip()
            return slot, name

    return slot, None


def wait_for_manual_filter(
    profile,
    timeout=600
):
    """
    For the INDI Manual Filter driver, do NOT change the slot
    programmatically.

    Instead, wait for the user to select/confirm the desired
    filter through Ekos/INDI's normal manual-filter workflow.

    If no Manual Filter driver is detected, return immediately.
    The captured FITS FILTER header remains the final safeguard.
    """
    slot, current = get_manual_filter_state()

    if slot is None:
        print(
            "Manual Filter driver not detected; "
            "continuing with FITS verification."
        )
        return

    print(
        f"Current manual filter: {current} "
        f"(slot {slot})"
    )

    if current == profile:
        print(
            f"Required filter already confirmed: "
            f"{profile}"
        )
        return

    print()
    print("=" * 72)
    print("MANUAL FILTER CHANGE REQUIRED")
    print("=" * 72)
    print(f"Required filter: {profile}")
    print(f"Current filter:  {current}")
    print()
    print(
        f"Select {profile} in Ekos and confirm the "
        "physical filter change."
    )
    print(
        "Waiting for the Manual Filter driver "
        "to report the requested state..."
    )
    print("=" * 72)

    started = time.time()
    last_reported = current

    while time.time() - started <= timeout:
        slot, current = get_manual_filter_state()

        if current == profile:
            print()
            print(
                f"Filter confirmed: {profile} "
                f"(slot {slot})"
            )
            return

        if current != last_reported:
            print(
                f"Manual filter now reports: "
                f"{current}"
            )
            last_reported = current

        time.sleep(1)

    raise RuntimeError(
        "MANUAL FILTER CHANGE TIMED OUT\n"
        f"Required filter: {profile}\n"
        f"Last reported:   {current!r}\n\n"
        "No flats were captured."
    )


def set_manual_flat_duration(
    job,
    exposure,
    dark=False,
):
    """
    Configure a Flat/DarkFlat job to use the exact frame
    exposure instead of Ekos ADU auto-adjustment.
    """
    exposure_node = job.find("Exposure")

    if exposure_node is None:
        raise RuntimeError(
            "Queue Job contains no Exposure element."
        )

    exposure_node.text = f"{float(exposure):.7f}"

    calibration = job.find("Calibration")

    if calibration is None:
        raise RuntimeError(
            "Queue Job contains no Calibration element."
        )

    flat_duration = calibration.find(
        "FlatDuration"
    )

    if flat_duration is None:
        flat_duration = ET.SubElement(
            calibration,
            "FlatDuration"
        )

    flat_duration.set(
        "dark",
        "true" if dark else "false"
    )

    # Remove the old ADU-mode children.
    for child in list(flat_duration):
        flat_duration.remove(child)

    type_node = ET.SubElement(
        flat_duration,
        "Type"
    )

    type_node.text = "Manual"


def set_adu_flat_duration(job, profile_data, config):
    """Let Ekos reach the target level, by panel brightness or by exposure."""
    flat_duration = job.find("./Calibration/FlatDuration")
    flat_duration.set("dark", "false")
    flat_duration.find("Type").text = "ADU"
    flat_duration.find("Value").text = str(profile_data["target_adu"])
    flat_duration.find("Tolerance").text = str(round(
        profile_data["target_adu"] * config["flat_target"]["tolerance_fraction"]))


def require_unused_group(root):
    if root.is_symlink() or (root.exists() and any(
        item.is_symlink() or not item.is_dir() for item in root.rglob("*")
    )):
        raise RuntimeError(f"Existing calibration data in {root}. Use a fresh output root.")


def build_group_root(
    config,
    session,
    profile,
    rotsteps,
):
    group_root = (
        Path(config["output"]["root"])
        / session
        / profile
    )

    if rotsteps is not None:
        group_root = (
            group_root
            / f"ROT_{fmt_number(rotsteps)}"
        )

    return group_root


def apply_frame(job, geometry):
    # Ekos expects unbinned CCD_FRAME coordinates. Never infer a missing origin.
    width = geometry["NAXIS1"] * geometry["XBINNING"]
    height = geometry["NAXIS2"] * geometry["YBINNING"]
    x, y = geometry["XORGSUBF"], geometry["YORGSUBF"]
    frame = job.find("Frame")
    if frame is not None:
        try:
            fx, fy, fw, fh = (int(frame.findtext(tag)) for tag in "XYWH")
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Invalid template Frame") from exc
        if (fw, fh) != (width, height) or min(fx, fy) < 0:
            raise RuntimeError("Template Frame does not match science geometry")
        if x is not None and (fx, fy) != (x, y):
            raise RuntimeError("Template origin does not match science geometry")
    elif x is not None:
        frame = ET.SubElement(job, "Frame")
        for tag, value in zip("XYWH", (x, y, width, height)):
            ET.SubElement(frame, tag).text = str(value)
    if x is None:
        print("WARNING: science ROI origin unavailable. Only dimensions and binning can be verified.")


def apply_common_job_settings(
    job,
    gain,
    offset,
    xbin,
    ybin,
):
    binning = job.find("Binning")
    binning.find("X").text = fmt_number(xbin)
    binning.find("Y").text = fmt_number(ybin)

    props = job.find("Properties")

    for vector in props.findall("PropertyVector"):
        name = vector.get("name")

        if name == "CCD_CONTROLS":
            for element in vector.findall("OneElement"):
                if element.get("name") == "Gain":
                    element.text = fmt_number(gain)

        elif name == "CCD_OFFSET":
            for element in vector.findall("OneElement"):
                if element.get("name") == "OFFSET":
                    element.text = fmt_number(offset)


def build_probe_queue(
    session,
    profile,
    gain,
    offset,
    xbin,
    ybin,
    rotsteps,
    profile_data,
    config,
    geometry,
):
    tree = ET.parse(TEMPLATE)
    root = tree.getroot()
    job = root.find("Job")

    if job is None:
        raise RuntimeError("Template contains no Job element.")

    job.find("Count").text = "1"

    target_name = job.find("TargetName")
    if target_name is not None:
        target_name.text = "FlatCalibration"

    apply_frame(job, geometry)
    apply_common_job_settings(
        job,
        gain,
        offset,
        xbin,
        ybin,
    )

    group_root = build_group_root(
        config,
        session,
        profile,
        rotsteps,
    )

    probe_dir = group_root / "probe"
    probe_dir.mkdir(parents=True, exist_ok=True)

    job.find("FITSDirectory").text = str(probe_dir)

    rotation_text = ""
    if rotsteps is not None:
        rotation_text = f"_R{fmt_number(rotsteps)}"

    prefix = (
        f"/{session}_{profile}"
        f"_G{fmt_number(gain)}"
        f"_O{fmt_number(offset)}"
        f"_B{fmt_number(xbin)}x{fmt_number(ybin)}"
        f"{rotation_text}_Probe"
    )

    job.find("PlaceholderFormat").text = prefix

    set_adu_flat_duration(job, profile_data, config)

    tree.write(
        PROBE_QUEUE,
        encoding="utf-8",
        xml_declaration=True,
    )

    return probe_dir


def build_production_flat_queue(
    session,
    profile,
    gain,
    offset,
    xbin,
    ybin,
    rotsteps,
    exposure,
    profile_data,
    config,
    geometry,
):
    tree = ET.parse(TEMPLATE)
    root = tree.getroot()
    job = root.find("Job")

    if job is None:
        raise RuntimeError("Template contains no Job element.")

    job.find("Count").text = str(
        config["frames"]["flats_per_group"]
    )

    target_name = job.find("TargetName")
    if target_name is not None:
        target_name.text = "FlatCalibration"

    apply_frame(job, geometry)
    apply_common_job_settings(
        job,
        gain,
        offset,
        xbin,
        ybin,
    )

    group_root = build_group_root(
        config,
        session,
        profile,
        rotsteps,
    )

    flat_dir = group_root / "flats"
    flat_dir.mkdir(parents=True, exist_ok=True)

    job.find("FITSDirectory").text = str(flat_dir)

    rotation_text = ""
    if rotsteps is not None:
        rotation_text = f"_R{fmt_number(rotsteps)}"

    prefix = (
        f"/{session}_{profile}"
        f"_G{fmt_number(gain)}"
        f"_O{fmt_number(offset)}"
        f"_B{fmt_number(xbin)}x{fmt_number(ybin)}"
        f"{rotation_text}_Flat"
    )

    job.find("PlaceholderFormat").text = prefix

    # Ekos may reach the level by panel brightness, which it restores after each
    # job. A fixed exposure would then miss the level that the probe found.
    job.find("Exposure").text = f"{float(exposure):.7f}"
    set_adu_flat_duration(job, profile_data, config)

    tree.write(
        EXEC_QUEUE,
        encoding="utf-8",
        xml_declaration=True,
    )

    return flat_dir


def build_darkflat_queue(
    session,
    profile,
    gain,
    offset,
    xbin,
    ybin,
    rotsteps,
    exposure,
    config,
    geometry,
):
    tree = ET.parse(TEMPLATE)
    root = tree.getroot()
    job = root.find("Job")

    if job is None:
        raise RuntimeError("Template contains no Job element.")

    type_node = job.find("Type")
    type_node.text = "Dark"

    job.find("Count").text = str(
        config["frames"]["flats_per_group"]
    )

    target_name = job.find("TargetName")
    if target_name is not None:
        target_name.text = "FlatCalibration"

    apply_frame(job, geometry)
    apply_common_job_settings(
        job,
        gain,
        offset,
        xbin,
        ybin,
    )

    group_root = build_group_root(
        config,
        session,
        profile,
        rotsteps,
    )

    dark_dir = group_root / "darkflats"
    dark_dir.mkdir(parents=True, exist_ok=True)

    job.find("FITSDirectory").text = str(dark_dir)

    rotation_text = ""
    if rotsteps is not None:
        rotation_text = f"_R{fmt_number(rotsteps)}"

    prefix = (
        f"/{session}_{profile}"
        f"_G{fmt_number(gain)}"
        f"_O{fmt_number(offset)}"
        f"_B{fmt_number(xbin)}x{fmt_number(ybin)}"
        f"{rotation_text}_DarkFlat"
    )

    job.find("PlaceholderFormat").text = prefix

    set_manual_flat_duration(
        job,
        exposure,
        dark=True,
    )

    tree.write(
        DARKFLAT_QUEUE,
        encoding="utf-8",
        xml_declaration=True,
    )

    return dark_dir


def capture_property(name):
    reply = run(["gdbus", "call", "--session", "--dest", get_kstars_dest(),
                 "--object-path", CAPTURE_PATH, "--method",
                 "org.freedesktop.DBus.Properties.Get", CAPTURE_IFACE, name])
    match = re.fullmatch(r"\(<(.+)>,\)", reply.strip())
    if not match:
        raise RuntimeError(f"Cannot read Capture {name}")
    return ast.literal_eval(match[1])


def value(method, *args):
    try:
        (result,) = ast.literal_eval(dbus(method, *args))
    except (ValueError, SyntaxError, TypeError) as exc:
        raise RuntimeError(f"Invalid Capture reply for {method}") from exc
    return result


def binding(camera, train):
    if (not camera or not train or
            value("findCameraPosition", train, "false") != 0 or
            value("mainCameraDeviceName") != camera or
            capture_property("camera") != camera or
            capture_property("opticalTrain") != train):
        raise RuntimeError("Capture lead camera or train mismatch")


def check_capture(camera, train, loaded=False):
    if value("getSequenceQueueStatus") not in ("Idle", "Complete", "Invalid"):
        raise RuntimeError("Capture busy or interrupted")
    if get_kstars_dest() != discover_kstars_capture_dest():
        raise RuntimeError("Capture service changed")
    binding(camera, train)
    key = camera + ".CCD_EXPOSURE._STATE"
    state = set(indi_get(key).strip().splitlines())
    status = value("getSequenceQueueStatus")
    count = value("getJobCount")
    ready = (status == "Idle" and count == 1) if loaded else (
        status == "Complete" or (status in ("Idle", "Invalid") and count == 0))
    if (not ready or value("getActiveJobID") != -1 or
            state not in ({key+"=Ok"}, {key+"=Idle"})):
        raise RuntimeError(f"Capture unavailable ({status}, {count} jobs, {state})")


def verify_job(claim):
    camera, train, fields = claim
    binding(camera, train)
    for method, expected in fields.items():
        args = (0,) if method in ("getJobFrameType", "getJobImageCount", "getJobExposureDuration") else ()
        actual = value(method, *args)
        if actual != expected:
            raise RuntimeError(f"Capture {method} expected {expected!r}, got {actual!r}")


def load_queue(queue_path, queue_name, camera, train=None):
    train = train or TRAIN
    jobs = ET.parse(queue_path).findall("Job")
    if len(jobs) != 1 or jobs[0].findtext("Type") not in ("Dark", "Flat"):
        raise RuntimeError("Expected one calibration job")
    job = jobs[0]
    fields = dict(getJobCount=1, getJobFrameType=2 if job.findtext("Type") == "Dark" else 3,
                  getJobImageCount=int(job.findtext("Count")),
                  getPicturesDirectory=job.findtext("FITSDirectory"),
                  getJobPlaceholderFormat=job.findtext("PlaceholderFormat"))
    if job.findtext("Calibration/FlatDuration/Type") != "ADU":
        fields["getJobExposureDuration"] = float(job.findtext("Exposure"))
    claim = camera, train, fields
    check_capture(camera, train)
    if dbus("loadSequenceQueue", str(queue_path.resolve()), train, "true", queue_name).strip() != "(true,)":
        raise RuntimeError("Capture refused calibration queue")
    verify_job(claim)
    return claim


def start_verified(claim):
    camera, train, _ = claim
    verify_job(claim)
    check_capture(camera, train, loaded=True)
    if value("start", "") != train:
        raise RuntimeError("Capture did not start on expected train")


PANEL_POLL_SECONDS = 10


def panel_brightness():
    """The panel's brightness now, or None. It is only reported, so it never raises and
    never waits long: the loop that calls it watches the capture."""
    try:
        command = fc.indi_command(
            "indi_getprop", f"{FLAT_DEVICE}.FLAT_LIGHT_INTENSITY.FLAT_LIGHT_INTENSITY_VALUE")
        command[1:1] = ["-t", "1"]
        result = subprocess.run(command, text=True, capture_output=True, timeout=3)
        return float(result.stdout.strip().rsplit("=", 1)[1])
    except (IndexError, ValueError, OSError, subprocess.SubprocessError):
        return None


def wait_for_completion(claim, timeout=1800, seen=None):
    """seen, if given, collects each new panel brightness while the job runs: KStars
    changes it to reach the level and puts the first one back when the job ends."""
    deadline = time.monotonic() + timeout
    next_poll = time.monotonic()
    while time.monotonic() < deadline:
        status = value("getSequenceQueueStatus")
        if seen is not None and time.monotonic() >= next_poll:
            next_poll = time.monotonic() + PANEL_POLL_SECONDS
            brightness = panel_brightness()
            if brightness is not None and (not seen or seen[-1] != brightness):
                seen.append(brightness)
        if status == "Complete":
            verify_job(claim)
            check_capture(*claim[:2])
            return
        if status not in ("Idle", "Running", "Progress", "Waiting", "Paused", "Suspended"):
            raise RuntimeError(f"Capture failed or unknown status {status}")
        time.sleep(2)
    raise RuntimeError("Capture timeout. Inspect active queue before retry.")


def verify_batch(directory, count, started, geometry, session, profile, dark, exposure=None):
    paths = sorted(directory.glob("*.fits"))
    if directory.is_symlink() or len(paths) != count:
        raise RuntimeError(f"Expected exactly {count} new frames in {directory}")
    if any(p.stat().st_mtime < started - 1 for p in paths):
        raise RuntimeError(f"Stale calibration files in {directory}")
    times = fc.validate_and_stamp(paths, geometry, session, profile, dark, exposure)
    return paths, times


def median_level(path):
    return float(np.median(fits.getdata(path, memmap=False)))


def verify_production_flats(geometry, flat_dir, profile, count, started, session, probe_file):
    """The flats must share one exposure and the level of the probe."""
    paths, times = verify_batch(flat_dir, count, started, geometry, session, profile, False)
    if len(set(times)) != 1:
        raise RuntimeError(f"Flats have different exposures: {sorted(set(times))}")
    probe = median_level(probe_file)
    for path in paths:
        level = median_level(path)
        # Two levels that Ekos accepts at a tolerance of 5% can be 10.5% apart.
        if abs(level - probe) > 0.12 * probe:
            raise RuntimeError(f"Flat level {level:.0f} is too far from the probe's {probe:.0f}: {path}")
    return paths, times[0]


def read_probe_result(geometry, probe_dir, started, profile, session):
    paths, times = verify_batch(probe_dir, 1, started, geometry, session, profile, False)
    print(f"Probe verified: {paths[0].name} ({times[0]:.7f} s)")
    return paths[0], times[0]


def measure_levels(paths, bits, target, tolerance_fraction, label, limits=None):
    """Measure frames for the report. A frame that cannot be measured is reported, never fatal."""
    frames, warnings = [], []
    for number, path in enumerate(paths, 1):
        name = label if len(paths) == 1 else f"{label} {number}"
        try:
            levels = flat_levels.measure(path, bits)
        except Exception as error:      # the report must not end a run that produced its frames
            warnings.append(f"{name}: levels not measured: {error}")
            continue
        frames.append(levels)
        if target is not None:
            warnings.extend(flat_levels.judge_frame(levels, target, tolerance_fraction, name, limits))
    return frames, warnings


def report_warnings(warnings):
    for warning in warnings:
        print(f"WARNING: {warning}")


def write_run_manifest(
    geometry,
    group_root,
    session,
    profile,
    camera,
    gain,
    offset,
    xbin,
    ybin,
    rotsteps,
    brightness,
    exposure,
    flat_files,
    darkflat_files,
    levels=None,
):
    manifest = {
        "edge_check": 1,
        "geometry": geometry,
        "session": session,
        "profile": profile,
        "camera": camera,
        "gain": gain,
        "offset": offset,
        "binning": {
            "x": xbin,
            "y": ybin,
        },
        "rotsteps": rotsteps,
        "brightness": brightness,
        "exposure": exposure,
        "status": "complete",
        "flats": [
            str(path)
            for path in flat_files
        ],
        "darkflats": [
            str(path)
            for path in darkflat_files
        ],
    }

    if levels is not None:
        manifest["levels"] = levels

    manifest_path = (
        group_root
        / "manifest.json"
    )

    try:
        with manifest_path.open("x") as stream:
            json.dump(manifest, stream, indent=2, sort_keys=True)
            stream.write("\n")
    except FileExistsError as exc:
        raise RuntimeError(f"Refusing to replace {manifest_path}") from exc

    print(
        f"Manifest written: {manifest_path}"
    )


def verify_new_darkflats(geometry, dark_dir, count, started, session, expected_exposure,
                         profile=None):
    return verify_batch(dark_dir, count, started, geometry, session, profile, True,
                        expected_exposure)[0]


def verify_new_flats(geometry, flat_dir, profile, count, started, session, expected_exposure=None):
    return verify_batch(flat_dir, count, started, geometry, session, profile, False,
                        expected_exposure)[0]


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--session",
        required=True,
    )

    parser.add_argument(
        "--profile",
        required=True,
    )

    parser.add_argument(
        "--rotsteps",
        type=float,
        default=None,
        help=(
            "Select a specific ROTSTEPS calibration group. "
            "Omit for groups without ROTSTEPS metadata."
        ),
    )

    parser.add_argument(
        "--yes",
        action="store_true",
        help="Skip interactive confirmation.",
    )

    parser.add_argument(
        "--rotator-only",
        action="store_true",
        help=(
            "Move and verify the rotator for the selected "
            "light group, then exit without capturing."
        ),
    )

    args = parser.parse_args()
    with fc.capture_lock():
        execute(args)


def execute(args):

    config = load_json(CONFIG)

    configure_runtime(
        config
    )

    profiles = load_json(PROFILES)

    if args.profile not in profiles:
        raise RuntimeError(
            f"No calibrated profile exists for "
            f"{args.profile!r}."
        )

    groups = fc.find_session_groups(
        PICTURES,
        args.session,
        use_rotsteps=config[
            "capabilities"
        ].get(
            "use_rotsteps_if_present",
            True,
        ),
    )

    profile_matches = [
        (key, paths)
        for key, paths in groups.items()
        if key[0] == args.profile
    ]

    if args.rotsteps is None:
        matches = [
            (key, paths)
            for key, paths in profile_matches
            if key[6] is None
        ]
    else:
        matches = [
            (key, paths)
            for key, paths in profile_matches
            if (
                key[6] is not None
                and abs(
                    float(key[6])
                    - float(args.rotsteps)
                ) < 1e-6
            )
        ]

    if not matches:
        rotation_text = (
            str(args.rotsteps)
            if args.rotsteps is not None
            else "none"
        )

        raise RuntimeError(
            f"No lights found for session "
            f"{args.session}, profile "
            f"{args.profile}, ROTSTEPS="
            f"{rotation_text}."
        )

    if len(matches) != 1:
        raise RuntimeError(
            f"Profile {args.profile} resolves "
            f"to {len(matches)} groups. "
            "Single-group executor refuses "
            "to guess."
        )

    key, lights = matches[0]
    geometry = fc.frame_geometry(fits.getheader(lights[0]))

    (
        profile,
        camera,
        gain,
        offset,
        xbin,
        ybin,
        rotsteps,
    ) = key

    rotatang = fc.group_rotatang(
        lights
    )

    rotsteps_rounded = (
        rotsteps is not None
        and fc.group_rotsteps_rounded(lights)
    )

    profile_data = profiles[profile]

    print()
    print("=" * 72)
    print("SUPERVISED FLAT EXECUTION")
    print("=" * 72)
    print(f"Session:       {args.session}")
    print(f"Profile:       {profile}")
    print(f"Camera:        {camera}")
    print(f"Gain:          {gain}")
    print(f"Offset:        {offset}")
    print(f"Binning:       {xbin}x{ybin}")
    print(
        "ROTSTEPS:      "
        + (
            str(rotsteps)
            if rotsteps is not None
            else "ignored"
        )
        + (" (rounded in the lights; never used as a target)" if rotsteps_rounded else "")
    )
    print(
        "ROTATANG:      "
        + (
            str(rotatang)
            if rotatang is not None
            else "unavailable"
        )
    )
    print(f"Matching lights: {len(lights)}")
    print(
        f"Brightness:    "
        f"{profile_data['brightness']}"
    )
    print(
        f"Target ADU:    "
        f"{profile_data['target_adu']}"
    )
    print(
        f"Flat count:    "
        f"{config['frames']['flats_per_group']}"
    )
    print()

    if not args.rotator_only:
        require_unused_group(build_group_root(config, args.session, profile, rotsteps))

    probe_dir = build_probe_queue(
        geometry=geometry,
        session=args.session,
        profile=profile,
        gain=gain,
        offset=offset,
        xbin=xbin,
        ybin=ybin,
        rotsteps=rotsteps,
        profile_data=profile_data,
        config=config,
    )

    print(
        f"Probe queue:     {PROBE_QUEUE}"
    )
    print(
        f"Probe output:    {probe_dir}"
    )
    print()

    if args.rotator_only:
        move_rotator_to_light_state(
            camera,
            rotsteps,
            rotatang,
            rounded=rotsteps_rounded,
            light_angles=fc.group_light_angles(lights) if rotsteps_rounded else None,
        )

        print()
        print("=" * 72)
        print("ROTATOR TEST COMPLETE")
        print("=" * 72)
        print("No flats were captured.")
        print("=" * 72)
        return

    if not args.yes:
        answer = input(
            "Run this calibration group? "
            "Type YES to continue: "
        )

        if answer != "YES":
            print("Cancelled.")
            return

    check_capture(camera, TRAIN)
    # For a manual-filter system this pauses until the
    # user changes/confirms the requested filter in INDI.
    wait_for_manual_filter(
        profile
    )

    move_rotator_to_light_state(
        camera,
        rotsteps,
        rotatang,
        rounded=rotsteps_rounded,
        light_angles=fc.group_light_angles(lights) if rotsteps_rounded else None,
    )

    ensure_cover_closed()

    set_brightness(
        int(profile_data["brightness"])
    )

    # What the level report needs. It only reports: see flat_levels.py.
    bits = int(profile_data.get("camera_bits", 14))
    target = float(profile_data["target_adu"])
    tolerance_fraction = float(config["flat_target"]["tolerance_fraction"])
    limits = flat_levels.limits(config.get("level_report"))
    probe_brightness, flat_brightness = [], []
    probe_levels, flat_levels_found, dark_levels, level_warnings = [], [], [], []

    # ------------------------------------------------------------
    # Phase 1: one ADU-controlled probe
    # ------------------------------------------------------------

    print()
    print("=" * 72)
    print("PHASE 1: ADU PROBE")
    print("=" * 72)

    light_on()

    try:
        claim = load_queue(
            PROBE_QUEUE,
            "FlatProbe",
            camera,
        )

        probe_started = time.time()

        start_verified(claim)
        wait_for_completion(claim, seen=probe_brightness)

        probe_file, exposure = (
            read_probe_result(
                geometry,
                probe_dir,
                probe_started,
                profile,
                args.session,
            )
        )

        probe_levels, level_warnings = measure_levels(
            [probe_file], bits, target, tolerance_fraction, "probe", limits)
        for levels in probe_levels:
            print(flat_levels.describe(levels, target, "Probe"))
        report_warnings(level_warnings)

        # ------------------------------------------------------------
        # Phase 2: production flats at FIXED probe exposure
        # ------------------------------------------------------------

        flat_dir = build_production_flat_queue(
            geometry=geometry,
            session=args.session,
            profile=profile,
            gain=gain,
            offset=offset,
            xbin=xbin,
            ybin=ybin,
            rotsteps=rotsteps,
            exposure=exposure,
            profile_data=profile_data,
            config=config,
        )

        print()
        print("=" * 72)
        print("PHASE 2: FLATS AT THE TARGET LEVEL")
        print("=" * 72)
        print(
            f"Exposure: {exposure:.7f} s"
        )
        print(
            f"Output:   {flat_dir}"
        )

        claim = load_queue(
            EXEC_QUEUE,
            "FlatProduction",
            camera,
        )

        flat_started = time.time()

        start_verified(claim)
        wait_for_completion(claim, seen=flat_brightness)

        flat_files, exposure = verify_production_flats(
            geometry,
            flat_dir,
            profile,
            config["frames"][
                "flats_per_group"
            ],
            flat_started,
            args.session,
            probe_file,
        )

        flat_levels_found, warnings = measure_levels(
            flat_files, bits, target, tolerance_fraction, "flat", limits)
        level_warnings.extend(warnings)
        report_warnings(warnings)

    finally:
        light_off()

    # ------------------------------------------------------------
    darkflat_files = []
    # Phase 3: matching dark-flats
    # ------------------------------------------------------------

    if config[
        "frames"
    ].get(
        "darkflats_enabled",
        True
    ):
        dark_dir = build_darkflat_queue(
            geometry=geometry,
            session=args.session,
            profile=profile,
            gain=gain,
            offset=offset,
            xbin=xbin,
            ybin=ybin,
            rotsteps=rotsteps,
            exposure=exposure,
            config=config,
        )

        print()
        print("=" * 72)
        print("PHASE 3: MATCHING DARK-FLATS")
        print("=" * 72)
        print(
            f"Exposure: {exposure:.7f} s"
        )
        print(
            f"Output:   {dark_dir}"
        )

        # Panel must remain off for dark-flats.
        light_off()

        claim = load_queue(
            DARKFLAT_QUEUE,
            "DarkFlatProduction",
            camera,
        )

        dark_started = time.time()

        start_verified(claim)
        wait_for_completion(claim)

        darkflat_files = verify_new_darkflats(
            geometry,
            dark_dir,
            config["frames"][
                "flats_per_group"
            ],
            dark_started,
            args.session,
            exposure,
            profile,
        )

    if darkflat_files:
        dark_levels, warnings = measure_levels(
            darkflat_files, bits, None, tolerance_fraction, "dark flat", limits)
        level_warnings.extend(warnings)
        report_warnings(warnings)
    warnings = flat_levels.judge_set(flat_levels_found, dark_levels, limits)
    level_warnings.extend(warnings)
    report_warnings(warnings)
    if flat_levels_found:
        numbers = flat_levels.summary(flat_levels_found)
        print(f"Flats: level {numbers['level_lowest']:.0f} to {numbers['level_highest']:.0f} "
              f"against target {target:.0f}, brightest colour at the centre up to "
              f"{numbers['centre_share_highest']:.1%} of full scale")
    print(f"Level report: {len(level_warnings)} warning(s). Warnings do not stop the run.")

    group_root = build_group_root(
        config,
        args.session,
        profile,
        rotsteps,
    )

    write_run_manifest(
        geometry=geometry,
        group_root=group_root,
        session=args.session,
        profile=profile,
        camera=camera,
        gain=gain,
        offset=offset,
        xbin=xbin,
        ybin=ybin,
        rotsteps=rotsteps,
        brightness=int(
            profile_data["brightness"]
        ),
        exposure=exposure,
        flat_files=flat_files,
        darkflat_files=darkflat_files,
        levels={
            "target": target,
            "tolerance_fraction": tolerance_fraction,
            "camera_bits": bits,
            "limits": limits,
            "probe": probe_levels[0] if probe_levels else None,
            "flats": flat_levels.summary(flat_levels_found),
            "darkflats": flat_levels.summary(dark_levels),
            "panel_brightness_seen": {"probe": probe_brightness, "flats": flat_brightness},
            "warnings": level_warnings,
        },
    )

    print()
    print("=" * 72)
    print("CALIBRATION GROUP COMPLETE")
    print("=" * 72)
    print(
        f"Session:  {args.session}"
    )
    print(
        f"Profile:  {profile}"
    )
    print(
        f"Exposure: {exposure:.7f} s"
    )
    print(
        f"Flats:    {flat_dir}"
    )

    if config[
        "frames"
    ].get(
        "darkflats_enabled",
        True
    ):
        print(
            f"Darkflats: {dark_dir}"
        )

    print("=" * 72)


if __name__ == "__main__":
    try:
        main()

    except RuntimeError as e:
        print()
        print("=" * 72)
        print("FLAT EXECUTION ABORTED")
        print("=" * 72)
        print(str(e).strip())
        print("=" * 72)
        raise SystemExit(2)

    except KeyboardInterrupt:
        print()
        print("Cancelled by user.")
        raise SystemExit(130)
