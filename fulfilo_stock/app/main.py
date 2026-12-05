from __future__ import annotations

import logging
import os
import signal
import threading

from .config import load_settings
from .fulfilo import FulfiloClient
from .server import serve
from .sinks.emag import EmagSink
from .store import Store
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
    service = SyncService(client, store, settings, sinks=[EmagSink(settings, store)])

    stop = threading.Event()
    thread = threading.Thread(target=service.run_forever, args=(stop,), name="scheduler", daemon=True)
    thread.start()

    httpd = serve(service, store, settings)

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
