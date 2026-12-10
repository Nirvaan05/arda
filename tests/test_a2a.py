import json
import subprocess
import sys
import threading
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import isolation  # noqa: F401  (before any test runs: keeps tests away from real Herdr)


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps(body).encode('utf-8'))

    def do_GET(self):
        self.server.calls.append(('GET', self.path, self.headers['A2A-Version']))
        if self.server.redirect_card:
            self.send_response(302)
            self.send_header('Location', '/elsewhere')
            self.end_headers()
        else:
            self.reply(200, self.server.card)

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.calls.append(('POST', self.path, self.headers['A2A-Version'], request))
        self.reply(200, {'jsonrpc': '2.0', 'id': request['id'], **self.server.reply_fields})

    def log_message(self, *args):
        pass


class A2ATests(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(self.server.server_close)
        self.server.calls = []
        self.server.redirect_card = False
        self.interface = {'url': f'http://127.0.0.1:{self.server.server_port}/rpc',
                          'protocolVersion': '1.0', 'protocolBinding': 'JSONRPC'}
        self.server.card = {'supportedInterfaces': [self.interface]}
        self.server.reply_fields = {'result': {'message': {
            'messageId': 'reply-1', 'contextId': 'context-1', 'role': 'ROLE_AGENT',
            'parts': [{'text': 'Echo: hello'}],
        }}}
        worker = threading.Thread(target=self.server.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def run_probe(self, *options):
        return subprocess.run(
            [sys.executable, '-m', 'arda.a2a', *options, str(self.server.server_port), '--', 'hello'],
            capture_output=True, text=True, timeout=10,
        )

    def test_discovers_and_sends_one_a2a_1_0_message(self):
        self.server.card['supportedInterfaces'].insert(0, {**self.interface, 'protocolVersion': '0.3'})
        result = self.run_probe()
        self.assertEqual(result.returncode, 0, result.stderr)
        discovery, (method, path, version, request) = self.server.calls
        self.assertEqual(discovery, ('GET', '/.well-known/agent-card.json', '1.0'))
        self.assertEqual((method, path, version), ('POST', '/rpc', '1.0'))
        self.assertEqual((request['jsonrpc'], request['method']), ('2.0', 'SendMessage'))
        message = request['params']['message']
        self.assertTrue(message['messageId'])
        self.assertEqual((message['role'], message['parts']), ('ROLE_USER', [{'text': 'hello'}]))
        self.assertEqual(json.loads(result.stdout)['result'], self.server.reply_fields['result'])

    def test_require_answer_accepts_direct_text_and_completed_artifact(self):
        message = self.server.reply_fields['result']
        task = {'id': 't', 'contextId': 'c', 'status': {'state': 'TASK_STATE_COMPLETED'},
                'artifacts': [{'artifactId': 'a', 'parts': [{'text': '23000 g'}]}]}
        for reply in (message, {'task': task}):
            with self.subTest(reply=reply):
                self.server.reply_fields = {'result': reply}
                process = self.run_probe('--require-answer')
                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertEqual(json.loads(process.stdout)['result'], reply)

    def test_caller_message_id_is_independent_of_the_rpc_id(self):
        for options in (('--message-id', 'conversion-41'), ('--message-id', 'conversion-41'), (), ()):
            process = self.run_probe(*options)
            self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual([call[0] for call in self.server.calls], ['GET', 'POST'] * 4)
        posts = [call[3] for call in self.server.calls if call[0] == 'POST']
        message_ids = [post['params']['message']['messageId'] for post in posts]
        self.assertEqual(message_ids[:2], ['conversion-41', 'conversion-41'])
        self.assertEqual(len(set(message_ids)), 3)
        self.assertEqual(len({post['id'] for post in posts}), 4)

    def test_blank_message_id_is_rejected_before_discovery(self):
        for invalid in ('', '   '):
            process = self.run_probe('--message-id', invalid)
            self.assertEqual(process.returncode, 2)
            self.assertIn('nonblank', process.stderr)
        self.assertEqual(self.server.calls, [])

    def test_explicit_socket_timeout_allows_the_normal_exchange(self):
        from arda import a2a

        port = self.server.server_port
        for options, seconds in (([], 5), (['--socket-timeout', '12.5'], 12.5)):
            with self.subTest(seconds=seconds), mock.patch.object(a2a, 'HTTPConnection', wraps=HTTPConnection) as conn:
                self.assertEqual(a2a.main([*options, str(port), 'hello']), 0)
                conn.assert_called_once_with('127.0.0.1', port, timeout=seconds)
        self.assertEqual([call[0] for call in self.server.calls], ['GET', 'POST'] * 2)

    def test_invalid_socket_timeout_is_rejected_before_discovery(self):
        for timeout in ('0', '-1', 'nan', 'inf', 'bad', '1e100'):
            with self.subTest(timeout=timeout):
                result = self.run_probe('--socket-timeout', timeout)
                self.assertEqual(result.returncode, 2)
                self.assertIn('--socket-timeout', result.stderr)
        self.assertEqual(self.server.calls, [])

    def test_require_answer_preserves_nonanswers_for_inspection(self):
        task = {'id': 't', 'contextId': 'c'}
        message = self.server.reply_fields['result']['message']
        cases = [
            ({'task': {}}, 'task identity'),
            ({'message': dict(message, role='ROLE_USER')}, 'agent message'),
            ({'message': dict(message, contextId='')}, 'agent message'),
            ({'message': dict(message, parts=[{'text': '   '}])}, 'text'),
            ({'message': dict(message, parts=[{'text': 'x', 'data': 1}])}, 'text'),
            ({'task': dict(task, status={'state': 'TASK_STATE_COMPLETED'})}, 'artifact'),
            ({'task': dict(task, status={'state': 'TASK_STATE_COMPLETED'},
                           artifacts=[{'parts': [{'text': '23000 g'}]}])}, 'artifact'),
            ({'task': dict(task, status={'state': 'TASK_STATE_COMPLETED'},
                           artifacts=[{'artifactId': 'a', 'parts': [{'url': 'urn:example:a'}]}])}, 'text'),
            ({'task': dict(task, status={'state': 'other'})}, 'unknown task state'),
        ]
        for state in ('FAILED', 'REJECTED', 'CANCELED', 'INPUT_REQUIRED', 'AUTH_REQUIRED',
                      'WORKING', 'SUBMITTED'):
            cases.append(({'task': dict(task, status={'state': 'TASK_STATE_' + state})}, state))
        for reply, reason in cases:
            with self.subTest(reply=reply):
                self.server.reply_fields = {'result': reply}
                process = self.run_probe('--require-answer')
                self.assertEqual(process.returncode, 1, process.stderr)
                self.assertIn(reason, process.stderr)
                self.assertEqual(json.loads(process.stdout)['result'], reply)
        process = self.run_probe()
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_refuses_cards_without_a_same_origin_1_0_interface(self):
        for changes in ({'protocolVersion': '0.3'}, {'url': 'http://127.0.0.1:1/rpc'}):
            with self.subTest(changes=changes):
                self.server.calls.clear()
                self.server.card['supportedInterfaces'] = [{**self.interface, **changes}]
                result = self.run_probe()
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn('same-origin A2A 1.0 JSON-RPC', result.stderr)
                self.assertEqual(self.server.calls, [('GET', '/.well-known/agent-card.json', '1.0')])

    def test_rejects_a_response_with_the_wrong_request_id(self):
        self.server.reply_fields['id'] = 'wrong-id'
        result = self.run_probe()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('does not match the request', result.stderr)
        self.assertEqual(result.stdout, '')

    def test_ignores_patch_version_in_the_card(self):
        self.interface['protocolVersion'] = '1.0.3'
        result = self.run_probe()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.server.calls[1][2], '1.0')

    def test_does_not_follow_a_card_redirect(self):
        self.server.redirect_card = True
        result = self.run_probe()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('GET returned HTTP 302', result.stderr)
        self.assertEqual(self.server.calls, [('GET', '/.well-known/agent-card.json', '1.0')])

    def test_does_not_send_a_message_if_the_card_requires_authentication(self):
        self.server.card['securityRequirements'] = [{'schemes': {'bearer': {'list': []}}}]
        result = self.run_probe()
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('without security requirements', result.stderr)
        self.assertEqual(self.server.calls, [('GET', '/.well-known/agent-card.json', '1.0')])
