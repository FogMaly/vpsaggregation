#!/usr/bin/env python3
"""Tiny authoritative UDP DNS server for the isolated netns resolver test."""
from __future__ import annotations

import argparse
import ipaddress
import socket
import struct


def _question(packet: bytes) -> tuple[str, int, int, bytes]:
    if len(packet) < 12:
        raise ValueError("short DNS packet")
    identifier, flags, questions, _, _, _ = struct.unpack("!HHHHHH", packet[:12])
    if flags & 0x8000 or questions != 1:
        raise ValueError("unsupported DNS packet")
    labels: list[str] = []
    offset = 12
    while True:
        if offset >= len(packet):
            raise ValueError("truncated DNS name")
        length = packet[offset]
        offset += 1
        if length == 0:
            break
        if length & 0xC0 or length > 63 or offset + length > len(packet):
            raise ValueError("invalid DNS name")
        labels.append(packet[offset : offset + length].decode("ascii").lower())
        offset += length
    if offset + 4 > len(packet):
        raise ValueError("truncated DNS question")
    query_type, query_class = struct.unpack("!HH", packet[offset : offset + 4])
    if query_class != 1:
        raise ValueError("unsupported DNS class")
    return ".".join(labels), query_type, identifier, packet[12 : offset + 4]


def _response(packet: bytes, records: dict[str, bytes]) -> bytes:
    name, query_type, identifier, question = _question(packet)
    address = records.get(name.rstrip("."))
    answers = 1 if address is not None and query_type == 1 else 0
    header = struct.pack("!HHHHHH", identifier, 0x8180, 1, answers, 0, 0)
    if not answers:
        return header + question
    answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 30, 4) + address
    return header + question + answer


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--record", action="append", required=True)
    arguments = parser.parse_args()
    records: dict[str, bytes] = {}
    for item in arguments.record:
        name, separator, value = item.partition("=")
        if not separator or not name or name.lower() in records:
            return 2
        address = ipaddress.ip_address(value)
        if address.version != 4:
            return 2
        records[name.lower().rstrip(".")] = address.packed
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((arguments.bind, 53))
    while True:
        packet, peer = server.recvfrom(4096)
        try:
            response = _response(packet, records)
        except (UnicodeError, ValueError, struct.error):
            continue
        server.sendto(response, peer)


if __name__ == "__main__":
    raise SystemExit(main())
