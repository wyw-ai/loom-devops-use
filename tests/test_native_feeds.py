from contextlib import contextmanager
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from host import feeds, native
from sdk.contract import digest
from start import save


class NativeFeeds(unittest.TestCase):
    def test_native_socket_dispatches_import_request(self):
        source = dict(upstream=dict(kind="workspace"))
        expected = digest(source)
        request = json.dumps(dict(source="app", expected=expected)) + "\n"
        connection = Mock()
        connection.makefile.return_value = BytesIO(request.encode())

        @contextmanager
        def listener(path, handler):
            server = SimpleNamespace()
            server.serve_forever = lambda: handler(connection, "", server)
            yield server

        with TemporaryDirectory() as folder, \
                patch("socketserver.UnixStreamServer", listener, create=True), \
                patch.object(feeds, "Store") as store, \
                patch.object(feeds, "sync", return_value="ws-v2") as sync:
            home = Path(folder).resolve()
            site = home / "site"
            site.mkdir()
            save(site / "site.json", dict(source_socket=str(home / "feeds.sock")))
            store.return_value.base_site.return_value = dict(sources=dict(app=source))
            native.serve_feeds(site, home)

        self.assertEqual(json.loads(connection.sendall.call_args.args[0]), dict(ok=True, revision="ws-v2"))
        store.assert_called_once_with(site)
        sync.assert_called_once_with(store.return_value, home, "app", expected)
