import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from app.import_legacy115 import extract
from app.settings import load, public

class ImportLegacyTests(unittest.TestCase):
    def test_exact_enabled_mount_and_old_settings(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);db=p/'data.db'
            c=sqlite3.connect(db)
            c.execute('create table x_storages(driver text,mount_path text,addition text,disabled int)')
            v=json.dumps({'access_token':'fake-access','refresh_token':'fake-refresh','root_folder_id':'123'})
            c.executemany('insert into x_storages values(?,?,?,?)',[('115 Open','/115',v,0),('115 Open','/other',v,0),('115 Open','/115',v,1)])
            c.commit();c.close()
            before=db.read_bytes()
            self.assertEqual(extract(db,'/115'),('fake-access','fake-refresh','123'))
            self.assertEqual(before,db.read_bytes())
            with self.assertRaises(ValueError):extract(db,'/missing')
            c=sqlite3.connect(db);c.execute('insert into x_storages values(?,?,?,?)',('115 Open','/115',v,0));c.commit();c.close()
            with self.assertRaises(ValueError):extract(db,'/115')
            path=p/'service-settings.json'
            path.write_text(json.dumps({'CLOUD_BACKEND':'openlist','OPENLIST_TOKEN':'legacy','CLOUD_PREFIX':'/115'}))
            cfg=load(path)
            self.assertEqual(cfg['CLOUD_BACKEND'],'115')
            self.assertNotIn('OPENLIST_TOKEN',cfg)
            self.assertNotIn('PAN115_ACCESS_TOKEN',public(cfg))

    def test_wal_snapshot_contains_committed_rows(self):
        with tempfile.TemporaryDirectory() as t:
            db=Path(t)/'data.db'
            c=sqlite3.connect(db)
            try:
                c.execute('PRAGMA journal_mode=WAL')
                c.execute('PRAGMA wal_autocheckpoint=0')
                c.execute('create table x_storages(driver text,mount_path text,addition text,disabled int)')
                c.execute('insert into x_storages values(?,?,?,?)',('115 Open','/115',json.dumps({'access_token':'a','refresh_token':'r','root_folder_id':'0'}),0))
                c.commit()
                wal=Path(str(db)+'-wal');self.assertTrue(wal.exists())
                before=(db.read_bytes(),wal.read_bytes())
                self.assertEqual(extract(db,'/115'),('a','r','0'))
                self.assertEqual(before,(db.read_bytes(),wal.read_bytes()))
            finally:c.close()
