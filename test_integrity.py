"""Exercise production validators with disposable FITS and actual manifest paths."""
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from astropy.io import fits
import flat_common as fc

ROOT = Path(__file__).resolve().parent


class Products(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.ex = runpy.run_path(str(ROOT / 'flats-execute.py'))
        self.night = runpy.run_path(str(ROOT / 'flats-nightly.py'))
        self.config = self.base / 'config.json'
        self.config.write_text(json.dumps({'frames': {'flats_per_group': 2, 'darkflats_enabled': True}}))
        cfg = patch.object(fc, 'CONFIG_FILE', self.config)
        cfg.start()
        self.addCleanup(cfg.stop)
        self.manifest = self.base / 'manifest.json'
        self.data = dict(status='complete', session='20990101', profile='R', edge_check=1,
                         camera='Sim', gain=80, offset=15, exposure=1, binning={'x': 1, 'y': 1},
                         rotsteps=None)
        for group, kind in [('flats', 'Flat Frame'), ('darkflats', 'Dark Frame')]:
            folder = self.base / group
            folder.mkdir()
            self.data[group] = [str(folder / f'{i}.fits') for i in range(2)]
            for f in self.data[group]:
                self.image(f, kind)
        self.geo = fc.frame_geometry(fits.getheader(self.data['flats'][0]))
        self.data['geometry'] = self.geo

    def image(self, path, kind):
        hdr = fits.Header(dict(INSTRUME='Sim', FILTER='R', EXPTIME=1., SESSION='20990101',
                               GAIN=80, OFFSET=15, IMAGETYP=kind))
        fits.PrimaryHDU(np.full((32, 32), 1000, dtype=np.uint16), header=hdr).writeto(path)

    def check(self):
        self.manifest.write_text(json.dumps(self.data))
        return self.night['manifest_complete'](self.geo, self.manifest, '20990101', 'R', None)


class Integrity(Products):
    def test_valid(self):
        self.assertTrue(self.check())

    def test_bad_membership(self):
        for group in ('flats', 'darkflats'):
            original = self.data[group]
            for variant in ('missing', 'duplicate', 'short', 'escaped', 'empty'):
                with self.subTest(group=group, variant=variant):
                    other = 'darkflats' if group == 'flats' else 'flats'
                    self.data[group] = dict(missing=[original[0], original[1]+'x'],
                                            duplicate=[original[0]]*2, short=original[:1],
                                            escaped=self.data[other], empty=[])[variant]
                    with self.assertRaises(RuntimeError):
                        self.check()
                    self.data[group] = original

    def test_broken_product(self):
        for group in ('flats', 'darkflats'):
            p = Path(self.data[group][1])
            before = p.read_bytes()
            for field, value in [('SESSION', 'old'), ('GAIN', 1), ('EXPTIME', 2.),
                                 ('FILTER', 'B'), ('IMAGETYP', 'Light Frame'), ('truncated', None)]:
                with self.subTest(group=group, field=field):
                    if field == 'truncated':
                        p.write_bytes(before[:3000])
                    else:
                        fits.setval(p, field, value=value)
                    changed = p.read_bytes()
                    with self.assertRaises(RuntimeError):
                        self.check()
                    self.assertEqual(p.read_bytes(), changed)
                p.write_bytes(before)

    def test_unlisted(self):
        self.image(self.base/'flats'/'extra.fits', 'Flat Frame')
        with self.assertRaises(RuntimeError):
            self.check()

    def test_link(self):
        path = Path(self.data['flats'][0])
        target = self.base/'elsewhere'
        path.rename(target)
        path.symlink_to(target)
        with self.assertRaises(RuntimeError):
            self.check()

    def test_disabled_darkflats(self):
        self.config.write_text(json.dumps({'frames': {'flats_per_group': 2, 'darkflats_enabled': False}}))
        self.data['darkflats'] = []
        (self.base/'darkflats').rename(self.base/'other')
        self.assertTrue(self.check())

    def test_duplicate_inode(self):
        first, second = map(Path, self.data['flats'])
        second.rename(self.base/'other')
        second.hardlink_to(first)
        with self.assertRaises(RuntimeError):
            self.check()


class Classification(Products):
    def test_new_flat_set(self):
        for wrong in ('Light Frame', 'Bias Frame', 'Dark Frame', 'Flat Dark', 'Flatulent', ''):
            with self.subTest(kind=wrong):
                files = list(map(Path, self.data['flats']))
                for p in files:
                    if 'SESSION' in fits.getheader(p):
                        fits.delval(p, 'SESSION')
                fits.setval(files[1], 'IMAGETYP', value=wrong)
                before = [p.read_bytes() for p in files]
                with self.assertRaises(RuntimeError):
                    self.ex['verify_new_flats'](self.geo, files[0].parent, 'R', 2, 0, '20990101')
                self.assertEqual(before, [p.read_bytes() for p in files])

    def test_dark_substring(self):
        folder = self.base/'darkflats'
        fits.setval(folder/'1.fits', 'IMAGETYP', value='not dark')
        with self.assertRaises(RuntimeError):
            self.ex['verify_new_darkflats'](self.geo, folder, 2, 0, '20990101', 1.)

    def test_probe_type(self):
        folder = self.base/'probe'
        folder.mkdir()
        self.image(folder/'probe.fits', 'Dark Frame')
        with self.assertRaises(RuntimeError):
            self.ex['read_probe_result'](self.geo, folder, 0, 'R', '20990101')

    def test_stale_session(self):
        fits.setval(self.base/'flats/1.fits', 'SESSION', value='19990101')
        with self.assertRaises(RuntimeError):
            self.ex['verify_new_flats'](self.geo, self.base/'flats', 'R', 2, 0, '20990101')

    def test_new_products(self):
        for p in self.data['flats']:
            fits.delval(p, 'SESSION')
        files = self.ex['verify_new_flats'](self.geo, self.base/'flats', 'R', 2, 0, '20990101')
        self.assertEqual([fits.getval(p, 'SESSION') for p in files], ['20990101']*2)
