import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
import pytest

@contextmanager
def run_server(handler=SimpleHTTPRequestHandler):
    """Run a local HTTP server for the duration of the block, yielding its base URL.

    Port 0 lets the OS pick a free one, so a leftover server never collides.
    serve_forever() is the accept loop and blocks until shutdown(), so it gets
    its own thread -- otherwise the caller never reaches its own request.
    """
    server = ThreadingHTTPServer(('localhost', 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://localhost:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

@pytest.fixture
def server_url():
    """A running server for one test, torn down afterwards."""
    with run_server() as url:
        yield url


def make_capture_handler(status=201, body=None):
    """Build a handler class that records every request it receives.

    Returns (handler_class, received). The server instantiates the handler once
    per request, so the record list is closed over rather than stored on self.
    """
    received = []
    response_body = json.dumps({"status": "ok"} if body is None else body).encode()

    class CaptureHandler(BaseHTTPRequestHandler):
        def _capture(self):
            # The base class parses the request line and headers but never the
            # body. Leaving those bytes unread desyncs the next keep-alive
            # request, so always drain exactly Content-Length.
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            try:
                parsed = json.loads(raw) if raw else None
            except json.JSONDecodeError:
                parsed = None
            received.append({
                "method": self.command,
                "path": self.path,
                "headers": dict(self.headers),
                "body": parsed,
                "raw_body": raw,
            })
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response_body)))
            self.end_headers()
            self.wfile.write(response_body)

        # Dispatch is getattr(self, 'do_' + method), so each verb needs a name.
        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _capture

        def log_message(self, *args):
            pass  # keep pytest output clean

    return CaptureHandler, received

@pytest.fixture
def capture_server():
    """A server that records requests. Yields (url, received)."""
    handler, received = make_capture_handler()
    with run_server(handler) as url:
        yield url, received

@pytest.fixture
def token_server():
    """A capture server that answers every request like /service-auth/token. Yields (url, received)."""
    handler, received = make_capture_handler(status=200, body={"token": "service.jwt", "expiresInMs": 300000})
    with run_server(handler) as url:
        yield url, received
