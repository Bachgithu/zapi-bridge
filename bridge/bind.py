"""Listen address for the panel and the signal listeners.

The default is 127.0.0.1, so nothing is reachable from another machine. Inside a container the
process must listen on 0.0.0.0 for Docker's published ports to reach it; set ZAPI_BIND=0.0.0.0 in
the container environment (never in .env) and publish the ports on 127.0.0.1 of the host only.
The Host/Origin checks of the panel and the HMAC API still accept only 127.0.0.1 and localhost.
"""
import os

LOOPBACK = "127.0.0.1"
ALLOWED = (LOOPBACK, "0.0.0.0")


def bind_host(env=None):
    env = os.environ if env is None else env
    value = (env.get("ZAPI_BIND") or LOOPBACK).strip()
    if value not in ALLOWED:
        raise ValueError("ZAPI_BIND debe ser 127.0.0.1 o 0.0.0.0. / ZAPI_BIND must be 127.0.0.1 or 0.0.0.0.")
    return value
