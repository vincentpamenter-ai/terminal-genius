import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from terminal_genius import Bridge, TERMINAL_STATES, MAX_OUTPUT, checked_command, safe_env


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.urls = []
        self.bridge = Bridge(self.root, opener=lambda url: self.urls.append(url) or True)

    def tearDown(self):
        self.bridge.close()
        self.tmp.cleanup()

    def request(self, code, **kwargs):
        return self.bridge.request([sys.executable, '-c', code], **kwargs)

    def action(self, action, origin=None):
        req = Request(self.urls[-1], data=('action=' + action).encode(),
                      headers={'Origin': origin or self.bridge.origin,
                               'Content-Type': 'application/x-www-form-urlencoded'})
        with urlopen(req, timeout=3) as response:
            return response.status, response.read().decode()

    def wait(self, request):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            state = self.bridge.status(request['id'])
            if state['status'] in TERMINAL_STATES:
                return state
            time.sleep(0.05)
        self.fail('Command did not complete')

    def test_approval_required_and_output(self):
        marker = self.root / 'marker.txt'
        req = self.request('from pathlib import Path; Path("marker.txt").write_text("yes"); print("hello")')
        self.assertEqual(req['status'], 'pending')
        self.assertNotIn('token', req)
        self.assertNotIn('url', req)
        self.assertFalse(marker.exists())
        with urlopen(self.urls[-1], timeout=3) as response:
            self.assertIn('Approve once', response.read().decode())
        self.assertFalse(marker.exists())
        self.action('approve')
        result = self.wait(req)
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['exit_code'], 0)
        self.assertEqual(result['stdout'].strip(), 'hello')
        self.assertEqual(marker.read_text(), 'yes')
        with self.assertRaises(HTTPError) as err:
            self.action('approve')
        self.assertEqual(err.exception.code, 409)

    def test_denial_does_not_execute(self):
        req = self.request('from pathlib import Path; Path("bad").touch()')
        self.action('deny')
        self.assertEqual(self.wait(req)['status'], 'denied')
        self.assertFalse((self.root / 'bad').exists())

    def test_cross_origin_blocked(self):
        req = self.request('print("no")')
        with self.assertRaises(HTTPError) as err:
            self.action('approve', origin='https://example.org')
        self.assertEqual(err.exception.code, 403)
        self.assertEqual(self.bridge.status(req['id'])['status'], 'pending')

    def test_invalid_token_and_host(self):
        self.request('print("no")')
        for req in [Request(self.bridge.origin + '/bad'), Request(self.urls[-1], headers={'Host':'example.org'})]:
            with self.assertRaises(HTTPError) as err:
                urlopen(req, timeout=3)
            self.assertEqual(err.exception.code, 404)

    def test_one_active_request(self):
        self.request('print(1)')
        with self.assertRaises(ValueError):
            self.request('print(2)')

    def test_timeout(self):
        req = self.request('import time; time.sleep(20)', timeout=1)
        self.action('approve')
        self.assertEqual(self.wait(req)['status'], 'timed_out')

    def test_cancel(self):
        req = self.request('import time; time.sleep(20)', timeout=30)
        self.action('approve')
        self.action('cancel')
        self.assertEqual(self.wait(req)['status'], 'cancelled')

    def test_bounded_output(self):
        req = self.request('import sys; print("x"*100000); print("y"*100000,file=sys.stderr)')
        self.action('approve')
        result = self.wait(req)
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(result['stdout_truncated'])
        self.assertTrue(result['stderr_truncated'])
        self.assertEqual(len(result['stdout']), MAX_OUTPUT)
        self.assertEqual(len(result['stderr']), MAX_OUTPUT)

    def test_expired_request_cannot_run(self):
        req = self.request('print("no")')
        with self.bridge.lock:
            self.bridge.requests[req['id']].created -= 200
        self.assertEqual(self.bridge.status(req['id'])['status'], 'expired')
        with self.assertRaises(HTTPError) as err:
            self.action('approve')
        self.assertEqual(err.exception.code, 409)

    def test_workspace_validation(self):
        with self.assertRaises(ValueError):
            checked_command(self.root, [sys.executable], cwd='..')
        with self.assertRaises(ValueError):
            checked_command(self.root, [sys.executable], timeout=121)
        with self.assertRaises(ValueError):
            checked_command(self.root, [sys.executable, '\x00'])
        with self.assertRaises(ValueError):
            checked_command(self.root, [sys.executable], timeout=True)

    def test_escaped_approval_page(self):
        self.request('print("<script>alert(1)</script>")', reason='<img src=x onerror=alert(1)>')
        with urlopen(self.urls[-1], timeout=3) as response:
            page = response.read().decode()
            self.assertIn('frame-ancestors', response.headers['Content-Security-Policy'])
        self.assertNotIn('<script>alert', page)
        self.assertNotIn('<img src=x', page)

    def test_no_secret_environment_inheritance(self):
        name = 'TERMINAL_GENIUS_TEST_API_SECRET'
        old = os.environ.get(name)
        os.environ[name] = 'dummy-secret'
        try:
            self.assertNotIn(name, safe_env())
            req = self.request(f'import os; print(os.getenv({name!r}, "absent"))')
            self.action('approve')
            self.assertEqual(self.wait(req)['stdout'].strip(), 'absent')
        finally:
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old


class ProtocolTests(unittest.TestCase):
    def test_cli_version(self):
        script = Path(__file__).resolve().parents[1] / "terminal_genius.py"
        result = subprocess.run([sys.executable, str(script), "--version"],
                                capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(result.stdout.strip(), "Terminal Genius 0.1.1")

    def test_stdio_handshake_and_tools(self):
        script = Path(__file__).resolve().parents[1] / 'terminal_genius.py'
        with tempfile.TemporaryDirectory() as root:
            messages = [
                {'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-11-25','capabilities':{},'clientInfo':{'name':'test','version':'1'}}},
                {'jsonrpc':'2.0','method':'notifications/initialized'},
                {'jsonrpc':'2.0','id':2,'method':'tools/list'},
                {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'workspace_info','arguments':{}}},
                {'jsonrpc':'2.0','id':4,'method':'tools/call','params':{'name':'request_command','arguments':{'argv':[]}}},
            ]
            completed = subprocess.run([sys.executable, str(script), '--workspace', root],
                                       input='\n'.join(map(json.dumps, messages))+'\n', text=True,
                                       capture_output=True, timeout=10, check=True)
            result = [json.loads(line) for line in completed.stdout.splitlines()]
            self.assertEqual(len(result), 4)
            self.assertEqual(result[0]['result']['serverInfo']['name'], 'terminal-genius')
            self.assertEqual(len(result[1]['result']['tools']), 3)
            info = json.loads(result[2]['result']['content'][0]['text'])
            self.assertEqual(info['approval'], 'required for every command')
            self.assertTrue(result[3]['result']['isError'])


if __name__ == '__main__':
    unittest.main()
