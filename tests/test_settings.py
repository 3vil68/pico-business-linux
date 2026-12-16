"""Profile persistence, live settings and UDP metadata without a network or real HMD."""
from dataclasses import asdict,replace
import tempfile,unittest,os,json,sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"app"))
import business1 as api
from stream_settings import Settings,MODES

def unpack(packet):
    assert packet[:2]==b"/>" and len(packet)<=1024
    return json.loads(packet[2:])

def command(settings,mic=False,test=False):
    return b"prefs "+json.dumps(dict(settings=asdict(settings),test=test,mic=mic)).encode()

def mock():
    host=api.Wireless.__new__(api.Wireless)
    host.device="0"
    host.link="session"
    host.engine=None
    host.active=False
    host.partial=b""
    host.running=True
    host.deferred=None
    host.update_live(command(Settings(quality=2)))
    return host

class ProfileTest(unittest.TestCase):
    def test_details(self):
        for i,(render,encoded,declared,cut) in enumerate(((1664,1120,1280,384),(1920,1280,1472,448),
                    (2160,1440,1536,624),(2560,1696,1792,768)),1):
            for hz in (72,90):
                p=Settings(quality=i,hz=hz)
                self.assertEqual(p.mode.encoded,encoded)
                a,b=[unpack(packet) for packet in api.packets("test","1","2",35000,i,hz,40,True)]
                for message in a,b:
                    self.assertEqual(message["quality"],i)
                    self.assertEqual(message["enableMic"],0)
                    self.assertEqual(message["pcLinkId"],"2")
                self.assertEqual(b["framerate"],hz)
                self.assertEqual(b["edgeCompressionConfig"],dict(renderWidth=render,renderHeight=render,
                       encodeWidth=declared,encodeHeight=declared,cutX=cut,cutY=cut,compress=2))
                self.assertEqual((a["enableImageSharpen"],a["enableFrameBuffer"]),(40,1))
                self.assertEqual(p.env()["PBS_RENDER_SIZE"],str(render))
    def test_storage(self):
        with tempfile.TemporaryDirectory() as d:
            where=Path(d)/"prefs"
            p=Settings(quality=4,bitrate=55,hz=90,volume=80,sharpness=23,codec="h264",haptics=False)
            self.assertEqual(Settings.load(where),Settings())
            p.save(where)
            self.assertEqual(Settings.load(where),p)
            self.assertNotIn("mic",where.read_text().lower())
            self.assertFalse(where.stat().st_mode & 0o077)
            for raw in ("", "[]","null","not json",'{"hz":59}', '{"mic":true}',"x"*4097):
                where.write_text(raw)
                self.assertEqual(Settings.load(where),Settings())
    def test_confirmation_migration(self):
        with tempfile.TemporaryDirectory() as d:
            where=Path(d)/"prefs"
            self.assertTrue(Settings.load(where).confirm)
            profile=asdict(Settings())
            del profile["confirm"]
            where.write_text(json.dumps(profile))
            self.assertFalse(Settings.load(where).confirm)
            where.write_text("invalid")
            self.assertTrue(Settings.load(where).confirm)

    def test_reject(self):
        for k,v in (("quality",True),("quality",5),("hz",120),("bitrate",0),("bitrate",101),
             ("sharpness",-1),("sharpness",101),("codec","AV1"),("volume",-1),("dual",2)):
            with self.assertRaises(ValueError):Settings(**{k:v})
    def test_controls(self):
        host=mock()
        p=Settings(quality=3,hz=90,bitrate=45,codec="h264",dual=False,haptics=False,volume=15)
        host.update_live(command(p,True,True))
        self.assertEqual(host.launch_env,p.env())
        self.assertTrue(host.short and host.mic)
        self.assertEqual(unpack(host.response)["enableMic"],1)
        self.assertEqual(host.kbps,45000)
        self.assertEqual(host.codec,"h264")
        host.update_live(command(Settings(quality=2)))
        self.assertEqual(unpack(host.response)["enableMic"],0)
        host.engine=True
        host.update_live(command(replace(p,sharpness=87,buffered=True),True,True))
        self.assertEqual(host.quality,2)
        self.assertEqual(host.link,"session")
        self.assertFalse(host.short or host.mic)
        self.assertEqual(unpack(host.beacon)["enableImageSharpen"],87)
        self.assertEqual(unpack(host.beacon)["enableFrameBuffer"],1)
        self.assertEqual(unpack(host.response)["enableMic"],0)
        for invalid in [b"sharp 101",b"prefs []",b"buffer -1",b"mic 1",b"prefs {"]:
            host.update_live(invalid)
        self.assertFalse(host.mic)
        self.assertEqual(host.sharp,87)
    def test_split_pipe(self):
        host=mock()
        a,b=os.pipe()
        try:
            host.control=a
            msg=command(Settings(quality=3,sharpness=77))
            os.write(b,msg[:20])
            host.poll_input()
            self.assertEqual(host.quality,2)
            os.write(b,msg[20:]+b"\n")
            host.poll_input()
            self.assertEqual(host.quality,3)
            self.assertEqual(host.sharp,77)
        finally:os.close(b)
        host.poll_input()
        self.assertFalse(host.running)
        os.close(a)

    def test_microphone_revoke_race(self):
        host=mock()
        host.update_live(command(Settings(),True))
        host.engine=True
        host.update_live(command(Settings(),False))
        self.assertFalse(host.running)
        self.assertIsNone(host.deferred)

    def test_unexpected_host_exit(self):
        import queue
        from unittest.mock import Mock
        for result in (1,0,-1):
            host=mock()
            host.queue=queue.Queue()
            host.engine=Mock(returncode=result)
            host.engine.poll.return_value=result
            host.send=Mock()
            host.mic=True
            with patch.object(api,"CLOCK",return_value=120.):
                host.events()
            self.assertTrue(host.running)
            self.assertIsNone(host.engine)
            self.assertFalse(host.mic or host.active or host.ready)
            self.assertNotEqual(host.link,"session")
            self.assertEqual(host.retry_after,122.)
            self.assertEqual(unpack(host.send.call_args.args[0])["cmdType"],1002)
            self.assertEqual(unpack(host.beacon)["enableMic"],0)
            self.assertEqual(unpack(host.beacon)["cmdType"],1001)
            host.short=True
            host.engine=Mock(returncode=result)
            host.engine.poll.return_value=result
            host.events()
            self.assertFalse(host.running)
            self.assertGreater(host.exit_code,0)

if __name__=="__main__":
    with patch.object(api,"report"):unittest.main()
