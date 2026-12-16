"""Temporary local receiver for a generated Tripo viewer GLB."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "candidates" / "tripo" / "raw_v3"
OUT.mkdir(parents=True, exist_ok=True)
DEST = OUT / "tripo_studio_h35_pbr_meshopt_v3.glb"


class Handler(BaseHTTPRequestHandler):
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        data = self.rfile.read(length)
        name = self.headers.get("X-Dent-Name", DEST.name)
        dest = OUT / Path(name).name
        dest.write_bytes(data)
        body = f"{dest.name}:{len(data)}".encode("utf-8")
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        print(fmt % args, flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8768), Handler).serve_forever()
