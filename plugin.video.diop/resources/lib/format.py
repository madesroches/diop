"""Classify a file for the receiver: cast it as-is, or refuse it with the reason."""

import collections
import json
import math
import os
import subprocess

import const

PLAY, REFUSE = "play", "refuse"

# Plan.duration: the file's duration in seconds when ffprobe reported one, else None.
Plan = collections.namedtuple("Plan", "action path content_type reason duration")
Prepared = collections.namedtuple("Prepared", "path content_type duration")

# What the receiver's player decodes.
SUPPORTED_VIDEO = frozenset(("h264", "hevc", "vp9", "vp8", "av1"))
SUPPORTED_AUDIO = frozenset(("aac", "ac3", "eac3", "mp3", "opus", "vorbis", "flac"))

# Friendly names for the ffprobe codec_name values seen in a Kodi library; unknown names
# are shown raw.
CODEC_LABELS = {
    "h264": "H.264",
    "hevc": "HEVC",
    "vp9": "VP9",
    "vp8": "VP8",
    "av1": "AV1",
    "mpeg1video": "MPEG-1",
    "mpeg2video": "MPEG-2",
    "mpeg4": "MPEG-4",
    "vc1": "VC-1",
    "wmv3": "WMV3",
    "aac": "AAC",
    "ac3": "AC-3",
    "eac3": "E-AC-3",
    "dca": "DTS",
    "dts": "DTS",
    "truehd": "TrueHD",
    "mp3": "MP3",
    "opus": "Opus",
    "vorbis": "Vorbis",
    "flac": "FLAC",
    "subrip": "SRT",
    "webvtt": "WebVTT",
    "hdmv_pgs_subtitle": "PGS",
    "dvd_subtitle": "VobSub",
    "dvdsub": "VobSub",
    "ass": "ASS",
    "ssa": "SSA",
}


class FormatError(Exception):
    """Raised when a file cannot be classified or probed."""


def codec_label(codec_name):
    """Return the user-readable name of an ffprobe codec_name."""
    if not codec_name:
        # ffprobe omits codec_name for a stream whose codec it cannot identify.
        return "unknown"
    return CODEC_LABELS.get(codec_name, codec_name)


def ffprobe_executable(ffmpeg=const.DEFAULT_FFMPEG):
    """Return the ffprobe path beside the ffmpeg executable (same directory).

    The directory is found by string search, not os.path.dirname, so a Windows path gives
    the same answer on POSIX.
    """
    path = ffmpeg or const.DEFAULT_FFMPEG
    index = max(path.rfind("/"), path.rfind("\\"))
    probe = "ffprobe" if index < 0 else path[:index + 1] + "ffprobe"
    if path.lower().endswith(".exe"):
        probe += ".exe"
    return probe


def _last_stderr_line(text):
    if not text:
        return None
    lines = [line.strip() for line in str(text).splitlines() if line.strip()]
    return lines[-1] if lines else None


def probe_streams(path, ffmpeg=const.DEFAULT_FFMPEG, run=subprocess.run, timeout=const.FFPROBE_TIMEOUT):
    """Run ffprobe on path and return its JSON report."""
    executable = ffprobe_executable(ffmpeg)
    argv = [executable, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path]
    try:
        # ffprobe writes UTF-8 JSON (it echoes the file name and tag values) regardless of the
        # locale, so decode it as UTF-8 and never raise on a stray byte.
        completed = run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                        timeout=timeout,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        error = FormatError("ffprobe was not found (looked for %s); install ffmpeg or set "
                            "its path in Diop settings" % executable)
        error.missing = True
        raise error
    except subprocess.TimeoutExpired:
        raise FormatError("ffprobe timed out after %ss on %s" % (timeout, os.path.basename(path)))
    except OSError:
        raise FormatError("ffprobe could not be run at %s; install ffmpeg or set its path in "
                          "Diop settings" % executable)
    if completed.returncode != 0:
        detail = _last_stderr_line(completed.stderr) or "ffprobe exited with status %d" % completed.returncode
        raise FormatError(detail)
    try:
        data = json.loads(completed.stdout)
    except ValueError as error:
        raise FormatError("%s did not return ffprobe JSON: %s" % (executable, error))
    if not isinstance(data, dict):
        raise FormatError("%s did not return an ffprobe JSON object" % executable)
    return data


def _refuse(path, name, reason):
    return Plan(REFUSE, path, None, "cannot cast %s: %s" % (name, reason), None)


def _positive_seconds(value):
    """Return value as a positive finite number of seconds, or None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or seconds <= 0:
        return None
    return seconds


def _duration(info):
    """Return the probed duration in seconds: format.duration, else the first stream's."""
    if not isinstance(info, dict):
        return None
    container = info.get("format")
    if isinstance(container, dict):
        seconds = _positive_seconds(container.get("duration"))
        if seconds is not None:
            return seconds
    for stream in info.get("streams") or []:
        if not isinstance(stream, dict):
            continue
        seconds = _positive_seconds(stream.get("duration"))
        if seconds is not None:
            return seconds
    return None


def _streams(info, codec_type):
    """Return (absolute index, stream) for every stream of codec_type in an ffprobe report."""
    found = []
    for position, stream in enumerate(info.get("streams") or []):
        if not isinstance(stream, dict) or stream.get("codec_type") != codec_type:
            continue
        index = stream.get("index")
        if not isinstance(index, int) or isinstance(index, bool):
            index = position
        found.append((index, stream))
    return found


def _primary_video(info):
    """Return the first video stream that is not cover art, or None."""
    for index, stream in _streams(info, "video"):
        disposition = stream.get("disposition") or {}
        if isinstance(disposition, dict) and disposition.get("attached_pic") == 1:
            continue
        return (index, stream.get("codec_name"))
    return None


def _first_with_codec(candidates, allowed):
    for index, stream in candidates:
        codec = stream.get("codec_name")
        if codec in allowed:
            return (index, codec)
    return None


def _accepted_extensions():
    """Return const.LIBRARY_EXTENSIONS as a readable list: ".m4v, .mkv, .mov and .mp4"."""
    names = sorted(const.LIBRARY_EXTENSIONS)
    if len(names) < 2:
        return "".join(names)
    return "%s and %s" % (", ".join(names[:-1]), names[-1])


def classify(path, probe=None, ffmpeg=const.DEFAULT_FFMPEG):
    """Return the Plan for path; never raises (a probe failure falls back to the extension)."""
    name = os.path.basename(path)
    run_probe = probe or probe_streams
    extension = os.path.splitext(name)[1].lower()
    if extension not in const.LIBRARY_EXTENSIONS:
        return _refuse(path, name, "unsupported file type (only %s are)" % _accepted_extensions())
    try:
        info = run_probe(path, ffmpeg=ffmpeg)
    except FormatError:
        # Without ffprobe a supported extension is still cast as-is: the receiver is then
        # the only judge of its codecs.
        return Plan(PLAY, path, const.content_type_for(name), None, None)
    if not isinstance(info, dict):
        info = {}
    duration = _duration(info)

    video = _primary_video(info)
    if video is None:
        return _refuse(path, name, "no video stream found")
    video_codec = video[1]
    if video_codec not in SUPPORTED_VIDEO:
        return _refuse(path, name, "video codec %s is not decoded by the TV (H.264, HEVC, VP9, "
                                   "VP8 and AV1 are)" % codec_label(video_codec))
    audio_streams = _streams(info, "audio")
    if audio_streams and _first_with_codec(audio_streams, SUPPORTED_AUDIO) is None:
        return _refuse(path, name, _audio_refusal(audio_streams))
    return Plan(PLAY, path, const.content_type_for(name), None, duration)


def _audio_refusal(audio_streams):
    codec = codec_label(audio_streams[0][1].get("codec_name"))
    return ("audio codec %s is not supported by the TV and diop does not transcode (AAC, AC-3, "
            "E-AC-3, MP3, Opus, Vorbis and FLAC are)" % codec)


def prepare(path, ffmpeg=const.DEFAULT_FFMPEG, log=None, probe=None):
    """Return the Prepared file to serve for path, or raise FormatError with the reason.

    log is accepted for the session's prepare seam and unused: the file is served as-is.
    """
    plan = classify(path, probe=probe, ffmpeg=ffmpeg)
    if plan.action == REFUSE:
        raise FormatError(plan.reason)
    return Prepared(plan.path, plan.content_type, plan.duration)
