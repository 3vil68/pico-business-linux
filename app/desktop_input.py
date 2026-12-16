# SPDX-License-Identifier: AGPL-3.0-or-later
"""Map only local, visible OpenVR overlay events into one approved monitor."""
from desktop_card import choose
import os
import select
import subprocess as sp
import time

UNIT=1_000_000

def supported(binary, name):
    if not name:return False
    try:
        return sp.check_output([binary,"--check",name],timeout=1,stderr=sp.DEVNULL)==b"READY\n"
    except (OSError,sp.SubprocessError):
        return False

class Pointer:
    def __init__(self, binary, name):
        self.binary, self.name = binary, name
        self.proc = None
        self.clear()

    def clear(self):
        self.last = (UNIT//2,UNIT//2)
        self.offset = None
        self.held = set()
        self.card_down = None
        self.focus_lost = False
        self.live = False
        self.block_until = 0.

    def start(self):
        self.stop()
        try:
            self.proc = sp.Popen([self.binary,"--session-output",self.name], stdin=sp.PIPE,
                                 stdout=sp.PIPE, bufsize=0)
            if (select.select([self.proc.stdout],[],[],.8)[0] and
                    self.proc.stdout.read(6)==b"READY\n"):
                os.set_blocking(self.proc.stdin.fileno(), False)
                return True
        except (OSError,sp.SubprocessError):
            pass
        self.stop()
        return False

    def stop(self):
        p, self.proc = self.proc, None
        self.clear()
        if p:
            p.stdin.close() # EOF releases every held button, even on broker death.
            p.stdout.close()
            try: p.wait(timeout=.5)
            except sp.TimeoutExpired:
                p.terminate()
                try: p.wait(timeout=.5)
                except sp.TimeoutExpired:
                    p.kill()
                    p.wait()

    def send(self,line):
        if self.proc:
            data=(line+"\n").encode("ascii")
            if self.proc.stdin.write(data)!=len(data):
                raise BrokenPipeError("Virtual pointer stalled")

    def release(self):
        if self.held: self.send("R")
        self.held.clear()

    def allow(self):
        self.card_down=None
        self.live=True
        # The trigger that selected the permission card must not click through.
        self.block_until=time.monotonic()+.25

    def zoom(self, capture):
        if not self.live:return
        self.release()
        self.block_until=time.monotonic()+.25
        if self.offset is None:
            # Keep the original point under the laser at any monitor position.
            self.offset=tuple(round(.6*v) for v in self.last)
            cmd="Z %d %d\n"%self.offset
        else:
            self.offset=None
            cmd="F\n"
        capture.stdin.write(cmd.encode("ascii"))
        capture.stdin.flush()

    def event(self, line, card, mouse):
        if line==b"R":
            self.release()
            self.card_down = None
            self.focus_lost = True
            return
        fields=line.split()
        if not fields:return
        kind=fields[0]
        # FocusLeave cancels a drag and any click still on the permission
        # card. Wait for a new laser position before acting on queued buttons.
        if self.focus_lost and kind != b"M":return
        if kind==b"S":
            if self.live and not card and len(fields)==2 and time.monotonic()>=self.block_until:
                steps=int(fields[1])
                if 0<abs(steps)<=8:self.send(f"S {steps}")
            return
        if kind==b"M" and len(fields)==3:button=None
        elif kind in (b"D",b"U") and len(fields)==4:
            button=int(fields[1])
            if button not in (1,2,4):return
        else:return
        x,y=map(int,fields[-2:])
        if not (0<=x<=UNIT and 0<=y<=UNIT):
            self.release()
            self.card_down = None
            self.focus_lost = True
            return
        if kind==b"M":self.focus_lost=False
        if card:
            # A single trigger click is enough. Never grant a press that
            # was interrupted or released outside its original target.
            target=choose(x/UNIT,y/UNIT,mouse)
            if kind==b"D" and button==1:self.card_down=target
            elif kind==b"U" and button==1:
                down,self.card_down=self.card_down,None
                if down and down==target:return down
            return
        if not self.live:return
        self.last=(x,y)
        if self.offset is not None:
            x,y=(a+round(.4*b) for a,b in zip(self.offset,self.last))
        if kind==b"M":
            self.send(f"M {x} {y}")
        elif kind==b"D":
            if button not in self.held and time.monotonic()>=self.block_until and self.proc:
                self.held.add(button)
                self.send(f"D {button} {x} {y}")
        elif button in self.held:
            self.held.remove(button)
            self.send(f"U {button} {x} {y}")
