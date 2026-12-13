import unittest
import httpx
from tools.probe_route import run, ProbeError

URL = 'https://nas.example/download?path=test'


class RangeTests(unittest.TestCase):
    def exercise(self, mode):
        seen = []
        def handler(request):
            seen.append(request)
            if request.url.host == 'nas.example':
                self.assertIn('authorization', request.headers)
                if mode == 'proxy':
                    pass
                else:
                    target = 'https://cloud.example.evil/file' if mode == 'unsafe' else 'https://cdn.cloud.example/file?sign=secret'
                    return httpx.Response(302, headers={'location': target, 'set-cookie': 'a=b; Domain=nas.example'})
            else:
                self.assertNotIn('authorization', request.headers)
                self.assertNotIn('cookie', request.headers)
            s, e = map(int, request.headers['range'][6:].split('-'))
            if mode == 'ignored':
                return httpx.Response(200, content=b'x'*8192)
            if mode == 'wrong':
                s += 1
            return httpx.Response(206, headers={'content-range': f'bytes {s}-{e}/10000'}, stream=httpx.ByteStream(b'x'*4096))
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            result = run(client, URL, ('admin', 'secret'), cloud_hosts=('cloud.example',))
        self.assertNotIn('secret', str(result))
        self.assertTrue(result['range_verified'])
        return result

    def test_direct(self):
        self.assertTrue(self.exercise('direct')['cloud_endpoint_candidate'])

    def test_proxy(self):
        self.assertFalse(self.exercise('proxy')['cloud_endpoint_candidate'])

    def test_block_unapproved_host(self):
        with self.assertRaises(ProbeError): self.exercise('unsafe')

    def test_reject_full_body(self):
        with self.assertRaises(ProbeError): self.exercise('ignored')

    def test_reject_wrong_range(self):
        with self.assertRaises(ProbeError): self.exercise('wrong')


if __name__ == '__main__':
    unittest.main()
