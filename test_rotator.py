#!/usr/bin/env python3
"""The rotator step: no command when in position, never a move to a rounded ROTSTEPS.

INDI 2.2.6 saves the rotator position with one digit: -52462 steps is
written as ROTSTEPS = -5E+04. The cards below are what CFITSIO writes.
"""
import runpy
import tempfile
import unittest
from pathlib import Path

import numpy as np
from astropy.io import fits

import flat_common as fc

ROOT = Path(__file__).resolve().parent
ROUNDED = "ROTSTEPS=               -5E+04 / Rotator absolute position in steps"
INTEGER = "ROTSTEPS=               -52462 / Rotator absolute position in steps"


def header(card):
    return fits.Header([fits.Card.fromstring(card)])


class RoundedCard(unittest.TestCase):
    def test_exponent_with_one_digit_is_rounded(self):
        self.assertTrue(fc.rotsteps_card_is_rounded(header(ROUNDED)))
        self.assertEqual(header(ROUNDED)["ROTSTEPS"], -50000.0)

    def test_other_forms_are_trusted(self):
        for card in (
            INTEGER,
            "ROTSTEPS=             -52462.0 / written by a test",
            "ROTSTEPS=                5E+00 / under ten the one digit is exact",
            "ROTSTEPS=                0E+00 / zero",
            "ROTSTEPS=           -5.2462E+4 / every digit kept",
        ):
            self.assertFalse(fc.rotsteps_card_is_rounded(header(card)), card)
        self.assertFalse(fc.rotsteps_card_is_rounded(fits.Header()))

    def test_survives_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, card, expected in (("r.fits", ROUNDED, True), ("i.fits", INTEGER, False)):
                path = Path(tmp) / name
                hdu = fits.PrimaryHDU(np.zeros((2, 2), dtype=np.uint16))
                hdu.header.append(fits.Card.fromstring(card))
                hdu.writeto(path)
                self.assertEqual(fc.group_rotsteps_rounded([path]), expected)

    def test_round_like_card(self):
        self.assertEqual(fc.round_like_card(-52462), -50000.0)
        self.assertEqual(fc.round_like_card(-55001), -60000.0)
        self.assertEqual(fc.round_like_card(1405), 1000.0)


class RotatorStep(unittest.TestCase):
    """1405 steps per degree: -52462 steps is 37.34 degrees."""

    def setUp(self):
        self.ex = runpy.run_path(str(ROOT / "flats-execute.py"))
        self.sent = []
        self.steps = -52462.0
        self.angle = 37.34
        g = self.ex["move_rotator_to_light_state"].__globals__
        g["get_active_rotator"] = lambda camera: "Rotator"
        g["get_rotator_position"] = lambda device: self.steps
        g["get_rotator_angle"] = lambda device: self.angle
        g["get_rotator_state"] = lambda device: "Ok"
        g["get_kstars_rotator_threshold"] = lambda: (30.0, "test")
        g["indi_set"] = self.send
        g["print"] = lambda *a, **k: None

    def send(self, expression):
        self.sent.append(expression)
        self.steps = float(expression.split("=")[1])
        self.angle = (self.steps / -1405.0) % 360.0

    def move(self, rotsteps, rotatang, rounded=False):
        self.ex["move_rotator_to_light_state"]("Camera", rotsteps, rotatang, rounded=rounded)

    def test_rounded_and_in_place_sends_nothing(self):
        self.move(-50000.0, 37.34, rounded=True)
        self.assertEqual(self.sent, [])

    def test_rounded_never_moves(self):
        for steps, angle in ((-50000.0, 35.587), (-48000.0, 34.164), (-54900.0, 39.075)):
            self.steps, self.angle = steps, angle
            with self.assertRaisesRegex(RuntimeError, "ROTATOR NOT MOVED"):
                self.move(-50000.0, 37.34, rounded=True)
        self.assertEqual(self.sent, [])

    def test_rounded_needs_an_angle_to_compare(self):
        with self.assertRaisesRegex(RuntimeError, "ROTATOR NOT MOVED"):
            self.move(-50000.0, None, rounded=True)
        self.angle = None
        with self.assertRaisesRegex(RuntimeError, "ROTATOR NOT MOVED"):
            self.move(-50000.0, 37.34, rounded=True)
        self.assertEqual(self.sent, [])

    def test_exact_and_in_place_sends_nothing(self):
        self.move(-52462, 37.34)
        self.assertEqual(self.sent, [])

    def test_exact_and_elsewhere_moves_as_before(self):
        self.steps, self.angle = -50000.0, 35.587
        self.move(-52462, 37.34)
        self.assertEqual(self.sent, ["Rotator.ABS_ROTATOR_POSITION.ROTATOR_ABSOLUTE_POSITION=-52462"])

    def test_in_place_still_checks_the_angle(self):
        self.angle = 90.0
        with self.assertRaisesRegex(RuntimeError, "ROTATOR VERIFICATION FAILED"):
            self.move(-52462, 37.34)
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
