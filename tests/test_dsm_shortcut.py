import hashlib
import io
import json
import struct
import tarfile
import unittest
from tools.build_dsm_shortcut import build, LINK, APP

class DSMTests(unittest.TestCase):
    def test_archive_registration_and_icons(self):
        with tarfile.open(fileobj=io.BytesIO(build('https://gateway.example.org/','1.0.0-0001'))) as spk:
            info=spk.extractfile('INFO').read().decode(); payload=spk.extractfile('package.tgz').read()
            self.assertIn(f'dsmuidir="{LINK}:ui/{LINK}"',info); self.assertIn('dsmappname="'+APP+'"',info)
            self.assertIn(hashlib.md5(payload).hexdigest(),info); self.assertNotIn('startable="no"',info)
            self.assertEqual(json.load(spk.extractfile('conf/resource')),{'systemd-unit':{}})
            self.assertEqual(spk.getmember('scripts/start-stop-status').mode,0o755)
            with tarfile.open(fileobj=io.BytesIO(payload)) as inner:
                base=f'ui/{LINK}/'; c=json.load(inner.extractfile(base+'config'))['.url'][APP]
                self.assertEqual(c['url'],'https://gateway.example.org/'); self.assertFalse(c['allUsers'])
                for size in (16,32,64,128,256):
                    raw=inner.extractfile(base+f'images/icon_{size}.png').read(); self.assertEqual(struct.unpack('>II',raw[16:24]),(size,size))
    def test_unsafe_input(self):
        for u in ('http://example.org','https://u:p@example.org','https://example.org/?token=x','https://example.org/#x'):
            with self.assertRaises(ValueError): build(u,'1.0.0-0001')
        with self.assertRaises(ValueError): build('https://example.org','wrong')
