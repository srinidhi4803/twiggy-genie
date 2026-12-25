"""Offline tests of the black-box evaluator itself; never claim live MCP coverage."""

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from evals.mcp_external import REQUIRED_TOOLS, Catalogue, MCPClient, clean_error, profile


class WireStub(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/eval/token":
            answer = {"token": "a" * 43}
        else:
            assert self.headers["Authorization"] == "Bearer " + "a" * 43
            method = body["method"]
            if method == "notifications/initialized":
                self.send_response(202)
                self.end_headers()
                return
            if method == "initialize":
                result = {"protocolVersion": "2025-03-26"}
            elif method == "tools/list":
                result = {"tools": [{"name": name} for name in REQUIRED_TOOLS]}
            elif method == "tools/call":
                result = {"structuredContent": {"items": []}}
            else:
                raise AssertionError(method)
            answer = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        raw = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class TestExternalEvaluator(unittest.TestCase):
    def test_public_wire_handshake_and_return_data(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), WireStub)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = MCPClient(f"http://127.0.0.1:{server.server_port}", profile(), "2025-03-26")
            self.assertEqual(client.call("view_cart"), {"items": []})
            self.assertEqual(client.tool_calls, 1)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_redacts_confirmation_and_bearer_shape(self):
        self.assertEqual(clean_error("token=" + "a" * 43), "token=[REDACTED]")

    def test_oracle_rejects_inaccurate_price_and_eta(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            restaurant = {
                "id": "R1",
                "city": "Bengaluru",
                "description": "Normal.",
                "is_open": True,
                "lat": 12.0,
                "lng": 77.0,
            }
            dish = {
                "id": "D1",
                "restaurant_id": "R1",
                "name": "Dosa",
                "veg_type": "veg",
                "jain_friendly": False,
                "spice_level": 3,
                "allergens": [],
                "price": 100,
                "prep_minutes": 10,
            }
            (root / "restaurants.json").write_text(json.dumps([restaurant]))
            (root / "dishes.json").write_text(json.dumps([dish]))
            c = Catalogue(root)
            view = dict(dish, price_paise=10000, line_total_paise=10000, quantity=1, eta_minutes=11)
            c.verify_dish(view, profile())
            with self.assertRaisesRegex(AssertionError, "Price mismatch"):
                c.verify_dish(dict(view, price_paise=1), profile())
            with self.assertRaisesRegex(AssertionError, "ETA mismatch"):
                c.verify_dish(dict(view, eta_minutes=10), profile())


if __name__ == "__main__":
    unittest.main()
