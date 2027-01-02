import os
import platform
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

import const
import ssdp

UDN = "01234567-89ab-cdef-0123-456789abcdef"
LOCATION = "http://192.168.2.142:9199/dd.xml"
ALL_TYPES = ["upnp:rootdevice", "uuid:" + UDN, const.RENDERER_DEVICE_TYPE,
             const.RENDERER_SERVICE_TYPES["AVTransport"],
             const.RENDERER_SERVICE_TYPES["ConnectionManager"],
             const.RENDERER_SERVICE_TYPES["RenderingControl"]]
M_SEARCH = ("M-SEARCH * HTTP/1.1\r\n"
            "HOST: 239.255.255.250:1900\r\n"
            'MAN: "ssdp:discover"\r\n'
            "MX: 1\r\n"
            "ST: upnp:rootdevice\r\n"
            "\r\n")


def parse(message):
    """Return (start line, {lower-cased header name: value}) for one SSDP message."""
    lines = message.split("\r\n")
    headers = {}
    for line in lines[1:]:
        if ":" not in line:
            continue
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return lines[0], headers


def usn(nt):
    return "uuid:%s" % UDN if nt == "uuid:" + UDN else "uuid:%s::%s" % (UDN, nt)


class AliveMessagesTest(unittest.TestCase):
    def setUp(self):
        self.messages = ssdp.alive_messages(UDN, LOCATION, 1800)
        self.parsed = [parse(message) for message in self.messages]

    def test_one_message_per_notification_type(self):
        self.assertEqual(len(self.messages), 6)
        self.assertEqual([headers["nt"] for _, headers in self.parsed], ALL_TYPES)

    def test_each_message_is_an_alive_announcement_of_the_location(self):
        server = "%s/%s UPnP/1.0 %s" % (platform.system(), platform.release(), const.USER_AGENT)
        for nt, (start, headers) in zip(ALL_TYPES, self.parsed):
            with self.subTest(nt=nt):
                self.assertEqual(start, "NOTIFY * HTTP/1.1")
                self.assertEqual(headers["host"], "239.255.255.250:1900")
                self.assertEqual(headers["nts"], "ssdp:alive")
                self.assertEqual(headers["cache-control"], "max-age=1800")
                self.assertEqual(headers["location"], LOCATION)
                self.assertEqual(headers["server"], server)
                self.assertEqual(headers["usn"], usn(nt))

    def test_the_max_age_is_the_given_one(self):
        messages = ssdp.alive_messages(UDN, LOCATION, 60)
        for _, headers in (parse(message) for message in messages):
            with self.subTest(nt=headers["nt"]):
                self.assertEqual(headers["cache-control"], "max-age=60")


class ByebyeMessagesTest(unittest.TestCase):
    def test_byebye_omits_location_and_cache_control(self):
        parsed = [parse(message) for message in ssdp.byebye_messages(UDN)]
        self.assertEqual([headers["nt"] for _, headers in parsed], ALL_TYPES)
        for nt, (start, headers) in zip(ALL_TYPES, parsed):
            with self.subTest(nt=nt):
                self.assertEqual(start, "NOTIFY * HTTP/1.1")
                self.assertEqual(headers["nts"], "ssdp:byebye")
                self.assertEqual(headers["usn"], usn(nt))
                self.assertNotIn("location", headers)
                self.assertNotIn("cache-control", headers)


class SearchRepliesTest(unittest.TestCase):
    def test_a_matching_search_target_gets_one_reply(self):
        for nt in ALL_TYPES:
            with self.subTest(nt=nt):
                replies = ssdp.search_replies(UDN, LOCATION, nt)
                self.assertEqual(len(replies), 1)
                start, headers = parse(replies[0])
                self.assertEqual(start, "HTTP/1.1 200 OK")
                self.assertEqual(headers["st"], nt)
                self.assertEqual(headers["usn"], usn(nt))
                self.assertEqual(headers["location"], LOCATION)
                self.assertEqual(headers["cache-control"], "max-age=1800")
                self.assertIn("ext", headers)
                self.assertNotIn("nt", headers)

    def test_ssdp_all_gets_one_reply_per_notification_type(self):
        replies = ssdp.search_replies(UDN, LOCATION, "ssdp:all")
        self.assertEqual(len(replies), 6)
        parsed = [parse(reply) for reply in replies]
        self.assertEqual([headers["st"] for _, headers in parsed], ALL_TYPES)
        self.assertEqual([headers["usn"] for _, headers in parsed], [usn(nt) for nt in ALL_TYPES])

    def test_an_unrelated_search_target_gets_no_reply(self):
        for st in ("urn:schemas-upnp-org:device:MediaServer:1",
                   "urn:schemas-upnp-org:service:AVTransport:2", "uuid:someone-else",
                   "upnp:rootdevice2", "", None):
            with self.subTest(st=st):
                self.assertEqual(ssdp.search_replies(UDN, LOCATION, st), [])


class ResponderTest(unittest.TestCase):
    def setUp(self):
        self.responder = ssdp.SsdpResponder(UDN, LOCATION, "192.168.2.142")
        self.sent = []
        self.sender = ("192.168.2.142", 51000)

    def deliver(self, data):
        return self.responder.handle_datagram(
            data, self.sender, send=lambda sender, message: self.sent.append((sender, message)))

    def test_one_m_search_datagram_is_answered_unicast(self):
        replies = self.deliver(M_SEARCH)
        self.assertEqual(len(replies), 1)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][0], self.sender)
        start, headers = parse(self.sent[0][1])
        self.assertEqual(start, "HTTP/1.1 200 OK")
        self.assertEqual(headers["st"], "upnp:rootdevice")
        self.assertEqual(headers["usn"], "uuid:%s::upnp:rootdevice" % UDN)
        self.assertEqual(headers["location"], LOCATION)

    def test_an_ssdp_all_search_is_answered_with_six_unicast_replies(self):
        data = M_SEARCH.replace("ST: upnp:rootdevice", "ST: ssdp:all")
        replies = self.deliver(data)
        self.assertEqual(len(replies), 6)
        self.assertEqual([parse(message)[1]["st"] for _, message in self.sent], ALL_TYPES)

    def test_the_search_headers_are_read_whatever_their_case_and_quotes(self):
        for man in ('MAN: "ssdp:discover"', "MAN: ssdp:discover", 'man: "SSDP:DISCOVER"'):
            with self.subTest(man=man):
                self.sent.clear()
                data = M_SEARCH.replace('MAN: "ssdp:discover"', man).replace("ST: upnp:rootdevice",
                                                                            "st: upnp:rootdevice")
                self.assertEqual(len(self.deliver(data)), 1)

    def test_anything_but_a_discovery_search_is_ignored(self):
        cases = (
            ("a notify", "NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
                         "NTS: ssdp:alive\r\nNT: upnp:rootdevice\r\nUSN: uuid:x\r\n\r\n"),
            ("a search without MAN", "M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
                                     "ST: upnp:rootdevice\r\n\r\n"),
            ("a search with another MAN", M_SEARCH.replace("ssdp:discover", "ssdp:probe")),
            ("a search without ST", "M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
                                    'MAN: "ssdp:discover"\r\n\r\n'),
            ("a search for another device", M_SEARCH.replace("upnp:rootdevice", "uuid:other")),
            ("garbage", "hello there\r\n\r\n"),
            ("empty", ""),
        )
        for label, data in cases:
            with self.subTest(case=label):
                self.assertEqual(self.deliver(data), [])
        self.assertEqual(self.sent, [])

    def test_a_search_datagram_as_bytes_is_answered(self):
        self.assertEqual(len(self.deliver(M_SEARCH.encode("utf-8"))), 1)

    def test_stopping_a_responder_that_never_started_is_a_no_op(self):
        responder = ssdp.SsdpResponder(UDN, LOCATION, "192.168.2.142")
        responder.stop()
        responder.stop()
        self.assertIsNone(responder._socket)


if __name__ == "__main__":
    unittest.main()
