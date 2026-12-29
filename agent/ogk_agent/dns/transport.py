"""DNS wire format and UDP/TCP transport for the loopback proxy."""

from collections.abc import Callable
from contextlib import ExitStack
import socket
import logging
from socketserver import BaseRequestHandler, StreamRequestHandler, ThreadingTCPServer, ThreadingUDPServer, UDPServer
from threading import BoundedSemaphore, Event, Thread

import dns.exception
import dns.flags
import dns.message
import dns.opcode
import dns.query
import dns.rcode
import dns.rdataclass


QueryHandler = Callable[[dns.message.Message], dns.message.Message]


def make_reply(query: dns.message.Message, rcode: int) -> dns.message.Message:
    response = dns.message.make_response(query, recursion_available=True)
    response.set_rcode(dns.rcode.Rcode(rcode))
    return response


class AdapterResolvers:
    """Use only DNS addresses from the leased adapter and the configured fallback."""
    def __init__(self, fallback):
        self.fallback = fallback
        self.addresses = ()
        self.preferred = None
        self.refresh({})

    def refresh(self, snapshot):
        from ipaddress import ip_address
        from uuid import UUID
        addresses = []
        for row in snapshot.get("Families", []):
            original = row.get("OriginalAddresses") or row.get("StaticAddresses") or []
            if row["Family"] == "IPv4" and not row.get("StaticAddresses"):
                try:
                    import winreg
                    path = r"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces" + "\\{%s}" % UUID(snapshot["AdapterGuid"])
                    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
                        current = winreg.QueryValueEx(key, "DhcpNameServer")[0].replace(",", " ").split()
                    original = current or original
                except (ImportError, OSError, ValueError, KeyError):
                    pass
            addresses.extend(original)
        valid = []
        for raw in [*addresses, self.fallback]:
            try:
                ip = ip_address(str(raw))
            except ValueError:
                continue
            ip = getattr(ip, "ipv4_mapped", None) or ip
            if (ip.is_loopback or ip.is_multicast or ip.is_unspecified or ip.is_link_local
                    or str(ip) == "255.255.255.255"):
                continue
            if str(ip) not in valid:
                valid.append(str(ip))
        candidates = tuple(valid[:2] + ([valid[-1]] if len(valid) > 2 else []))
        if self.addresses != candidates:
            self.addresses = candidates
            self.preferred = None

    def resolve(self, query):
        addresses, first = self.addresses, self.preferred
        for host in sorted(addresses, key=lambda item: item != first):
            reply = forward_udp(query, (host, 53))
            if reply.rcode() != dns.rcode.SERVFAIL:
                self.preferred = host
                return reply
        return make_reply(query, dns.rcode.SERVFAIL)


def forward_udp(query: dns.message.Message, upstream: tuple[str, int]) -> dns.message.Message:
    if isinstance(upstream, AdapterResolvers):
        return upstream.resolve(query)
    host, port = upstream
    try:
        reply, _ = dns.query.udp_with_fallback(query, host, port=port, timeout=2.0)
        return reply
    except (OSError, dns.exception.DNSException):
        return make_reply(query, dns.rcode.SERVFAIL)


def handle_wire(wire: bytes, handle_query: QueryHandler, *, udp: bool) -> bytes | None:
    try:
        query = dns.message.from_wire(wire)
    except dns.exception.DNSException:
        return None

    if query.flags & dns.flags.QR:
        return None
    if len(query.question) != 1:
        response = make_reply(query, dns.rcode.FORMERR)
    elif query.opcode() != dns.opcode.QUERY or query.question[0].rdclass != dns.rdataclass.IN:
        response = make_reply(query, dns.rcode.NOTIMP)
    elif any(b"." in label for label in query.question[0].name.labels):
        response = make_reply(query, dns.rcode.REFUSED)
    else:
        response = handle_query(query)

    max_size = max(512, min(query.payload, 4096)) if udp else 65535
    try:
        return response.to_wire(max_size=max_size, prefer_truncation=udp)
    except dns.exception.TooBig:
        return make_reply(query, dns.rcode.SERVFAIL).to_wire(max_size=max_size)


def udp_handler(handle_query: QueryHandler) -> type[BaseRequestHandler]:
    class Handler(BaseRequestHandler):
        def handle(self) -> None:
            wire, listener = self.request
            reply = handle_wire(wire, handle_query, udp=True)
            if reply is not None:
                listener.sendto(reply, self.client_address)

    return Handler


def tcp_handler(handle_query: QueryHandler, stop: Event | None = None) -> type[StreamRequestHandler]:
    class Handler(StreamRequestHandler):
        def handle(self) -> None:
            self.request.settimeout(3.0)
            try:
                while stop is None or not stop.is_set():
                    length = self.rfile.read(2)
                    if len(length) != 2:
                        return
                    size = int.from_bytes(length, "big")
                    wire = self.rfile.read(size)
                    if not size or len(wire) != size:
                        return
                    reply = handle_wire(wire, handle_query, udp=False)
                    if reply is None:
                        return
                    self.request.sendall(len(reply).to_bytes(2, "big") + reply)
            except OSError:
                return

    return Handler


def _exclusive_bind(listener: socket.socket) -> None:
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)


class _UDPServer(ThreadingUDPServer):
    daemon_threads = True
    allow_reuse_address = False
    _slots = BoundedSemaphore(64)

    def server_bind(self) -> None:
        _exclusive_bind(self.socket)
        super().server_bind()

    def process_request(self, request, client_address) -> None:
        if not self._slots.acquire(blocking=False):
            logging.warning("DNS UDP concurrency cap reached; dropping excess query")
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class _IPv6UDPServer(_UDPServer):
    address_family = socket.AF_INET6


class _TCPServer(ThreadingTCPServer):
    daemon_threads = True

    def server_bind(self) -> None:
        _exclusive_bind(self.socket)
        super().server_bind()


class _IPv6TCPServer(_TCPServer):
    address_family = socket.AF_INET6


def serve_udp(port: int, handle_query: QueryHandler) -> None:
    with _UDPServer(("127.0.0.1", port), udp_handler(handle_query)) as server:
        print(f"DNS lab listening on 127.0.0.1:{server.server_address[1]}", flush=True)
        server.serve_forever()


class DnsServerGroup:
    """Bind all listeners before publishing readiness; own their shutdown together."""

    def __init__(self, port: int, handle_query: QueryHandler, *, ipv6: bool = True) -> None:
        self.port = port
        self._handle_query = handle_query
        self._ipv6 = ipv6
        self._sockets = ExitStack()
        self._workers: list[tuple[UDPServer | ThreadingTCPServer, Thread]] = []
        self._stop = Event()
        self.failed = Event()

    def _serve(self, server: UDPServer | ThreadingTCPServer) -> None:
        try:
            server.serve_forever(poll_interval=0.1)
        except Exception:
            logging.exception("DNS listener failed")
        finally:
            if not self._stop.is_set():
                self.failed.set()

    def start(self) -> None:
        if self._stop.is_set():
            raise RuntimeError("Create a new DNS listener group after closing it")
        if self._workers:
            raise RuntimeError("DNS listeners are already running")
        try:
            udp = udp_handler(self._handle_query)
            tcp = tcp_handler(self._handle_query, self._stop)
            # Port zero is for labs. A free UDP port may be reserved for TCP or IPv6.
            requested = self.port
            for attempt in range(8):
                with ExitStack() as sockets:
                    primary = sockets.enter_context(_UDPServer(("127.0.0.1", requested), udp))
                    self.port = int(primary.server_address[1])
                    try:
                        servers: list[UDPServer | ThreadingTCPServer] = [
                            primary, sockets.enter_context(_TCPServer(("127.0.0.1", self.port), tcp)),
                        ]
                        if self._ipv6:
                            servers.extend([
                                sockets.enter_context(_IPv6UDPServer(("::1", self.port), udp)),
                                sockets.enter_context(_IPv6TCPServer(("::1", self.port), tcp)),
                            ])
                    except OSError as exc:
                        if requested or attempt == 7 or getattr(exc, "winerror", None) not in (10013, 10048):
                            raise
                        continue
                    self._sockets.enter_context(sockets.pop_all())
                    break
            for server in servers:
                worker = Thread(target=self._serve, args=(server,), name="agent-dns", daemon=True)
                worker.start()
                self._workers.append((server, worker))
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._stop.set()
        for server, worker in self._workers:
            if worker.is_alive():
                server.shutdown()
            worker.join(timeout=5)
        self._workers.clear()
        self._sockets.close()


def serve_dns(port: int, handle_query: QueryHandler, *, ipv6: bool = True) -> None:
    group = DnsServerGroup(port, handle_query, ipv6=ipv6)
    try:
        group.start()
        print(f"DNS proxy listening on loopback:{group.port} (UDP/TCP)", flush=True)
        while not group.failed.wait(0.5):
            pass
        raise RuntimeError("DNS listener stopped unexpectedly")
    finally:
        group.close()
