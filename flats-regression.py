#!/usr/bin/env python3

from pathlib import Path
import json
import os
import runpy
import subprocess
import sys
import tempfile

from astropy.io import fits
import numpy as np


ROOT = Path(__file__).resolve().parent

PLAN = ROOT / "flats-plan.py"
EXEC = ROOT / "flats-execute.py"
NIGHTLY = ROOT / "flats-nightly.py"

COMPLETED_SESSION = "20261003"
ROT_SESSION = "20990101"


def run(cmd, expect=0):
    print()
    print("$", " ".join(str(x) for x in cmd))

    result = subprocess.run(
        [str(x) for x in cmd],
        text=True,
        capture_output=True,
    )

    if result.stdout:
        print(result.stdout.rstrip())

    if result.stderr:
        print(result.stderr.rstrip())

    if result.returncode != expect:
        raise RuntimeError(
            f"Command returned {result.returncode}, "
            f"expected {expect}"
        )

    return result.stdout + result.stderr


def require(text, needle, label):
    if needle not in text:
        raise RuntimeError(
            f"{label} FAILED\n"
            f"Missing expected text:\n{needle}"
        )

    print(f"PASS: {label}")


def create_sessions(root):
    pictures = root / "Pictures"
    pictures.mkdir()
    config = root / "config"
    config.mkdir()
    os.environ.update(
        FLATENGINE_PICTURES=str(pictures),
        FLATENGINE_CONFIG_DIR=str(config),
        FLATENGINE_STATE_DIR=str(root / "state"),
        PYTHONPYCACHEPREFIX=str(root / "cache"),
    )
    defaults = runpy.run_path(str(ROOT / "flat-setup.py"))["DEFAULTS"]
    defaults["frames"]["flats_per_group"] = 1
    output = root / "Calibration"
    defaults["output"]["root"] = str(output)
    (config / "flat-config.json").write_text(json.dumps(defaults))

    def light(filename, session, profile, **rotation):
        header = fits.Header(dict(
            SESSION=session, IMAGETYP="Light Frame", FILTER=profile,
            INSTRUME="Synthetic", GAIN=80, OFFSET=15,
            XBINNING=1, YBINNING=1, **rotation,
        ))
        fits.PrimaryHDU(data=np.full((16, 16), 1000, dtype=np.uint16), header=header).writeto(pictures / filename)

    for profile in ("R", "G", "B"):
        light(f"{profile}.fits", COMPLETED_SESSION, profile)
        group = output / COMPLETED_SESSION / profile
        group.mkdir(parents=True)
        products = {}
        for phase, kind in (("flats", "Flat Frame"), ("darkflats", "Dark Frame")):
            (group / phase).mkdir()
            product = group / phase / "001.fits"
            with fits.open(pictures / f"{profile}.fits") as hdus:
                hdus[0].header.update(IMAGETYP=kind, EXPTIME=1.)
                hdus.writeto(product)
            products[phase] = [str(product)]
        (group / "manifest.json").write_text(json.dumps({
            **products, "exposure": 1., "camera": "Synthetic", "gain": 80, "offset": 15,
            "binning": {"x": 1, "y": 1},
            "geometry": {"NAXIS1": 16, "NAXIS2": 16, "XBINNING": 1, "YBINNING": 1,
                         "XORGSUBF": None, "YORGSUBF": None,
                         "INSTRUME": "Synthetic", "GAIN": 80, "OFFSET": 15},
            "edge_check": 1, "status": "complete", "session": COMPLETED_SESSION, "profile": profile,
        }))

    light("minus4.fits", ROT_SESSION, "L-eNh", ROTSTEPS=-4.0, ROTATANG=0.0)
    light("250.fits", ROT_SESSION, "L-eNh", ROTSTEPS=250.0, ROTATANG=359.822064)


def main():
    print("=" * 72)
    print("FLAT ENGINE REGRESSION")
    print("=" * 72)

    with tempfile.TemporaryDirectory(prefix="flatengine-") as tmp:
        create_sessions(Path(tmp))
        # ----------------------------------------------------
        # 1. Syntax checks
        # ----------------------------------------------------
        run([
            sys.executable,
            "-m",
            "py_compile",
            PLAN,
            EXEC,
            NIGHTLY,
        ])

        print("PASS: Python syntax")
        run([sys.executable, "-m", "unittest", "discover", "-s", ROOT, "-p", "test_integrity.py", "-v"])

        # ----------------------------------------------------
        # 2. Existing completed session stays idempotent
        # ----------------------------------------------------
        out = run([
            NIGHTLY,
            "--session",
            COMPLETED_SESSION,
            "--dry-run",
        ])

        require(
            out,
            "Groups to run:  0",
            "completed session has no work",
        )

        require(
            out,
            "Groups skipped: 3",
            "completed session manifests recognized",
        )

        # ----------------------------------------------------
        # 3. Planner explicit session
        # ----------------------------------------------------
        out = run([
            PLAN,
            "--session",
            COMPLETED_SESSION,
        ])

        require(
            out,
            f"Session: {COMPLETED_SESSION}",
            "planner honors explicit session",
        )

        # ----------------------------------------------------
        # 4. CLI features
        # ----------------------------------------------------
        out = run([
            EXEC,
            "--help",
        ])

        require(
            out,
            "--rotator-only",
            "executor exposes rotator-only mode",
        )

        require(
            out,
            "--rotsteps",
            "executor exposes rotsteps selector",
        )

        # ----------------------------------------------------
        # 5. Self-contained ROTSTEPS regression session
        # ----------------------------------------------------
        out = run([
            NIGHTLY,
            "--session",
            ROT_SESSION,
            "--dry-run",
        ])

        require(
            out,
            "Light groups:   2",
            "ROTSTEPS session splits into two groups",
        )

        require(
            out,
            "ROTSTEPS=-4.0",
            "negative ROTSTEPS group preserved",
        )

        require(
            out,
            "ROTSTEPS=250.0",
            "positive ROTSTEPS group preserved",
        )

        out = run([
            PLAN,
            "--session",
            ROT_SESSION,
        ])

        require(
            out,
            f"Session: {ROT_SESSION}",
            "planner sees synthetic session",
        )

        require(
            out,
            "Flat groups required: 2",
            "planner preserves two rotation groups",
        )

        require(
            out,
            "ROTSTEPS:     -4.0",
            "planner prints negative rotation",
        )

        require(
            out,
            "ROTSTEPS:     250.0",
            "planner prints positive rotation",
        )

    print()
    print("=" * 72)
    print("REGRESSION COMPLETE")
    print("=" * 72)
    print("All tested checks passed.")
    print("Synthetic regression data cleaned up.")


if __name__ == "__main__":
    try:
        main()

    except RuntimeError as e:
        print()
        print("=" * 72)
        print("REGRESSION FAILED")
        print("=" * 72)
        print(str(e))
        print("=" * 72)
        raise SystemExit(2)
