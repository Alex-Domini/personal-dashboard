"""Perform the system resolver call in an expendable child process."""

import json
import socket
import sys

MAX_ADDRESSES = 64


def main(host: str) -> None:
    try:
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except OSError:
        raise SystemExit(1) from None
    if len(answers) > MAX_ADDRESSES:
        raise SystemExit(1)
    addresses = []
    for family, _, _, _, sockaddr in answers:
        if family == socket.AF_INET6 and sockaddr[3]:
            raise SystemExit(1)
        if family in (socket.AF_INET, socket.AF_INET6):
            addresses.append((family, sockaddr[0]))
    print(json.dumps(addresses))


if __name__ == "__main__":
    main(sys.argv[1])
