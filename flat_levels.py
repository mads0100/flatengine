"""Colour levels of a flat frame, measured from the raw colour cells.

KStars controls a flat by the average of the three colours after colour conversion.
With a light source that is stronger in one colour, that colour sits much higher in the
raw frame than the controlled value says. These functions read what the raw frame holds,
so that a run can report it. They change nothing and decide nothing.

The level equals what KStars measures only while KStars converts colour frames
("auto debayer" on, its default on most machines). With that switched off, KStars
compares the raw mean with the target instead, and the level warning does not apply.
"""
import numpy as np
from astropy.io import fits

# Defaults, as shares of the full scale. "level_report" in flat-config.json can replace any of them.
DEFAULTS = {
    "centre_limit": 0.85,           # brightest colour, mean of the central box
    "percentile_limit": 0.90,       # brightest colour, 99.9th percentile
    "spread_limit": 0.05,           # flats of one set, against their own middle
    "near_limit_margin": 0.00001,   # share of pixels near the limit allowed beyond the dark flats'
}
NEAR_LIMIT = 0.946          # a pixel above this share of the full scale counts as near the limit
CENTRE_BOX = 0.10           # the central box is this share of the width and of the height
CELLS = ("c00", "c01", "c10", "c11")
POSITIONS = ((0, 0), (0, 1), (1, 0), (1, 1))


def limits(settings=None):
    """The defaults, with those values replaced that the settings give as numbers between 0 and 1."""
    result = dict(DEFAULTS)
    for name, value in (settings.items() if isinstance(settings, dict) else ()):
        if name in result and isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
            result[name] = float(value)
    return result


def shifted(pattern, x_offset, y_offset):
    """The pattern as it lies on the stored pixels when the header gives an offset."""
    grid = [[pattern[0], pattern[1]], [pattern[2], pattern[3]]]
    return "".join(grid[(row + y_offset) % 2][(column + x_offset) % 2] for row, column in POSITIONS)


def measure(path, bits):
    """Return the levels of one frame as plain numbers."""
    with fits.open(path, memmap=False) as hdul:
        header = hdul[0].header
        data = np.asarray(hdul[0].data)
    if data.ndim != 2:
        raise ValueError(f"{path}: expected one image plane, found shape {data.shape}")
    full = float(2 ** bits - 1)
    pattern = str(header.get("BAYERPAT", "")).strip().upper()
    if len(pattern) != 4 or set(pattern) != set("RGB") or pattern.count("G") != 2:
        pattern = None
    if pattern is not None:
        try:
            pattern = shifted(pattern, int(header.get("XBAYROFF", 0) or 0), int(header.get("YBAYROFF", 0) or 0))
        except (TypeError, ValueError):
            pattern = None      # an unreadable offset: report the frame as a whole
    result = {
        "file": str(path),
        "pattern": pattern,
        "raw_mean": float(data.mean()),
        "near_limit_share": float(np.count_nonzero(data > NEAR_LIMIT * full) / data.size),
    }
    if pattern is None:
        planes = {"frame": data}
        result["level"] = result["raw_mean"]
    else:
        planes = {name: data[row::2, column::2] for name, (row, column) in zip(CELLS, POSITIONS)}
        means = {name: float(plane.mean()) for name, plane in planes.items()}
        colours = {colour: float(np.mean([means[name] for name, letter in zip(CELLS, pattern) if letter == colour]))
                   for colour in "RGB"}
        result["cells"] = means
        result["colours"] = colours
        # What KStars compares with the target: each colour counts once.
        result["level"] = float(np.mean(list(colours.values())))
    name = max(planes, key=lambda key: float(planes[key].mean()))
    plane = planes[name]
    rows, columns = plane.shape
    box_rows, box_columns = max(1, round(rows * CENTRE_BOX)), max(1, round(columns * CENTRE_BOX))
    top, left = (rows - box_rows) // 2, (columns - box_columns) // 2
    result["brightest"] = name if pattern is None else f"{name} ({pattern[CELLS.index(name)]})"
    result["centre_share"] = float(plane[top:top + box_rows, left:left + box_columns].mean() / full)
    result["percentile_share"] = float(np.percentile(plane, 99.9) / full)
    return result


def judge_frame(levels, target, tolerance_fraction, label, chosen=None):
    """Return the warnings for one frame. An empty list means nothing to report."""
    chosen = chosen or DEFAULTS
    warnings = []
    if abs(levels["level"] - target) > tolerance_fraction * target:
        warnings.append(f"{label}: level {levels['level']:.0f} is outside {target:.0f} "
                        f"± {tolerance_fraction * target:.0f}")
    if levels["centre_share"] > chosen["centre_limit"]:
        warnings.append(f"{label}: {levels['brightest']} is at {levels['centre_share']:.1%} of full scale "
                        f"at the frame centre, above {chosen['centre_limit']:.0%}")
    if levels["percentile_share"] >= chosen["percentile_limit"]:
        warnings.append(f"{label}: the 99.9th percentile of {levels['brightest']} is at "
                        f"{levels['percentile_share']:.1%} of full scale, not below {chosen['percentile_limit']:.0%}")
    return warnings


def judge_set(flats, darkflats, chosen=None):
    """Return the warnings that concern a whole set of flats."""
    chosen = chosen or DEFAULTS
    warnings = []
    if flats:
        values = [frame["level"] for frame in flats]
        middle = float(np.median(values))
        worst = max(values, key=lambda value: abs(value - middle))
        if abs(worst - middle) > chosen["spread_limit"] * middle:
            warnings.append(f"flats: level {worst:.0f} is more than {chosen['spread_limit']:.0%} "
                            f"from the set's middle {middle:.0f}")
        dark = max((frame["near_limit_share"] for frame in darkflats), default=None)
        bright = max(frame["near_limit_share"] for frame in flats)
        if dark is not None and bright > dark + chosen["near_limit_margin"]:
            warnings.append(f"flats: {bright:.4%} of the pixels are near the limit, more than "
                            f"the dark flats' {dark:.4%}")
    return warnings


def describe(levels, target, label):
    """One line for the run's log."""
    text = (f"{label}: level {levels['level']:.0f} against target {target:.0f} "
            f"({levels['level'] / target - 1:+.1%}), {levels['brightest']} at the centre "
            f"{levels['centre_share']:.1%} of full scale, 99.9th percentile {levels['percentile_share']:.1%}")
    if levels["pattern"] is None:
        text += ", no colour pattern in the header"
    return text


def summary(frames):
    """The numbers of a set that go into the manifest."""
    if not frames:
        return None
    return {
        "count": len(frames),
        "level_lowest": min(frame["level"] for frame in frames),
        "level_highest": max(frame["level"] for frame in frames),
        "centre_share_highest": max(frame["centre_share"] for frame in frames),
        "percentile_share_highest": max(frame["percentile_share"] for frame in frames),
        "near_limit_share_highest": max(frame["near_limit_share"] for frame in frames),
    }
