#!/usr/bin/env python3
"""Loopback only. Usage: test_alternate.py BASE [h265|h264|both] [SECONDS] [RUNS] [--probe].

Requires the installed matching SteamVR driver and a closed standalone GUI.
Each .h265 or .h264 file contains exactly one lane, with restored Annex-B prefixes.
"""
import argparse
import json
import math
import os
from pathlib import Path
import select
import statistics
import socket
import struct
import subprocess as sp
import sys
import time
from contextlib import ExitStack

RENDER = int(os.environ.get("PBS_RENDER_SIZE", "1920"))
QUALITY, PIXELS, WIDTH, CUT = {1664:(1,1120,1280,384), 1920:(2,1280,1472,448),
                               2160:(3,1440,1536,624), 2560:(4,1696,1792,768)}[RENDER]
HZ = int(os.environ.get("PBS_REFRESH","72"))
RATE = int(os.environ.get("PBS_TEST_BITRATE","30000"))
SHARP = int(os.environ.get("PBS_SHARPEN","0"))
IP = "127.0.0.1"
PORTS = (29702, 29704)
CLOCK = time.monotonic
HEADER = struct.Struct("<IBB4f3f4xQf4xQIIII")
assert HEADER.size == 78


def check(ok, *info):
    if not ok:
        raise AssertionError(info)


def readn(sock, count):
    data = bytearray()
    while len(data) < count:
        part = sock.recv(count - len(data))
        if not part:
            raise EOFError(f"short read {len(data)}/{count}")
        data.extend(part)
    return bytes(data)


def send(sock, cmd):
    obj = dict(app_version="1.2.10", connection_mode=1, model="PICO Neo3 Pro",
               device_name="Test Neo3", rom_version="5.9.9", hmd_battery=80,
               left_battery=70, right_battery=60, sn="LOCAL", link_id="LOCAL-1")
    sock.sendto(b"\x8b\x2a" + json.dumps(dict(cmdType=cmd, cmdObject=obj)).encode(), (IP, 29875))


def wait(sock, cmd, last=None):
    until = CLOCK() + 10
    while CLOCK() < until:
        sock.settimeout(max(0.01, until - CLOCK()))
        data, address = sock.recvfrom(8192)
        if address != (IP, 29875):
            continue
        check(data.startswith(b"/>"), "bad discovery prefix", address)
        msg = json.loads(data[2:])
        if msg["cmdType"] == cmd and (last is None or msg.get("pcLinkId") != last):
            return msg
    raise TimeoutError(f"no fresh command {cmd}")


def motion(frames, elapsed, force):
    stamp = time.monotonic_ns()
    # Both yaw signs, plus nonzero X/Y/Z so sign mistakes cannot pass as zero.
    half = .15 * math.cos(2.8 * elapsed)
    body = bytearray(456)
    struct.pack_into("<7f4xQf", body, 0, 0., math.sin(half), 0., math.cos(half),
                     .16, 1.63, -.21, stamp, -2000.0 if force else .064)
    if os.environ.get("PBS_TEST_MOTION")=="1":
        # Derivative in rad/s of yaw = 0.30 * cos(2.8 * elapsed).
        struct.pack_into("<3f",body,80,0.,-.84*math.sin(2.8*elapsed),0.)
    frames[stamp] = struct.unpack_from("<7f", body)
    for off, x in ((104, -.3), (272, .3)):
        struct.pack_into("<7f", body, off, 0., 0., 0., 1., x, 1.2, -.25)
        struct.pack_into("<Q", body, off + 56, stamp)
        struct.pack_into("<I", body, off + 136, 2)
    return struct.pack("<BI", 17, len(body)) + body


class Lane:
    def __init__(self, number, codec, stream, file, sign):
        self.number = number
        self.hevc = codec == "h265"
        self.sock, self.file, self.sign = stream, file, sign
        self.buffer = bytearray()
        self.ids, self.keys, self.types, self.bad = [], [], [], []
        self.signs = set()
        self.first_header = self.start = None
        self.frame_header = None
        self.match = 0
        self.timing = []
        self.finished = False

    def receive(self, frames, target):
        data = self.sock.recv(256 * 1024)
        check(data, "video EOF", self.number)
        self.buffer.extend(data)
        while len(self.buffer) >= HEADER.size and not self.finished:
            if self.first_header is None:
                self.first_header = CLOCK()
            h = HEADER.unpack_from(self.buffer)
            n, codec, eye = h[:3]
            check(0 < n < 4 * 1024 * 1024 and codec == (98 if self.hevc else 96)
                  and eye == 255, "invalid header", self.number, n, codec, eye)
            check(h[-1] == RATE * 500, "incorrect rate for PICO panel", h[-1])
            idx, depth, stamp = h[10:13]
            check(idx % 2 == self.number and depth == 200.0,
                  "index or depth", idx, depth)
            check(stamp in frames, "unknown or stale HMD timestamp", self.number, idx, stamp)
            if len(self.buffer) < HEADER.size + n:
                break
            nal = self.buffer[HEADER.size:HEADER.size + n]
            del self.buffer[:HEADER.size + n]
            kind = (nal[0] >> 1) & 63 if self.hevc else nal[0] & 31
            if self.start is None:
                self.start = CLOCK()
                check(idx == 2 + self.number, "first global index", self.number, idx)
                check(self.start - self.first_header >= .055, "missing header priming", self.number)
            if self.frame_header is None or self.frame_header[10] != idx:
                check(not self.ids or idx == self.ids[-1] + 2, "frame gap", self.ids[-3:], idx)
                self.frame_header = h
            check(h[1:] == self.frame_header[1:], "NALs disagree on frame metadata", idx)
            self.types.append(kind)
            vcl = kind <= 31 if self.hevc else 1 <= kind <= 5
            if vcl and (not self.ids or self.ids[-1] != idx):
                if kind in ((19, 20) if self.hevc else (5,)):
                    self.keys.append(idx)
                    sequence = [32, 33, 34, kind] if self.hevc else [7, 8, kind]
                    check(self.types[-len(sequence):] == sequence, "missing parameter sets", idx)
                check(self.keys and self.keys[0] == 2 + self.number, "missing initial IDR", idx)
                self.ids.append(idx)
                self.timing.append(((time.monotonic_ns() - stamp)*1e-6,h[14]*1e-6))
                orig = frames[stamp]
                expected = [v if i == 3 else self.sign * v for i, v in enumerate(orig)]
                actual = h[3:10]
                if max(abs(x - y) for x, y in zip(expected, actual)) < .012:
                    self.match += 1
                    if abs(orig[1]) > .05:
                        self.signs.add(orig[1] > 0)
                elif len(self.bad) < 3:
                    self.bad.append((idx, expected, actual))
            self.file.write(b"\0\0\0\1" + nal)
            if target is not None and vcl and idx == target + self.number:
                self.finished = True


def trial(args, codec, run, udp, servers, last):
    beacon = wait(udp, 1001, last)
    check(beacon["mode"] == 1 and beacon["version"] == "1.2.11.1"
          and beacon["quality"] == QUALITY and beacon["enableImageSharpen"] == SHARP and beacon["enableQuic"] == 0, "beacon")
    if not args.resume:
        send(udp, 3001)
        send(udp, 3002)
        reply = wait(udp, 2001)
        check(reply["status"] == 200 and reply["device_id"] == beacon["deviceId"]
              and reply["pcLinkId"] == beacon["pcLinkId"] and reply["framerate"] == HZ, "accept")
        check(reply["quality"] == QUALITY and reply["bitRate"] == RATE*1000,"profile")
        check(reply["edgeCompressionConfig"] == dict(renderWidth=RENDER,renderHeight=RENDER,
              encodeWidth=WIDTH,encodeHeight=WIDTH,cutX=CUT,cutY=CUT,compress=2),"metadata")
        check(reply["enableMic"] == 0 and beacon["enableMic"] == 0,"microphone disabled")
    frames, chunks = {}, 0
    with ExitStack() as stack:
        stack.callback(send, udp, 3003)
        sensor = stack.enter_context(socket.create_connection((IP, 29724), timeout=6))
        sensor.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        if args.resume:
            data=motion(frames,0,False)
            sensor.sendall(data[:3])
            time.sleep(.075)
            sensor.sendall(data[3:])
        check(readn(sensor, 256) == b"picovr go" + bytes(247), "tracking handshake")
        sensor.sendall(motion(frames, 0, False))
        audio = stack.enter_context(socket.create_connection((IP, 29714), timeout=6))
        lanes = []
        for i, server in enumerate(servers):
            stream, addr = server.accept()
            stack.enter_context(stream)
            check(addr[0] == IP, "unexpected peer")
            file = stack.enter_context((args.output / f"eye{run}-{PORTS[i]}.{codec}").open("wb"))
            lanes.append(Lane(i, codec, stream, file, -1 if args.pose == "inverse" else 1))
        t0 = nxt = ping = CLOCK()
        audio_data = bytearray()
        target = request = begin = None
        while not all(l.finished for l in lanes):
            now = CLOCK()
            check(now - t0 < args.seconds + 25, "video timeout", [len(l.ids) for l in lanes])
            if now >= ping:
                send(udp, 3001)
                ping = now + .25
            if now >= nxt:
                force = begin is not None and request is None and now - begin >= 1.36
                if force:
                    request = max(l.ids[-1] for l in lanes)
                sensor.sendall(motion(frames, now - t0, force))
                nxt = max(nxt + 1 / HZ, now + .001)
            readers = [audio] + [l.sock for l in lanes if not l.finished]
            incoming, _, _ = select.select(readers, [], [], max(0, nxt - CLOCK()))
            if audio in incoming:
                block = audio.recv(65536)
                check(block, "audio EOF")
                audio_data.extend(block)
                while len(audio_data) >= 9:
                    kind, size, rate = struct.unpack_from("<BII", audio_data)
                    check((kind, size, rate) == (18, 1920, 48000), "audio header", kind, size, rate)
                    if len(audio_data) < 9 + size:
                        break
                    del audio_data[:9 + size]
                    chunks += 1
            for lane in lanes:
                if lane.sock in incoming:
                    lane.receive(frames, target)
            if begin is None and all(l.ids for l in lanes):
                begin = CLOCK()
            if begin is not None and target is None and CLOCK() - begin >= args.seconds:
                target = (max(l.ids[-1] for l in lanes) // 2 + 2) * 2
        elapsed = CLOCK() - begin
    ids = sorted(lanes[0].ids + lanes[1].ids)
    check(ids == list(range(2, target + 2)), "missing global frames", len(ids), target)
    check(len(ids) > 20 and chunks > 5, "not enough data", len(ids), chunks)
    # Report steady-state timing after initial decoder setup and the forced IDR.
    data=[t for lane in lanes for i,t in zip(lane.ids,lane.timing) if i>=160]
    if data:
        for label,series in zip(("sensor_to_local_video_ms", "capture_to_packet_ms"),zip(*data)):
            series=sorted(series)
            print("TIMING",codec,run,label,len(series),"p10",round(series[len(series)//10],3),
                  "median",round(statistics.median(series),3),"p95",round(series[int(len(series)*.95)],3),
                  "max",round(series[-1],3),flush=True)
    for lane in lanes:
        print("LANE", PORTS[lane.number], codec, "frames", len(lane.ids),
              "priming_ms", round(1000 * (lane.start - lane.first_header)),
              "correct_poses", lane.match, "depth", lane.frame_header[11],
              "IDRs", lane.keys, "request_after", request,
              "bad_examples", lane.bad, flush=True)
        check(lane.signs == {True, False} and lane.match >= len(lane.ids) * .95,
              "wrong pose sign or timestamp", lane.number, lane.bad)
        check(any(request < idx <= request + 36 for idx in lane.keys),
              "missing requested IDR", lane.number, request, lane.keys)
        if args.probe:
            info = sp.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0",
                "-count_frames", "-show_entries", "stream=codec_name,width,height,nb_read_frames",
                "-of", "json", lane.file.name])
            s = json.loads(info)["streams"][0]
            check((s["codec_name"], s["width"], s["height"], int(s["nb_read_frames"])) ==
                  ("hevc" if codec == "h265" else "h264", 2*PIXELS, PIXELS, len(lane.ids)), "ffprobe", s)
            sp.run(["ffmpeg", "-v", "error", "-xerror", "-threads", "4", "-i", lane.file.name,
                    "-f", "null", "-"], check=True)
    print("PASS", codec, "trial", run, len(ids), "frames", round(len(ids) / elapsed, 2),
          "fps, gap 0, audio", chunks, flush=True)
    return beacon["pcLinkId"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("codec", choices=("h265", "h264", "both"), nargs="?", default="both")
    parser.add_argument("seconds", type=float, nargs="?", default=6.)
    parser.add_argument("runs", type=int, nargs="?", default=2)
    parser.add_argument("--pose", choices=("inverse", "direct"), default="inverse")
    parser.add_argument("--output", type=Path, default=Path.cwd())
    parser.add_argument("--vaapi", default=os.environ.get("PBS_VAAPI"))
    parser.add_argument("--probe", action="store_true", help="Run ffprobe and ffmpeg on both lanes")
    parser.add_argument("--resume", action="store_true", help="Reconnect directly over tracking TCP without UDP 3002")
    args = parser.parse_args()
    check(args.seconds >= 2.5 and args.runs > 0, "need >=2.5 seconds and >=1 trial")
    args.output.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PBS_LEGACY_LAYOUT="alternate", PBS_MIC="0")
    if args.vaapi:
        env["PBS_VAAPI"] = args.vaapi
    with ExitStack() as stack:
        udp = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
        udp.bind((IP, 29889))
        servers = []
        for port in PORTS:
            server = stack.enter_context(socket.socket())
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((IP, port))
            server.listen(2)
            server.settimeout(12)
            servers.append(server)
        for codec in (("h265", "h264") if args.codec == "both" else (args.codec,)):
            last = None
            udp.setblocking(False)
            try:
                while udp.recvfrom(8192):
                    pass
            except BlockingIOError:
                pass
            host = sp.Popen([sys.executable, "-Bu", str(args.base.resolve() / "business1.py"),
                             IP, str(RATE), codec], env=env)
            try:
                for run in range(args.runs):
                    last = trial(args, codec, run, udp, servers, last)
            finally:
                host.terminate()
                try:
                    host.wait(timeout=6)
                except sp.TimeoutExpired:
                    host.kill()
                    host.wait()


if __name__ == "__main__":
    main()
