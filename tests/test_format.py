import glob
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

import const
import format
from format import FormatError, Prepared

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


class ClassifyTest(unittest.TestCase):
    def classify(self, name, streams, ffmpeg="ffmpeg", fmt=None):
        return format.classify(os.path.join(LIBRARY, name), probe=FakeProbe(streams, fmt=fmt),
                               ffmpeg=ffmpeg)

    def test_classification_table(self):
        h264_aac = [video(0, "h264"), audio(1, "aac")]
        h264_ac3 = [video(0, "h264"), audio(1, "ac3")]
        h264_dts_refusal = ("cannot cast film.mkv: audio codec DTS is not supported by the TV "
                            "and diop does not transcode (AAC, AC-3, E-AC-3, MP3, Opus, Vorbis "
                            "and FLAC are)")
        video_refusal = ("video codec %s is not decoded by the TV (H.264, HEVC, VP9, VP8 and AV1 "
                         "are)")
        cases = (
            ("film.mp4", h264_aac, format.PLAY, "video/mp4", None),
            ("film.mp4", h264_aac + [subtitle(2, "mov_text")], format.PLAY, "video/mp4", None),
            ("film.webm", [video(0, "vp9"), audio(1, "opus")], format.PLAY, "video/webm", None),
            ("film.ts", [video(0, "h264"), audio(1, "mp3")], format.PLAY, "video/mp2t", None),
            ("film.ts", [video(0, "h264"), audio(1, "mp3"), subtitle(2, "dvb_subtitle")],
             format.PLAY, "video/mp2t", None),
            ("film.mov", [video(0, "h264"), audio(1, "aac")], format.PLAY, "video/quicktime",
             None),
            ("film.MP4", h264_aac, format.PLAY, "video/mp4", None),
            ("film.MKV", h264_ac3, format.PLAY, "video/x-matroska", None),
            ("film.mkv", h264_ac3, format.PLAY, "video/x-matroska", None),
            ("film.mkv", [video(0, "hevc"), audio(1, "aac")], format.PLAY, "video/x-matroska",
             None),
            ("film.mkv", [video(0, "h264"), audio(1, "dca"), audio(2, "ac3")], format.PLAY,
             "video/x-matroska", None),
            ("film.mkv", [video(0, "h264"), audio(1, "vorbis"), audio(2, "aac")], format.PLAY,
             "video/x-matroska", None),
            ("film.mkv", [video(0, "h264"), audio(1, "vorbis")], format.PLAY, "video/x-matroska",
             None),
            ("film.mkv", [video(0, "vp8"), audio(1, "aac")], format.PLAY, "video/x-matroska",
             None),
            ("film.mkv", [video(0, "mjpeg", attached_pic=1), video(1, "h264"), audio(2, "ac3")],
             format.PLAY, "video/x-matroska", None),
            ("film.mkv", [video(0, "h264")], format.PLAY, "video/x-matroska", None),
            ("film.mkv", h264_ac3 + [subtitle(2, "subrip")], format.PLAY, "video/x-matroska",
             None),
            ("film.mkv", h264_ac3 + [subtitle(2, "webvtt")], format.PLAY, "video/x-matroska",
             None),
            ("film.mkv", h264_ac3 + [subtitle(2, "hdmv_pgs_subtitle")], format.PLAY,
             "video/x-matroska", None),
            ("film.mkv", h264_ac3 + [subtitle(2, "dvd_subtitle")], format.PLAY,
             "video/x-matroska", None),
            ("film.mkv", h264_ac3 + [subtitle(2, "ass")], format.PLAY, "video/x-matroska", None),
            ("film.mkv", [video(0, "h264"), audio(1, "dca")], format.REFUSE, None,
             h264_dts_refusal),
            ("film.mkv", [video(0, "hevc"), audio(1, "truehd"), audio(2, "dca")], format.REFUSE,
             None, h264_dts_refusal.replace("DTS", "TrueHD")),
            ("film.mkv", [video(0, "mpeg2video"), audio(1, "ac3")], format.REFUSE, None,
             "cannot cast film.mkv: " + video_refusal % "MPEG-2"),
            ("film.mkv", [audio(0, "ac3")], format.REFUSE, None,
             "cannot cast film.mkv: no video stream found"),
            ("film.mp4", [audio(0, "aac")], format.REFUSE, None,
             "cannot cast film.mp4: no video stream found"),
            ("film.mp4", [video(0, "vc1"), audio(1, "ac3")], format.REFUSE, None,
             "cannot cast film.mp4: " + video_refusal % "VC-1"),
            ("film.mp4", [video(0, "h264"), audio(1, "truehd")], format.REFUSE, None,
             "cannot cast film.mp4: audio codec TrueHD is not supported by the TV and diop does "
             "not transcode (AAC, AC-3, E-AC-3, MP3, Opus, Vorbis and FLAC are)"),
            ("film.avi", h264_aac, format.REFUSE, None,
             "cannot cast film.avi: unsupported file type (only %s are)" % accepted_extensions()),
        )
        for name, streams, action, content_type, reason in cases:
            with self.subTest(name=name, streams=[s["codec_name"] for s in streams]):
                plan = self.classify(name, streams)
                self.assertEqual(plan.action, action)
                self.assertEqual(plan.path, os.path.join(LIBRARY, name))
                self.assertEqual(plan.content_type, content_type)
                self.assertEqual(plan.reason, reason)
                if reason is not None:
                    self.assertTrue(reason.startswith("cannot cast %s: " % name))
                    self.assertNotIn(LIBRARY, reason)

    def test_a_play_plan_carries_the_probed_duration(self):
        cases = (("film.mkv", "video/x-matroska"), ("film.mp4", "video/mp4"))
        for name, content_type in cases:
            with self.subTest(name=name):
                plan = self.classify(name, [video(0, "h264"), audio(1, "ac3")],
                                     fmt={"duration": "7121.99"})
                self.assertEqual(plan, format.Plan(format.PLAY, os.path.join(LIBRARY, name),
                                                   content_type, None, 7121.99))

    def test_unknown_codec_names_are_shown_raw(self):
        plan = self.classify("film.mkv", [video(0, "h264"), audio(1, "sometranscoded")])
        self.assertEqual(plan.action, format.REFUSE)
        self.assertIn("audio codec sometranscoded is not supported by the TV", plan.reason)

    def test_dts_alias_is_labelled_dts(self):
        plan = self.classify("film.mkv", [video(0, "h264"), audio(1, "dts")])
        self.assertIn("audio codec DTS is not supported", plan.reason)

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
                                   ("film.ts", "video/mp2t"), ("film.mkv", "video/x-matroska")):
            with self.subTest(name=name):
                plan = format.classify(os.path.join(LIBRARY, name), probe=FakeProbe(error=error))
                self.assertEqual(plan.action, format.PLAY)
                self.assertEqual(plan.content_type, content_type)
                self.assertIsNone(plan.duration)
                self.assertIsNone(plan.reason)

    def test_probe_failure_falls_back_to_the_extension(self):
        error = FormatError("ffprobe timed out after 15.0s on film.mkv")
        for name, content_type in (("film.mp4", "video/mp4"), ("film.webm", "video/webm"),
                                   ("film.ts", "video/mp2t"), ("film.mkv", "video/x-matroska")):
            with self.subTest(name=name):
                plan = format.classify(os.path.join(LIBRARY, name), probe=FakeProbe(error=error))
                self.assertEqual(plan.action, format.PLAY)
                self.assertEqual(plan.content_type, content_type)
                self.assertIsNone(plan.duration)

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

    def test_prepare_copies_the_plan_duration_into_the_prepared_file(self):
        for name, content_type in (("film.mp4", "video/mp4"), ("film.mkv", "video/x-matroska")):
            with self.subTest(name=name):
                prepared = format.prepare(os.path.join(LIBRARY, name),
                                          probe=FakeProbe([video(0, "h264"), audio(1, "ac3")],
                                                          fmt={"duration": "75.5"}))
                self.assertEqual(prepared,
                                 Prepared(os.path.join(LIBRARY, name), content_type, 75.5))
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
        self.assertEqual(plan.action, format.PLAY)
        self.assertEqual(plan.content_type, "video/x-matroska")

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


class PrepareTest(unittest.TestCase):
    def leftovers(self):
        """The temp entries a prepare could have created: it creates none."""
        return glob.glob(os.path.join(tempfile.gettempdir(), "diop-*"))

    def test_play_returns_the_library_file_and_creates_nothing(self):
        before = self.leftovers()
        for name, content_type in (("film.mp4", "video/mp4"), ("film.mkv", "video/x-matroska")):
            with self.subTest(name=name):
                prepared = format.prepare(os.path.join(LIBRARY, name),
                                          probe=FakeProbe([video(0, "h264"), audio(1, "aac")]))
                self.assertEqual(prepared,
                                 Prepared(os.path.join(LIBRARY, name), content_type, None))
        self.assertEqual(self.leftovers(), before)

    def test_refusal_raises_the_message_and_creates_nothing(self):
        before = self.leftovers()
        with self.assertRaises(FormatError) as context:
            format.prepare(os.path.join(LIBRARY, "film.mkv"),
                           probe=FakeProbe([video(0, "h264"), audio(1, "dts")]))
        self.assertEqual(str(context.exception),
                         "cannot cast film.mkv: audio codec DTS is not supported by the TV and "
                         "diop does not transcode (AAC, AC-3, E-AC-3, MP3, Opus, Vorbis and FLAC "
                         "are)")
        self.assertEqual(self.leftovers(), before)

    def test_prepare_accepts_log_and_ffmpeg_and_probes_with_ffmpeg(self):
        probe = FakeProbe([video(0, "h264"), audio(1, "ac3")])
        prepared = format.prepare(os.path.join(LIBRARY, "film.mkv"), ffmpeg="/opt/ffmpeg",
                                  log=lambda message, level="info": None, probe=probe)
        self.assertEqual(prepared.path, os.path.join(LIBRARY, "film.mkv"))
        self.assertEqual(probe.calls, [(os.path.join(LIBRARY, "film.mkv"), "/opt/ffmpeg")])


if __name__ == "__main__":
    unittest.main()
