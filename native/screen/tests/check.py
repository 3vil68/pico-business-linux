"""Tests only synthetic data. No access to the user's Wayland session."""
import os
import select
import signal
import socket
import subprocess as sp
import time

env = dict(PATH='/usr/bin', WAYLAND_DISPLAY='no-real-display', XDG_RUNTIME_DIR='/nonexistent')
exe = 'build/pbs-screen'
def run(*args, **kwargs):
    return sp.run((exe,*args), env=kwargs.pop('env',env), capture_output=True, timeout=5, **kwargs)

def corners(buf, w, h):
    assert len(buf)==w*h*4
    for pixel, color in zip([w*(h//4)+w//4, w*(h//4)+3*w//4, w*(3*h//4)+w//4, w*(3*h//4)+3*w//4],
                            [(255,0,0,255),(0,255,0,255),(0,0,255,255),(255,255,0,255)]):
        got=tuple(buf[4*pixel:4*pixel+4])
        assert all(abs(a-b)<=2 for a,b in zip(got,color)),(got,color)

for args in ([],['--output',''], ['--test','--output','invalid'],['--list','--test'],
             ['--width','0','--test'],['--fps','bad','--test'],['--height','-1','--test']):
    res=run(*args)
    assert res.returncode==2 and not res.stdout

with sp.Popen([exe,'--test','--width','1600','--height','900','--fps','20'],env=env,stdout=sp.PIPE) as p:
    n=1600*900*4
    t=time.monotonic()
    for _ in range(5): corners(p.stdout.read(n),1600,900)
    assert .155<time.monotonic()-t<2.0
    p.send_signal(signal.SIGUSR1)
    assert not select.select([p.stdout],[],[],.17)[0]
    p.send_signal(signal.SIGUSR2)
    assert select.select([p.stdout],[],[],.25)[0]
    corners(p.stdout.read(n),1600,900)
    p.stdout.close()
    assert p.wait(1)==0
with sp.Popen([exe,'--test'],env=env,stdout=sp.PIPE) as p:
    assert select.select([p.stdout],[],[],1)[0]
    p.terminate()
    assert p.wait(1)==0
print("OK synthetic top-down RGBA, rate, pause/resume, SIGTERM and EPIPE")

def simulated(test, *args, data=None):
    server,client=socket.socketpair()
    with sp.Popen(('build/fake-wayland',test,str(server.fileno())), env=env,pass_fds=(server.fileno(),)) as proc:
        server.close()
        try:
            return run(*args,input=data,env=dict(env,WAYLAND_SOCKET=str(client.fileno())),pass_fds=(client.fileno(),))
        finally:
            client.close()
            assert proc.wait(2)==0
listing=simulated('v3','--list')
assert listing.returncode==0 and set(listing.stdout.splitlines())=={b'TEST-A 128 72',b'TEST-B 128 72'}
for test, target in [('v3','UNKNOWN'),('denied','TEST-B'),('dma-only','TEST-B')]:
    res=simulated(test,'--output',target)
    assert res.returncode==1 and not res.stdout
for test in ('v3','v2'):
    res=simulated(test,'--output','TEST-B','--width','97','--height','55','--fps','120')
    assert res.returncode==1 and b'getrennt' in res.stderr,res.stderr
    n=97*55*4
    assert len(res.stdout)==11*n,(len(res.stdout),res.stderr)
    for i in range(11):
        corners(res.stdout[i*n:(i+1)*n],97,55)
    print("OK synthetic Wayland",test,"cursor, output selection, memfd/stride, RGB/BGR 8+10 bits, inversion, unplug")

# The supervisor owns the test stream even with no writer activity or pipe
# readers to signal an EPIPE. Watch its child via pidfd to avoid PID reuse.
supervisor_script = """
import os, subprocess as sp, signal, time
p = sp.Popen(['build/pbs-screen','--test','--width','64','--height','36'], stdout=sp.DEVNULL)
time.sleep(.12)
os.kill(p.pid, signal.SIGUSR1)
print(p.pid, flush=True)
signal.pause()
"""
with sp.Popen(['python3','-c',supervisor_script],env=env,stdout=sp.PIPE) as sup:
    try:
        assert select.select([sup.stdout],[],[],2)[0]
        fd=os.pidfd_open(int(sup.stdout.readline()))
        try:
            assert not select.select([fd],[],[],.15)[0]
            sup.kill()
            assert sup.wait(1)==-signal.SIGKILL
            assert select.select([fd],[],[],1)[0]
        finally:
            os.close(fd)
    finally:
        if sup.poll() is None: sup.kill()
print("OK paused helper exits when supervisor is killed")

# Compare rotated crops with the corresponding point on the uncropped
# synthetic display. Test fractional sizes, row padding and Y inversion.
for transform in range(8):
    w,h=(72,128) if transform & 1 else (128,72)
    n=w*h*4
    args=('rotation'+str(transform),'--output','TEST-B','--width',str(w),
          '--height',str(h),'--fps','120','--zoom-control')
    reference=simulated(*args,data=b'F\n')
    assert len(reference.stdout)==11*n
    for x,y in [(0,0),(600000,0),(0,600000),(600000,600000)]:
        res=simulated(*args,data=f'Z {x} {y}\n'.encode())
        assert len(res.stdout)==11*n
        ref=4*((3*h//4 if y else h//4)*w + (3*w//4 if x else w//4))
        for i in range(11):
            pixel=i*n+ref
            expected=reference.stdout[pixel:pixel+4]
            for pos in [i*n, i*n+4*(w*(h//2)+w//2), (i+1)*n-4]:
                actual=res.stdout[pos:pos+4]
                assert all(abs(a-b)<=3 for a,b in zip(actual,expected)),(transform,x,y,i,pos,actual,expected)
print('OK native zoom on 8 rotations/reflections, 4 corners, Y inversion, RGB/BGR 8+10 bits')

# 320x180 -> 128x72 is exactly 40%. A crop at x=25%, y=25% puts the
# full-size quadrant boundaries at x=80,y=45. Verify single-pixel accuracy.
with sp.Popen([exe,'--test','--width','128','--height','72','--fps','25','--zoom-control'],
              env=env,stdin=sp.PIPE,stdout=sp.PIPE) as p:
    n=128*72*4
    def read():
        assert select.select([p.stdout],[],[],1)[0]
        img=p.stdout.read(n)
        assert len(img)==n
        return lambda x,y: img[(128*y+x)*4:(128*y+x)*4+3]
    def send(data):
        p.stdin.write(data)
        p.stdin.flush()
    red,green,blue=b'\xff\0\0',b'\0\xff\0',b'\0\0\xff'
    try:
        read()
        send(b'Z 250000 ')
        read()
        send(b'250000\n')
        read()
        img=read()
        assert img(79,20)==red and img(80,20)==green and img(19,44)==red and img(19,45)==blue
        send(b'Z 600001 0\nZ 0 -7\n'+b'a'*100+b'F\nZ 0 0extra\n')
        read()
        assert read()(79,20)==red
        send(b'Z 0 0\nF\n')
        read()
        assert read()(79,20)[1]>240
    finally:
        p.terminate()
        assert p.wait(1)==0
print('OK exact 40% native crop, split/malformed inputs and full frame reset')
