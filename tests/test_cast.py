import json
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

import const
import proto
from cast import EXPECTED_REPLIES, CastClient, CastError, frame_message


def wait_for(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class FakeSocket:
    """A socket stand-in: feed() inbound bytes, inspect what sendall() wrote."""

    def __init__(self):
        self._condition = threading.Condition()
        self._incoming = bytearray()
        self.sent = []
        self.closed = False

    def feed(self, data):
        with self._condition:
            self._incoming.extend(data)
            self._condition.notify_all()

    def recv(self, size):
        with self._condition:
            while not self._incoming:
                if self.closed:
                    return b""
                self._condition.wait(0.05)
            data = bytes(self._incoming[:size])
            del self._incoming[:size]
            return data

    def sendall(self, data):
        with self._condition:
            if self.closed:
                raise OSError("socket is closed")
            self.sent.append(bytes(data))
            self._condition.notify_all()

    def shutdown(self, how):
        with self._condition:
            self.closed = True
            self._condition.notify_all()

    def close(self):
        with self._condition:
            self.closed = True
            self._condition.notify_all()
        return None

    def payloads(self):
        with self._condition:
            sent = list(self.sent)
        result = []
        for packet in sent:
            fields = proto.decode(packet[4:])
            text = fields.get(proto.FIELD_PAYLOAD_UTF8)
            if text is not None:
                result.append(json.loads(text))
        return result

    def wait_for_payloads(self, count, timeout=2.0):
        return wait_for(lambda: len(self.payloads()) >= count, timeout)


def inbound(payload, namespace=const.NS_MEDIA, source="receiver-0", destination=const.SENDER_ID):
    return frame_message(source, destination, namespace, payload)


class Logs(list):
    """Log messages in order, each paired with the level it was logged at."""

    def __init__(self):
        super().__init__()
        self.levels = []

    def add(self, message, level="info"):
        self.append(message)
        self.levels.append(level)

    def levels_of(self, needle):
        return [level for message, level in zip(self, self.levels) if needle in message]


class CastClientTest(unittest.TestCase):
    HEARTBEAT_INTERVAL = const.HEARTBEAT_INTERVAL
    HEARTBEAT_TIMEOUT = const.HEARTBEAT_TIMEOUT

    def tearDown(self):
        const.HEARTBEAT_INTERVAL = self.HEARTBEAT_INTERVAL
        const.HEARTBEAT_TIMEOUT = self.HEARTBEAT_TIMEOUT

    def make_client(self, **kwargs):
        statuses = []
        disconnects = []
        logs = Logs()
        client = CastClient("127.0.0.1", on_status=statuses.append, on_disconnect=disconnects.append,
                            log=logs.add, **kwargs)
        sock = FakeSocket()
        client.connect(sock=sock)
        self.addCleanup(client.close)
        return client, sock, statuses, disconnects, logs

    def test_split_frame_and_two_frames_in_one_read(self):
        client, sock, statuses, _, _ = self.make_client()
        first = inbound({"type": "MEDIA_STATUS", "status": [{"playerState": "PLAYING", "mediaSessionId": 1}]})
        second = inbound({"type": "MEDIA_STATUS", "status": [{"playerState": "PAUSED", "mediaSessionId": 1}]})
        third = inbound({"type": "RECEIVER_STATUS", "status": {"applications": []}},
                        namespace=const.NS_RECEIVER)
        sock.feed(first[:5])
        time.sleep(0.05)
        self.assertEqual(statuses, [])
        sock.feed(first[5:] + second + third)
        self.assertTrue(wait_for(lambda: len(statuses) == 3), "frames did not reach on_status")
        self.assertEqual([payload["type"] for payload in statuses],
                         ["MEDIA_STATUS", "MEDIA_STATUS", "RECEIVER_STATUS"])
        self.assertEqual([payload["status"][0]["playerState"] for payload in statuses[:2]],
                         ["PLAYING", "PAUSED"])

    def test_request_completes_from_the_matching_request_id(self):
        client, sock, statuses, _, _ = self.make_client()
        seen = {}

        def responder():
            if not sock.wait_for_payloads(1, 2.0):
                return
            payload = sock.payloads()[0]
            seen.update(payload)
            sock.feed(inbound({"type": "MEDIA_STATUS", "requestId": payload["requestId"],
                               "status": [{"mediaSessionId": 7, "playerState": "PLAYING"}]}))

        thread = threading.Thread(target=responder)
        thread.start()
        reply = client.request("transport-1", const.NS_MEDIA, {"type": "LOAD", "media": {}}, 2.0)
        thread.join(2.0)
        self.assertEqual(seen.get("type"), "LOAD")
        self.assertEqual(seen.get("requestId"), 1)
        self.assertEqual(reply["status"][0]["mediaSessionId"], 7)
        self.assertEqual(len(statuses), 1)

    def test_request_ids_are_fresh_and_positive(self):
        client, sock, _, _, _ = self.make_client()

        def responder(count):
            for index in range(count):
                if not sock.wait_for_payloads(index + 1, 2.0):
                    return
                payload = sock.payloads()[index]
                sock.feed(inbound({"type": "MEDIA_STATUS", "requestId": payload["requestId"],
                                   "status": [{"mediaSessionId": 1, "playerState": "PLAYING"}]}))

        thread = threading.Thread(target=responder, args=(2,))
        thread.start()
        client.request("transport-1", const.NS_MEDIA, {"type": "LOAD", "media": {}}, 2.0)
        client.request("transport-1", const.NS_MEDIA, {"type": "LOAD", "media": {}}, 2.0)
        thread.join(2.0)
        identifiers = [payload["requestId"] for payload in sock.payloads()]
        self.assertEqual(identifiers, [1, 2])

    def test_request_timeout_raises_cast_error(self):
        client, _, _, _, _ = self.make_client()
        with self.assertRaises(CastError):
            client.request("transport-1", const.NS_MEDIA, {"type": "LOAD", "media": {}}, 0.1)

    def test_error_reply_raises_cast_error_with_reason(self):
        client, sock, statuses, _, _ = self.make_client()

        def responder():
            if not sock.wait_for_payloads(1, 2.0):
                return
            payload = sock.payloads()[0]
            sock.feed(inbound({"type": "INVALID_REQUEST", "requestId": payload["requestId"],
                               "reason": "INVALID_PARAMS"}))

        thread = threading.Thread(target=responder)
        thread.start()
        with self.assertRaises(CastError) as context:
            client.request("transport-1", const.NS_MEDIA, {"type": "LOAD", "media": {}}, 2.0)
        thread.join(2.0)
        self.assertIn("INVALID_PARAMS", str(context.exception))
        self.assertEqual(statuses, [])

    def test_missed_heartbeat_calls_on_disconnect(self):
        const.HEARTBEAT_INTERVAL = 0.05
        const.HEARTBEAT_TIMEOUT = 0.2
        client, sock, _, disconnects, logs = self.make_client()
        self.assertTrue(wait_for(lambda: disconnects, 3.0), "on_disconnect was not called")
        self.assertTrue(wait_for(lambda: any(p.get("type") == "PING" for p in sock.payloads()), 1.0),
                        "a PING should be sent before the timeout")
        self.assertTrue(sock.closed)

    def test_pong_keeps_the_connection_alive(self):
        const.HEARTBEAT_INTERVAL = 0.05
        const.HEARTBEAT_TIMEOUT = 0.2
        client, sock, _, disconnects, _ = self.make_client()

        def ponger():
            deadline = time.monotonic() + 0.4
            while time.monotonic() < deadline:
                sock.feed(inbound({"type": "PONG"}, namespace=const.NS_HEARTBEAT))
                time.sleep(0.04)

        threading.Thread(target=ponger).start()
        time.sleep(0.45)
        self.assertEqual(disconnects, [])

    def test_unhandled_receiver_message_is_logged_at_info(self):
        client, sock, statuses, _, logs = self.make_client()
        sock.feed(inbound({"type": "LAUNCH_ERROR", "reason": "CANCELLED"}, namespace=const.NS_RECEIVER))
        self.assertTrue(wait_for(lambda: any("LAUNCH_ERROR" in line for line in logs), 2.0))
        self.assertEqual(logs.levels_of("unhandled message"), ["info"])
        self.assertEqual(statuses, [])

    def test_unhandled_receiver_messages_reach_the_log_at_info(self):
        client, sock, statuses, _, logs = self.make_client()
        sock.feed(inbound({"type": "LAUNCH_STATUS", "status": "PENDING", "requestId": 7},
                          namespace=const.NS_RECEIVER))
        sock.feed(inbound({"type": "MULTIZONE_STATUS", "devices": []}, namespace=const.NS_RECEIVER))
        self.assertTrue(wait_for(lambda: len(logs) >= 2, 2.0), "unhandled messages were not logged")
        self.assertIn("LAUNCH_STATUS", logs[0])
        self.assertIn("MULTIZONE_STATUS", logs[1])
        self.assertEqual(logs.levels, ["info", "info"])
        self.assertEqual(statuses, [])

    def test_receiver_launch_request_completes_from_receiver_status(self):
        client, sock, statuses, _, _ = self.make_client()
        app = {"appId": const.DEFAULT_MEDIA_RECEIVER, "sessionId": "session-1",
               "transportId": "transport-1"}
        seen = {}

        def responder():
            if not sock.wait_for_payloads(1, 2.0):
                return
            payload = sock.payloads()[0]
            seen.update(payload)
            sock.feed(inbound({"type": "RECEIVER_STATUS", "requestId": payload["requestId"],
                               "status": {"applications": [app]}},
                              namespace=const.NS_RECEIVER))

        thread = threading.Thread(target=responder)
        thread.start()
        reply = client.request(const.RECEIVER_ID, const.NS_RECEIVER,
                               {"type": "LAUNCH", "appId": const.DEFAULT_MEDIA_RECEIVER}, 2.0)
        thread.join(2.0)
        self.assertEqual(seen.get("type"), "LAUNCH")
        self.assertEqual(seen.get("requestId"), 1)
        self.assertEqual(reply["type"], "RECEIVER_STATUS")
        self.assertEqual(len(statuses), 1)
        self.assertEqual(statuses[0]["status"]["applications"][0]["transportId"], "transport-1")

    def test_receiver_launch_error_reply_is_returned_to_the_caller(self):
        client, sock, statuses, _, _ = self.make_client()

        def responder():
            if not sock.wait_for_payloads(1, 2.0):
                return
            payload = sock.payloads()[0]
            sock.feed(inbound({"type": "LAUNCH_ERROR", "reason": "CANCELLED",
                               "requestId": payload["requestId"]},
                              namespace=const.NS_RECEIVER))

        thread = threading.Thread(target=responder)
        thread.start()
        reply = client.request(const.RECEIVER_ID, const.NS_RECEIVER,
                               {"type": "LAUNCH", "appId": const.DEFAULT_MEDIA_RECEIVER}, 2.0)
        thread.join(2.0)
        self.assertEqual(reply, {"type": "LAUNCH_ERROR", "reason": "CANCELLED", "requestId": 1})
        self.assertEqual(statuses, [])

    def test_send_uses_the_envelope_variant(self):
        client, sock, _, _, _ = self.make_client(envelope="minimal")
        client.send(const.RECEIVER_ID, const.NS_HEARTBEAT, {"type": "PING"})
        self.assertTrue(sock.wait_for_payloads(1, 1.0))
        with sock._condition:
            packet = sock.sent[0]
        fields = proto.decode(packet[4:])
        self.assertNotIn(proto.FIELD_PROTOCOL_VERSION, fields)
        self.assertNotIn(proto.FIELD_PAYLOAD_TYPE, fields)

    def test_send_after_close_raises(self):
        client, sock, _, _, _ = self.make_client()
        client.close()
        with self.assertRaises(CastError):
            client.send(const.RECEIVER_ID, const.NS_HEARTBEAT, {"type": "PING"})

    def test_connect_failure_raises_cast_error(self):
        client = CastClient("127.0.0.1", port=1)
        with self.assertRaises(CastError):
            client.connect()

    def test_play_pause_and_seek_expect_a_media_status_reply(self):
        for kind in ("PLAY", "PAUSE", "SEEK"):
            with self.subTest(kind=kind):
                self.assertEqual(EXPECTED_REPLIES[(const.NS_MEDIA, kind)], ("MEDIA_STATUS",))

    def test_play_pause_and_seek_accept_the_matching_media_status_reply(self):
        for kind in ("PLAY", "PAUSE", "SEEK"):
            with self.subTest(kind=kind):
                client, sock, statuses, _, _ = self.make_client()

                def responder():
                    if not sock.wait_for_payloads(1, 2.0):
                        return
                    payload = sock.payloads()[0]
                    sock.feed(inbound({"type": "MEDIA_STATUS", "requestId": payload["requestId"],
                                       "status": [{"mediaSessionId": 7, "playerState": "PAUSED"}]}))

                thread = threading.Thread(target=responder)
                thread.start()
                reply = client.request("transport-1", const.NS_MEDIA,
                                       {"type": kind, "mediaSessionId": 7}, 2.0)
                thread.join(2.0)
                self.assertEqual(reply["type"], "MEDIA_STATUS")
                self.assertEqual(sock.payloads()[0]["mediaSessionId"], 7)

    def test_play_pause_and_seek_a_wrong_reply_type_raise_a_cast_error_naming_the_type(self):
        for kind, reply in (("PLAY", {"type": "PLAY_ERROR", "reason": "INVALID_PARAMS"}),
                            ("PAUSE", {"type": "PAUSE_ERROR"}),
                            ("SEEK", {"type": "SEEK_ERROR", "reason": "INVALID_REQUEST"}),
                            ("PAUSE", {"type": "RECEIVER_STATUS", "status": {}})):
            with self.subTest(kind=kind, reply=reply["type"]):
                client, sock, _, _, _ = self.make_client()

                def responder():
                    if not sock.wait_for_payloads(1, 2.0):
                        return
                    payload = sock.payloads()[0]
                    bad = dict(reply)
                    bad["requestId"] = payload["requestId"]
                    sock.feed(inbound(bad))

                thread = threading.Thread(target=responder)
                thread.start()
                with self.assertRaises(CastError) as context:
                    client.request("transport-1", const.NS_MEDIA,
                                   {"type": kind, "mediaSessionId": 7}, 2.0)
                thread.join(2.0)
                self.assertIn(kind, str(context.exception))
                self.assertTrue(reply["type"] in str(context.exception)
                                or reply.get("reason") in str(context.exception),
                                str(context.exception))


if __name__ == "__main__":
    unittest.main()
