"""One POST to an address somebody else chose, without letting it reach our own network."""

import http.client
import ipaddress
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

from django.conf import settings

TIMEOUT = 10
AT_MOST = 20  # seconds for everything, so a server that drips cannot hold a worker


class BadAddress(ValueError):
    """The message is written for the person who entered it."""


def split(url):
    """(is https, host, port, path), or BadAddress."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise BadAddress("This is not a web address.") from None
    near = settings.WEBHOOKS_TO_PRIVATE_ADDRESSES
    if parts.scheme != "https" and not (near and parts.scheme == "http"):
        raise BadAddress("Use an address that starts with https://.")
    if not parts.hostname or parts.username or not url.isascii() or not url.isprintable():
        raise BadAddress("This is not a web address.")
    secure = parts.scheme == "https"
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    return secure, parts.hostname, port or (443 if secure else 80), path.replace(" ", "%20")


def reachable(host, port):
    """An address of this host to connect to. All of them must be public: otherwise a name
    could lead to our database or to the cloud provider's secrets."""
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise BadAddress(f"{host} was not found.") from None
    addresses = [ipaddress.ip_address(row[4][0].partition("%")[0]) for row in found]
    if not settings.WEBHOOKS_TO_PRIVATE_ADDRESSES:
        for address in addresses:
            inner = getattr(address, "ipv4_mapped", None) or address
            if not inner.is_global or inner.is_multicast:
                raise BadAddress(f"{host} is not a public address.")
    return str(addresses[0])


def check(url):
    """Raises BadAddress if we would refuse to post to it."""
    _, host, port, _ = split(url)
    reachable(host, port)


def post(url, body, headers):
    """(status or None, error, milliseconds). Redirects are not followed."""
    start = time.monotonic()
    status, error, connection, timer = None, "", None, None
    try:
        secure, host, port, path = split(url)
        # Connect to the very address that was checked: a second lookup could answer differently.
        line = socket.create_connection((reachable(host, port), port), TIMEOUT)
        timer = threading.Timer(AT_MOST, _cut, [line])
        timer.daemon = True
        timer.start()
        connection = http.client.HTTPConnection(host, port, timeout=TIMEOUT)
        connection.sock = line
        if secure:
            connection.default_port = 443
            context = ssl.create_default_context()
            connection.sock = context.wrap_socket(line, server_hostname=host)
        connection.request("POST", path, body, headers)
        status = connection.getresponse().status
        if not 200 <= status < 300:
            error = f"It answered {status}."
    except BadAddress as problem:
        error = str(problem)
    except ssl.SSLError:
        error = "Its certificate could not be trusted."
    except TimeoutError:
        error = "It did not answer in time."
    except (OSError, http.client.HTTPException, ValueError):
        error = "It could not be reached."
    finally:
        if timer:
            timer.cancel()
            line.close()
        if connection:
            connection.close()
    return status, error, int(1000 * (time.monotonic() - start))


def _cut(line):
    try:
        line.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
