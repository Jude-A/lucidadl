"""Local audio transcoding via ffmpeg (bundled by imageio-ffmpeg).

Download the original (FLAC) from lucida, then convert here to the chosen
format/bitrate — full codec + bitrate control, tags and cover art preserved."""

from __future__ import annotations

import os
import re
import subprocess
from typing import List, Optional

# target format -> output extension
EXT = {
    "mp3": ".mp3", "aac": ".m4a", "m4a": ".m4a", "opus": ".opus",
    "ogg": ".ogg", "vorbis": ".ogg", "flac": ".flac", "wav": ".wav",
}
CHOICES = ["mp3", "aac", "m4a", "opus", "ogg", "flac", "wav"]


def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def available() -> bool:
    try:
        r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-version"],
                           capture_output=True, text=True)
        return r.returncode == 0
    except Exception:
        return False


def norm_bitrate(b: Optional[str]) -> Optional[str]:
    """A bare number means kbps: '192' -> '192k'. Avoids ffmpeg reading it as bits/s."""
    if not b:
        return None
    b = str(b).strip().lower()
    if re.fullmatch(r"\d+", b):
        return b + "k"
    return b


def build_cmd(ff: str, src: str, dst: str, fmt: str, bitrate: Optional[str]) -> List[str]:
    fmt = fmt.lower()
    bitrate = norm_bitrate(bitrate)
    base = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", src, "-map_metadata", "0"]
    if fmt == "mp3":
        enc = ["-map", "0:a", "-map", "0:v?", "-c:v", "copy", "-id3v2_version", "3",
               "-c:a", "libmp3lame", "-b:a", bitrate or "320k"]
    elif fmt in ("aac", "m4a"):
        enc = ["-map", "0:a", "-map", "0:v?", "-c:v", "copy", "-disposition:v", "attached_pic",
               "-c:a", "aac", "-b:a", bitrate or "256k"]
    elif fmt == "opus":
        enc = ["-map", "0:a", "-c:a", "libopus", "-b:a", bitrate or "192k"]
    elif fmt in ("ogg", "vorbis"):
        enc = ["-map", "0:a", "-c:a", "libvorbis"] + (
            ["-b:a", bitrate] if bitrate else ["-q:a", "6"])
    elif fmt == "flac":
        enc = ["-map", "0:a", "-map", "0:v?", "-c:v", "copy", "-c:a", "flac"]
    elif fmt == "wav":
        enc = ["-map", "0:a", "-c:a", "pcm_s16le"]
    else:
        raise ValueError(f"unknown transcode format: {fmt}")
    return base + enc + [dst]


def transcode(src: str, fmt: str, bitrate: Optional[str] = None,
              keep_original: bool = False, log=print) -> str:
    """Transcode `src` to `fmt`; return the new path (or `src` unchanged if already
    that format). On ffmpeg failure raises RuntimeError (caller keeps the original)."""
    fmt = (fmt or "").lower()
    ext = EXT.get(fmt)
    if not ext:
        raise ValueError(f"unknown format: {fmt}")
    root, src_ext = os.path.splitext(src)
    if src_ext.lower() == ext.lower():
        return src  # already in the target format — nothing to do
    dst = root + ext
    cmd = build_cmd(ffmpeg_exe(), src, dst, fmt, bitrate)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        try:
            if os.path.exists(dst):
                os.remove(dst)
        except OSError:
            pass
        raise RuntimeError((r.stderr or "ffmpeg error").strip().splitlines()[-1][:300]
                           if (r.stderr or "").strip() else "ffmpeg error")
    if not keep_original:
        try:
            os.remove(src)
        except OSError:
            pass
    return dst


# --- per-track size cap ---------------------------------------------------------

MP3_LADDER = (320, 256, 224, 192, 160, 128, 112, 96)   # kbps, best first
_FIT_MARGIN = 0.96            # leave room for tags and cover art


def _audio_info(path: str):
    """(seconds, bits per sample, sample rate) via mutagen; unknown parts are None."""
    try:
        import mutagen
        f = mutagen.File(path)
        info = f.info if f is not None else None
    except Exception:
        info = None
    if info is None:
        return None, None, None
    return (getattr(info, "length", None) or None,
            getattr(info, "bits_per_sample", None) or None,
            getattr(info, "sample_rate", None) or None)


def _run_ffmpeg(cmd: List[str], dst: str) -> bool:
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        try:
            if os.path.exists(dst):
                os.remove(dst)
        except OSError:
            pass
        return False
    return True


def fit_size(src: str, max_bytes: int) -> tuple:
    """Make ``src`` at most ``max_bytes``, keeping as much quality as possible.

    Returns ``(path, note)``; ``note`` is "" when the file already fits. Steps:
    a Hi-Res FLAC (above 16-bit or 48 kHz) is first converted losslessly to 16-bit
    FLAC; if that is still too large (or the file was CD quality already), it is
    encoded to MP3 at the highest bitrate of ``MP3_LADDER`` that fits. The oversize
    file is removed. Tags and cover art are copied. Raises RuntimeError when even
    the lowest bitrate does not fit or ffmpeg fails (the original is then kept)."""
    size = os.path.getsize(src)
    if size <= max_bytes:
        return src, ""
    ff = ffmpeg_exe()
    seconds, bits, rate = _audio_info(src)
    root, ext = os.path.splitext(src)
    mb = lambda n: f"{n / 1_000_000:.1f} MB"            # noqa: E731

    if ext.lower() == ".flac" and ((bits or 0) > 16 or (rate or 0) > 48000):
        out_rate = 44100 if not rate or rate % 44100 == 0 else 48000
        tmp = root + ".fit.flac"
        cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-i", src,
               "-map_metadata", "0", "-map", "0:a", "-map", "0:v?", "-c:v", "copy",
               "-c:a", "flac", "-sample_fmt", "s16", "-ar", str(out_rate), tmp]
        if _run_ffmpeg(cmd, tmp):
            if os.path.getsize(tmp) <= max_bytes:
                os.replace(tmp, src)
                return src, (f"{mb(size)} over the limit → FLAC 16-bit / "
                             f"{out_rate / 1000:g} kHz ({mb(os.path.getsize(src))})")
            os.remove(tmp)

    ladder = list(MP3_LADDER)
    if seconds:
        fitting = max_bytes * 8 * _FIT_MARGIN / seconds / 1000
        ladder = [b for b in MP3_LADDER if b <= fitting] or [MP3_LADDER[-1]]
    dst = root + ".mp3"
    for kbps in ladder:
        if not _run_ffmpeg(build_cmd(ff, src, dst, "mp3", f"{kbps}k"), dst):
            raise RuntimeError("ffmpeg could not encode MP3")
        if os.path.getsize(dst) <= max_bytes:
            os.remove(src)
            return dst, f"{mb(size)} over the limit → MP3 {kbps} kbps ({mb(os.path.getsize(dst))})"
    os.remove(dst)
    raise RuntimeError(f"{mb(size)}: does not fit even as MP3 {MP3_LADDER[-1]} kbps")

