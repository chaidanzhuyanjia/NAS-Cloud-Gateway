import unittest
from unittest.mock import patch
from app.gateway import OpenList
from app.route_info import inspect_route


class RouteInfoTests(unittest.TestCase):
    def setUp(self):
        self.ol = OpenList('http://openlist:5244', 'token', '', ('cloud.example',))

    def test_unknown_host_sanitized_and_not_trusted_automatically(self):
        data = {'raw_url': 'https://cdn.other.example/file?sign=secret'}
        r = inspect_route(self.ol, '/115/a', data)
        self.assertEqual(r['candidate_host'], 'cdn.other.example')
        self.assertTrue(r['trust_candidate'])
        self.assertEqual(r['state'], 'link_blocked')
        self.assertNotIn('secret', str(r))
        self.assertNotIn('cdn.other.example', self.ol.hosts)

    def test_known_host_and_required_headers(self):
        data = {'raw_url':'https://cdn.cloud.example/file?sign=secret'}
        self.assertEqual(inspect_route(self.ol, '/115/a', data)['route'], 'cloud_candidate')
        data['header'] = {'Cookie':'private-cookie'}
        r = inspect_route(self.ol, '/115/a', data)
        self.assertTrue(r['requires_headers'])
        self.assertFalse(r['trust_candidate'])
        self.assertNotIn('private-cookie', str(r))
        self.assertEqual(r['state'], 'link_blocked')

    def test_openlist_url_without_public_address(self):
        r = inspect_route(self.ol, '/115/a', {'raw_url':'http://openlist:5244/d/115/a?sign=secret'})
        self.assertEqual(r['detail'], '需要配置 OpenList 公网 HTTPS 地址')
        self.assertFalse(r['trust_candidate'])
        self.ol.public = 'https://files.example'
        r = inspect_route(self.ol, '/115/a', {'raw_url':'http://openlist:5244/d/115/a?sign=secret'})
        self.assertEqual(r['route'], 'openlist_redirect_or_proxy')

    def test_invalid_link_and_error_redaction(self):
        for url in ['https://user:secret@cloud.example/a', 'file:///tmp/a', 'https://[bad', '', None, 'https://cloud.example/a\n']:
            r = inspect_route(self.ol, '/115/a', {'raw_url':url})
            self.assertIsNone(r['candidate_host'])
            self.assertNotIn('secret', str(r))
        with patch.object(self.ol, 'link', side_effect=ValueError('secret URL')):
            r = inspect_route(self.ol, '/115/a', {'raw_url':'https://cloud.example/a'})
            self.assertNotIn('secret', str(r))
            self.assertEqual(r['state'], 'link_blocked')


if __name__ == '__main__': unittest.main()
