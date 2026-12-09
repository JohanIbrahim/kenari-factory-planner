"""Internal Python planning engine behind the Nuxt planner service.

The engine runs the replanning coordinator, simulator client, inbox harness, and commit journal.
It listens on loopback only and accepts the engine credentials that the Nuxt server holds.
Browsers talk to the Nuxt service, never to this process.
"""

import ipaddress
import os
import sys
from urllib.parse import urlsplit

from planner_service import load_environment, serve


def engine_address(url):
    parts = urlsplit(url)
    if parts.scheme != "http" or not parts.hostname or parts.port is None or parts.path not in ("", "/"):
        raise ValueError("ENGINE_URL must look like http://127.0.0.1:8092")
    host = "127.0.0.1" if parts.hostname == "localhost" else parts.hostname
    if not ipaddress.ip_address(host).is_loopback:
        raise ValueError("the planning engine must listen on a loopback address")
    return host, parts.port


def main():
    load_environment()
    try:
        bind, port = engine_address(os.getenv("ENGINE_URL", "http://127.0.0.1:8092"))
    except ValueError as exc:
        sys.exit(f"planning engine configuration error: {exc}")
    serve(bind=bind, port=port, planner_token=os.getenv("ENGINE_PLANNER_TOKEN"),
          approver_token=os.getenv("ENGINE_APPROVER_TOKEN"))


if __name__ == "__main__":
    main()
