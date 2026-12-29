"""Background threads of the leader side, alive only while live monitoring runs."""
import threading
import time
from contextlib import contextmanager

from .leader import DEFAULT_PORT, LeaderHub, leader_strategies
from .leader_watch import LeaderWatcher
from .ledger import Ledger
from .security import Blocked, deny
from .signals import SignalGate, SignalServer
from .trade_venues import Rejected
from .transport import TransportError
from .watch_feeds import FEEDS, WatchLoop


@contextmanager
def open_hub(directory, cfg, source, venues=None, clock=time.time):
    ledger = Ledger(directory, "live", cfg)
    try:
        yield LeaderHub(cfg, ledger, source, venues, clock)
    finally:
        ledger.close()


class LeaderRuntime:
    def __init__(self, directory, cfg, source, venues, active=lambda: True, feeds=None, clock=time.time):
        self.dir, self.cfg, self.source, self.venues = directory, cfg, source, venues
        self.active, self.feeds, self.clock = active, feeds or {}, clock
        self.done, self.wake = threading.Event(), threading.Event()
        self.threads, self.servers, self.transports = [], [], {}

    def hub(self):
        return open_hub(self.dir, self.cfg, self.source, self.venues, self.clock)

    def running(self):
        return not self.done.is_set() and self.active()

    def _spawn(self, fn, *a):
        t = threading.Thread(target=fn, args=a, daemon=True, name="zapi-leader")
        t.start()
        self.threads.append(t)

    def start(self):
        lead = self.cfg.get("leader") or {}
        on = {s: c for s, c in leader_strategies(self.cfg).items() if c.get("enabled", True)}
        if not on:
            return self
        if hasattr(self.source, "can_write") and not self.source.can_write():
            deny("blocked_credentials", "El modo líder requiere HIFAS_BRIDGE_AGENT_KEY; el token hbr_ es de solo lectura.")
        gate = SignalGate(self.hub, self.cfg, self.dir, self.clock, self.running, self.wake.set)
        try:
            for ch, port in (("api", lead.get("signal_port", DEFAULT_PORT)), ("tradingview", lead.get("tradingview_port"))):
                if any(ch in c.get("signals", []) for c in on.values()):
                    try:
                        self.servers.append(SignalServer(gate, ch, port).start())
                    except OSError:
                        deny("blocked_allowlist", f"El puerto {port} para señales no está disponible.")
        except Blocked:
            self.stop()
            raise
        self._spawn(self._publish)
        from .exchanges import adapter_disabled, disabled_message
        for s, c in on.items():
            if c.get("watch"):
                venue = self.venues.get(c["service"])
                if getattr(venue, "unavailable", False) or adapter_disabled(getattr(venue, "kind", None)):
                    self.transports[s] = "disabled"
                    with self.hub() as hub:
                        hub.ledger.audit("blocked_unavailable", service=c["service"], strategy=s,
                                         reason=disabled_message(venue.kind))
                    continue
                self._spawn(self._watch, s, c["service"])
        return self

    def stop(self):
        self.done.set()
        self.wake.set()
        for srv in self.servers:
            srv.stop()
        self.servers = []
        for t in self.threads:
            t.join(timeout=3)
        self.transports = {}

    def _publish(self):
        with self.hub() as hub:
            while self.running():
                try:
                    hub.flush()
                except Exception:
                    hub._once("leader", "flush", "Error interno al publicar eventos del líder.")
                self.wake.wait(2)
                self.wake.clear()

    def _watch(self, s, service):
        with self.hub() as hub:
            venue = self.venues[service]
            w = LeaderWatcher(hub, s, venue)
            feed = self.feeds.get(s) or FEEDS[venue.kind](venue, w.symbols, clock=self.clock)
            w.v = feed
            loop = WatchLoop(w, feed, self.clock)
            try:
                while self.running():
                    try:
                        if loop.step(1.0):
                            self.wake.set()
                        self.transports[s] = loop.transport
                        if feed.ws is None:
                            self.done.wait(1.0)
                    except (Blocked, TransportError, Rejected) as e:
                        self.transports[s] = "error"
                        hub._once(s, "watch", f"Vigilante del líder: {e}")
                        self.done.wait(5)
                    except Exception:
                        self.transports[s] = "error"
                        hub._once(s, "watch", "Error interno del vigilante del líder.")
                        self.done.wait(10)
            finally:
                feed.close()
