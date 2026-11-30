"""Outbound TCP connections for the device runtime and adapter."""
import itertools
import socket
import time

CONNECT_ATTEMPT_S = 2


def interleaved_connect(address, timeout=None, source_address=None):
    """socket.create_connection that alternates IPv4 and IPv6 addresses (IPv4 first) with a short timeout for each, so a
    network whose IPv6 route silently drops packets costs seconds instead of a full timeout per address."""
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    v4 = [info for info in infos if info[0] == socket.AF_INET]
    v6 = [info for info in infos if info[0] != socket.AF_INET]
    order = [info for pair in itertools.zip_longest(v4, v6) for info in pair if info]
    deadline = time.monotonic() + (timeout or 30)
    error = OSError("no_address")
    for family, kind, proto, _, target in order:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        sock = socket.socket(family, kind, proto)
        sock.settimeout(min(CONNECT_ATTEMPT_S, remaining))
        try:
            if source_address:
                sock.bind(source_address)
            sock.connect(target)
        except OSError as failure:
            sock.close()
            error = failure
            continue
        sock.settimeout(timeout)
        return sock
    raise error


def install():
    """Route every standard-library connection (http.client, urllib, the signal socket) through interleaved_connect."""
    socket.create_connection = interleaved_connect
