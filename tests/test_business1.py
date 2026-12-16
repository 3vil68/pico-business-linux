"""Offline message checks for the 1.2.10 control plane."""
import json,sys,unittest,queue,socket,struct
from unittest.mock import Mock, patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"app"))
import business1 as api
class ControlTest(unittest.TestCase):
    def test_types(self):
        beacon,response=api.packets("Test-PC","123","session",30000)
        for msg in (beacon,response):
            self.assertTrue(msg.startswith(b'/>'))
            self.assertLessEqual(len(msg),1024)
        b,r=[json.loads(m[2:]) for m in (beacon,response)]
        self.assertEqual((b["cmdType"],b["mode"],b["version"]),(1001,1,"1.2.11.1"))
        self.assertEqual((b["enableFrameBuffer"],b["enableImageSharpen"]),(0,0))
        self.assertEqual(b["deviceId"],r["device_id"])
        self.assertEqual(b["pcLinkId"],r["pcLinkId"])
        self.assertEqual((r["cmdType"],r["status"],r["framerate"],r["enableQuic"],r["quality"]),(2001,200,72,0,2))
    def test_commands(self):
        for kind in (3001,3002,3003):
            msg=dict(cmdType=kind,cmdObject=dict(app_version="1.2.10",connection_mode=1))
            self.assertEqual(api.parse(b'\x8b\x2a'+json.dumps(msg).encode())[0],kind)
        for bad in [b"{}",b"\x8b\x2a[]",b"\x8b\x2a{",b'\x8b\x2a{"cmdType":3002,"cmdObject":{}}',
                     b'\x8b\x2a{"cmdType":3002,"cmdObject":{"app_version":"2.2.0"}}',bytes(9999)]:
            self.assertIsNone(api.parse(bad))
    def test_timer(self):
        c=api.Wireless.__new__(api.Wireless)
        c.engine=True
        c.start_at=c.last=15.
        c.deadline=35.
        c.active=True
        self.assertIsNone(c.end_reason(34.99))
        self.assertEqual(c.end_reason(35.),"TEST_COMPLETE")
        c.deadline=None
        self.assertIsNone(c.end_reason(600.))
        c.active=False
        self.assertEqual(c.end_reason(600.),"TIMEOUT")
    def test_late_disconnect_and_resume(self):
        c=api.Wireless.__new__(api.Wireless)
        c.engine=Mock()
        c.engine.poll.return_value=None
        c.queue=queue.Queue()
        c.start_at=c.last=15.
        c.deadline=None
        c.active=True
        def event(line,now):
            c.queue.put((c.engine,"PBS_LEGACY "+line))
            with patch.object(api,"CLOCK",return_value=now),patch("builtins.print"):
                c.events()
        event("DISCONNECTED",600.)
        self.assertIsNone(c.end_reason(602.99))
        c.last=602.99
        self.assertEqual(c.end_reason(603.),"TIMEOUT")
        event("TRACKING",602.)
        self.assertIsNone(c.end_reason(619.9))
        self.assertEqual(c.end_reason(620.),"NO_VIDEO")
        event("STREAMING",603.)
        self.assertIsNone(c.end_reason(720.))
        event("DISCONNECTED",800.)
        self.assertIsNone(c.end_reason(801.))
        c.deadline=801.
        self.assertEqual(c.end_reason(801.),"TEST_COMPLETE")
    def test_other_sender(self):
        c=api.Wireless.__new__(api.Wireless)
        c.peer="192.0.2.33"
        c.seen=False
        c.receive(b'\x8b\x2a{"cmdType":3002,"cmdObject":{"app_version":"1.2.10"}}',("192.0.2.34",23454))
        self.assertFalse(c.seen)


class ResumeTest(unittest.TestCase):
    """Only AF_UNIX streams. Never bind a host port or start the VR engine."""
    def setUp(self):
        self.host = api.Wireless.__new__(api.Wireless)
        self.host.local, self.host.peer = "192.0.2.10", "192.0.2.33"
        self.host.short, self.host.engine = False, None
        self.host.launch = Mock()
        self.server = Mock()
        self.server.accept.side_effect = BlockingIOError
        mock_server = patch.object(api.socket, "create_server", return_value=self.server)
        self.create = mock_server.start()
        self.addCleanup(mock_server.stop)
        no_process = patch.object(api.sp, "Popen", side_effect=AssertionError("unexpected child"))
        no_process.start()
        self.addCleanup(no_process.stop)
        quiet = patch.object(api, "report")
        quiet.start()
        self.addCleanup(quiet.stop)
        self.addCleanup(self.host.close_idle)

    def offer(self, peer=None):
        sender, accepted = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(sender.close)
        self.addCleanup(accepted.close)
        self.server.accept.side_effect = [(accepted, (peer or self.host.peer, 54321)), BlockingIOError]
        return sender, accepted

    @staticmethod
    def packet(length=440, kind=0x11, rotation=(0, 0, 0, 1), position=(0, 1.65, 0), stamp=12345678901):
        payload = bytearray(length)
        struct.pack_into("<4f", payload, 0, *rotation)
        struct.pack_into("<3f", payload, 16, *position)
        struct.pack_into("<q", payload, 32, stamp)
        return struct.pack("<BI", kind, length) + payload

    def test_fragmented_pose_preserved_for_decoder(self):
        for size in (440, 456):
            with self.subTest(length=size):
                sender, sock = self.offer()
                frame = self.packet(length=size)
                trailing = self.packet()[:17]
                self.host.launch.reset_mock()
                passed = []
                self.host.launch.side_effect = lambda client: passed.append(client.dup())
                self.host.check_resume(10.)  # A connection alone is insufficient.
                for part in (frame[:2], frame[2:5], frame[5:-1]):
                    sender.sendall(part)
                    self.host.check_resume(11.)
                    self.assertIs(self.host.candidate, sock)
                    self.host.launch.assert_not_called()
                sender.sendall(frame[-1:] + trailing)
                self.host.check_resume(11.9)
                self.host.launch.assert_called_once_with(sock)
                self.assertIsNone(self.host.candidate)
                self.assertEqual(sock.fileno(), -1)
                with passed[0] as decoder:
                    decoder.settimeout(1.)
                    sender.shutdown(socket.SHUT_WR)
                    with decoder.makefile("rb") as stream:
                        self.assertEqual(stream.read(), frame + trailing)

    def test_reject_other_peer_even_with_a_valid_pose(self):
        sender, sock = self.offer("192.0.2.34")
        sender.sendall(self.packet())
        self.host.check_resume(5.)
        self.assertEqual(sock.fileno(), -1)
        self.assertIsNone(self.host.candidate)
        self.host.launch.assert_not_called()

    def test_reject_invalid_sensor_data(self):
        for invalid in (dict(kind=0x12), dict(length=439), dict(length=441), dict(length=457),
                        dict(rotation=(0, 0, 0, 0)), dict(rotation=(0, 0, 0, 2)),
                        dict(rotation=(0, float("nan"), 0, 1)), dict(position=(0, -10000, 0)),
                        dict(position=(0, 0, float("inf"))), dict(stamp=0), dict(stamp=-1)):
            with self.subTest(**invalid):
                sender, sock = self.offer()
                sender.sendall(self.packet(**invalid))
                self.host.check_resume(5.)
                self.assertEqual(sock.fileno(), -1)
                self.assertIsNone(self.host.candidate)
                self.host.launch.assert_not_called()

    def test_partial_pose_has_fixed_deadline_and_listener_recovers(self):
        sender, sock = self.offer()
        sender.sendall(self.packet()[:5])
        self.host.check_resume(30.)
        sender.sendall(self.packet()[5:-1])
        self.host.check_resume(31.99)
        self.assertIs(self.host.candidate, sock)
        self.host.check_resume(32.)
        self.assertEqual(sock.fileno(), -1)
        self.assertIsNone(self.host.candidate)
        self.host.launch.assert_not_called()
        sender, sock = self.offer()
        sender.sendall(self.packet())
        self.host.check_resume(32.1)
        self.host.launch.assert_called_once_with(sock)
        self.create.assert_called_once()

    def test_skip_busy_short_and_backoff(self):
        self.host.engine = Mock()
        self.host.check_resume(10.)
        self.host.engine, self.host.short = None, True
        self.host.check_resume(10.)
        self.host.short, self.host.retry_after = False, 11.
        self.host.check_resume(10.)
        self.create.assert_not_called()
        self.create.side_effect = [OSError("busy"), self.server]
        self.host.check_resume(11.)
        self.host.check_resume(13.99)
        self.create.assert_called_once()
        self.host.check_resume(14.)
        self.assertIs(self.host.idle_sensor, self.server)
        self.host.launch.assert_not_called()

if __name__=="__main__":unittest.main()
