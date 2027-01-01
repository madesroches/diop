import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

import const
import format
from format import FormatError, Plan, Prepared

LIBRARY = "/fake-library"


def accepted_extensions():
    """const.LIBRARY_EXTENSIONS as the unsupported-file-type refusal lists it."""
    names = sorted(const.LIBRARY_EXTENSIONS)
    return "%s and %s" % (", ".join(names[:-1]), names[-1])


def video(index, codec_name, attached_pic=None):
    entry = {"index": index, "codec_type": "video", "codec_name": codec_name}
    if attached_pic is not None:
        entry["disposition"] = {"attached_pic": attached_pic}
    return entry


def audio(index, codec_name):
    return {"index": index, "codec_type": "audio", "codec_name": codec_name}


def subtitle(index, codec_name):
    return {"index": index, "codec_type": "subtitle", "codec_name": codec_name}


class FakeProbe:
    """Stands in for probe_streams: returns scripted ffprobe JSON or raises."""

    def __init__(self, streams=None, error=None, fmt=None):
        self.streams = list(streams or [])
        self.error = error
        self.fmt = dict(fmt or {})
        self.calls = []

    def __call__(self, path, ffmpeg=None):
        self.calls.append((path, ffmpeg))
        if self.error is not None:
            raise self.error
        report = {"filename": path}
        report.update(self.fmt)
        return {"format": report, "streams": list(self.streams)}


class FakeCompleted:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FakeRun:
    """Stands in for subprocess.run in probe_streams."""

    def __init__(self, completed=None, error=None):
        self.completed = completed
        self.error = error
        self.argv = None
        self.kwargs = None

    def __call__(self, argv, **kwargs):
        self.argv = list(argv)
        self.kwargs = kwargs
        if self.error is not None:
            raise self.error
        return self.completed


class FakeProcess:
    """Stands in for a Popen in remux."""

    def __init__(self, returncode=0, stderr="", timeout_times=0, wait_hangs=False,
                 communicate_error=None):
        self.returncode = returncode
        self.stderr = stderr
        self.timeout_times = timeout_times
        self.wait_hangs = wait_hangs
        self.communicate_error = communicate_error
        self.communicate_timeouts = []
        self.waits = []
        self.terminated = False
        self.killed = False

    def communicate(self, timeout=None):
        self.communicate_timeouts.append(timeout)
        if self.communicate_error is not None:
            raise self.communicate_error
        if self.timeout_times > 0:
            self.timeout_times -= 1
            raise subprocess.TimeoutExpired("ffmpeg", timeout)
        return "", self.stderr

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if self.wait_hangs and not self.killed:
            raise subprocess.TimeoutExpired("ffmpeg", timeout)
        return self.returncode


class FakePopen:
    """Stands in for subprocess.Popen in remux."""

    def __init__(self, process=None, error=None):
        self.process = process if process is not None else FakeProcess()
        self.error = error
        self.argv = None
        self.kwargs = None
        self.calls = 0

    def __call__(self, argv, **kwargs):
        self.calls += 1
        self.argv = list(argv)
        self.kwargs = kwargs
        if self.error is not None:
            raise self.error
        return self.process


def remux_plan(path="/fake-library/film.mkv", video_track=(0, "h264"), audio_track=(1, "ac3"),
               duration=None):
    return Plan(format.REMUX, path, "video/mp4", None, video_track, audio_track, duration)


class ClassifyTest(unittest.TestCase):
    def classify(self, name, streams, ffmpeg="ffmpeg"):
        return format.classify(os.path.join(LIBRARY, name), probe=FakeProbe(streams), ffmpeg=ffmpeg)

    def test_classification_table(self):
        h264_aac = [video(0, "h264"), audio(1, "aac")]
        h264_ac3 = [video(0, "h264"), audio(1, "ac3")]
        cases = (
            ("film.mp4", h264_aac, format.PLAY, "video/mp4", (0, "h264"), (1, "aac"), None),
            ("film.mp4", h264_aac + [subtitle(2, "mov_text")], format.PLAY, "video/mp4",
             (0, "h264"), (1, "aac"), None),
            ("film.webm", [video(0, "vp9"), audio(1, "opus")], format.PLAY, "video/webm",
             (0, "vp9"), (1, "opus"), None),
            ("film.ts", [video(0, "h264"), audio(1, "mp3")], format.PLAY, "video/mp2t",
             (0, "h264"), (1, "mp3"), None),
            ("film.ts", [video(0, "h264"), audio(1, "mp3"), subtitle(2, "dvb_subtitle")],
             format.PLAY, "video/mp2t", (0, "h264"), (1, "mp3"), None),
            ("film.mov", [video(0, "h264"), audio(1, "aac")], format.PLAY, "video/quicktime",
             (0, "h264"), (1, "aac"), None),
            ("film.MP4", h264_aac, format.PLAY, "video/mp4", (0, "h264"), (1, "aac"), None),
            ("film.MKV", h264_ac3, format.REMUX, "video/mp4", (0, "h264"), (1, "ac3"), None),
            ("film.mkv", h264_ac3, format.REMUX, "video/mp4", (0, "h264"), (1, "ac3"), None),
            ("film.mkv", [video(0, "hevc"), audio(1, "aac")], format.REMUX, "video/mp4",
             (0, "hevc"), (1, "aac"), None),
            ("film.mkv", [video(0, "h264"), audio(1, "dca"), audio(2, "ac3")], format.REMUX,
             "video/mp4", (0, "h264"), (2, "ac3"), None),
            ("film.mkv", [video(0, "h264"), audio(1, "vorbis"), audio(2, "aac")], format.REMUX,
             "video/mp4", (0, "h264"), (2, "aac"), None),
            ("film.mkv", [video(0, "mjpeg", attached_pic=1), video(1, "h264"), audio(2, "ac3")],
             format.REMUX, "video/mp4", (1, "h264"), (2, "ac3"), None),
            ("film.mkv", [video(0, "h264")], format.REMUX, "video/mp4", (0, "h264"), None, None),
            ("film.mkv", h264_ac3 + [subtitle(2, "subrip")], format.REMUX, "video/mp4",
             (0, "h264"), (1, "ac3"), None),
            ("film.mkv", h264_ac3 + [subtitle(2, "webvtt")], format.REMUX, "video/mp4",
             (0, "h264"), (1, "ac3"), None),
            ("film.mkv", [video(0, "h264"), audio(1, "dca")], format.REFUSE, None, None, None,
             "cannot cast film.mkv: audio codec DTS is not supported by the TV and diop does "
             "not transcode (AAC, AC-3, E-AC-3, MP3, Opus, Vorbis and FLAC are)"),
            ("film.mkv", h264_ac3 + [subtitle(2, "hdmv_pgs_subtitle")], format.REFUSE, None,
             None, None,
             "cannot cast film.mkv: subtitle codec PGS is not supported by the TV (only SRT and "
             "WebVTT text subtitles are)"),
            ("film.mkv", [video(0, "h264"), audio(1, "vorbis")], format.REFUSE, None, None, None,
             "cannot cast film.mkv: MKV with VP8 video or Vorbis-only audio cannot be "
             "stream-copied into MP4 (H.264, HEVC, VP9, AV1, AAC, AC-3, E-AC-3, MP3, Opus and "
             "FLAC can)"),
            ("film.mkv", [video(0, "vp8"), audio(1, "aac")], format.REFUSE, None, None, None,
             "cannot cast film.mkv: MKV with VP8 video or Vorbis-only audio cannot be "
             "stream-copied into MP4 (H.264, HEVC, VP9, AV1, AAC, AC-3, E-AC-3, MP3, Opus and "
             "FLAC can)"),
            ("film.mkv", [video(0, "mpeg2video"), audio(1, "ac3")], format.REFUSE, None, None,
             None,
             "cannot cast film.mkv: video codec MPEG-2 is not decoded by the TV (H.264, HEVC, "
             "VP9, VP8 and AV1 are)"),
            ("film.mkv", [audio(0, "ac3")], format.REFUSE, None, None, None,
             "cannot cast film.mkv: no video stream found"),
            ("film.mp4", [audio(0, "aac")], format.REFUSE, None, None, None,
             "cannot cast film.mp4: no video stream found"),
            ("film.mp4", [video(0, "vc1"), audio(1, "ac3")], format.REFUSE, None, None, None,
             "cannot cast film.mp4: video codec VC-1 is not decoded by the TV (H.264, HEVC, "
             "VP9, VP8 and AV1 are)"),
            ("film.mp4", [video(0, "h264"), audio(1, "truehd")], format.REFUSE, None, None, None,
             "cannot cast film.mp4: audio codec TrueHD is not supported by the TV and diop does "
             "not transcode (AAC, AC-3, E-AC-3, MP3, Opus, Vorbis and FLAC are)"),
            ("film.avi", h264_aac, format.REFUSE, None, None, None,
             "cannot cast film.avi: unsupported file type (only %s are)" % accepted_extensions()),
        )
        for name, streams, action, content_type, video_track, audio_track, reason in cases:
            with self.subTest(name=name, streams=[s["codec_name"] for s in streams]):
                plan = self.classify(name, streams)
                self.assertEqual(plan.action, action)
                self.assertEqual(plan.path, os.path.join(LIBRARY, name))
                self.assertEqual(plan.content_type, content_type)
                self.assertEqual(plan.video, video_track)
                self.assertEqual(plan.audio, audio_track)
                self.assertEqual(plan.reason, reason)
                if reason is not None:
                    self.assertTrue(reason.startswith("cannot cast %s: " % name))
                    self.assertNotIn(LIBRARY, reason)

    def test_unknown_codec_names_are_shown_raw(self):
        plan = self.classify("film.mkv", [video(0, "h264"), audio(1, "sometranscoded")])
        self.assertEqual(plan.action, format.REFUSE)
        self.assertIn("audio codec sometranscoded is not supported by the TV", plan.reason)

    def test_dts_alias_and_vobsub_labels(self):
        plan = self.classify("film.mkv", [video(0, "h264"), audio(1, "dts")])
        self.assertIn("audio codec DTS is not supported", plan.reason)
        plan = self.classify("film.mkv", [video(0, "h264"), audio(1, "ac3"),
                                          subtitle(2, "dvd_subtitle")])
        self.assertIn("subtitle codec VobSub is not supported", plan.reason)

    def test_a_stream_without_a_codec_name_is_refused_as_unknown(self):
        # ffprobe omits codec_name for a stream whose codec it cannot identify.
        unidentified = {"index": 0, "codec_type": "video"}
        plan = self.classify("film.mkv", [unidentified, audio(1, "ac3")])
        self.assertEqual(plan.action, format.REFUSE)
        self.assertEqual(plan.reason,
                         "cannot cast film.mkv: video codec unknown is not decoded by the TV "
                         "(H.264, HEVC, VP9, VP8 and AV1 are)")

    def test_an_empty_codec_name_is_labelled_unknown(self):
        self.assertEqual(format.codec_label(None), "unknown")
        self.assertEqual(format.codec_label(""), "unknown")
        self.assertEqual(format.codec_label("h264"), "H.264")

    def test_ffprobe_missing_falls_back_to_the_extension(self):
        error = FormatError("ffprobe was not found (looked for ffprobe); install ffmpeg or set "
                            "its path in Diop settings")
        error.missing = True
        for name, content_type in (("film.mp4", "video/mp4"), ("film.webm", "video/webm"),
                                   ("film.ts", "video/mp2t"), ("film.mkv", None)):
            with self.subTest(name=name):
                plan = format.classify(os.path.join(LIBRARY, name), probe=FakeProbe(error=error))
                if content_type is not None:
                    self.assertEqual(plan.action, format.PLAY)
                    self.assertEqual(plan.content_type, content_type)
                    self.assertIsNone(plan.video)
                    self.assertIsNone(plan.audio)
                    self.assertIsNone(plan.reason)
                else:
                    self.assertEqual(plan.action, format.REFUSE)
                    self.assertEqual(plan.reason,
                                     "cannot cast film.mkv: remuxing MKV needs ffprobe; install "
                                     "ffmpeg or set its path in Diop settings")

    def test_probe_failure_falls_back_for_play_and_refuses_mkv(self):
        error = FormatError("ffprobe timed out after 15.0s on film.mkv")
        for name, content_type in (("film.mp4", "video/mp4"), ("film.webm", "video/webm"),
                                   ("film.ts", "video/mp2t"), ("film.mkv", None)):
            with self.subTest(name=name):
                plan = format.classify(os.path.join(LIBRARY, name), probe=FakeProbe(error=error))
                if content_type is not None:
                    self.assertEqual(plan.action, format.PLAY)
                    self.assertEqual(plan.content_type, content_type)
                else:
                    self.assertEqual(plan.action, format.REFUSE)
                    self.assertEqual(plan.reason,
                                     "cannot cast film.mkv: could not inspect the file with "
                                     "ffprobe (ffprobe timed out after 15.0s on film.mkv)")
                    self.assertNotIn(LIBRARY, plan.reason)

    def test_classify_passes_the_ffmpeg_path_to_the_probe(self):
        probe = FakeProbe([video(0, "h264"), audio(1, "ac3")])
        path = os.path.join(LIBRARY, "film.mkv")
        format.classify(path, probe=probe, ffmpeg="/opt/ffmpeg/bin/ffmpeg")
        self.assertEqual(probe.calls, [(path, "/opt/ffmpeg/bin/ffmpeg")])


class DurationTest(unittest.TestCase):
    def test_duration_comes_from_the_format(self):
        info = {"format": {"duration": "3600.500000"}, "streams": [video(0, "h264")]}
        self.assertEqual(format._duration(info), 3600.5)
        self.assertEqual(format._duration({"format": {"duration": 12}, "streams": []}), 12.0)

    def test_duration_falls_back_to_the_first_stream(self):
        info = {"format": {"filename": "film.mkv"},
                "streams": [{"codec_type": "video", "duration": "20.0"}, audio(1, "aac")]}
        self.assertEqual(format._duration(info), 20.0)
        self.assertIsNone(format._duration({"streams": [audio(1, "aac")]}))

    def test_a_missing_non_numeric_or_non_positive_duration_is_none(self):
        cases = (("missing", {}), ("empty", {"format": {}}), ("not a number", {"format": {"duration": "soon"}}),
                 ("none", {"format": {"duration": None}}), ("zero", {"format": {"duration": "0"}}),
                 ("negative", {"format": {"duration": -1}}), ("nan", {"format": {"duration": "nan"}}),
                 ("infinite", {"format": {"duration": "inf"}}), ("a boolean", {"format": {"duration": True}}),
                 ("a list", {"format": {"duration": [1]}}))
        for label, info in cases:
            with self.subTest(case=label):
                self.assertIsNone(format._duration(info))
        for broken in (None, "not a dict", [], 5):
            with self.subTest(info=broken):
                self.assertIsNone(format._duration(broken))

    def test_play_and_remux_plans_carry_the_probed_duration(self):
        probe = FakeProbe([video(0, "h264"), audio(1, "aac")], fmt={"duration": "60.0"})
        plan = format.classify(os.path.join(LIBRARY, "film.mp4"), probe=probe)
        self.assertEqual(plan.action, format.PLAY)
        self.assertEqual(plan.duration, 60.0)
        probe = FakeProbe([video(0, "h264"), audio(1, "ac3")], fmt={"duration": "120.0"})
        plan = format.classify(os.path.join(LIBRARY, "film.mkv"), probe=probe)
        self.assertEqual(plan.action, format.REMUX)
        self.assertEqual(plan.duration, 120.0)

    def test_a_refused_plan_has_no_duration(self):
        probe = FakeProbe([video(0, "h264"), audio(1, "dts")], fmt={"duration": "60.0"})
        plan = format.classify(os.path.join(LIBRARY, "film.mkv"), probe=probe)
        self.assertEqual(plan.action, format.REFUSE)
        self.assertIsNone(plan.duration)

    def test_the_probe_failure_play_fallback_has_no_duration(self):
        error = FormatError("ffprobe timed out after 15.0s on film.mp4")
        plan = format.classify(os.path.join(LIBRARY, "film.mp4"), probe=FakeProbe(error=error))
        self.assertEqual(plan.action, format.PLAY)
        self.assertIsNone(plan.duration)

    def test_prepare_copies_the_plan_duration_into_both_kinds_of_prepared(self):
        prepared = format.prepare(os.path.join(LIBRARY, "film.mp4"),
                                  probe=FakeProbe([video(0, "h264"), audio(1, "aac")],
                                                  fmt={"duration": "60.0"}))
        self.assertEqual(prepared.duration, 60.0)
        prepared = format.prepare(os.path.join(LIBRARY, "film.mkv"),
                                  probe=FakeProbe([video(0, "h264"), audio(1, "ac3")],
                                                  fmt={"duration": "75.5"}),
                                  popen=FakePopen())
        self.addCleanup(shutil.rmtree, prepared.temp_dir, True)
        self.assertEqual(prepared.duration, 75.5)
        prepared = format.prepare(os.path.join(LIBRARY, "film.mp4"),
                                  probe=FakeProbe([video(0, "h264"), audio(1, "aac")]))
        self.assertIsNone(prepared.duration)


class FfprobeExecutableTest(unittest.TestCase):
    def test_ffprobe_sits_beside_ffmpeg(self):
        cases = (("ffmpeg", "ffprobe"),
                 ("ffmpeg.exe", "ffprobe.exe"),
                 ("/usr/bin/ffmpeg", "/usr/bin/ffprobe"),
                 ("/usr/bin/ffmpeg.exe", "/usr/bin/ffprobe.exe"),
                 (r"C:\tools\ffmpeg.exe", r"C:\tools\ffprobe.exe"),
                 (r"C:\tools\ffmpeg", r"C:\tools\ffprobe"))
        for ffmpeg, expected in cases:
            with self.subTest(ffmpeg=ffmpeg):
                self.assertEqual(format.ffprobe_executable(ffmpeg), expected)

    def test_default_is_ffprobe_on_path(self):
        self.assertEqual(format.ffprobe_executable(), "ffprobe")


class ProbeStreamsTest(unittest.TestCase):
    def test_argv_kwargs_and_json_are_captured(self):
        report = {"streams": [video(0, "h264")]}
        run = FakeRun(FakeCompleted(stdout=json.dumps(report)))
        data = format.probe_streams("/library/film.mkv", ffmpeg="/usr/bin/ffmpeg", run=run,
                                    timeout=7.5)
        self.assertEqual(data, report)
        self.assertEqual(run.argv, ["/usr/bin/ffprobe", "-v", "error", "-print_format", "json",
                                    "-show_format", "-show_streams", "/library/film.mkv"])
        self.assertEqual(run.kwargs, {"capture_output": True, "text": True,
                                      "encoding": "utf-8", "errors": "replace",
                                      "timeout": 7.5,
                                      "creationflags": getattr(subprocess, "CREATE_NO_WINDOW",
                                                               0)})

    def test_ffprobe_output_is_decoded_as_utf8_and_never_raises(self):
        report = {"format": {"filename": "/library/\u0414\u043e\u043a\u0443\u043c\u0435\u043d\u0442.mkv"},
                  "streams": [video(0, "h264"), audio(1, "ac3")]}
        run = FakeRun(FakeCompleted(stdout=json.dumps(report, ensure_ascii=False)))
        data = format.probe_streams("/library/\u0414\u043e\u043a\u0443\u043c\u0435\u043d\u0442.mkv", run=run)
        self.assertEqual(data, report)
        self.assertEqual(run.kwargs["encoding"], "utf-8")
        self.assertEqual(run.kwargs["errors"], "replace")
        self.assertTrue(run.kwargs["text"])
        plan = format.classify("/library/\u0414\u043e\u043a\u0443\u043c\u0435\u043d\u0442.mkv",
                               probe=lambda path, ffmpeg=None: data)
        self.assertEqual(plan.action, format.REMUX)
        self.assertEqual(plan.video, (0, "h264"))
        self.assertEqual(plan.audio, (1, "ac3"))

    def test_missing_ffprobe_is_marked_missing(self):
        run = FakeRun(error=FileNotFoundError(2, "No such file or directory"))
        with self.assertRaises(FormatError) as context:
            format.probe_streams("/library/film.mkv", run=run)
        self.assertIn("ffprobe was not found", str(context.exception))
        self.assertIn("Diop settings", str(context.exception))
        self.assertTrue(getattr(context.exception, "missing", False))

    def test_an_unrunnable_ffprobe_names_the_path_and_the_setting(self):
        run = FakeRun(error=PermissionError(13, "Permission denied"))
        with self.assertRaises(FormatError) as context:
            format.probe_streams("/library/film.mkv", ffmpeg="/opt/bin/ffmpeg", run=run)
        self.assertIn("ffprobe could not be run at /opt/bin/ffprobe", str(context.exception))
        self.assertIn("Diop settings", str(context.exception))
        self.assertFalse(getattr(context.exception, "missing", False))

    def test_timeout_names_the_timeout_and_the_file(self):
        run = FakeRun(error=subprocess.TimeoutExpired("ffprobe", 5.0))
        with self.assertRaises(FormatError) as context:
            format.probe_streams("/library/film.mkv", run=run, timeout=5.0)
        self.assertEqual(str(context.exception), "ffprobe timed out after 5.0s on film.mkv")

    def test_non_zero_exit_carries_the_last_stderr_line(self):
        run = FakeRun(FakeCompleted(returncode=1, stderr="first line\nfilm.mkv: Invalid data\n\n"))
        with self.assertRaises(FormatError) as context:
            format.probe_streams("/library/film.mkv", run=run)
        self.assertEqual(str(context.exception), "film.mkv: Invalid data")

    def test_non_zero_exit_with_empty_stderr_names_the_status(self):
        run = FakeRun(FakeCompleted(returncode=2, stdout="", stderr=""))
        with self.assertRaises(FormatError) as context:
            format.probe_streams("/library/film.mkv", run=run)
        self.assertEqual(str(context.exception), "ffprobe exited with status 2")

    def test_invalid_json_is_a_format_error(self):
        run = FakeRun(FakeCompleted(stdout="not json"))
        with self.assertRaises(FormatError) as context:
            format.probe_streams("/library/film.mkv", run=run)
        self.assertIn("ffprobe JSON", str(context.exception))

    def test_json_that_is_not_an_object_is_a_format_error(self):
        run = FakeRun(FakeCompleted(stdout="[1, 2]"))
        with self.assertRaises(FormatError) as context:
            format.probe_streams("/library/film.mkv", run=run)
        self.assertEqual(str(context.exception),
                         "ffprobe did not return an ffprobe JSON object")


class RemuxCommandTest(unittest.TestCase):
    def test_h264_ac3_argv_is_exact(self):
        argv = format.remux_command(remux_plan(), "/tmp/out.mp4")
        self.assertEqual(argv, ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                                "-y", "-i", "/fake-library/film.mkv", "-map", "0:0", "-map",
                                "0:1", "-c", "copy", "-sn", "-dn", "-movflags", "+faststart",
                                "/tmp/out.mp4"])

    def test_hevc_adds_the_hvc1_tag(self):
        argv = format.remux_command(remux_plan(video_track=(1, "hevc"), audio_track=(2, "eac3")),
                                    "/tmp/out.mp4")
        self.assertEqual(argv, ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                                "-y", "-i", "/fake-library/film.mkv", "-map", "0:1", "-map",
                                "0:2", "-c", "copy", "-sn", "-dn", "-tag:v", "hvc1",
                                "-movflags", "+faststart", "/tmp/out.mp4"])

    def test_video_only_has_no_second_map(self):
        argv = format.remux_command(remux_plan(audio_track=None), "/tmp/out.mp4", ffmpeg="/opt/ffmpeg")
        self.assertEqual(argv, ["/opt/ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
                                "-y", "-i", "/fake-library/film.mkv", "-map", "0:0", "-c", "copy",
                                "-sn", "-dn", "-movflags", "+faststart", "/tmp/out.mp4"])
        self.assertEqual(argv.count("-map"), 1)

    def test_stream_copy_flags_and_order(self):
        argv = format.remux_command(remux_plan(), "/tmp/out.mp4")
        self.assertLess(argv.index("-y"), argv.index("-i"))
        self.assertLess(argv.index("-nostdin"), argv.index("-i"))
        self.assertEqual(argv[argv.index("-c"):argv.index("-c") + 2], ["-c", "copy"])
        self.assertIn("-sn", argv)
        self.assertIn("-dn", argv)
        self.assertNotIn("-tag:v", argv)
        self.assertEqual(argv[argv.index("-movflags"):argv.index("-movflags") + 2],
                         ["-movflags", "+faststart"])
        self.assertEqual(argv[-1], "/tmp/out.mp4")


class RemuxTest(unittest.TestCase):
    def setUp(self):
        self.logs = []
        self.levels = []

    def log(self, message, level="info"):
        self.logs.append(message)
        self.levels.append(level)

    def test_success_runs_ffmpeg_and_logs_the_remux(self):
        popen = FakePopen()
        format.remux(remux_plan(), "/tmp/out.mp4", log=self.log, popen=popen, poll_interval=0.5)
        self.assertEqual(popen.argv, format.remux_command(remux_plan(), "/tmp/out.mp4"))
        self.assertEqual(popen.kwargs, {"stderr": subprocess.PIPE, "text": True,
                                        "encoding": "utf-8", "errors": "replace",
                                        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW",
                                                                 0)})
        self.assertEqual(popen.process.communicate_timeouts, [0.5])
        self.assertEqual(self.logs[0],
                         "diop: remuxing film.mkv (video=h264, audio=ac3) to /tmp/out.mp4")
        self.assertRegex(self.logs[1], r"^diop: remux finished in \d+\.\ds$")
        self.assertEqual(self.levels, ["info", "info"])

    def test_video_only_remux_logs_no_audio(self):
        popen = FakePopen()
        format.remux(remux_plan(audio_track=None), "/tmp/out.mp4", log=self.log, popen=popen)
        self.assertEqual(self.logs[0],
                         "diop: remuxing film.mkv (video=h264, audio=none) to /tmp/out.mp4")

    def test_non_zero_exit_raises_with_the_tail_of_stderr(self):
        popen = FakePopen(FakeProcess(returncode=1, stderr="noise\nConversion failed!\n"))
        with self.assertRaises(FormatError) as context:
            format.remux(remux_plan(), "/tmp/out.mp4", popen=popen)
        self.assertEqual(str(context.exception), "Conversion failed!")

    def test_non_zero_exit_with_empty_stderr_names_the_status(self):
        popen = FakePopen(FakeProcess(returncode=3, stderr=""))
        with self.assertRaises(FormatError) as context:
            format.remux(remux_plan(), "/tmp/out.mp4", popen=popen)
        self.assertEqual(str(context.exception), "ffmpeg exited with status 3")

    def test_missing_ffmpeg_names_the_setting(self):
        popen = FakePopen(error=FileNotFoundError(2, "No such file or directory"))
        with self.assertRaises(FormatError) as context:
            format.remux(remux_plan(), "/tmp/out.mp4", popen=popen)
        self.assertEqual(str(context.exception),
                         "ffmpeg was not found; install ffmpeg or set its path in Diop settings")

    def test_unrunnable_ffmpeg_names_the_path_and_the_setting(self):
        popen = FakePopen(error=PermissionError(13, "Permission denied"))
        with self.assertRaises(FormatError) as context:
            format.remux(remux_plan(), "/tmp/out.mp4", ffmpeg="/opt/ffmpeg", popen=popen)
        self.assertEqual(str(context.exception),
                         "ffmpeg could not be run at /opt/ffmpeg; install ffmpeg or set its path "
                         "in Diop settings")

    def test_abort_terminates_ffmpeg_and_raises(self):
        process = FakeProcess(timeout_times=1)
        popen = FakePopen(process)
        with self.assertRaises(FormatError) as context:
            format.remux(remux_plan(), "/tmp/out.mp4", popen=popen, should_abort=lambda: True,
                         poll_interval=0.1)
        self.assertEqual(str(context.exception), "cast aborted while remuxing")
        self.assertTrue(process.terminated)
        self.assertFalse(process.killed)
        self.assertEqual(process.waits, [format.KILL_TIMEOUT])

    def test_abort_kills_ffmpeg_when_it_does_not_exit(self):
        process = FakeProcess(timeout_times=1, wait_hangs=True)
        popen = FakePopen(process)
        with self.assertRaises(FormatError):
            format.remux(remux_plan(), "/tmp/out.mp4", popen=popen, should_abort=lambda: True)
        self.assertTrue(process.terminated)
        self.assertTrue(process.killed)
        self.assertEqual(len(process.waits), 2)

    def test_no_abort_keeps_polling_until_ffmpeg_exits(self):
        process = FakeProcess(timeout_times=3)
        popen = FakePopen(process)
        format.remux(remux_plan(), "/tmp/out.mp4", popen=popen, should_abort=lambda: False,
                     poll_interval=0.1)
        self.assertEqual(len(process.communicate_timeouts), 4)
        self.assertFalse(process.terminated)

    def test_a_failing_communicate_stops_ffmpeg_and_raises(self):
        process = FakeProcess(communicate_error=OSError(5, "Input/output error"))
        popen = FakePopen(process)
        with self.assertRaises(FormatError) as context:
            format.remux(remux_plan(), "/tmp/out.mp4", popen=popen)
        self.assertEqual(str(context.exception),
                         "ffmpeg failed while remuxing: [Errno 5] Input/output error")
        self.assertTrue(process.terminated)
        self.assertEqual(process.waits, [format.KILL_TIMEOUT])


class PrepareTest(unittest.TestCase):
    def setUp(self):
        self.temp_dirs_seen = []
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for path in self.temp_dirs_seen:
            shutil.rmtree(path, True)

    def leftovers(self):
        return glob.glob(os.path.join(tempfile.gettempdir(), "diop-remux-*"))

    def test_play_returns_the_library_file_and_creates_nothing(self):
        before = self.leftovers()
        popen = FakePopen()
        prepared = format.prepare(os.path.join(LIBRARY, "film.mp4"),
                                  probe=FakeProbe([video(0, "h264"), audio(1, "aac")]),
                                  popen=popen)
        self.assertEqual(prepared, Prepared(os.path.join(LIBRARY, "film.mp4"), "video/mp4", None, None))
        self.assertEqual(popen.calls, 0)
        self.assertEqual(self.leftovers(), before)

    def test_remux_returns_a_temp_file_named_after_the_source(self):
        popen = FakePopen()
        prepared = format.prepare(os.path.join(LIBRARY, "first film.mkv"),
                                  probe=FakeProbe([video(0, "h264"), audio(1, "ac3")]),
                                  popen=popen)
        self.temp_dirs_seen.append(prepared.temp_dir)
        self.assertEqual(prepared.content_type, "video/mp4")
        self.assertTrue(os.path.isdir(prepared.temp_dir))
        self.assertTrue(os.path.basename(prepared.temp_dir).startswith("diop-remux-"))
        self.assertEqual(prepared.path, os.path.join(prepared.temp_dir, "first film.mp4"))
        self.assertEqual(os.path.dirname(popen.argv[-1]), prepared.temp_dir)
        self.assertEqual(popen.argv[-1], prepared.path)
        self.assertEqual(popen.argv[popen.argv.index("-i") + 1],
                         os.path.join(LIBRARY, "first film.mkv"))

    def test_remux_failure_removes_the_temp_dir_and_prefixes_the_name(self):
        popen = FakePopen(FakeProcess(returncode=1, stderr="Conversion failed!\n"))
        before = self.leftovers()
        with self.assertRaises(FormatError) as context:
            format.prepare(os.path.join(LIBRARY, "film.mkv"),
                           probe=FakeProbe([video(0, "h264"), audio(1, "ac3")]), popen=popen)
        self.assertEqual(str(context.exception), "cannot cast film.mkv: Conversion failed!")
        temp_dir = os.path.dirname(popen.argv[-1])
        self.assertFalse(os.path.exists(temp_dir))
        self.assertEqual(self.leftovers(), before)

    def test_abort_during_remux_removes_the_temp_dir(self):
        popen = FakePopen(FakeProcess(timeout_times=1))
        before = self.leftovers()
        with self.assertRaises(FormatError) as context:
            format.prepare(os.path.join(LIBRARY, "film.mkv"),
                           probe=FakeProbe([video(0, "h264"), audio(1, "ac3")]), popen=popen,
                           should_abort=lambda: True)
        self.assertEqual(str(context.exception),
                         "cannot cast film.mkv: cast aborted while remuxing")
        self.assertFalse(os.path.exists(os.path.dirname(popen.argv[-1])))
        self.assertEqual(self.leftovers(), before)

    def test_a_failing_communicate_removes_the_temp_dir_after_stopping_ffmpeg(self):
        popen = FakePopen(FakeProcess(communicate_error=OSError(5, "Input/output error")))
        before = self.leftovers()
        with self.assertRaises(FormatError) as context:
            format.prepare(os.path.join(LIBRARY, "film.mkv"),
                           probe=FakeProbe([video(0, "h264"), audio(1, "ac3")]), popen=popen)
        self.assertEqual(str(context.exception),
                         "cannot cast film.mkv: ffmpeg failed while remuxing: "
                         "[Errno 5] Input/output error")
        self.assertTrue(popen.process.terminated)
        self.assertFalse(os.path.exists(os.path.dirname(popen.argv[-1])))
        self.assertEqual(self.leftovers(), before)

    def test_refusal_raises_the_message_and_creates_nothing(self):
        before = self.leftovers()
        popen = FakePopen()
        with self.assertRaises(FormatError) as context:
            format.prepare(os.path.join(LIBRARY, "film.mkv"),
                           probe=FakeProbe([video(0, "h264"), audio(1, "ac3"),
                                            subtitle(2, "hdmv_pgs_subtitle")]), popen=popen)
        self.assertEqual(str(context.exception),
                         "cannot cast film.mkv: subtitle codec PGS is not supported by the TV "
                         "(only SRT and WebVTT text subtitles are)")
        self.assertEqual(popen.calls, 0)
        self.assertEqual(self.leftovers(), before)


if __name__ == "__main__":
    unittest.main()
