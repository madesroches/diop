import os
import sys
import unittest
import xml.etree.ElementTree as ElementTree

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "plugin.video.diop", "resources", "lib"))

import const
import upnp

UDN = "01234567-89ab-cdef-0123-456789abcdef"

AVTRANSPORT = const.RENDERER_SERVICE_TYPES["AVTransport"]
CONNECTIONMANAGER = const.RENDERER_SERVICE_TYPES["ConnectionManager"]
RENDERINGCONTROL = const.RENDERER_SERVICE_TYPES["RenderingControl"]


def local_name(tag):
    return tag.rsplit("}", 1)[-1]


def child(element, name):
    """Return the first child of element whose local name is name, or None."""
    for candidate in element:
        if local_name(candidate.tag) == name:
            return candidate
    return None


def children(element, name):
    return [candidate for candidate in element if local_name(candidate.tag) == name]


def text_of(element, name):
    found = child(element, name)
    return found.text if found is not None else None


def soap_body(service_type, action, arguments):
    """Return a SOAP request body for one action with (name, value) arguments."""
    parts = "".join("<%s>%s</%s>" % (name, value, name) for name, value in arguments)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
        's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        "<s:Body>"
        '<u:%s xmlns:u="%s">%s</u:%s>'
        "</s:Body>"
        "</s:Envelope>" % (action, service_type, parts, action)
    )


class DeviceDescriptionTest(unittest.TestCase):
    def setUp(self):
        self.root = ElementTree.fromstring(upnp.device_description(UDN))
        self.device = child(self.root, "device")

    def test_it_declares_a_mediarenderer_with_its_udn_and_friendly_name(self):
        self.assertEqual(local_name(self.root.tag), "root")
        self.assertIsNotNone(self.device)
        self.assertEqual(text_of(self.device, "deviceType"), const.RENDERER_DEVICE_TYPE)
        self.assertEqual(text_of(self.device, "friendlyName"), "Diop (living-room TV)")
        self.assertEqual(text_of(self.device, "UDN"), "uuid:" + UDN)

    def test_it_lists_the_three_services_with_their_urls(self):
        service_list = child(self.device, "serviceList")
        self.assertIsNotNone(service_list)
        services = {text_of(service, "serviceType"): service
                    for service in children(service_list, "service")}
        self.assertEqual(sorted(services), sorted(const.RENDERER_SERVICE_TYPES.values()))
        for name, service_type in const.RENDERER_SERVICE_TYPES.items():
            with self.subTest(service=name):
                service = services[service_type]
                self.assertEqual(text_of(service, "serviceId"), const.RENDERER_SERVICE_IDS[name])
                self.assertEqual(text_of(service, "SCPDURL"), "/scpd/%s.xml" % name)
                self.assertEqual(text_of(service, "controlURL"), "/ctrl/%s" % name)
                self.assertEqual(text_of(service, "eventSubURL"), "/evt/%s" % name)


class ServiceDescriptionTest(unittest.TestCase):
    def scpd(self, service):
        return ElementTree.fromstring(upnp.service_description(service))

    def actions(self, root):
        return [text_of(action, "name")
                for action in children(child(root, "actionList"), "action")]

    def state_variables(self, root):
        table = child(root, "serviceStateTable")
        return {text_of(variable, "name"): variable
                for variable in children(table, "stateVariable")}

    def test_each_scpd_declares_the_services_actions(self):
        for service, actions in upnp.ACTIONS.items():
            with self.subTest(service=service):
                root = self.scpd(service)
                self.assertEqual(local_name(root.tag), "scpd")
                self.assertEqual(self.actions(root), [name for name, _, _ in actions])

    def test_each_scpd_declares_the_evented_variables(self):
        for service in upnp.SERVICES:
            with self.subTest(service=service):
                variables = self.state_variables(self.scpd(service))
                evented = tuple(name for name, variable in variables.items()
                                if variable.get("sendEvents") == "yes")
                self.assertEqual(evented, upnp.EVENTED_VARIABLES[service])

    def test_every_argument_names_a_declared_state_variable(self):
        for service, actions in upnp.ACTIONS.items():
            variables = self.state_variables(self.scpd(service))
            declared = {text_of(action, "name"): action
                        for action in children(child(self.scpd(service), "actionList"), "action")}
            for action_name, inputs, outputs in actions:
                arguments = [(name, "in", related) for name, related in inputs]
                arguments += [(name, "out", related) for name, related in outputs]
                element = declared[action_name]
                action_argument_list = child(element, "argumentList")
                found = set()
                if action_argument_list is not None:
                    found = {(text_of(argument, "name"), text_of(argument, "direction"),
                              text_of(argument, "relatedStateVariable"))
                             for argument in children(action_argument_list, "argument")}
                for argument in arguments:
                    with self.subTest(service=service, action=action_name, argument=argument[0]):
                        self.assertIn(argument[2], variables)
                        self.assertIn(argument, found)

    def allowed_values(self, variable):
        allowed = child(variable, "allowedValueList")
        if allowed is None:
            return []
        return [value.text for value in children(allowed, "allowedValue")]

    def test_the_spellings_the_handlers_answer_are_declared(self):
        transport = self.state_variables(self.scpd("AVTransport"))
        for value in ("STOPPED", "PLAYING", "TRANSITIONING", "PAUSED_PLAYBACK", "NO_MEDIA_PRESENT"):
            with self.subTest(variable="TransportState", value=value):
                self.assertIn(value, self.allowed_values(transport["TransportState"]))
        for value in ("OK", "ERROR_OCCURED"):
            with self.subTest(variable="TransportStatus", value=value):
                self.assertIn(value, self.allowed_values(transport["TransportStatus"]))
        self.assertIn("1", self.allowed_values(transport["TransportPlaySpeed"]))
        self.assertIn("NETWORK", self.allowed_values(transport["PlaybackStorageMedium"]))
        self.assertIn("NOT_IMPLEMENTED", self.allowed_values(transport["RecordStorageMedium"]))
        self.assertIn("NOT_IMPLEMENTED", self.allowed_values(transport["RecordMediumWriteStatus"]))
        self.assertIn("NORMAL", self.allowed_values(transport["CurrentPlayMode"]))
        for unit in ("REL_TIME", "ABS_TIME"):
            with self.subTest(variable="A_ARG_TYPE_SeekMode", unit=unit):
                self.assertIn(unit, self.allowed_values(transport["A_ARG_TYPE_SeekMode"]))

        connection = self.state_variables(self.scpd("ConnectionManager"))
        self.assertIn("Output", self.allowed_values(connection["A_ARG_TYPE_Direction"]))
        self.assertIn("OK", self.allowed_values(connection["A_ARG_TYPE_ConnectionStatus"]))

        control = self.state_variables(self.scpd("RenderingControl"))
        self.assertIn("Master", self.allowed_values(control["A_ARG_TYPE_Channel"]))
        volume_range = child(control["Volume"], "allowedValueRange")
        self.assertIsNotNone(volume_range)
        self.assertEqual(text_of(volume_range, "minimum"), "0")
        self.assertEqual(text_of(volume_range, "maximum"), "100")

    def test_an_unknown_service_has_no_scpd(self):
        with self.assertRaises(upnp.UpnpError) as context:
            upnp.service_description("RenderingControlX")
        self.assertEqual(context.exception.code, 404)


class SoapActionTest(unittest.TestCase):
    def test_the_action_is_read_from_the_soapaction_header(self):
        cases = (
            ('"urn:schemas-upnp-org:service:AVTransport:1#Play"', AVTRANSPORT, "Play"),
            ("urn:schemas-upnp-org:service:AVTransport:1#SetAVTransportURI", AVTRANSPORT,
             "SetAVTransportURI"),
            ('  "urn:schemas-upnp-org:service:ConnectionManager:1#GetProtocolInfo"  ',
             CONNECTIONMANAGER, "GetProtocolInfo"),
            ('"urn:schemas-upnp-org:service:RenderingControl:1#SetVolume"', RENDERINGCONTROL,
             "SetVolume"),
        )
        for header, service_type, action in cases:
            with self.subTest(header=header):
                self.assertEqual(upnp.parse_soap_action(header), (service_type, action))

    def test_a_missing_or_malformed_soapaction_is_an_invalid_action_fault(self):
        for header in (None, "", "   ", "urn:schemas-upnp-org:service:AVTransport:1", "#Play",
                       "urn:schemas-upnp-org:service:AVTransport:1#"):
            with self.subTest(header=header):
                with self.assertRaises(upnp.UpnpError) as context:
                    upnp.parse_soap_action(header)
                self.assertEqual(context.exception.code, 401)


class SoapBodyTest(unittest.TestCase):
    def test_the_arguments_are_read_from_the_action_element(self):
        cases = (
            ("SetAVTransportURI", AVTRANSPORT,
             [("InstanceID", "0"), ("CurrentURI", "http://192.168.2.142:2004/%25/abc/film.mp4"),
              ("CurrentURIMetaData", "&lt;DIDL-Lite/&gt;")],
             {"InstanceID": "0", "CurrentURI": "http://192.168.2.142:2004/%25/abc/film.mp4",
              "CurrentURIMetaData": "<DIDL-Lite/>"}),
            ("Seek", AVTRANSPORT,
             [("InstanceID", "0"), ("Unit", "REL_TIME"), ("Target", "0:00:33.000")],
             {"InstanceID": "0", "Unit": "REL_TIME", "Target": "0:00:33.000"}),
            ("SetVolume", RENDERINGCONTROL,
             [("InstanceID", "0"), ("Channel", "Master"), ("DesiredVolume", "100")],
             {"InstanceID": "0", "Channel": "Master", "DesiredVolume": "100"}),
            ("SetPlayMode", AVTRANSPORT,
             [("InstanceID", "0"), ("NewPlayMode", "NORMAL")],
             {"InstanceID": "0", "NewPlayMode": "NORMAL"}),
        )
        for action, service_type, arguments, expected in cases:
            with self.subTest(action=action):
                body = soap_body(service_type, action, arguments)
                self.assertEqual(upnp.parse_soap_body(body), expected)

    def test_an_argument_less_action_parses_to_no_arguments(self):
        body = soap_body(CONNECTIONMANAGER, "GetProtocolInfo", [])
        self.assertEqual(upnp.parse_soap_body(body), {})

    def test_bytes_are_accepted_and_a_bad_body_is_an_invalid_action_fault(self):
        body = soap_body(AVTRANSPORT, "Pause", [("InstanceID", "0")]).encode("utf-8")
        self.assertEqual(upnp.parse_soap_body(body), {"InstanceID": "0"})
        for raw in ("", "not xml", "<a/>", "<s:Envelope xmlns:s='x'><s:Body/></s:Envelope>"):
            with self.subTest(raw=raw):
                with self.assertRaises(upnp.UpnpError) as context:
                    upnp.parse_soap_body(raw)
                self.assertEqual(context.exception.code, 401)


class SoapEnvelopeTest(unittest.TestCase):
    def test_a_response_escapes_its_argument_values(self):
        response = upnp.soap_response("AVTransport", "GetMediaInfo",
                                      {"NrTracks": "1", "CurrentURIMetaData": "A & B < C"})
        self.assertIn("&amp;", response)
        self.assertIn("&lt;", response)
        root = ElementTree.fromstring(response)
        body = None
        for element in root.iter():
            if local_name(element.tag) == "Body":
                body = element
                break
        self.assertIsNotNone(body)
        action = list(body)[0]
        self.assertEqual(local_name(action.tag), "GetMediaInfoResponse")
        self.assertEqual(action.tag.split("}", 1)[0].lstrip("{"), AVTRANSPORT)
        self.assertEqual(text_of(action, "NrTracks"), "1")
        self.assertEqual(text_of(action, "CurrentURIMetaData"), "A & B < C")

    def test_a_fault_carries_the_error_code_and_description(self):
        fault = upnp.soap_fault(701, "Transition not available")
        root = ElementTree.fromstring(fault)
        names = [local_name(element.tag) for element in root.iter()]
        self.assertIn("Fault", names)
        self.assertIn("UPnPError", names)
        error = None
        for element in root.iter():
            if local_name(element.tag) == "UPnPError":
                error = element
                break
        self.assertEqual(text_of(error, "errorCode"), "701")
        self.assertEqual(text_of(error, "errorDescription"), "Transition not available")


class PropertySetTest(unittest.TestCase):
    def test_the_property_set_names_and_escapes_its_properties(self):
        body = upnp.property_set({"TransportState": "PLAYING", "TransportStatus": "OK",
                                  "AVTransportURI": "http://x/a&b"})
        root = ElementTree.fromstring(body)
        self.assertEqual(local_name(root.tag), "propertyset")
        properties = children(root, "property")
        self.assertEqual([local_name(list(prop)[0].tag) for prop in properties],
                         ["TransportState", "TransportStatus", "AVTransportURI"])
        self.assertEqual([list(prop)[0].text for prop in properties],
                         ["PLAYING", "OK", "http://x/a&b"])
        self.assertIn("a&amp;b", body)


class SubscribeHeadersTest(unittest.TestCase):
    def test_a_callback_nt_and_timeout_are_parsed(self):
        headers = upnp.parse_subscribe_headers({
            "CALLBACK": "<http://192.168.2.142:1544/%s/%s>"
                        % (UDN, const.RENDERER_SERVICE_IDS["AVTransport"]),
            "NT": "upnp:event",
            "TIMEOUT": "Second-1800",
        })
        self.assertEqual(headers["callback"],
                         "http://192.168.2.142:1544/%s/%s"
                         % (UDN, const.RENDERER_SERVICE_IDS["AVTransport"]))
        self.assertEqual(headers["nt"], "upnp:event")
        self.assertIsNone(headers["sid"])
        self.assertEqual(headers["timeout"], 1800)

    def test_a_timeout_without_the_second_prefix_is_accepted(self):
        default = const.RENDERER_SUBSCRIPTION_TIMEOUT
        for value, expected in (("Second-300", 300), ("300", 300), ("SECOND-120", 120),
                                ("Second-infinite", default), ("garbage", default),
                                ("Second-0", default), (None, default)):
            with self.subTest(value=value):
                headers = {"SID": "uuid:1"}
                if value is not None:
                    headers["TIMEOUT"] = value
                self.assertEqual(upnp.parse_subscribe_headers(headers)["timeout"], expected)

    def test_a_sid_renewal_parses_without_a_callback(self):
        headers = upnp.parse_subscribe_headers({"SID": "uuid:abc", "TIMEOUT": "Second-60"})
        self.assertIsNone(headers["callback"])
        self.assertIsNone(headers["nt"])
        self.assertEqual(headers["sid"], "uuid:abc")
        self.assertEqual(headers["timeout"], 60)

    def test_the_headers_are_found_whatever_their_case(self):
        headers = upnp.parse_subscribe_headers({"callback": "<http://192.168.2.142:1544/x>",
                                               "nt": "upnp:event", "Timeout": "Second-20"})
        self.assertEqual(headers["callback"], "http://192.168.2.142:1544/x")
        self.assertEqual(headers["timeout"], 20)

    def test_no_headers_give_the_defaults(self):
        headers = upnp.parse_subscribe_headers(None)
        self.assertEqual(headers, {"callback": None, "nt": None, "sid": None,
                                   "timeout": const.RENDERER_SUBSCRIPTION_TIMEOUT})


if __name__ == "__main__":
    unittest.main()
