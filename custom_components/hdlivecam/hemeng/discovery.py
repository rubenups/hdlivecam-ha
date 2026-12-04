"""Find cameras on the local network. No credentials needed.

The camera answers a search beacon sent straight to its address (not a
broadcast one) at the UDP port written in the beacon, so every search uses its
own ephemeral port and several searches can run at the same time.
"""

from __future__ import annotations

from collections.abc import Iterable
import ipaddress
import socket
import time

from .protocol import DISCOVERY_PORT, Announce, build_discovery, parse_announce

MAX_HOSTS = 1024  # never sweep more than this many addresses per network


def _udp_socket() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.bind(("0.0.0.0", 0))
    return sock


def _search(targets: list[str], timeout: float, interval: float, want: str | None) -> dict[str, Announce]:
    found: dict[str, Announce] = {}
    with _udp_socket() as sock:
        port = sock.getsockname()[1]
        beacon = build_discovery(port, port)
        end = time.monotonic() + timeout
        next_send = 0.0
        while True:
            now = time.monotonic()
            if now >= end:
                break
            if now >= next_send:
                for target in targets:
                    try:
                        sock.sendto(beacon, (target, DISCOVERY_PORT))
                    except OSError:
                        pass
                next_send = now + interval
            sock.settimeout(max(0.05, min(next_send, end) - now))
            try:
                data, addr = sock.recvfrom(2048)
            except OSError:  # timeout, or an ICMP error from a previous send
                continue
            announce = parse_announce(data, addr[0])
            if announce is None:
                continue
            found[addr[0]] = announce
            if want is not None and addr[0] == want:
                break
    return found


def probe(host: str, timeout: float = 3.0) -> Announce | None:
    """Ask one address. None if no camera of this kind answers."""
    return _search([host], timeout, 0.5, want=host).get(host)


def networks_around(addresses: Iterable[tuple[str, int]]) -> list[ipaddress.IPv4Network]:
    """(address, prefix) of the local interfaces -> networks worth sweeping.
    Big networks are reduced to the /24 around the address."""
    nets: list[ipaddress.IPv4Network] = []
    for address, prefix in addresses:
        try:
            ip = ipaddress.IPv4Address(address)
        except ValueError:
            continue
        if ip.is_loopback or ip.is_link_local or not ip.is_private:
            continue
        net = ipaddress.IPv4Network(f"{address}/{max(prefix, 0)}", strict=False)
        if net.num_addresses > MAX_HOSTS + 2:
            net = ipaddress.IPv4Network(f"{address}/24", strict=False)
        if net not in nets:
            nets.append(net)
    return nets


def local_networks() -> list[ipaddress.IPv4Network]:
    """Fallback when the caller does not know the interfaces: the /24 of this
    machine's main address."""
    addresses = set()
    try:
        for res in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addresses.add(res[4][0])
    except OSError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("192.0.2.1", 9))  # no packet is sent
            addresses.add(sock.getsockname()[0])
        except OSError:
            pass
    return networks_around((address, 24) for address in addresses)


def sweep(networks: Iterable[ipaddress.IPv4Network] | None = None, timeout: float = 4.0) -> list[Announce]:
    """Search every address of the given networks (default: the local /24)."""
    targets: list[str] = []
    for net in networks if networks is not None else local_networks():
        targets += [str(host) for host in list(net.hosts())[:MAX_HOSTS]]
    if not targets:
        return []
    targets.append("255.255.255.255")
    return sorted(_search(targets, timeout, 1.5, want=None).values(), key=lambda a: a.host)
