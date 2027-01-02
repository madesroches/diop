import http.client
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

import const
import media_server
import stub
from media_server import UNSATISFIABLE, FileSource, MediaServer, parse_range


class ParseRangeTest(unittest.TestCase):
    def test_none_and_malformed_serve_the_full_file(self):
        for header in (None, "", "items=0-1", "bytes=", "bytes=abc", "bytes=abc-def", "bytes=5-2",
                       "bytes=0-1,5-6", "bytes=-", "bytes=1"):
            with self.subTest(header=header):
                self.assertIsNone(parse_range(header, 100))

    def test_start_end(self):
        self.assertEqual(parse_range("bytes=0-1", 100), (0, 1))
        self.assertEqual(parse_range("bytes=0-1", 2), (0, 1))

    def test_open_ended(self):
        self.assertEqual(parse_range("bytes=10-", 100), (10, 99))

    def test_suffix(self):
        self.assertEqual(parse_range("bytes=-10", 100), (90, 99))
        self.assertEqual(parse_range("bytes=-1000", 100), (0, 99))

    def test_end_past_eof_is_clamped(self):
        self.assertEqual(parse_range("bytes=90-999", 100), (90, 99))

    def test_unsatisfiable(self):
        self.assertIs(parse_range("bytes=100-", 100), UNSATISFIABLE)
        self.assertIs(parse_range("bytes=200-300", 100), UNSATISFIABLE)
        self.assertIs(parse_range("bytes=-0", 100), UNSATISFIABLE)
        self.assertIs(parse_range("bytes=0-", 0), UNSATISFIABLE)


class RangeServerTest(unittest.TestCase):
    CONTENT = bytes(range(256)) * 4  # 1024 bytes

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="diop-range-")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.path = self.make_file("video.mp4", self.CONTENT)
        self.logs = []
        self.server = MediaServer(self.path, "127.0.0.1", log=lambda message, level="info": self.logs.append(message))
        self.server.start()
        self.addCleanup(self.server.stop)
        self.conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(self.conn.close)

    def make_file(self, name, content):
        path = os.path.join(self.tmpdir, name)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def get(self, path, method="GET", headers=None):
        self.conn.request(method, path, headers=headers or {})
        response = self.conn.getresponse()
        body = response.read()
        return response, body

    def range_get(self, header, method="GET"):
        return self.get(self.server.url_path, method=method, headers={"Range": header})

    def test_full_get(self):
        response, body = self.get(self.server.url_path)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Accept-Ranges"), "bytes")
        self.assertEqual(response.getheader("Content-Type"), "video/mp4")
        self.assertEqual(response.getheader("Content-Length"), str(len(self.CONTENT)))
        self.assertIsNone(response.getheader("Content-Range"))
        self.assertEqual(body, self.CONTENT)

    def test_first_two_bytes(self):
        response, body = self.range_get("bytes=0-1")
        self.assertEqual(response.status, 206)
        self.assertEqual(response.getheader("Content-Range"), "bytes 0-1/1024")
        self.assertEqual(response.getheader("Content-Length"), "2")
        self.assertEqual(body, self.CONTENT[:2])

    def test_open_ended_range(self):
        response, body = self.range_get("bytes=1000-")
        self.assertEqual(response.status, 206)
        self.assertEqual(response.getheader("Content-Range"), "bytes 1000-1023/1024")
        self.assertEqual(response.getheader("Content-Length"), "24")
        self.assertEqual(body, self.CONTENT[1000:])

    def test_suffix_range(self):
        response, body = self.range_get("bytes=-10")
        self.assertEqual(response.status, 206)
        self.assertEqual(response.getheader("Content-Range"), "bytes 1014-1023/1024")
        self.assertEqual(response.getheader("Content-Length"), "10")
        self.assertEqual(body, self.CONTENT[-10:])

    def test_range_past_eof(self):
        response, body = self.range_get("bytes=4096-")
        self.assertEqual(response.status, 416)
        self.assertEqual(response.getheader("Content-Range"), "bytes */1024")
        self.assertEqual(response.getheader("Content-Length"), "0")
        self.assertEqual(body, b"")

    def test_malformed_and_multi_range_serve_full_file(self):
        for header in ("bytes=abc", "bytes=0-1,100-200"):
            with self.subTest(header=header):
                response, body = self.range_get(header)
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Content-Length"), "1024")
                self.assertEqual(body, self.CONTENT)

    def test_wrong_path_and_stale_token(self):
        other = MediaServer(self.path, "127.0.0.1")
        self.addCleanup(other.stop)
        for path in ("/", "/wrong", other.url_path, self.server.url_path + "x"):
            with self.subTest(path=path):
                response, body = self.get(path)
                self.assertEqual(response.status, 404)
                self.assertEqual(body, b"")

    def test_token_path_carries_the_quoted_name(self):
        path = self.make_file("a b.mp4", b"0123")
        server = MediaServer(path, "127.0.0.1")
        self.addCleanup(server.stop)
        self.assertTrue(server.url_path.endswith("/a%20b.mp4"))
        self.assertEqual(len(server.url_path.split("/")[1]), 32)

    def test_post_is_not_allowed(self):
        response, body = self.get(self.server.url_path, method="POST")
        self.assertEqual(response.status, 405)
        self.assertEqual(response.getheader("Allow"), "GET, HEAD")
        self.assertEqual(body, b"")

    def test_head_returns_headers_without_body(self):
        response, body = self.get(self.server.url_path, method="HEAD")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Length"), "1024")
        self.assertEqual(response.getheader("Accept-Ranges"), "bytes")
        self.assertEqual(body, b"")

    def test_head_with_range_advertises_the_range_length(self):
        response, body = self.range_get("bytes=0-9", method="HEAD")
        self.assertEqual(response.status, 206)
        self.assertEqual(response.getheader("Content-Range"), "bytes 0-9/1024")
        self.assertEqual(response.getheader("Content-Length"), "10")
        self.assertEqual(body, b"")

    def test_head_unsatisfiable_range(self):
        response, body = self.range_get("bytes=2000-", method="HEAD")
        self.assertEqual(response.status, 416)
        self.assertEqual(response.getheader("Content-Range"), "bytes */1024")
        self.assertEqual(response.getheader("Content-Length"), "0")
        self.assertEqual(body, b"")

    def test_content_type_per_extension(self):
        cases = ((".mp4", "video/mp4"), (".m4v", "video/mp4"), (".webm", "video/webm"),
                 (".ts", "video/mp2t"), (".mov", "video/quicktime"),
                 (".mkv", "video/x-matroska"))
        for extension, expected in cases:
            with self.subTest(extension=extension):
                path = self.make_file("sample" + extension, b"0123456789")
                server = MediaServer(path, "127.0.0.1")
                server.start()
                self.addCleanup(server.stop)
                conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
                self.addCleanup(conn.close)
                conn.request("GET", server.url_path)
                response = conn.getresponse()
                response.read()
                self.assertEqual(response.status, 200)
                self.assertEqual(response.getheader("Content-Type"), expected)

    def test_mkv_without_an_override_is_offered_as_matroska(self):
        # content_type_for takes a file name (splitext reads ".mkv" alone as a hidden file).
        self.assertEqual(const.content_type_for("film.mkv"), "video/x-matroska")
        path = self.make_file("sample.MKV", b"0123456789")
        server = MediaServer(path, "127.0.0.1")
        self.assertEqual(server.content_type, "video/x-matroska")
        self.assertEqual(server.source.content_type, "video/x-matroska")

    def test_explicit_content_type_override(self):
        path = self.make_file("sample.mkv", b"0123456789")
        server = MediaServer(path, "127.0.0.1", content_type="video/webm")
        self.addCleanup(server.stop)
        self.assertEqual(server.content_type, "video/webm")

    def test_stop_closes_the_listening_socket(self):
        port = self.server.port
        self.server.stop()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        self.addCleanup(conn.close)
        with self.assertRaises(OSError):
            conn.request("GET", self.server.url_path)

    def test_client_disconnect_is_tolerated(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        conn.request("GET", self.server.url_path)
        response = conn.getresponse()
        response.read(16)
        conn.close()
        response, body = self.get(self.server.url_path)
        self.assertEqual(body, self.CONTENT)

    def test_requests_are_logged_through_the_log_callable(self):
        self.get(self.server.url_path)
        self.assertTrue(any("diop: media" in line for line in self.logs))

    def test_the_file_is_read_through_a_file_source(self):
        self.assertIsInstance(self.server.source, FileSource)
        self.assertEqual(self.server.source.name, "video.mp4")
        self.assertEqual(self.server.source.content_type, "video/mp4")
        self.assertEqual(self.server.size, len(self.CONTENT))


class StubSourceServerTest(unittest.TestCase):
    """A MediaServer over a synthetic source (the silence stub) instead of a file on disk."""

    def setUp(self):
        self.silence = stub.SilenceStub(1.0)
        self.logs = []
        self.server = MediaServer(self.silence, "127.0.0.1",
                                  log=lambda message, level="info": self.logs.append(message))
        self.server.start()
        self.addCleanup(self.server.stop)
        self.conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(self.conn.close)
        self.body = stub.wav_header(self.silence.data_size) + stub.SILENCE_BYTE * self.silence.data_size

    def get(self, path, method="GET", headers=None):
        self.conn.request(method, path, headers=headers or {})
        response = self.conn.getresponse()
        body = response.read()
        return response, body

    def test_the_stub_url_carries_the_token_and_its_name(self):
        self.assertRegex(self.server.url_path, r"^/[0-9a-f]{32}/stub\.wav$")
        self.assertEqual(self.server.content_type, "audio/wav")
        self.assertEqual(self.server.size, 44 + self.silence.data_size)

    def test_full_get_is_the_header_and_the_fill(self):
        response, body = self.get(self.server.url_path)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "audio/wav")
        self.assertEqual(response.getheader("Accept-Ranges"), "bytes")
        self.assertEqual(response.getheader("Content-Length"), str(self.silence.size))
        self.assertEqual(body, self.body)

    def test_head_matches_the_get(self):
        response, body = self.get(self.server.url_path, method="HEAD")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.getheader("Content-Type"), "audio/wav")
        self.assertEqual(response.getheader("Accept-Ranges"), "bytes")
        self.assertEqual(response.getheader("Content-Length"), str(self.silence.size))
        self.assertEqual(body, b"")

    def test_a_range_inside_the_data_is_fill(self):
        response, body = self.get(self.server.url_path, headers={"Range": "bytes=100-199"})
        self.assertEqual(response.status, 206)
        self.assertEqual(response.getheader("Content-Range"),
                         "bytes 100-199/%d" % self.silence.size)
        self.assertEqual(response.getheader("Content-Length"), "100")
        self.assertEqual(body, stub.SILENCE_BYTE * 100)

    def test_a_range_across_the_header_boundary_is_header_then_fill(self):
        response, body = self.get(self.server.url_path, headers={"Range": "bytes=40-47"})
        self.assertEqual(response.status, 206)
        self.assertEqual(response.getheader("Content-Range"),
                         "bytes 40-47/%d" % self.silence.size)
        self.assertEqual(body, self.body[40:48])

    def test_a_range_after_the_end_is_unsatisfiable(self):
        response, body = self.get(self.server.url_path,
                                  headers={"Range": "bytes=%d-" % self.silence.size})
        self.assertEqual(response.status, 416)
        self.assertEqual(response.getheader("Content-Range"),
                         "bytes */%d" % self.silence.size)
        self.assertEqual(response.getheader("Content-Length"), "0")
        self.assertEqual(body, b"")

    def test_an_explicit_content_type_overrides_the_source(self):
        server = MediaServer(self.silence, "127.0.0.1", content_type="audio/x-wav")
        self.addCleanup(server.stop)
        self.assertEqual(server.content_type, "audio/x-wav")
        self.assertEqual(server.source.content_type, "audio/wav")


if __name__ == "__main__":
    unittest.main()
