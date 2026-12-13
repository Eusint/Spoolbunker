"""Camerabeeld van Bambu Lab-printers.

P1P/P1S/A1/A1 mini: eigen TLS-stroom op poort 6000 met losse JPEG-beelden (ca. 1 per seconde).
X1/X1C/X1E/H2D gebruiken RTSPS op poort 322; dat vraagt ffmpeg en wordt alleen gebruikt als ffmpeg aanwezig is.
De verbinding wordt alleen opengehouden zolang iemand kijkt.
"""
import logging
import shutil
import socket
import ssl
import struct
import subprocess
import threading
import time

log = logging.getLogger("camera")
IDLE_STOP = 25        # seconden zonder kijker: verbinding sluiten
JPEG_PORT = 6000
RTSP_PORT = 322


def kind_for(model: str | None) -> str | None:
    m = (model or "").upper().replace(" ", "")
    if m.startswith(("P1", "A1")):
        return "jpeg"
    if m.startswith(("X1", "H2", "P2")):
        return "rtsp" if shutil.which("ffmpeg") else "rtsp_unsupported"
    return None


class Stream:
    def __init__(self, pid: int, host: str, code: str, kind: str):
        self.pid, self.host, self.code, self.kind = pid, host, code, kind
        self.frame: bytes | None = None
        self.frame_at = 0.0
        self.seq = 0
        self.error: str | None = None
        self.last_view = time.time()
        self._cv = threading.Condition()
        self._stop = False
        self._thread = threading.Thread(target=self._run, name=f"camera-{pid}", daemon=True)
        self._thread.start()

    # -------------------------------------------------------------- publiek
    def touch(self) -> None:
        self.last_view = time.time()

    def alive(self) -> bool:
        return self._thread.is_alive()

    def wait_frame(self, after_seq: int = 0, timeout: float = 8) -> bytes | None:
        end = time.time() + timeout
        with self._cv:
            while self.seq <= after_seq and not self._stop and time.time() < end:
                self._cv.wait(max(0.05, end - time.time()))
            return self.frame if self.seq > after_seq or self.frame else None

    def stop(self) -> None:
        self._stop = True
        with self._cv:
            self._cv.notify_all()

    # -------------------------------------------------------------- intern
    def _publish(self, jpg: bytes) -> None:
        with self._cv:
            self.frame, self.frame_at, self.error = jpg, time.time(), None
            self.seq += 1
            self._cv.notify_all()

    def _idle(self) -> bool:
        return self._stop or time.time() - self.last_view > IDLE_STOP

    def _run(self) -> None:
        backoff = 2
        while not self._idle():
            try:
                if self.kind == "jpeg":
                    self._run_jpeg()
                else:
                    self._run_rtsp()
                backoff = 2
            except Exception as e:  # noqa: BLE001
                self.error = _nice(e)
                log.info("Camera printer %s: %s", self.pid, self.error)
                with self._cv:
                    self._cv.notify_all()
                time.sleep(backoff)
                backoff = min(backoff * 2, 15)
        log.info("Camera printer %s gestopt (geen kijkers)", self.pid)

    def _run_jpeg(self) -> None:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE      # printer gebruikt een eigen certificaat
        auth = struct.pack("<IIII", 0x40, 0x3000, 0, 0) + b"bblp".ljust(32, b"\0") + self.code.encode()[:32].ljust(32, b"\0")
        with socket.create_connection((self.host, JPEG_PORT), timeout=10) as raw, \
                ctx.wrap_socket(raw, server_hostname=self.host) as s:
            s.sendall(auth)
            s.settimeout(15)
            got = False
            while not self._idle():
                try:
                    head = _read(s, 16)
                except ConnectionError:
                    if not got:
                        raise ConnectionError("De camera sloot de verbinding direct: klopt de toegangscode, "
                                              "en staat 'LAN Only Liveview' aan op de printer?") from None
                    raise
                got = True
                size = int.from_bytes(head[0:4], "little")
                if not 0 < size < 5_000_000:
                    raise ConnectionError("onverwacht antwoord van de camera")
                jpg = _read(s, size)
                if jpg[:2] == b"\xff\xd8":
                    self._publish(jpg)

    def _run_rtsp(self) -> None:
        if self.kind == "rtsp_unsupported":
            self._stop = True
            raise RuntimeError("Camera van dit model wordt nog niet ondersteund (ffmpeg ontbreekt)")
        url = f"rtsps://bblp:{self.code}@{self.host}:{RTSP_PORT}/streaming/live/1"
        p = subprocess.Popen(["ffmpeg", "-loglevel", "error", "-rtsp_transport", "tcp", "-i", url, "-an",
                              "-vf", "fps=2,scale=1280:-2", "-f", "mjpeg", "-q:v", "6", "pipe:1"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        buf = b""
        try:
            while not self._idle():
                chunk = p.stdout.read(65536)
                if not chunk:
                    raise ConnectionError("camerastroom gestopt")
                buf += chunk
                while True:
                    a = buf.find(b"\xff\xd8")
                    b = buf.find(b"\xff\xd9", a + 2)
                    if a < 0 or b < 0:
                        break
                    self._publish(buf[a:b + 2])
                    buf = buf[b + 2:]
                if len(buf) > 8_000_000:
                    buf = b""
        finally:
            p.kill()


def _read(s, n: int) -> bytes:
    out = bytearray()
    while len(out) < n:
        chunk = s.recv(n - len(out))
        if not chunk:
            raise ConnectionError("verbinding met de camera verbroken")
        out += chunk
    return bytes(out)


def _nice(e: Exception) -> str:
    t = str(e) or e.__class__.__name__
    if isinstance(e, (TimeoutError, socket.timeout)):
        return "Camera reageert niet (staat de printer aan en in LAN-modus?)"
    if isinstance(e, ConnectionRefusedError):
        return "Camera weigert de verbinding (LAN-modus of 'LAN Only Liveview' aan in de printer?)"
    if isinstance(e, ssl.SSLError):
        return "Beveiligde verbinding met de camera mislukt (toegangscode juist?)"
    return t


_streams: dict[int, Stream] = {}
_lock = threading.Lock()


def get(pid: int, host: str, code: str, model: str | None) -> Stream | None:
    kind = kind_for(model)
    if not kind or not host or not code:
        return None
    with _lock:
        st = _streams.get(pid)
        if st and (not st.alive() or st.host != host or st.code != code):
            st.stop()
            st = None
        if not st:
            st = _streams[pid] = Stream(pid, host, code, kind)
        st.touch()
        return st
