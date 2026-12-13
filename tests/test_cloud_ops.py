import unittest
from app.cloud_ops import directory_entries, prepare_upload


def split(s):
    return s.strip('/').split('/') if s.strip('/') else []


class Fake:
    def __init__(self):
        self.dirs = {'/115': {}}
        self.calls = []

    def listing(self, path, page):
        items = [{'name': k, 'is_dir': v} for k, v in self.dirs[path].items()]
        return {'total': len(items), 'content': items[(page-1)*100:page*100]}

    def api(self, endpoint, body):
        assert endpoint == 'mkdir'
        path = body['path']
        parent, name = path.rsplit('/', 1)
        self.calls.append(path)
        self.dirs[parent][name] = True
        self.dirs[path] = {}


class CloudTests(unittest.TestCase):
    def test_create_nested_and_reuse(self):
        ol = Fake()
        self.assertEqual(prepare_upload(ol, '/115', 'TV/A/ep.mkv', split), '/115/TV/A/ep.mkv')
        self.assertEqual(ol.calls, ['/115/TV', '/115/TV/A'])
        prepare_upload(ol, '/115', 'TV/A/ep2.mkv', split)
        self.assertEqual(len(ol.calls), 2)

    def test_conflict_parent_and_target(self):
        ol = Fake()
        ol.dirs['/115']['TV'] = False
        with self.assertRaises(ValueError): prepare_upload(ol, '/115', 'TV/a', split)
        with self.assertRaises(ValueError): prepare_upload(ol, '/115', 'TV', split)
        self.assertEqual(ol.calls, [])

    def test_multi_page(self):
        ol = Fake()
        ol.dirs['/115'] = {str(i): False for i in range(250)}
        self.assertEqual(len(directory_entries(ol, '/115')), 250)
        with self.assertRaises(ValueError): prepare_upload(ol, '/115', '249', split)

    def test_ambiguous_listing_rejects(self):
        ol = Fake()
        for result in [{'total': 2, 'content': []}, {'total': 1, 'content': [{'name':'a'}]}, {'total': 2, 'content': [{'name':'a','is_dir':True}]*2}]:
            ol.listing = lambda p,n: result
            with self.assertRaises(ValueError): prepare_upload(ol, '/115', 'TV/a', split)
        self.assertEqual(ol.calls, [])

    def test_empty_null_and_failed_mkdir(self):
        ol = Fake()
        ol.listing = lambda p,n: {'total':0,'content':None}
        ol.api = lambda e,b: None
        self.assertEqual(directory_entries(ol, '/115'), {})
        with self.assertRaises(ValueError): prepare_upload(ol, '/115', 'TV/a', split)

    def test_missing_root_does_not_create(self):
        ol = Fake()
        with self.assertRaises(KeyError): prepare_upload(ol, '/other', 'TV/a', split)
        self.assertEqual(ol.calls, [])

if __name__ == '__main__': unittest.main()
