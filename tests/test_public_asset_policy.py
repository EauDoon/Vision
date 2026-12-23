import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import app


class PublicAssetPolicy(unittest.TestCase):
    # Expected public surface is independent of the server's route table.
    routes = {
        "/": "index.html", "/index.html": "index.html", "/watch/": "watch.html",
        "/favicon.svg": "replay/favicon.svg", "/favicon.ico": "replay/favicon.svg",
        **{"/static/" + name: name for name in (
            "app.js", "format.js", "style.css", "dossier.css", "report.html", "report.css",
            "report-figure.svg", "watch.js", "watch.css",
        )},
        "/replay/": "replay/index.html",
        **{"/replay/" + name: "replay/" + name for name in (
            "index.html", "review.js", "atlas.html", "atlas.css", "atlas.js", "style.css",
            "favicon.svg",
        )},
    }
    formats = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
               ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}

    def handler(self, path):
        handler = object.__new__(app.Handler)
        handler.path = path
        handler.received_target = path
        handler.headers = {"Host": "localhost:4173"}
        handler.server = SimpleNamespace(server_port=4173, store=None)
        handler.send_data = Mock()
        return handler

    def test_every_public_route_and_alias_reads_only_its_declared_asset(self):
        self.assertEqual(set(app.FILES), set(self.routes))
        for route, name in self.routes.items():
            with self.subTest(route=route), patch.object(Path, "read_bytes", autospec=True, return_value=b"sample") as read:
                handler = self.handler(route + "?edition=blue")
                handler.dispatch(False)
                read.assert_called_once_with((app.STATIC / name).resolve())
                handler.send_data.assert_called_once_with(200, b"sample", self.formats[Path(name).suffix])

    def test_unlisted_routes_and_write_methods_never_consult_the_filesystem(self):
        for route, write in [("/static/sample-brochure.html", False), ("/replay/", True)]:
            with self.subTest(route=route), patch.object(Path, "resolve", autospec=True) as locate, \
                 patch.object(Path, "read_bytes", autospec=True) as read:
                handler = self.handler(route)
                with self.assertRaises(app.Problem) as failure:
                    handler.dispatch(write)
                self.assertEqual(failure.exception.status, 404)
                locate.assert_not_called()
                read.assert_not_called()
                handler.send_data.assert_not_called()

    def test_an_approved_route_still_requires_a_public_canonical_location(self):
        # The resolver returns inert path labels. The byte reader is a spy.
        public = Path("sample-assets").absolute()
        other = Path("sample-staging", "guide.css").absolute()
        with patch.object(Path, "resolve", autospec=True, side_effect=[public, other]), \
             patch.object(Path, "read_bytes", autospec=True, return_value=b"sample") as read:
            handler = self.handler("/static/style.css")
            with self.assertRaises(app.Problem) as failure:
                handler.dispatch(False)
            self.assertEqual(failure.exception.status, 404)
            read.assert_not_called()
            handler.send_data.assert_not_called()
