"""Experimental A2A 1.0 interoperability probe for a local test peer."""

import argparse
import json
import re
import sys
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlsplit
from uuid import uuid4

HOST = '127.0.0.1'
VERSION = '1.0'
CARD_VERSION = re.compile(rf'{re.escape(VERSION)}(?:\.[0-9]+)?')
MAX_RESPONSE = 1024 * 1024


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


def send_message(port, text):
    # Connect only to the explicitly selected loopback port, even when a card advertises other URLs.
    with closing(HTTPConnection(HOST, port, timeout=5)) as connection:
        card = request_json(connection, 'GET', '/.well-known/agent-card.json')
        path = jsonrpc_path(card, port)
        request_id = str(uuid4())
        response = request_json(connection, 'POST', path, {
            'jsonrpc': '2.0', 'id': request_id, 'method': 'SendMessage',
            'params': {
                'message': {'messageId': str(uuid4()), 'role': 'ROLE_USER', 'parts': [{'text': text}]},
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


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('port', type=int, help=f'HTTP port on {HOST}')
    parser.add_argument('text', help='one synthetic text message')
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535 or not args.text.strip():
        parser.error('provide a port from 1 to 65535 and nonempty text')
    try:
        response = send_message(args.port, args.text)
    except (OSError, HTTPException, ValueError, RecursionError) as error:
        print(f'a2a: {error}', file=sys.stderr)
        return 1
    print(json.dumps(response))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
