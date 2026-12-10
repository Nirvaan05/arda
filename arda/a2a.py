"""Experimental A2A 1.0 interoperability probe for a local test peer."""

import argparse
import json
import re
import sys
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from threading import TIMEOUT_MAX
from urllib.parse import urlsplit
from uuid import uuid4

HOST = '127.0.0.1'
VERSION = '1.0'
CARD_VERSION = re.compile(rf'{re.escape(VERSION)}(?:\.[0-9]+)?')
MAX_RESPONSE = 1024 * 1024
DEFAULT_TIMEOUT = 5


def request_json(connection, method, path, payload=None):
    headers = {'A2A-Version': VERSION, 'Accept': 'application/json'}
    body = None
    if payload is not None:
        body = json.dumps(payload).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    connection.request(method, path, body=body, headers=headers)
    with connection.getresponse() as response:
        if response.status != 200:
            raise ValueError(f'{method} returned HTTP {response.status}')
        if response.headers.get_content_type() != 'application/json':
            raise ValueError(f'{method} did not return application/json')
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError(f'{method} response exceeds {MAX_RESPONSE} bytes')
    data = json.loads(raw.decode('utf-8'))
    if not isinstance(data, dict):
        raise ValueError(f'{method} response must be a JSON object')
    return data


def jsonrpc_path(card, port):
    if card.get('securityRequirements'):
        raise ValueError('this probe supports only peers without security requirements')
    interfaces = card.get('supportedInterfaces')
    if isinstance(interfaces, list):
        for interface in interfaces:
            if not isinstance(interface, dict) or interface.get('protocolBinding') != 'JSONRPC':
                continue
            version = interface.get('protocolVersion')
            if not isinstance(version, str) or not CARD_VERSION.fullmatch(version) or interface.get('tenant'):
                continue
            url = interface.get('url')
            if not isinstance(url, str) or not url.startswith(f'http://{HOST}'):
                continue
            target = urlsplit(url)
            same_origin = target.netloc == f'{HOST}:{port}' or (port == 80 and target.netloc == HOST)
            if same_origin and not (
                target.path.startswith('//') or target.query or target.fragment
            ):
                return target.path or '/'
    raise ValueError('Agent Card has no same-origin A2A 1.0 JSON-RPC interface for this probe')


def send_message(port, text, *, message_id=None, socket_timeout=DEFAULT_TIMEOUT):
    if message_id is None:
        message_id = str(uuid4())
    elif not nonblank(message_id):
        raise ValueError('message ID must be nonblank')
    # Connect only to the explicitly selected loopback port, even when a card advertises other URLs.
    with closing(HTTPConnection(HOST, port, timeout=socket_timeout)) as connection:
        card = request_json(connection, 'GET', '/.well-known/agent-card.json')
        path = jsonrpc_path(card, port)
        request_id = str(uuid4())
        response = request_json(connection, 'POST', path, {
            'jsonrpc': '2.0', 'id': request_id, 'method': 'SendMessage',
            'params': {
                'message': {'messageId': message_id, 'role': 'ROLE_USER', 'parts': [{'text': text}]},
                'configuration': {'acceptedOutputModes': ['text/plain']},
            },
        })
    if response.get('jsonrpc') != '2.0' or response.get('id') != request_id:
        raise ValueError('JSON-RPC response does not match the request')
    if 'error' in response:
        raise ValueError(f'JSON-RPC error {json.dumps(response["error"])}')
    result = response.get('result')
    if not isinstance(result, dict):
        raise ValueError('SendMessage result must contain a Message or Task')
    variants = {'message', 'task'} & result.keys()
    if len(variants) != 1 or not isinstance(result[next(iter(variants))], dict):
        raise ValueError('SendMessage result must contain a Message or Task')
    return response


def nonblank(value):
    return isinstance(value, str) and bool(value.strip())


def require_text_parts(parts):
    if not isinstance(parts, list) or not parts:
        raise ValueError('expected nonempty text parts')
    for part in parts:
        if (not isinstance(part, dict) or not isinstance(part.get('text'), str)
                or {'raw', 'url', 'data'} & part.keys()):
            raise ValueError('expected a text-only answer')
    if not any(nonblank(part['text']) for part in parts):
        raise ValueError('expected nonblank answer text')


def require_answer(result):
    """Check the one-turn text contract after send_message validated the RPC envelope."""
    if 'message' in result:
        message = result['message']
        if (message.get('role') != 'ROLE_AGENT' or not nonblank(message.get('messageId'))
                or not nonblank(message.get('contextId'))):
            raise ValueError('expected an agent message with messageId and contextId')
        require_text_parts(message.get('parts'))
        return

    task = result['task']
    if not nonblank(task.get('id')) or not nonblank(task.get('contextId')):
        raise ValueError('missing task identity')
    status = task.get('status')
    state = status.get('state') if isinstance(status, dict) else None
    if state in ('TASK_STATE_SUBMITTED', 'TASK_STATE_WORKING'):
        raise ValueError(f'blocking SendMessage returned {state}')
    if state in ('TASK_STATE_FAILED', 'TASK_STATE_REJECTED', 'TASK_STATE_CANCELED',
                 'TASK_STATE_INPUT_REQUIRED', 'TASK_STATE_AUTH_REQUIRED'):
        raise ValueError(f'no final answer: {state}')
    if state != 'TASK_STATE_COMPLETED':
        raise ValueError('missing or unknown task state')
    artifacts = task.get('artifacts')
    if not isinstance(artifacts, list) or not artifacts:
        raise ValueError('completed task has no answer artifact')
    for artifact in artifacts:
        if not isinstance(artifact, dict) or not nonblank(artifact.get('artifactId')):
            raise ValueError('missing answer artifact identity')
        require_text_parts(artifact.get('parts'))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--require-answer', action='store_true',
                        help='require a nonblank agent text reply or completed task with text artifacts')
    parser.add_argument('--message-id', help='use this logical message ID (default: a new UUID)')
    parser.add_argument('--socket-timeout', type=float, default=DEFAULT_TIMEOUT, metavar='SECONDS',
                        help='socket operation timeout in seconds (default: %(default)s)')
    parser.add_argument('port', type=int, help=f'HTTP port on {HOST}')
    parser.add_argument('text', help='one synthetic text message')
    args = parser.parse_args(argv)
    if not 0 < args.socket_timeout <= TIMEOUT_MAX:
        parser.error('--socket-timeout must be positive and within the platform timeout range')
    if args.message_id is not None and not nonblank(args.message_id):
        parser.error('--message-id must be nonblank')
    if not 1 <= args.port <= 65535 or not args.text.strip():
        parser.error('provide a port from 1 to 65535 and nonempty text')
    try:
        response = send_message(args.port, args.text, message_id=args.message_id,
                                socket_timeout=args.socket_timeout)
        print(json.dumps(response))
        if args.require_answer:
            require_answer(response['result'])
    except (OSError, HTTPException, ValueError, RecursionError) as error:
        print(f'a2a: {error}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
