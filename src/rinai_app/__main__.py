"""CLI entrypoint for `python3 -m rinai_app`."""

from __future__ import annotations

import logging
import signal
import sys
import threading

from rinai_el import EchonetClient

from .config import load_config
from .controller import RinaiController
from .db import RinaiDB
from .server import RinaiHTTPServer


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logger = logging.getLogger("rinai_app")
    config = load_config()

    if config.bind_ip in ("", "0.0.0.0"):
        logger.warning(
            "RINAI_BIND_IP is %r. If nichicon-ess.service is running on 0.0.0.0:%d, "
            "binding 0.0.0.0:%d can collide with its UDP replies! Use a dedicated secondary IP "
            "(e.g. RINAI_BIND_IP=192.0.2.42).",
            config.bind_ip,
            config.echonet_port,
            config.echonet_port,
        )

    db = RinaiDB(config.db_path)
    client = EchonetClient(
        bind_ip=config.bind_ip,
        local_ip=config.local_ip,
        port=config.echonet_port,
        target_port=config.target_port,
    )
    controller = RinaiController(config, db, client)
    httpd = RinaiHTTPServer((config.http_host, config.http_port), controller)

    def _handle_signal(signum: int, _frame: object) -> None:
        logger.info("Received signal %d, shutting down...", signum)
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    logger.info(
        "Starting ECO ONE server target=%s bind=%s:%d http=%s:%d db=%s",
        config.target_ip,
        config.bind_ip,
        config.echonet_port,
        config.http_host,
        config.http_port,
        config.db_path,
    )
    controller.start()
    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        controller.stop()
        httpd.server_close()
        db.close()
        logger.info("Shutdown complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
