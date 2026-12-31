"""Images, screen capture, microphone, speech.

Everything platform-specific lives here and is dependency-light: Pillow is included with the core requirements;
mss (screenshots) and sounddevice (microphone input) are optional (`pip install mss sounddevice`). Windows and WSL
fall back to PowerShell for screenshots and speech.
"""
from __future__ import annotations

import base64
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

from .shells import child_env      # subprocesses do not inherit provider credentials or the vault password

MAX_SIDE = 1568
MAX_BYTES = 4_000_000
IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
             ".webp": "image/webp"}
IMG_PATH_RE = re.compile(r'^(?:"([^"]+)"|(\S+\.(?:png|jpe?g|gif|webp)))\s*(.*)$', re.I | re.S)


class MediaError(Exception):
    pass


def is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


# ---------------------------------------------------------------- images ---------------------------
def _sniff_mime(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] == b"GIF8":
        return "image/gif"
    raise MediaError("not a recognised image (png/jpg/gif/webp)")


def encode_image(data: bytes, max_side: int = MAX_SIDE) -> dict:
    """bytes -> {"type": "image", "mime", "data": b64}. Downscales big images when Pillow is installed."""
    try:
        from PIL import Image
    except ImportError:
        Image = None
    if Image is None:
        mime = _sniff_mime(data)
        if len(data) > 8_000_000:
            raise MediaError("image is over 8 MB and Pillow is not installed to shrink it (pip install pillow)")
        return {"type": "image", "mime": mime, "data": base64.b64encode(data).decode()}
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception as e:
        raise MediaError(f"cannot read image: {e}") from e
    if getattr(im, "n_frames", 1) > 1:
        im.seek(0)                                  # animated gif/webp: first frame
    if max(im.size) > max_side:
        im.thumbnail((max_side, max_side))
    if im.mode not in ("RGB", "RGBA"):
        im = im.convert("RGBA" if "A" in im.mode or im.mode == "P" else "RGB")
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    mime = "image/png"
    if buf.tell() > MAX_BYTES:                      # photos: PNG is huge, JPEG is fine
        buf = io.BytesIO()
        im.convert("RGB").save(buf, "JPEG", quality=85)
        mime = "image/jpeg"
    return {"type": "image", "mime": mime, "data": base64.b64encode(buf.getvalue()).decode()}


def load_image(path: str | Path) -> dict:
    p = Path(path).expanduser()
    if not p.is_file():
        raise MediaError(f"image not found: {path}")
    if p.suffix.lower() not in IMAGE_EXT:
        raise MediaError(f"unsupported image type '{p.suffix}' (png, jpg, gif, webp)")
    return encode_image(p.read_bytes())


# ------------------------------------------------------------ screen capture -------------------------
_PS_SHOT = ("$ErrorActionPreference='Stop'; Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
            "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bmp=New-Object System.Drawing.Bitmap $b.Width,$b.Height; "
            "$g=[System.Drawing.Graphics]::FromImage($bmp); "
            "$g.CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size); "
            "$p=Join-Path $env:TEMP 'multiagent_shot.png'; "
            "$bmp.Save($p,[System.Drawing.Imaging.ImageFormat]::Png); $g.Dispose(); $bmp.Dispose(); "
            "Write-Output $p")


def _shot_mss() -> bytes:
    import mss
    import mss.tools
    with mss.mss() as sct:
        mon = sct.monitors[0]                       # all monitors combined
        img = sct.grab(mon)
        return mss.tools.to_png(img.rgb, img.size)


def _shot_pil() -> bytes:
    from PIL import ImageGrab
    buf = io.BytesIO()
    ImageGrab.grab(all_screens=True).save(buf, "PNG")
    return buf.getvalue()


def _shot_powershell() -> bytes:
    ps = shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh")
    if not ps:
        raise MediaError("PowerShell not found")
    r = subprocess.run([ps, "-NoProfile", "-NonInteractive", "-Command", _PS_SHOT],
                       capture_output=True, text=True, timeout=30, env=child_env())
    path = (r.stdout or "").strip().splitlines()[-1] if (r.stdout or "").strip() else ""
    if r.returncode != 0 or not path:
        raise MediaError((r.stderr or "PowerShell screenshot failed").strip()[:300])
    if is_wsl():                                    # C:\Users\..\Temp\x.png -> /mnt/c/Users/../x.png
        w = subprocess.run(["wslpath", "-u", path], capture_output=True, text=True, timeout=10, env=child_env())
        path = w.stdout.strip() or path
    return Path(path).read_bytes()


def _shot_cli() -> bytes:
    out = Path(tempfile.gettempdir()) / "multiagent_shot.png"
    if sys.platform == "darwin" and shutil.which("screencapture"):
        cmds = [["screencapture", "-x", str(out)]]
    else:                 # Wayland: grim (Sway, Hyprland ...), gnome-screenshot (GNOME), spectacle (KDE); X11: scrot, maim, import
        cmds = [["grim", str(out)], ["gnome-screenshot", "-f", str(out)], ["spectacle", "-b", "-n", "-f", "-o", str(out)],
                ["scrot", "-o", str(out)], ["maim", str(out)], ["import", "-window", "root", str(out)]]
    for c in cmds:
        if shutil.which(c[0]):
            try:
                out.unlink()                                # never hand back the picture of an earlier capture
            except OSError:
                pass
            if subprocess.run(c, capture_output=True, timeout=30, env=child_env()).returncode == 0 and out.is_file():
                return out.read_bytes()
    raise MediaError("no screenshot tool found (Linux: install grim, gnome-screenshot, spectacle or scrot)")


def has_display(environ=None, platform: str | None = None, wsl: bool | None = None) -> bool:
    """False on a Linux session that has no screen to capture - a plain terminal, SSH, a container."""
    env = os.environ if environ is None else environ
    platform = platform or sys.platform
    if platform.startswith("win") or platform == "darwin" or (is_wsl() if wsl is None else wsl):
        return True
    return bool(env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def screen_backends(environ=None) -> list:
    env = os.environ if environ is None else environ
    if sys.platform.startswith("win") or is_wsl():
        # native Windows: mss is best; in WSL the Linux libs can't see the Windows desktop, so go straight to PowerShell
        return [_shot_powershell] if is_wsl() else [_shot_mss, _shot_pil, _shot_powershell]
    if env.get("WAYLAND_DISPLAY"):                # mss / Pillow only reach X11 windows there (often a black picture)
        return [_shot_cli, _shot_mss, _shot_pil]
    return [_shot_mss, _shot_pil, _shot_cli]


def capture_screen(backends: list | None = None) -> bytes:
    if backends is None and not has_display():
        raise MediaError("there is no screen to capture: neither DISPLAY nor WAYLAND_DISPLAY is set "
                         "(a terminal-only session, such as over SSH)")
    errs = []
    for fn in backends or screen_backends():
        try:
            return fn()
        except ImportError:
            errs.append(f"{fn.__name__.removeprefix('_shot_')}: not installed")
        except Exception as e:
            errs.append(f"{fn.__name__.removeprefix('_shot_')}: {str(e)[:120]}")
    tip = ("Try: pip install mss (X11), or install grim / gnome-screenshot / spectacle / scrot"
           if sys.platform.startswith("linux") else "Try: pip install mss")
    raise MediaError("could not capture the screen (" + "; ".join(errs) + "). " + tip)


def screen_part(backends: list | None = None) -> dict:
    return encode_image(capture_screen(backends))


# ------------------------------------------------------------------ microphone ----------------------
class Recorder:
    """Push-to-talk recorder. start() ... stop() -> WAV bytes (16 kHz mono 16-bit)."""
    RATE = 16000
    MAX_SECONDS = 120

    def __init__(self, backend=None):
        self._backend = backend      # test hook: object with start()/stop()->bytes of raw PCM
        self._stream = None
        self._frames: list[bytes] = []
        self._t0 = 0.0
        self.recording = False

    def start(self) -> None:
        if self.recording:
            return
        self._frames, self._t0 = [], time.time()
        if self._backend:
            self._backend.start()
        else:
            try:
                import sounddevice as sd
            except (ImportError, OSError) as e:
                raise MediaError("microphone support needs sounddevice + the PortAudio library "
                                 "(pip install sounddevice; Linux: sudo apt install libportaudio2, or your distribution's "
                                 "portaudio package). In WSL, run multiagent from Windows for voice.") from e

            def cb(indata, frames, t, status):
                if time.time() - self._t0 < self.MAX_SECONDS:
                    self._frames.append(bytes(indata))
            try:
                self._stream = sd.RawInputStream(samplerate=self.RATE, channels=1, dtype="int16", callback=cb)
                self._stream.start()
            except Exception as e:
                raise MediaError(f"cannot open microphone: {e}") from e
        self.recording = True

    def cancel(self) -> None:
        """Discard an in-progress recording."""
        if self.recording:
            try:
                self.stop()
            except MediaError:
                pass

    def elapsed(self) -> float:
        return time.time() - self._t0 if self.recording else 0.0

    def stop(self) -> bytes:
        if not self.recording:
            raise MediaError("not recording")
        self.recording = False
        if self._backend:
            pcm = self._backend.stop()
        else:
            self._stream.stop()
            self._stream.close()
            self._stream = None
            pcm = b"".join(self._frames)
        if len(pcm) < self.RATE * 2 * 0.3:
            raise MediaError("recording too short")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.RATE)
            w.writeframes(pcm)
        return buf.getvalue()


# ------------------------------------------------------------------- text to speech ------------------
def clean_for_speech(text: str, limit: int = 700) -> str:
    text = re.sub(r"```.*?```", " (code omitted) ", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", "link", text)
    text = re.sub(r"[#*_>|~]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def tts_command(text: str, platform: str | None = None, which=shutil.which, wsl: bool | None = None):
    """-> (argv, extra_env) or None when no speech engine exists."""
    platform = platform or sys.platform
    wsl = is_wsl() if wsl is None else wsl
    if platform.startswith("win") or wsl:
        ps = which("powershell.exe") or which("powershell") or which("pwsh")
        if not ps:
            return None
        script = ("Add-Type -AssemblyName System.Speech; "
                  "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.Speak($env:MULTIAGENT_TTS)")
        env = {"MULTIAGENT_TTS": text}
        if wsl:
            env["WSLENV"] = "MULTIAGENT_TTS" + (":" + os.environ["WSLENV"] if os.environ.get("WSLENV") else "")
        return [ps, "-NoProfile", "-NonInteractive", "-Command", script], env
    if platform == "darwin" and which("say"):
        return ["say", text], {}
    for exe in ("espeak-ng", "espeak", "spd-say"):
        if which(exe):
            return [exe, text], {}
    return None


class Speaker:
    def __init__(self):
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def speak(self, text: str) -> str | None:
        """Non-blocking. Returns an error string, or None on success."""
        text = clean_for_speech(text)
        if not text:
            return None
        cmd = tts_command(text)
        if not cmd:
            return "no speech engine found (Windows: built in; macOS: say; Linux: install espeak-ng)"
        argv, env = cmd
        with self._lock:
            self.stop()
            try:
                self._proc = subprocess.Popen(argv, env={**child_env(), **env}, stdout=subprocess.DEVNULL,
                                              stderr=subprocess.DEVNULL)
            except OSError as e:
                return f"speech failed: {e}"
        return None

    def stop(self) -> None:
        p = self._proc
        if p and p.poll() is None:
            p.terminate()
        self._proc = None
# Updated 2026-10-28
