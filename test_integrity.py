"""Exercise production validators with disposable FITS and actual manifest paths."""
import json
import os
import runpy
import tempfile
import unittest
import xml.etree.ElementTree as ET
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
    def test_added_hardlink_before_session_stamp(self):
        paths = list(map(Path, self.data['flats']))
        for path in paths:
            fits.delval(path, 'SESSION')
        alias = self.base / 'other.fits'
        original = fc.check_product

        def link_after_check(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if path == paths[-1]:
                os.link(paths[0], alias)
            return result

        with patch.object(fc, 'check_product', link_after_check):
            with self.assertRaises(RuntimeError):
                fc.validate_and_stamp(paths, self.geo, '20990101', 'R', False)
        self.assertTrue(alias.samefile(paths[0]))
        self.assertNotIn('SESSION', fits.getheader(alias))

    def fill_header(self, path, cards):
        """Pad the header to the given number of 80-byte cards, END included."""
        with fits.open(path, mode='update') as hdus:
            header = hdus[0].header
            header.remove('SESSION', ignore_missing=True)
            while len(header.tostring(sep='', endcard=True, padding=False)) // 80 < cards:
                header[f'PAD{len(header):04d}'] = len(header)
        self.assertEqual(os.path.getsize(path) % 2880, 0)
        return fits.getdata(path).copy(), fits.getheader(path).copy()

    def test_stamp_with_any_header_fill(self):
        # 36 and 72 cards fill the last 2880-byte header block exactly, so the
        # stamp needs a new block and the image data has to move.
        paths = list(map(Path, self.data['flats']))
        for cards in (34, 35, 36, 37, 71, 72, 73):
            with self.subTest(cards=cards):
                before = [self.fill_header(p, cards) for p in paths]
                sizes = [p.stat().st_size for p in paths]
                modes = [p.stat().st_mode for p in paths]
                fc.validate_and_stamp(paths, self.geo, '20990101', 'R', False)
                grown = 2880 if cards % 36 == 0 else 0
                for path, (data, header), size, mode in zip(paths, before, sizes, modes):
                    with fits.open(path) as hdus:
                        hdus.verify('exception')
                        self.assertEqual(hdus[0].header['SESSION'], '20990101')
                        np.testing.assert_array_equal(hdus[0].data, data)
                        for key in header:
                            self.assertEqual(hdus[0].header[key], header[key])
                    self.assertEqual(path.stat().st_size, size + grown)
                    self.assertEqual(path.stat().st_mode, mode)
                    self.assertEqual(path.stat().st_nlink, 1)
                self.assertEqual(sorted(p.name for p in paths[0].parent.iterdir()), ['0.fits', '1.fits'])
                self.assertTrue(self.check())

    def test_full_header_stamp_twice(self):
        paths = list(map(Path, self.data['flats']))
        for path in paths:
            self.fill_header(path, 36)
        fc.validate_and_stamp(paths, self.geo, '20990101', 'R', False)
        sizes = [p.stat().st_size for p in paths]
        fc.validate_and_stamp(paths, self.geo, '20990101', 'R', False)
        self.assertEqual([p.stat().st_size for p in paths], sizes)

    def test_full_header_swapped_file_is_refused(self):
        paths = list(map(Path, self.data['flats']))
        for path in paths:
            self.fill_header(path, 36)
        target = paths[0]
        moved = self.base / 'moved.fits'
        original = fc.shutil.copyfileobj

        def swap_during_copy(*args, **kwargs):
            original(*args, **kwargs)
            os.rename(target, moved)
            self.image(target, 'Flat Frame')

        with patch.object(fc.shutil, 'copyfileobj', swap_during_copy):
            with self.assertRaises(RuntimeError):
                fc.validate_and_stamp(paths, self.geo, '20990101', 'R', False)
        self.assertNotIn('SESSION', fits.getheader(moved))
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ['0.fits', '1.fits'])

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

    def test_production_level_and_exposure(self):
        flats = list(map(Path, self.data['flats']))
        probe = self.base/'probe.fits'
        self.image(probe, 'Flat Frame')

        def verify():
            return self.ex['verify_production_flats'](self.geo, self.base/'flats', 'R', 2, 0, '20990101', probe)
        self.assertEqual(verify(), (flats, 1.0))
        for level in (1090, 910):
            fits.update(flats[1], np.full((32, 32), level, dtype=np.uint16), fits.getheader(flats[1]), 0)
            verify()
        for level in (1267, 700):     # 1267 is what a lost panel brightness gave: 41509 for a probe of 32867
            fits.update(flats[1], np.full((32, 32), level, dtype=np.uint16), fits.getheader(flats[1]), 0)
            with self.assertRaisesRegex(RuntimeError, 'Flat level'):
                verify()
        fits.update(flats[1], np.full((32, 32), 1000, dtype=np.uint16), fits.getheader(flats[1]), 0)
        fits.setval(flats[1], 'EXPTIME', value=1.2)
        with self.assertRaisesRegex(RuntimeError, 'different exposures'):
            verify()


class Ownership(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.queue = self.root/'test.esq'
        self.queue.write_text(f"""<SequenceQueue><Job><Type>Dark</Type><Count>2</Count>
        <Exposure>1.5</Exposure><FITSDirectory>{self.root}</FITSDirectory>
        <PlaceholderFormat>/dark_%s3</PlaceholderFormat></Job></SequenceQueue>""")
        self.ex = runpy.run_path(str(ROOT/'flats-nightly.py'))['load_executor']()
        self.ex.TRAIN = 'Train'
        self.ex.CAMERA = 'Sim'
        self.ex.KSTARS_DEST = ':1.2'
        self.ex.discover_kstars_capture_dest = lambda: ':1.2'
        self.ex.capture_property = lambda k: {'camera': 'Sim', 'opticalTrain': 'Train'}[k]
        self.ex.indi_get = lambda key: key+'=Ok'
        self.events = []
        self.values = dict(getSequenceQueueStatus='Idle', getJobCount=0, getActiveJobID=-1,
                           findCameraPosition=0, mainCameraDeviceName='Sim', getJobImageCount=2,
                           getJobFrameType=2, getJobExposureDuration=1.5, getPicturesDirectory=str(self.root),
                           getJobPlaceholderFormat='/dark_%s3', start='Train')
        self.ex.dbus = self.bus

    def bus(self, method, *args):
        if method in ('stop', 'clearSequenceQueue', 'start', 'loadSequenceQueue'):
            self.events.append((method, args))
        if method == 'loadSequenceQueue':
            self.values['getJobCount'] = 1
            return '(true,)'
        return repr((self.values.get(method),))

    def load(self):
        return self.ex.load_queue(self.queue, 'Dark', 'Sim')

    def test_busy_queue_untouched(self):
        self.values['getSequenceQueueStatus'] = 'Running'
        with self.assertRaises(RuntimeError):
            self.load()
        self.assertEqual(self.events, [])

    def test_foreign_or_ambiguous(self):
        for key, val in [('getJobCount', 1), ('mainCameraDeviceName', 'Other'),
                         ('findCameraPosition', 1), ('findCameraPosition', -1),
                         ('getActiveJobID', 0), ('getSequenceQueueStatus', 'Suspended')]:
            with self.subTest(key=key, value=val), patch.dict(self.values, {key: val}):
                with self.assertRaises(RuntimeError):
                    self.load()
                self.assertEqual(self.events, [])

    def test_owner_replaced(self):
        self.ex.discover_kstars_capture_dest = lambda: ':1.8'
        with self.assertRaises(RuntimeError):
            self.load()
        self.assertFalse(self.events)

    def test_start_rechecks_identity(self):
        for key, val in [('getJobFrameType', 0), ('getJobImageCount', 1),
                         ('getJobExposureDuration', 3), ('getPicturesDirectory', '/elsewhere'),
                         ('getJobCount', 2), ('getSequenceQueueStatus', 'Running'),
                         ('getJobPlaceholderFormat', 'foreign')]:
            with self.subTest(key=key), patch.dict(self.values):
                claim = self.load()
                self.values[key] = val
                with self.assertRaises(RuntimeError):
                    self.ex.start_verified(claim)
        self.assertTrue(all(name == 'loadSequenceQueue' for name, args in self.events))

    def test_lead_only(self):
        claim = self.load()
        self.ex.start_verified(claim)
        self.assertEqual([x[0] for x in self.events], ['loadSequenceQueue', 'start'])
        self.assertEqual(self.events[0][1][2], 'true')
        self.assertEqual(self.events[1][1], ('',))

    def test_busy_sensor(self):
        self.ex.indi_get = lambda key: key+'=Busy'
        with self.assertRaises(RuntimeError):
            self.load()
        self.assertFalse(self.events)

    def test_duplicate_owners(self):
        import subprocess
        ex = runpy.run_path(str(ROOT/'flats-nightly.py'))['load_executor']()
        ex.run = lambda args: ':1.2 200 kstars\n:1.5 300 kstars\norg.kde.kstars 200 kstars'
        with patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess(
                [], 0, stdout=ex.CAPTURE_IFACE)):
            with self.assertRaises(RuntimeError):
                ex.discover_kstars_capture_dest()

    def test_no_cleanup_of_unowned_jobs(self):
        claim = self.load()
        self.ex.start_verified(claim)
        for state in ('Aborted', 'Error', 'Invalid', 'Incomplete', 'Complete'):
            with self.subTest(state=state), patch.dict(self.values, getSequenceQueueStatus=state,
                                                      getJobFrameType=0):
                with self.assertRaises(RuntimeError):
                    self.ex.wait_for_completion(claim)
        with self.assertRaises(RuntimeError):
            self.ex.wait_for_completion(claim, timeout=0)
        self.assertEqual([m for m, _ in self.events], ['loadSequenceQueue', 'start'])

    def test_shared_lock(self):
        with patch.object(self.ex.fc, 'STATE_DIR', self.root):
            with self.ex.fc.capture_lock():
                with self.assertRaises(RuntimeError):
                    with self.ex.fc.capture_lock():
                        self.fail('second writer admitted')
            with self.ex.fc.capture_lock():
                pass

    def test_duplicate_sensor_disagreement(self):
        self.ex.indi_get = lambda k: k+'=Idle\n'+k+'=Busy'
        with self.assertRaises(RuntimeError):
            self.load()
        self.assertFalse(self.events)

    def test_replaced_after_load(self):
        claim = self.load()
        self.ex.discover_kstars_capture_dest = lambda: ':1.3'
        with self.assertRaises(RuntimeError):
            self.ex.start_verified(claim)
        self.assertEqual(len(self.events), 1)


class NightlyQueues(unittest.TestCase):
    """The shipped template and the three nightly queues against Capture as Ekos behaves."""
    def setUp(self):
        Ownership.setUp(self)
        self.values['getJobPlaceholderFormat'] = None
        for name, value in [('TEMPLATE', ROOT/'templates/flat-calibration.esq'), ('PROBE_QUEUE', self.root/'probe.esq'),
                            ('EXEC_QUEUE', self.root/'flat.esq'), ('DARKFLAT_QUEUE', self.root/'dark.esq')]:
            setattr(self.ex, name, value)
        self.common = dict(session='20990101', profile='R', gain=80, offset=15, xbin=1, ybin=1, rotsteps=None,
                           geometry=dict(NAXIS1=32, NAXIS2=32, XBINNING=1, YBINNING=1, XORGSUBF=0, YORGSUBF=0),
                           config=dict(output=dict(root=str(self.root/'out')), frames=dict(flats_per_group=30),
                                       flat_target=dict(tolerance_fraction=.05)))
        self.level = dict(brightness=120, target_adu=30000)

    def bus(self, method, *args):
        if method == 'loadSequenceQueue':
            job = ET.parse(args[0]).find('Job')
            folder, name = job.findtext('FITSDirectory'), job.findtext('PlaceholderFormat')
            # Camera::previewFilename() adds the separator that is missing between the two.
            if not folder.endswith('/') and not name.startswith('/'):
                name = '/' + name
            self.values.update(getJobFrameType=dict(Dark=2, Flat=3)[job.findtext('Type')], getPicturesDirectory=folder,
                               getJobImageCount=int(job.findtext('Count')), getJobPlaceholderFormat=name,
                               getJobExposureDuration=float(job.findtext('Exposure')))
        return Ownership.bus(self, method, *args)

    def accepted(self, queue):
        self.values['getJobCount'] = 0
        self.ex.start_verified(self.ex.load_queue(queue, 'Flat', 'Sim'))
        return ET.parse(queue).find('Job')

    def test_probe(self):
        self.ex.build_probe_queue(profile_data=self.level, **self.common)
        self.accepted(self.ex.PROBE_QUEUE)

    def test_flats(self):
        self.ex.build_production_flat_queue(exposure=1.5, profile_data=self.level, **self.common)
        job = self.accepted(self.ex.EXEC_QUEUE)
        duration = job.find('Calibration/FlatDuration')
        self.assertEqual([duration.findtext(k) for k in ('Type', 'Value', 'Tolerance')], ['ADU', '30000', '1500'])
        self.assertEqual(float(job.findtext('Exposure')), 1.5)

    def test_darkflats(self):
        self.ex.build_darkflat_queue(exposure=1.5, **self.common)
        self.accepted(self.ex.DARKFLAT_QUEUE)
