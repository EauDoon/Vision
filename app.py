"""Vision | local Ethereum evidence workbench."""
import argparse
import json
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from chain import ChainError, crawl, normalize_address
import dossier
from dossier_page import error_page
import replay_compare
import watch_http
from watch_collection import Collection
from watch_cases import Casework
from reconcile import demo_case, reconcile
from store import DEMO_ADDRESS, Store, digest, encode
from transfer_review import build_packet

VERSION = "2.9.0"
STATIC = Path(__file__).resolve().parent / "static"
FILES = {"/":("index.html","text/html; charset=utf-8"),"/index.html":("index.html","text/html; charset=utf-8"),
         "/static/app.js":("app.js","text/javascript; charset=utf-8"),"/static/style.css":("style.css","text/css; charset=utf-8")}
for asset, mime in (("format.js", "text/javascript; charset=utf-8"), ("dossier.css", "text/css; charset=utf-8"), ("report.html", "text/html; charset=utf-8"), ("report.css", "text/css; charset=utf-8"), ("report-figure.svg", "image/svg+xml")):
    FILES["/static/" + asset] = (asset, mime)
for route, asset, mime in (
    ("/replay/", "replay/index.html", "text/html; charset=utf-8"),
    ("/replay/index.html", "replay/index.html", "text/html; charset=utf-8"),
    ("/replay/review.js", "replay/review.js", "text/javascript; charset=utf-8"),
    ("/replay/atlas.html", "replay/atlas.html", "text/html; charset=utf-8"),
    ("/replay/atlas.css", "replay/atlas.css", "text/css; charset=utf-8"),
    ("/replay/atlas.js", "replay/atlas.js", "text/javascript; charset=utf-8"),
    ("/replay/style.css", "replay/style.css", "text/css; charset=utf-8"),
    ("/replay/favicon.svg", "replay/favicon.svg", "image/svg+xml"),
    ("/favicon.svg", "replay/favicon.svg", "image/svg+xml"),
    ("/favicon.ico", "replay/favicon.svg", "image/svg+xml"),
):
    FILES[route] = (asset, mime)
FILES.update({
    "/watch/": ("watch.html", "text/html; charset=utf-8"),
    "/static/watch.js": ("watch.js", "text/javascript; charset=utf-8"),
    "/static/watch.css": ("watch.css", "text/css; charset=utf-8"),
})
DOSSIER = {"/dossier", "/dossier.json", "/dossier.csv", "/dossier-timeline.csv", "/dossier-peers.csv",
           "/dossier-days.csv", "/dossier-transactions.csv"}
REDIRECTS = {"/replay": "/replay/", "/watch": "/watch/", "/dossier/": "/dossier"}
PUBLIC_RPC = "https://ethereum-rpc.publicnode.com"
BOUNDARY = "Local research workbench. Public-chain observations and simulated case evidence are separate."


class Problem(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def workbench_url(target, received_target):
    if target != received_target:
        raise Problem(404, "Route not found.")
    url = urlsplit(target)
    # Static routes must be explicitly registered. Dynamic page aliases and
    # the API have their own dispatch rules and never fall back to static IO.
    if (url.path not in FILES and not url.path.startswith("/api/")
            and url.path not in {*REDIRECTS, *DOSSIER, "/replay/packet.json"}):
        raise Problem(404, "Route not found.")
    return url


def read_public_asset(route):
    entry = FILES.get(route)
    if entry is None:
        return None
    name, mime = entry
    root = STATIC.resolve()
    asset = (root / name).resolve()
    if not asset.is_relative_to(root):
        raise Problem(404, "Route not found.")
    return asset.read_bytes(), mime


class VisionServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, store, rpc_url=None, crawler=crawl, *, replay_capture=None):
        self.store, self.rpc_url, self.crawler = store, rpc_url, crawler
        self.crawl_lock = threading.Lock()
        self.collection = Collection(store, rpc_url=rpc_url, crawler=crawler)
        self.collection.crawl_lock = self.crawl_lock
        self.investigations = Casework(store, self.collection)
        self.collection.after_window = self.investigations.evaluate_in
        self.stop_scheduler = threading.Event()
        self.replay_packet = replay_compare.packet_bytes(replay_capture)
        super().__init__(("127.0.0.1",port), Handler)

    def run_schedules(self):
        while not self.stop_scheduler.wait(2):
            try:
                self.collection.tick()
            except sqlite3.OperationalError:
                # Another local writer can hold the database. Retry on the next tick.
                continue

    def serve_forever(self, poll_interval=0.5):
        self.stop_scheduler.clear()
        worker = threading.Thread(target=self.run_schedules, name="Vision schedules", daemon=True)
        worker.start()
        try:
            super().serve_forever(poll_interval)
        finally:
            self.stop_scheduler.set()
            worker.join()

    def case(self):
        data = demo_case()
        result = reconcile(data)
        reviews = self.store.reviews(result["evidence_hash"])
        return dict(input=data,result=result,review=reviews[-1] if reviews else None,
                    reviews=reviews,dataset="synthetic",boundary=BOUNDARY)


class Handler(BaseHTTPRequestHandler):
    server_version = "Vision/2"
    sys_version = ""

    def parse_request(self):
        # Preserve the request target before the standard HTTP parser runs.
        # The parser still owns request syntax, methods, versions and headers.
        words = self.raw_requestline.decode("iso-8859-1").split()
        self.received_target = words[1] if len(words) in (2, 3) else None
        return super().parse_request()

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, *args):
        # Never print URLs, wallet identifiers, review content or provider credentials.
        return

    def send_data(self, code, data, mime, download=None):
        self.send_response(code)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'")
        if download:
            self.send_header("Content-Disposition",'attachment; filename="'+download+'"')
        self.end_headers()
        self.wfile.write(data)

    def json(self, code, obj, download=None):
        self.send_data(code,encode(obj).encode(),"application/json; charset=utf-8",download)

    def guard(self, write=False):
        # Bind to loopback and reject DNS rebinding and arbitrary cross-site browser writes.
        host = self.headers.get("Host","")
        port = self.server.server_port
        if host not in {f"127.0.0.1:{port}",f"localhost:{port}"}:
            raise Problem(403,"Local access only; open the printed loopback URL.")
        origin = self.headers.get("Origin")
        if write and ((origin and origin!="http://"+host)
                      or self.headers.get("Sec-Fetch-Site")=="cross-site"):
            raise Problem(403,"Cross-origin writes are not accepted.")

    def payload(self):
        if self.headers.get("Content-Type","").split(";")[0]!="application/json":
            raise Problem(415,"JSON body required.")
        if self.headers.get("Transfer-Encoding"):
            raise Problem(400,"Send a fixed-length JSON body.")
        try: size = int(self.headers.get("Content-Length",""))
        except ValueError: raise Problem(411,"A content length is required.")
        if not 1<=size<=32768: raise Problem(413,"Body must be 1 to 32768 bytes.")
        try:
            data=json.loads(self.rfile.read(size))
        except (ValueError,UnicodeError,RecursionError):
            raise Problem(400,"Invalid JSON.")
        if not isinstance(data,dict): raise Problem(400,"Send a JSON object.")
        return data

    def dispatch(self,write):
        self.guard(write)
        url=workbench_url(self.path, self.received_target)
        path=url.path
        if not write:
            asset = read_public_asset(path)
            if asset is not None:
                return self.send_data(200, *asset)
        if not write and path in REDIRECTS:
            self.send_response(308)
            self.send_header("Location", REDIRECTS[path] + ("?" + url.query if url.query else ""))
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if not write and path in {"/replay/packet.json", "/api/replay-compare"}:
            if url.query:
                raise Problem(400, "This comparison uses the bundled replay observations and accepts no parameters.")
            return self.send_data(200, self.server.replay_packet, "application/json; charset=utf-8")
        if path.startswith("/api/watch/"):
            return watch_http.handle(self, path, url.query, write)
        db=self.server.store
        if not write and path in DOSSIER:
            entered = {}
            try:
                entered = parse_qs(url.query, keep_blank_values=True, max_num_fields=len(dossier.SCOPE))
                packet = dossier.build(db, *dossier.parse_scope(entered))
            except ValueError as exc:
                if path != "/dossier":
                    raise
                # A person submitted a form. Return the form, with what they typed.
                page = error_page(str(exc)[:200], {key: values[0] for key, values in entered.items()})
                return self.send_data(400, page.encode(), "text/html; charset=utf-8")
            if path.endswith(".json"):
                return self.json(200, packet, "vision-address-dossier.json")
            if path == "/dossier-timeline.csv":
                return self.send_data(200, dossier.timeline_csv(packet).encode(), "text/csv; charset=utf-8",
                                      "vision-transfer-timeline.csv")
            if path == "/dossier-transactions.csv":
                return self.send_data(200, dossier.transaction_csv(packet).encode(), "text/csv; charset=utf-8",
                                      "vision-transaction-flows.csv")
            if path == "/dossier-days.csv":
                return self.send_data(200, dossier.daily_csv(packet).encode(), "text/csv; charset=utf-8", "vision-daily-flows.csv")
            if path == "/dossier-peers.csv":
                return self.send_data(200, dossier.peer_csv(packet).encode(), "text/csv; charset=utf-8", "vision-peer-flows.csv")
            if path.endswith(".csv"):
                return self.send_data(200, dossier.event_csv(packet).encode(), "text/csv; charset=utf-8", "vision-transfers.csv")
            return self.send_data(200, dossier.render(packet, db.directory()).encode(), "text/html; charset=utf-8")
        if not write and path=="/api/status":
            return self.json(200,dict(name="Vision",version=VERSION,counts=db.status(),
                rpc_configured=bool(self.server.rpc_url),demo_address=DEMO_ADDRESS,boundary=BOUNDARY))
        if not write and path in ("/api/search","/api/search-export"):
            # Strict parsing rejects an empty query on Python 3.10.
            qs = parse_qs(url.query, keep_blank_values=True, strict_parsing=bool(url.query), max_num_fields=13)
            allowed = {"q", "dataset", "after", "start", "end", "direction", "peer", "asset", "min_raw", "max_raw", "since", "until", "order"}
            if set(qs) - allowed or any(len(values) != 1 for values in qs.values()):
                raise Problem(400, "Use each search parameter once.")
            filters = {key: values[0] for key, values in qs.items()}
            filters.setdefault("q", "")
            if path.endswith("export"):
                return self.json(200, db.search_export(**filters), "vision-index-extract.json")
            return self.json(200, db.search(**filters))
        if not write and path == "/api/labels":
            return self.json(200, {"labels": db.directory()})
        if not write and path=="/api/scans":
            return self.json(200,{"scans":db.scans()})
        if not write and path == "/api/transfer-review":
            if url.query:
                raise Problem(400, "This review covers three fixed blocks and accepts no parameters.")
            # Preserve this readable serialization for the browser preview and its download.
            body = json.dumps(build_packet(), indent=2, ensure_ascii=False, allow_nan=False) + "\n"
            return self.send_data(200, body.encode(), "application/json; charset=utf-8")
        if not write and path=="/api/case":
            return self.json(200,self.server.case())
        if not write and path=="/api/evidence":
            case=self.server.case()
            if case["result"]["status"]!="illustrative" or not case["result"]["evidence_hash"]:
                raise Problem(409,"Cannot export incomplete case lineage.")
            case.update(schema="vision/case-evidence@1",integrity="Canonical JSON SHA-256. Not a signature or proof of authenticity.")
            return self.json(200,{**case,"sha256":digest(case)},"vision-fictional-case.json")
        if write and path=="/api/simulate":
            data=self.payload()
            if set(data)!={"realized_gains","income"}:
                raise Problem(400,"Supply both declared amounts as plain decimal strings.")
            example=demo_case()
            example["declared"]=data
            result=reconcile(example)
            if result["status"]!="illustrative":
                raise Problem(400,"; ".join(result["issues"]))
            return self.json(200,{"result":result,"dataset":"synthetic","persisted":False})
        if write and path=="/api/review":
            data=self.payload()
            if set(data)!={"decision","note"}: raise Problem(400,"Expected decision and note.")
            result=self.server.case()["result"]
            return self.json(201,db.review(result["evidence_hash"],data.get("decision"),data.get("note")))
        if write and path=="/api/crawl":
            data=self.payload()
            if set(data)-{"address","blocks","end"}: raise Problem(400,"Unexpected crawl parameters.")
            addr=normalize_address(data.get("address"))
            count=data.get("blocks",4)
            end=data.get("end")
            if type(count) is not int or not 1<=count<=8: raise Problem(400,"Choose 1 to 8 blocks.")
            if end is not None and (type(end) is not int or not 0<=end<=2**53-1):
                raise Problem(400,"End must be a non-negative block height.")
            if not self.server.rpc_url:
                raise Problem(503,"No provider configured. Restart with --public-rpc, or set VISION_RPC_URL in the server environment.")
            if not self.server.crawl_lock.acquire(blocking=False):
                raise Problem(409,"One crawl is already running.")
            try:
                try:
                    record=self.server.crawler(addr,rpc_url=self.server.rpc_url,end=end,max_blocks=count)
                except ChainError as exc:
                    raise Problem(502,str(exc)) from None
                result=db.record_scan(record)
            finally:
                self.server.crawl_lock.release()
            return self.json(201,result)
        raise Problem(404,"Route not found.")

    def run_method(self,write):
        try:
            self.dispatch(write)
        except Problem as exc:
            self.json(exc.status,{"error":exc.message})
        except (ValueError,TypeError) as exc:
            self.json(400,{"error":str(exc)[:200]})
        except (BrokenPipeError,ConnectionResetError,TimeoutError):
            return
        except Exception:
            self.json(500,{"error":"Internal error. No provider credentials or case data are logged."})

    def do_GET(self): self.run_method(False)
    def do_POST(self): self.run_method(True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port",type=int,default=8765,
                        help="Loopback port to listen on (default: 8765; 0 picks a free port).")
    parser.add_argument("--db",default=os.getenv("VISION_DB","./data/vision.sqlite3"),metavar="FILE",
                        help="SQLite index file, created if missing (default: $VISION_DB or ./data/vision.sqlite3).")
    parser.add_argument("--replay-capture", type=Path, metavar="FILE",
                        help="Show this saved provider capture in the replay dashboard.")
    parser.add_argument("--public-rpc", action="store_true",
                        help=f"Allow block imports through {PUBLIC_RPC}, a keyless public endpoint. "
                             "It sees your IP address and every address you import or watch, and scheduled live "
                             "watches use it as soon as the server starts. VISION_RPC_URL takes priority.")
    args=parser.parse_args()
    if not 0<=args.port<=65535: parser.error("Port out of range.")
    os.umask(0o077)
    try:
        capture = replay_compare.read_json(args.replay_capture) if args.replay_capture else None
        server = VisionServer(args.port, Store(args.db), os.getenv("VISION_RPC_URL") or (PUBLIC_RPC if args.public_rpc else None), replay_capture=capture)
    except (OSError, ValueError, RecursionError, sqlite3.Error) as exc:
        parser.exit(1, f"Cannot start Vision: {exc}\n")
    with server:
        print(f"Vision {VERSION} is running at http://127.0.0.1:{server.server_port} (Ctrl+C to stop)",flush=True)
        try: server.serve_forever()
        except KeyboardInterrupt: pass


if __name__=="__main__": main()
