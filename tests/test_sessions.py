import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.account import Account
from app.sessions import Sessions,COOKIE,REMEMBER_SECONDS,SHORT_SECONDS,token_hash
from app.gateway import app

class SessionTests(unittest.TestCase):
    def test_persistence_expiration_logout_and_password_change(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);a=Account(p/'account.json','admin','secret')
            now=[100.0];clock=lambda:now[0]
            s=Sessions(p/'sessions.db',clock)
            token,age=s.login(a,'admin','secret',True)
            self.assertEqual(age,REMEMBER_SECONDS)
            self.assertTrue(Sessions(p/'sessions.db',clock).valid(token,a))
            from contextlib import closing
            with closing(s.db()) as c:self.assertEqual(c.execute('select token_hash from sessions').fetchone()[0],token_hash(token))
            now[0]+=REMEMBER_SECONDS
            self.assertFalse(s.valid(token,a))
            token,age=s.login(a,'admin','secret',False)
            self.assertEqual(age,SHORT_SECONDS)
            s.revoke(token);self.assertFalse(s.valid(token,a))
            token,_=s.login(a,'admin','secret',True)
            a.update('admin','new');self.assertFalse(s.valid(token,a))
    def test_failed_attempt_limit(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t);a=Account(p/'account.json','admin','secret');now=[100.0]
            s=Sessions(p/'sessions.db',lambda:now[0])
            for _ in range(8):self.assertIsNone(s.login(a,'admin','bad',True))
            with self.assertRaises(PermissionError):s.login(a,'admin','secret',True)
            now[0]+=61;self.assertIsNotNone(s.login(a,'admin','secret',True))
    def test_browser_auth_and_logout(self):
        with tempfile.TemporaryDirectory() as t:
            root=Path(t);env={'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'secret','MEDIA_ROOT':t,'DB_PATH':str(root/'jobs.db')}
            headers={'X-Gateway-Action':'1','X-Gateway-Browser':'1'}
            with patch.dict(os.environ,env),TestClient(app) as c:
                self.assertIn('loginForm',c.get('/').text)
                r=c.get('/api/account',headers=headers);self.assertEqual(r.status_code,401);self.assertNotIn('www-authenticate',r.headers)
                self.assertEqual(c.get('/api/account',headers=headers,auth=('admin','secret')).status_code,401)
                self.assertEqual(c.get('/api/account',auth=('admin','secret')).status_code,200)
                payload={'username':'admin','password':'secret','remember':True}
                self.assertEqual(c.post('/api/login',json=payload).status_code,403)
                r=c.post('/api/login',headers=headers,json=payload);self.assertEqual(r.status_code,200)
                self.assertIn('HttpOnly',r.headers['set-cookie']);self.assertIn('Max-Age=2592000',r.headers['set-cookie'])
                self.assertIn('id="migration"',c.get('/').text)
                self.assertEqual(c.get('/api/account',headers=headers).status_code,200)
                self.assertEqual(c.put('/api/account',headers=headers,json={'username':'admin','password':'new','current_password':'bad'}).status_code,403)
                token=c.cookies.get(COOKIE)
                self.assertEqual(c.post('/api/logout',headers=headers).status_code,200)
                # Replay the revoked token for one request, not by injecting
                # a domainless cookie into the client's persistent cookie jar.
                self.assertEqual(c.get('/api/account',headers={**headers,'Cookie':f'{COOKIE}={token}'}).status_code,401)
                self.assertIn('loginForm',c.get('/').text)
                self.assertEqual(c.post('/api/login',headers=headers,json=payload).status_code,200)
                self.assertNotEqual(c.cookies.get(COOKIE),token)
                self.assertEqual(c.get('/api/account',headers=headers).status_code,200)
                self.assertEqual(c.put('/api/account',headers=headers,json={'username':'admin','password':'new','current_password':'secret'}).status_code,200)
                self.assertEqual(c.get('/api/account',headers=headers).status_code,401)
    def test_https_cookie_and_short_session(self):
        with tempfile.TemporaryDirectory() as t:
            env={'GATEWAY_USERNAME':'admin','GATEWAY_PASSWORD':'secret','MEDIA_ROOT':t,'DB_PATH':str(Path(t)/'jobs.db')}
            with patch.dict(os.environ,env),TestClient(app,base_url='https://testserver') as c:
                r=c.post('/api/login',headers={'X-Gateway-Action':'1'},json={'username':'admin','password':'secret','remember':False})
                self.assertEqual(r.status_code,200)
                self.assertIn('Secure',r.headers['set-cookie'])
                self.assertNotIn('Max-Age',r.headers['set-cookie'])
