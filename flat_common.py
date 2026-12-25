#!/usr/bin/env python3

from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
import math
import re

import numpy as np
from astropy.io import fits

import os
import shutil
import tempfile


HOME = Path.home()

CONFIG_DIR = Path(
    os.environ.get(
        "FLATENGINE_CONFIG_DIR",
        HOME / ".config" / "flatengine",
    )
)

STATE_DIR = Path(
    os.environ.get(
        "FLATENGINE_STATE_DIR",
        HOME / ".local" / "state" / "flatengine",
    )
)

DATA_DIR = Path(
    os.environ.get(
        "FLATENGINE_DATA_DIR",
        HOME / ".local" / "share" / "flatengine",
    )
)

PICTURES = Path(
    os.environ.get(
        "FLATENGINE_PICTURES",
        HOME / "Pictures",
    )
)

CONFIG_FILE = CONFIG_DIR / "flat-config.json"
PROFILE_FILE = CONFIG_DIR / "flat-filters.json"

QUEUE_DIR = STATE_DIR / "queues"

TEMPLATE_FILE = (
    DATA_DIR
    / "templates"
    / "flat-calibration.esq"
)

PROBE_QUEUE = QUEUE_DIR / "flat-probe.esq"
EXEC_QUEUE = QUEUE_DIR / "flat-execute.esq"
DARKFLAT_QUEUE = QUEUE_DIR / "darkflat-execute.esq"



def indi_command(tool, argument):
    """Pass only configured endpoint options, leaving other defaults to INDI."""
    command = [tool]
    host = os.environ.get("INDI_HOST")
    port = os.environ.get("INDI_PORT")
    if host:
        command.extend(["-h", host])
    if port:
        command.extend(["-p", port])
    return [*command, argument]


def kstars_config_file():
    override = os.environ.get("FLATENGINE_KSTARSRC")
    if override:
        return Path(override).expanduser()

    base = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not base.is_absolute():
        base = Path.home() / ".config"
    return base / "kstarsrc"


def observing_session_id(date_obs):
    """
    Convert DATE-OBS into the observing-night ID.

    The observing day rolls over at local noon so frames
    captured after midnight remain associated with the
    previous evening's observing session.
    """
    dt = datetime.fromisoformat(
        str(date_obs).replace("Z", "+00:00")
    )

    return (
        dt - timedelta(hours=12)
    ).strftime("%Y%m%d")


def session_from_header(hdr):
    """
    SESSION is authoritative when present.
    DATE-OBS is the fallback for older frames.
    """
    session = hdr.get("SESSION")

    if session not in (
        None,
        "",
        "None",
    ):
        return str(session)

    date_obs = hdr.get("DATE-OBS")

    if not date_obs:
        return None

    return observing_session_id(date_obs)


def require_clean_edges(hdu):
    """Reject abrupt clipping at either edge of a 2-D calibration frame."""
    if len(hdu.shape) != 2:
        raise RuntimeError("Cannot verify edges of a non-2D calibration frame")
    height, width = hdu.shape
    depth = min(8, height // 4)
    if depth < 2 or width < 8:
        raise RuntimeError("Calibration image too small to verify edges")

    failed = []
    for start in (0, height - 2 * depth):
        block = hdu.section[start:start + 2 * depth, :].astype(float)
        if not np.isfinite(block).all():
            raise RuntimeError("Non-finite edge data")
        edge, reference = np.split(block, 2)
        if start:
            reference, edge = edge, reference
        for i, row in enumerate(edge):
            y = start + i + (depth if start else 0)
            # Compare like Bayer rows. Avoid using a hot pixel as the scale.
            interior = reference[(i + depth) % 2::2]
            center, high = np.percentile(interior, (50, 99))
            margin = max(8.0, abs(high) * 0.01)
            level = np.median(row)
            plateau = np.mean(row == level) >= 0.99
            if (plateau and level > high + margin) or (
                center > margin and level <= center * 0.01
                and np.mean(row <= center * 0.2) >= 0.99
            ):
                failed.append(y + 1)
    if failed:
        raise RuntimeError(
            "Suspect edge rows "
            f"(one-based FITS order): {sorted(failed)}"
        )


def profile_from_header(hdr):
    """
    FILTER is optional.

    Missing/blank filter state becomes NoFilter.
    """
    filt = hdr.get("FILTER")

    if filt in (
        None,
        "",
        "--",
        "None",
    ):
        return "NoFilter"

    return str(filt)


def is_light_frame(hdr):
    return (
        "light"
        in str(
            hdr.get("IMAGETYP", "")
        ).lower()
    )


def sensor_layout(hdr, height):
    """Normalize spelling and phase without ever flipping image data."""
    order = "".join(c for c in str(hdr.get("ROWORDER", "")).upper() if c not in " -_")
    order = {"TOPTOBOTTOM": "TOPDOWN", "BOTTOMTOTOP": "BOTTOMUP"}.get(order, order)
    pattern = str(hdr.get("BAYERPAT", "")).strip().upper()
    phase = []
    for key in ("XBAYROFF", "YBAYROFF"):
        value = hdr.get(key, 0)
        if str(value).strip() not in ("0", "1"):
            raise RuntimeError(f"Unsupported CFA phase {key}={value}")
        phase.append(int(value))
    if not (order or pattern or any(phase)):
        return {}
    if pattern in ("RGGB", "BGGR", "GBRG", "GRBG"):
        x, y = phase
        if order == "BOTTOMUP" and height % 2 == 0:
            y ^= 1
        pattern = "".join(pattern[i ^ x ^ (y << 1)] for i in range(4))
        return {"ROWORDER": order, "CFA": pattern}
    # Unknown mosaics must agree literally, including any reported offsets.
    return {"ROWORDER": order, "CFA": pattern, "phase": phase}


def frame_geometry(hdr):
    """Match stored dimensions and camera settings. Never infer an origin."""
    values = {k: hdr.get(k) for k in (
        "NAXIS1", "NAXIS2", "XBINNING", "YBINNING", "XORGSUBF", "YORGSUBF",
        "INSTRUME", "GAIN", "OFFSET",
    )}
    for k in ("NAXIS1", "NAXIS2", "XBINNING", "YBINNING"):
        if k.endswith("BINNING") and k not in hdr:
            values[k] = 1
        if type(values[k]) is not int or values[k] <= 0:
            raise RuntimeError(f"Invalid or missing frame geometry: {k}")
    origin = values["XORGSUBF"], values["YORGSUBF"]
    if origin != (None, None) and any(type(v) is not int or v < 0 for v in origin):
        raise RuntimeError("Incomplete or invalid subframe origin")
    values.update(sensor_layout(hdr, values["NAXIS2"]))
    return values


def require_geometry(hdr, expected):
    actual = frame_geometry(hdr)
    if actual != expected:
        raise RuntimeError(f"Frame geometry mismatch: {actual}, expected {expected}")


def flat_group_key(
    hdr,
    use_rotsteps=True,
):
    """
    Canonical calibration-group identity.

    ROTATANG deliberately does NOT participate in grouping.
    Small floating-point differences in reported angle must
    not split lights taken at the same mechanical position.
    """
    rotsteps = (
        hdr.get("ROTSTEPS")
        if use_rotsteps
        else None
    )

    return (
        profile_from_header(hdr),
        hdr.get("INSTRUME"),
        hdr.get("GAIN"),
        hdr.get("OFFSET"),
        hdr.get("XBINNING", 1),
        hdr.get("YBINNING", 1),
        rotsteps,
    )


def find_light_frames(
    pictures,
    session=None,
):
    pictures = Path(pictures)
    results = []

    for path in pictures.rglob("*.fits"):
        try:
            with fits.open(
                path,
                memmap=False,
            ) as hdul:
                hdr = hdul[0].header.copy()
        except Exception:
            continue

        if not is_light_frame(hdr):
            continue

        file_session = session_from_header(
            hdr
        )

        if file_session is None:
            continue

        if (
            session is not None
            and str(file_session)
            != str(session)
        ):
            continue

        results.append(
            (
                path,
                hdr,
                str(file_session),
            )
        )

    return results


def find_session_groups(
    pictures,
    session,
    use_rotsteps=True,
):
    groups = defaultdict(list)
    geometries = {}

    for path, hdr, _ in find_light_frames(
        pictures,
        session=session,
    ):
        key = flat_group_key(
            hdr,
            use_rotsteps=use_rotsteps,
        )

        expected = geometries.setdefault(key, frame_geometry(hdr))
        require_geometry(hdr, expected)
        groups[key].append(path)

    return groups


def _circular_mean_degrees(values):
    if not values:
        return None

    radians = [
        math.radians(
            float(value)
        )
        for value in values
    ]

    x = sum(
        math.cos(value)
        for value in radians
    )

    y = sum(
        math.sin(value)
        for value in radians
    )

    if (
        abs(x) < 1e-12
        and abs(y) < 1e-12
    ):
        return float(values[0]) % 360.0

    angle = math.degrees(
        math.atan2(y, x)
    )

    return angle % 360.0


def group_rotatang(paths):
    """
    Return one representative ROTATANG for a mechanical
    ROTSTEPS group.

    Circular mean handles the 359° / 0° boundary correctly.
    """
    values = []

    for path in paths:
        try:
            with fits.open(
                path,
                memmap=False,
            ) as hdul:
                angle = hdul[0].header.get(
                    "ROTATANG"
                )
        except Exception:
            continue

        if angle is not None:
            values.append(
                float(angle)
            )

    return _circular_mean_degrees(
        values
    )


def rotsteps_card_is_rounded(header):
    """
    True when ROTSTEPS cannot be trusted as a position.

    INDI 2.2.6 writes the step count as a number with no decimals, which
    CFITSIO saves as an exponent with one digit: -52462 becomes -5E+04.
    Below 10 steps the single digit is still exact.
    """
    if "ROTSTEPS" not in header:
        return False
    text = header.cards["ROTSTEPS"].image[10:].split("/", 1)[0].strip()
    if not re.fullmatch(r"[+-]?\dE[+-]?\d+", text):
        return False
    return abs(float(text)) >= 10


def group_rotsteps_rounded(paths):
    """True when any light of the group carries a rounded ROTSTEPS card."""
    for path in paths:
        if rotsteps_card_is_rounded(fits.getheader(path)):
            return True
    return False


def group_light_angles(paths):
    """(file name, ROTATANG or None) for every light of the group."""
    return [
        (Path(path).name, fits.getheader(path).get("ROTATANG"))
        for path in paths
    ]


def round_like_card(steps):
    """The value that the rounded card form keeps of a position."""
    return float(f"{float(steps):.0E}")


def latest_session(pictures):
    sessions = {
        session
        for _, _, session
        in find_light_frames(pictures)
    }

    if not sessions:
        return None

    return sorted(sessions)[-1]


def require_frame_type(hdr, dark, path):
    kind = " ".join(str(hdr.get("IMAGETYP", "")).casefold().split())
    allowed = {"dark", "dark frame", "dark flat", "darkflat", "dark flat frame", "darkflat frame"} if dark else {"flat", "flat frame"}
    if kind not in allowed:
        raise RuntimeError(f"Wrong IMAGETYP in {path}: {kind!r}")


def check_product(path, geometry, dark, profile, exposure=None, session=None, rotsteps=None, new=False):
    """Read-only validation shared by acquisition and manifest reuse."""
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"Missing or linked product: {path}")
    try:
        with fits.open(path, memmap=False) as hdus:
            hdu = hdus[0]
            hdr = hdu.header
            require_geometry(hdr, geometry)
            info = hdus.fileinfo(0)
            if path.stat().st_size < info["datLoc"] + info["datSpan"]:
                raise RuntimeError(f"Truncated product: {path}")
            require_frame_type(hdr, dark, path)
            actual = profile_from_header(hdr)
            if profile is not None and actual != profile and not (dark and actual == "NoFilter"):
                raise RuntimeError(f"Wrong filter in {path}: {actual}")
            if session is not None and not (new and "SESSION" not in hdr) and str(hdr.get("SESSION")) != session:
                raise RuntimeError(f"Wrong session in {path}")
            if rotsteps is not None and hdr.get("ROTSTEPS") != rotsteps:
                raise RuntimeError(f"Wrong rotation in {path}")
            seconds = float(hdr["EXPTIME"])
            if not math.isfinite(seconds) or seconds <= 0 or (
                exposure is not None and not math.isclose(seconds, exposure, rel_tol=1e-5, abs_tol=1e-6)
            ):
                raise RuntimeError(f"Invalid or mismatched exposure in {path}")
            require_clean_edges(hdu)
            return seconds
    except (KeyError, OSError, ValueError, TypeError, IndexError) as exc:
        raise RuntimeError(f"Unreadable calibration product: {path}") from exc


def validate_and_stamp(paths, geometry, session, profile, dark, exposure=None):
    """Reject an invalid batch before writing any observing-night stamps."""
    stamps = []
    times = []
    for path in paths:
        st = path.stat()
        if st.st_nlink != 1:
            raise RuntimeError(f"Refusing to modify linked image: {path}")
        stamps.append((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
        times.append(check_product(path, geometry, dark, profile, exposure, session, new=True))
    for path, identity in zip(paths, stamps):
        with os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW), "r+b") as stream:
            st = os.fstat(stream.fileno())
            if st.st_nlink != 1 or (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns) != identity:
                raise RuntimeError(f"File changed during verification: {path}")
            stamp_session(stream, path, session)
    return times


def header_has_room(header, keyword):
    """True if the keyword can be set without the header needing another 2880-byte block."""
    if keyword in header:
        return True
    cards = len(header.tostring(sep="", endcard=True, padding=False)) // 80
    return cards % 36 != 0


def stamp_session(stream, path, session):
    """Write SESSION into the primary header of the open, verified file.

    With room in the header's last block the card is written in place. A full
    header needs one more block, which moves the image data. astropy can only
    do that for a file it opened by name, so the longer file is written beside
    the original and takes its place in one step.
    """
    comment = "Observing-night session identifier"
    stream.seek(0)
    header = fits.Header.fromfile(stream)
    data_start = stream.tell()
    if header_has_room(header, "SESSION"):
        stream.seek(0)
        with fits.open(stream, mode="update", memmap=False) as hdus:
            hdus[0].header["SESSION"] = (session, comment)
        return
    header["SESSION"] = (session, comment)
    block = header.tostring(sep="", endcard=True, padding=True).encode("ascii")
    opened = os.fstat(stream.fileno())
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".stamp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            os.fchmod(out.fileno(), opened.st_mode & 0o7777)
            out.write(block)
            stream.seek(data_start)
            shutil.copyfileobj(stream, out, 1 << 20)
            out.flush()
            os.fsync(out.fileno())
        now = os.lstat(path)
        if (now.st_dev, now.st_ino) != (opened.st_dev, opened.st_ino):
            raise RuntimeError(f"File changed during verification: {path}")
        os.replace(name, path)
    except BaseException:
        try:
            os.unlink(name)
        except FileNotFoundError:
            pass
        raise
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def capture_lock():
    """Share the existing assisted lock across all Capture writers."""
    import fcntl
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock = (STATE_DIR / "assisted.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        lock.close()
        raise RuntimeError("FlatEngine Capture already in use") from exc
    return lock


def load_executor():
    import importlib.util
    EXECUTOR = Path(__file__).resolve().with_name("flats-execute.py")
    spec = importlib.util.spec_from_file_location(
        "flats_execute",
        EXECUTOR,
    )

    if spec is None or spec.loader is None:
        raise RuntimeError(
            f"Could not load executor: {EXECUTOR}"
        )

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module
