"""The renderer's UPnP documents and payloads: device description, SCPDs, SOAP and GENA."""

import collections
import xml.etree.ElementTree as ElementTree
from xml.sax.saxutils import escape

import const

# The three services Kodi's UPnP controller needs, in device-description order: it drops a
# device that lacks one of them.
SERVICES = ("AVTransport", "ConnectionManager", "RenderingControl")

# The evented variables of each service, in the order a GENA property set carries them. The
# SCPD marks exactly these sendEvents="yes".
EVENTED_VARIABLES = {
    "AVTransport": ("TransportState", "TransportStatus", "AVTransportURI",
                    "CurrentTrackURI", "CurrentTrackDuration", "CurrentTransportActions"),
    "ConnectionManager": ("SourceProtocolInfo", "SinkProtocolInfo", "CurrentConnectionIDs"),
    "RenderingControl": ("Volume", "Mute"),
}

# One state variable: its name, data type, allowedValueList (or None) and allowedValueRange
# (minimum, maximum) as strings (or None).
StateVariable = collections.namedtuple("StateVariable", "name data_type allowed range")

AVTRANSPORT_ACTIONS = (
    ("GetTransportInfo", (("InstanceID", "A_ARG_TYPE_InstanceID"),),
     (("CurrentTransportState", "TransportState"),
      ("CurrentTransportStatus", "TransportStatus"),
      ("CurrentSpeed", "TransportPlaySpeed"))),
    ("GetPositionInfo", (("InstanceID", "A_ARG_TYPE_InstanceID"),),
     (("Track", "CurrentTrack"),
      ("TrackDuration", "CurrentTrackDuration"),
      ("TrackMetaData", "CurrentTrackMetaData"),
      ("TrackURI", "CurrentTrackURI"),
      ("RelTime", "RelativeTimePosition"),
      ("AbsTime", "AbsoluteTimePosition"),
      ("RelCount", "RelativeCounterPosition"),
      ("AbsCount", "AbsoluteCounterPosition"))),
    ("GetMediaInfo", (("InstanceID", "A_ARG_TYPE_InstanceID"),),
     (("NrTracks", "NumberOfTracks"),
      ("MediaDuration", "CurrentMediaDuration"),
      ("CurrentURI", "AVTransportURI"),
      ("CurrentURIMetaData", "AVTransportURIMetaData"),
      ("NextURI", "NextAVTransportURI"),
      ("NextURIMetaData", "NextAVTransportURIMetaData"),
      ("PlayMedium", "PlaybackStorageMedium"),
      ("RecordMedium", "RecordStorageMedium"),
      ("WriteStatus", "RecordMediumWriteStatus"))),
    ("GetCurrentTransportActions", (("InstanceID", "A_ARG_TYPE_InstanceID"),),
     (("Actions", "CurrentTransportActions"),)),
    ("SetAVTransportURI", (("InstanceID", "A_ARG_TYPE_InstanceID"),
                           ("CurrentURI", "AVTransportURI"),
                           ("CurrentURIMetaData", "AVTransportURIMetaData")), ()),
    ("SetNextAVTransportURI", (("InstanceID", "A_ARG_TYPE_InstanceID"),
                              ("NextURI", "NextAVTransportURI"),
                              ("NextURIMetaData", "NextAVTransportURIMetaData")), ()),
    ("Play", (("InstanceID", "A_ARG_TYPE_InstanceID"), ("Speed", "TransportPlaySpeed")), ()),
    ("Pause", (("InstanceID", "A_ARG_TYPE_InstanceID"),), ()),
    ("Stop", (("InstanceID", "A_ARG_TYPE_InstanceID"),), ()),
    ("Seek", (("InstanceID", "A_ARG_TYPE_InstanceID"), ("Unit", "A_ARG_TYPE_SeekMode"),
              ("Target", "A_ARG_TYPE_SeekTarget")), ()),
    ("Next", (("InstanceID", "A_ARG_TYPE_InstanceID"),), ()),
    ("Previous", (("InstanceID", "A_ARG_TYPE_InstanceID"),), ()),
    ("SetPlayMode", (("InstanceID", "A_ARG_TYPE_InstanceID"),
                     ("NewPlayMode", "CurrentPlayMode")), ()),
)

AVTRANSPORT_STATE = (
    StateVariable("TransportState", "string",
                  ("STOPPED", "PLAYING", "TRANSITIONING", "PAUSED_PLAYBACK", "PAUSED_RECORDING",
                   "RECORDING", "NO_MEDIA_PRESENT"), None),
    StateVariable("TransportStatus", "string", ("OK", "ERROR_OCCURED"), None),
    StateVariable("AVTransportURI", "string", None, None),
    StateVariable("CurrentTrackURI", "string", None, None),
    StateVariable("CurrentTrackDuration", "string", None, None),
    StateVariable("CurrentTransportActions", "string", None, None),
    StateVariable("TransportPlaySpeed", "string", ("1",), None),
    StateVariable("CurrentTrack", "ui4", None, None),
    StateVariable("CurrentTrackMetaData", "string", None, None),
    StateVariable("CurrentMediaDuration", "string", None, None),
    StateVariable("AVTransportURIMetaData", "string", None, None),
    StateVariable("NextAVTransportURI", "string", None, None),
    StateVariable("NextAVTransportURIMetaData", "string", None, None),
    StateVariable("PlaybackStorageMedium", "string", ("UNKNOWN", "NETWORK", "NONE"), None),
    StateVariable("RecordStorageMedium", "string",
                  ("NOT_IMPLEMENTED", "UNKNOWN", "NETWORK", "NONE"), None),
    StateVariable("RecordMediumWriteStatus", "string",
                  ("NOT_IMPLEMENTED", "WRITABLE", "PROTECTED", "UNKNOWN"), None),
    StateVariable("RelativeTimePosition", "string", None, None),
    StateVariable("AbsoluteTimePosition", "string", None, None),
    StateVariable("RelativeCounterPosition", "i4", None, None),
    StateVariable("AbsoluteCounterPosition", "i4", None, None),
    StateVariable("NumberOfTracks", "ui4", None, None),
    StateVariable("CurrentPlayMode", "string",
                  ("NORMAL", "REPEAT_ONE", "REPEAT_ALL", "SHUFFLE", "RANDOM"), None),
    StateVariable("A_ARG_TYPE_InstanceID", "ui4", None, None),
    StateVariable("A_ARG_TYPE_SeekMode", "string", ("REL_TIME", "ABS_TIME", "TRACK_NR"), None),
    StateVariable("A_ARG_TYPE_SeekTarget", "string", None, None),
)

CONNECTIONMANAGER_ACTIONS = (
    ("GetProtocolInfo", (), (("Source", "SourceProtocolInfo"), ("Sink", "SinkProtocolInfo"))),
    ("GetCurrentConnectionIDs", (), (("ConnectionIDs", "CurrentConnectionIDs"),)),
    ("GetCurrentConnectionInfo", (("ConnectionID", "A_ARG_TYPE_ConnectionID"),),
     (("RcsID", "A_ARG_TYPE_RcsID"),
      ("AVTransportID", "A_ARG_TYPE_AVTransportID"),
      ("ProtocolInfo", "A_ARG_TYPE_ProtocolInfo"),
      ("PeerConnectionManager", "A_ARG_TYPE_ConnectionManager"),
      ("PeerConnectionID", "A_ARG_TYPE_ConnectionID"),
      ("Direction", "A_ARG_TYPE_Direction"),
      ("Status", "A_ARG_TYPE_ConnectionStatus"))),
)

CONNECTIONMANAGER_STATE = (
    StateVariable("SourceProtocolInfo", "string", None, None),
    StateVariable("SinkProtocolInfo", "string", None, None),
    StateVariable("CurrentConnectionIDs", "string", None, None),
    StateVariable("A_ARG_TYPE_ConnectionStatus", "string",
                  ("OK", "ContentFormatMismatch", "InsufficientBandwidth", "UnreliableChannel",
                   "Unknown"), None),
    StateVariable("A_ARG_TYPE_ConnectionManager", "string", None, None),
    StateVariable("A_ARG_TYPE_Direction", "string", ("Input", "Output"), None),
    StateVariable("A_ARG_TYPE_ProtocolInfo", "string", None, None),
    StateVariable("A_ARG_TYPE_ConnectionID", "i4", None, None),
    StateVariable("A_ARG_TYPE_AVTransportID", "i4", None, None),
    StateVariable("A_ARG_TYPE_RcsID", "i4", None, None),
)

RENDERINGCONTROL_ACTIONS = (
    ("GetVolume", (("InstanceID", "A_ARG_TYPE_InstanceID"), ("Channel", "A_ARG_TYPE_Channel")),
     (("CurrentVolume", "Volume"),)),
    ("SetVolume", (("InstanceID", "A_ARG_TYPE_InstanceID"), ("Channel", "A_ARG_TYPE_Channel"),
                   ("DesiredVolume", "Volume")), ()),
    ("GetMute", (("InstanceID", "A_ARG_TYPE_InstanceID"), ("Channel", "A_ARG_TYPE_Channel")),
     (("CurrentMute", "Mute"),)),
    ("SetMute", (("InstanceID", "A_ARG_TYPE_InstanceID"), ("Channel", "A_ARG_TYPE_Channel"),
                 ("DesiredMute", "Mute")), ()),
)

RENDERINGCONTROL_STATE = (
    StateVariable("Volume", "ui2", None, ("0", "100")),
    StateVariable("Mute", "boolean", None, None),
    StateVariable("A_ARG_TYPE_Channel", "string", ("Master",), None),
    StateVariable("A_ARG_TYPE_InstanceID", "ui4", None, None),
)

ACTIONS = {
    "AVTransport": AVTRANSPORT_ACTIONS,
    "ConnectionManager": CONNECTIONMANAGER_ACTIONS,
    "RenderingControl": RENDERINGCONTROL_ACTIONS,
}

STATE_VARIABLES = {
    "AVTransport": AVTRANSPORT_STATE,
    "ConnectionManager": CONNECTIONMANAGER_STATE,
    "RenderingControl": RENDERINGCONTROL_STATE,
}


class UpnpError(Exception):
    """A UPnP error: a SOAP fault carrying a UPnP errorCode, or an unparsable request."""

    def __init__(self, message, code=501, description=None):
        Exception.__init__(self, message)
        self.code = int(code)
        self.description = description or message


def _text(value):
    """Return value escaped for XML element text."""
    return escape(str(value))


def _local_name(tag):
    return tag.rsplit("}", 1)[-1]


def scpd_path(service):
    return "/scpd/%s.xml" % service


def control_path(service):
    return "/ctrl/%s" % service


def event_path(service):
    return "/evt/%s" % service


def device_description(udn):
    """Return the /dd.xml device description for a renderer with this raw uuid."""
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<root xmlns="urn:schemas-upnp-org:device-1-0">',
        "  <specVersion><major>1</major><minor>0</minor></specVersion>",
        "  <device>",
        "    <deviceType>%s</deviceType>" % const.RENDERER_DEVICE_TYPE,
        "    <friendlyName>%s</friendlyName>" % _text(const.RENDERER_FRIENDLY_NAME),
        "    <manufacturer>diop</manufacturer>",
        "    <manufacturerURL>https://github.com/madesroches/diop</manufacturerURL>",
        "    <modelDescription>Diop UPnP MediaRenderer bridge</modelDescription>",
        "    <modelName>Diop</modelName>",
        "    <modelNumber>1</modelNumber>",
        "    <UDN>uuid:%s</UDN>" % _text(udn),
        "    <serviceList>",
    ]
    for service in SERVICES:
        lines.append(
            "      <service>"
            "<serviceType>%s</serviceType>"
            "<serviceId>%s</serviceId>"
            "<SCPDURL>%s</SCPDURL>"
            "<controlURL>%s</controlURL>"
            "<eventSubURL>%s</eventSubURL>"
            "</service>" % (const.RENDERER_SERVICE_TYPES[service],
                            const.RENDERER_SERVICE_IDS[service],
                            scpd_path(service), control_path(service), event_path(service)))
    lines.extend(["    </serviceList>", "  </device>", "</root>", ""])
    return "\n".join(lines)


def service_description(service):
    """Return the SCPD document of one of the renderer's services."""
    if service not in ACTIONS:
        raise UpnpError("unknown service: %r" % (service,), 404)
    evented = EVENTED_VARIABLES[service]
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<scpd xmlns="urn:schemas-upnp-org:service-1-0">',
        "  <specVersion><major>1</major><minor>0</minor></specVersion>",
        "  <actionList>",
    ]
    for name, inputs, outputs in ACTIONS[service]:
        arguments = [(arg, "in") for arg in inputs] + [(arg, "out") for arg in outputs]
        lines.append("    <action>")
        lines.append("      <name>%s</name>" % name)
        if arguments:
            lines.append("      <argumentList>")
            for (arg_name, related), direction in arguments:
                lines.append(
                    "        <argument><name>%s</name><direction>%s</direction>"
                    "<relatedStateVariable>%s</relatedStateVariable></argument>"
                    % (arg_name, direction, related))
            lines.append("      </argumentList>")
        lines.append("    </action>")
    lines.extend(["  </actionList>", "  <serviceStateTable>"])
    for variable in STATE_VARIABLES[service]:
        send_events = "yes" if variable.name in evented else "no"
        lines.append('    <stateVariable sendEvents="%s">' % send_events)
        lines.append("      <name>%s</name>" % variable.name)
        lines.append("      <dataType>%s</dataType>" % variable.data_type)
        if variable.allowed:
            lines.append("      <allowedValueList>")
            for value in variable.allowed:
                lines.append("        <allowedValue>%s</allowedValue>" % _text(value))
            lines.append("      </allowedValueList>")
        if variable.range:
            lines.append("      <allowedValueRange><minimum>%s</minimum>"
                         "<maximum>%s</maximum></allowedValueRange>"
                         % (variable.range[0], variable.range[1]))
        lines.append("    </stateVariable>")
    lines.extend(["  </serviceStateTable>", "</scpd>", ""])
    return "\n".join(lines)


# SOAP ---------------------------------------------------------------------------

SOAP_ENVELOPE = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
    's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">\n'
    "  <s:Body>\n%s\n  </s:Body>\n"
    "</s:Envelope>\n"
)


def parse_soap_action(soapaction):
    """Return (service_type, action) from a SOAPACTION header; raise UpnpError(401) otherwise."""
    if not soapaction:
        raise UpnpError("missing SOAPACTION header", 401)
    value = str(soapaction).strip()
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        value = value[1:-1].strip()
    service_type, separator, action = value.partition("#")
    service_type = service_type.strip()
    action = action.strip()
    if not separator or not service_type or not action:
        raise UpnpError("SOAPACTION names no action: %r" % (soapaction,), 401)
    return service_type, action


def parse_soap_body(body):
    """Return the action's arguments as {name: text} from a SOAP request body."""
    text = body
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", "replace")
    if not isinstance(text, str) or not text.strip():
        raise UpnpError("empty SOAP body", 401)
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as error:
        raise UpnpError("unparsable SOAP body: %s" % error, 401)
    body_element = None
    for element in root.iter():
        if _local_name(element.tag).lower() == "body":
            body_element = element
            break
    if body_element is None or len(body_element) == 0:
        raise UpnpError("SOAP body carries no action element", 401)
    arguments = {}
    for child in body_element[0]:
        arguments[_local_name(child.tag)] = child.text or ""
    return arguments


def soap_response(service, action, arguments):
    """Return the SOAP response envelope for one action's out-arguments."""
    service_type = const.RENDERER_SERVICE_TYPES[service]
    values = "".join("<%s>%s</%s>" % (name, _text(value), name)
                     for name, value in arguments.items())
    if values:
        values = "\n      " + values + "\n    "
    inner = ('    <u:%sResponse xmlns:u="%s">%s</u:%sResponse>'
             % (action, service_type, values, action))
    return SOAP_ENVELOPE % inner


def soap_fault(code, description):
    """Return the SOAP fault envelope carrying one UPnPError."""
    inner = "\n".join([
        "    <s:Fault>",
        "      <faultcode>s:Client</faultcode>",
        "      <faultstring>UPnPError</faultstring>",
        "      <detail>",
        '        <UPnPError xmlns="urn:schemas-upnp-org:control-1-0">',
        "          <errorCode>%d</errorCode>" % int(code),
        "          <errorDescription>%s</errorDescription>" % _text(description),
        "        </UPnPError>",
        "      </detail>",
        "    </s:Fault>",
    ])
    return SOAP_ENVELOPE % inner


# GENA ---------------------------------------------------------------------------


def property_set(properties):
    """Return the GENA <e:propertyset> body for {name: value}, one property per entry."""
    entries = "".join("<e:property><%s>%s</%s></e:property>" % (name, _text(value), name)
                      for name, value in properties.items())
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">%s</e:propertyset>'
        % entries
    )


def _parse_timeout(value):
    """Return a TIMEOUT header as seconds, else the default subscription lifetime."""
    if not value:
        return const.RENDERER_SUBSCRIPTION_TIMEOUT
    text = str(value).strip()
    if text.lower().startswith("second-"):
        text = text[len("second-"):].strip()
    try:
        seconds = int(text)
    except ValueError:
        return const.RENDERER_SUBSCRIPTION_TIMEOUT
    if seconds <= 0:
        return const.RENDERER_SUBSCRIPTION_TIMEOUT
    return seconds


def parse_subscribe_headers(headers):
    """Return {"callback", "nt", "sid", "timeout"} parsed from SUBSCRIBE/UNSUBSCRIBE headers.

    A CALLBACK value is one or more <url> entries; the first one is kept, unwrapped. TIMEOUT
    accepts both "Second-1800" and "1800" and defaults to RENDERER_SUBSCRIPTION_TIMEOUT.
    """
    values = {}
    if headers:
        for key, value in dict(headers).items():
            values[str(key).lower()] = value
    callback = None
    raw_callback = values.get("callback")
    if raw_callback:
        text = str(raw_callback).strip()
        if text.startswith("<"):
            end = text.find(">")
            text = text[1:end] if end > 0 else text[1:]
        callback = text.strip() or None
    nt = values.get("nt")
    nt = str(nt).strip() if nt is not None else ""
    sid = values.get("sid")
    sid = str(sid).strip() if sid is not None else ""
    return {
        "callback": callback,
        "nt": nt or None,
        "sid": sid or None,
        "timeout": _parse_timeout(values.get("timeout")),
    }
