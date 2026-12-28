#!/usr/local/bin/python3
"""What crosses this host's own network interface, as whoever listens on the same network hears it: `wire.py FILE`. As root. Every TCP payload is appended to FILE, whole, with who sent
it to whom. ONLY FOR THE RUN'S OWN HOSTS: the story then looks in it for a token, an invite and the words that were typed."""
import socket
import struct
import sys

out = open(sys.argv[1], "ab", buffering=0)
heard = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
while True:
    frame, where = heard.recvfrom(65535)
    if where[0] == "lo" or frame[12:14] != b"\x08\x00" or frame[23] != 6:
        continue
    head = 14 + (frame[14] & 15) * 4
    port_from, port_to = struct.unpack("!HH", frame[head:head + 4])
    data = frame[head + (frame[head + 12] >> 4) * 4:14 + struct.unpack("!H", frame[16:18])[0]]
    if data:
        out.write(b"\n==%s:%d>%s:%d==" % (socket.inet_ntoa(frame[26:30]).encode(), port_from, socket.inet_ntoa(frame[30:34]).encode(), port_to) + data)
