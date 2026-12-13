import tempfile
import unittest
from pathlib import Path
from app.evidence import Evidence

class EvidenceTests(unittest.TestCase):
    def test_persistence_and_changed_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'evidence.db'; e=Evidence(p); fp=(1,2,3,4,5,1); h='a'*40
            self.assertEqual(e.assess('a','TV/a','/115/TV/a','http://openlist:5244',fp)['state'],'missing')
            e.record('a','TV/a','/115/TV/a','http://openlist:5244',fp,h)
            e=Evidence(p)
            self.assertEqual(e.assess('a','TV/a','/115/TV/a','http://openlist:5244',fp)['sha1'],h)
            for local,cloud,base,actual in [('TV/b','/115/TV/a','http://openlist:5244',fp),('TV/a','/115/TV/b','http://openlist:5244',fp),('TV/a','/115/TV/a','http://other:5244',fp),('TV/a','/115/TV/a','http://openlist:5244',(1,2,3,4,5,2))]:
                self.assertEqual(e.assess('a',local,cloud,base,actual)['state'],'changed')
