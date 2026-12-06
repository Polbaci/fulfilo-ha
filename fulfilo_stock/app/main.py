from __future__ import annotations

import logging
import os
import signal
import threading

from .config import load_settings
from .fulfilo import FulfiloClient
from .server import serve
from .sinks.emag import EmagSink
from .orders import OrderService
from .store import Store
from .watch import AccessWatcher
from .sync import SyncService


def main() -> None:
    settings = load_settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log = logging.getLogger("main")

    store = Store(os.path.join(settings.data_dir, "fulfilo.db"))
    client = FulfiloClient(settings.base_url, settings.api_token)
    emag_sink = EmagSink(settings, store)
    service = SyncService(client, store, settings, sinks=[emag_sink])
    orders = OrderService(settings, store, emag_sink.client, client)

    watcher = AccessWatcher(settings, store)
    stop = threading.Event()
    threading.Thread(target=watcher.run_forever, args=(stop,), name="access-watch", daemon=True).start()
    thread = threading.Thread(target=service.run_forever, args=(stop,), name="scheduler", daemon=True)
    thread.start()

    httpd = serve(service, store, settings, watcher, orders)

    def shutdown(*_):
        log.info("Opresc...")
        stop.set()
        service._wake.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
