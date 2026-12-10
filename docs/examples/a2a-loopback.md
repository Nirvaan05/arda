# A2A 1.0 loopback experiment

**EXPERIMENTAL.** This branch verifies outbound discovery and one non-streaming `SendMessage`
on Windows and Alpine Linux under WSL2 against the A2A Samples **Hello World Agent 0.0.1**,
served by A2A Python SDK **1.4.1**. The binding is JSON-RPC 2.0 over loopback HTTP, with
`A2A-Version: 1.0`. [Versioned specification](https://a2a-protocol.org/v1.0.0/specification/)
Â· [Pinned peer source](https://github.com/a2aproject/a2a-samples/tree/4896c81242ffe1492fd55f2942b36a70ba3ccae4/samples/python/agents/helloworld)

## Reproduce on Windows

In a temporary folder, download `__main__.py` and `agent_executor.py` from the pinned
sample. Run the peer in its own Python environment. ARDA uses only the standard library.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install 'a2a-sdk[http-server]==1.4.1' 'uvicorn==0.35.0'
.\.venv\Scripts\python.exe .\__main__.py
```

The sample listens on `127.0.0.1:9999`. From the ARDA checkout, run the probe, then stop
the sample server with `Ctrl+C`.

```powershell
python -m arda.a2a 9999 -- 'ARDA loopback hello'
```

## Reproduce on Linux

Use the same two pinned sample files. From their directory, start the peer in a
separate terminal.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install 'a2a-sdk[http-server]==1.4.1' 'uvicorn==0.35.0'
.venv/bin/python __main__.py
```

From the ARDA checkout, supply a logical message ID and require a final answer.

```sh
python3 -m arda.a2a --require-answer --message-id e453fdd4-ef6a-451f-ba9b-bf36b13477d1 --socket-timeout 12 9999 -- 'ARDA Linux loopback hello'
```

On Alpine 3.23.5 with Python 3.12.16, the CLI exited 0. The completed Task's
first artifact read `Hello, World! I have received your request (ARDA Linux loopback hello)`.
Its history preserved the supplied message ID and the RPC response had a separate ID.
Stop the sample with Ctrl+C when finished.

## Observed exchange

`GET /.well-known/agent-card.json` returned HTTP 200 and advertised
`http://127.0.0.1:9999` with `JSONRPC` and protocol `1.0`. The probe then sent `POST /`
with `A2A-Version: 1.0` and `Content-Type: application/json`.

```json
{
  "jsonrpc": "2.0",
  "id": "92adb425-6f97-41d5-9949-504d9435dd27",
  "method": "SendMessage",
  "params": {
    "message": {
      "messageId": "1eef051d-1633-4478-9b7f-a2bfdbe66c1f",
      "role": "ROLE_USER",
      "parts": [{"text": "ARDA loopback hello"}]
    },
    "configuration": {"acceptedOutputModes": ["text/plain"]}
  }
}
```

The HTTP 200 response echoed the request ID. Its `result.task.id` was
`e8fa2ae6-19fa-4b74-86ca-abd25f63d710`, its `result.task.status.state` was
`TASK_STATE_COMPLETED`, and its first artifact contained the following text.

```text
Hello, World! I have received your request (ARDA loopback hello)
```

## Scope

The probe sends one text part to the port you select on `127.0.0.1` and prints the
peer's returned Message or Task as JSON. It accepts same-origin HTTP interfaces without
a tenant or query string, with a five-second default socket timeout and a 1 MiB response limit.
Use `--socket-timeout SECONDS` before the port when a local peer needs longer to answer.
It skips proxies, redirects, credentials, retries, and follow-up requests. Use a peer
you started yourself and synthetic text. The returned JSON is data from that peer.

The exchange covers the outbound client path only. Production authentication, TLS,
public discovery, inbound requests, task polling or cancellation, streaming, push
notifications, multi-turn context, and a Herdr or Orca handoff are outside this experiment.
