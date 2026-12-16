import logging
import os
import threading
import xml.etree.ElementTree as ET
from io import BytesIO
from math import sqrt
from urllib.parse import unquote, urlparse

import pipewire_util
from jeepney import DBusAddress, new_method_call
from jeepney.bus_messages import MatchRule, message_bus
from jeepney.io.blocking import Proxy, open_dbus_connection
from PIL import Image
from PySide6.QtCore import QObject, Signal

from util.database import settings

logger = logging.getLogger("app_logger")


def getAppWindows(app):
    return []

def getAllApps():
    return []

resolutions = {
    "1080p": 1920*1080,
    "720p": 1280*720,
    "480p": 854*480,
    "360p": 640*360,
}

# -------- dbus xdg-desktop-portal-------------

class PortalError(Exception):

    def __init__(self, message, interface, err_code):
        super().__init__(message)
        self.message = message
        self.interface = interface
        self.err_code = err_code

    def __str__(self):
        return f"{self.interface}: {self.message} (response: {self.err_code})"

PORTAL = DBusAddress(
    object_path="/org/freedesktop/portal/desktop",
    bus_name="org.freedesktop.portal.Desktop",
)

def check_available(portal: str) -> bool:
        introspectable = PORTAL.with_interface("org.freedesktop.DBus.Introspectable")
        message = new_method_call(introspectable, "Introspect", "", ())

        try:
            with open_dbus_connection(bus="SESSION") as connection:
              reply = connection.send_and_get_reply(message, timeout=3)
        except TimeoutError:
            logger.exception("Portal introspection timed out")
            available = False
        else:
            xml = reply.body[0]
            root = ET.fromstring(xml)
            available = any(
                node.get("name") == portal
                for node in root.findall("interface")
            )
            if available:
                logger.info("%s available", portal)
            else:
                logger.error("%s unavailable", portal)

        return available


class ScreenCast:

    src_type = {
        "MONITOR": 1,
        "WINDOW": 2,
    }

    def __init__(self, restore_token: str | None = None):
        self.available = self.check_available()
        self.screencast = PORTAL.with_interface("org.freedesktop.portal.ScreenCast")
        self.session_token = "screencast_session_token"  # noqa: S105
        self.session_handle = None
        self.node_id = None
        self.restore_token = {
            "WINDOW": restore_token,
            "MONITOR": None,
        }
        self.conn = open_dbus_connection()
        self.sender_name = self.conn.unique_name[1:].replace(".", "_")
        self.session_open = False

    def check_available(self):
        return check_available("org.freedesktop.portal.ScreenCast")

    def close_session(self):
        session_object = DBusAddress(
            object_path=self.session_handle,
            bus_name="org.freedesktop.portal.Desktop",
        )
        session = session_object.with_interface("org.freedesktop.portal.Session")
        req = new_method_call(
                session,
                "Close",
            )
        self.conn.send(req)
        self.session_open = False

    def close_conn(self):
        if self.session_open:
            self.close_session()
        self.conn.close()

    def new_session(self, src_type: str = "WINDOW"):

        self.create_session()

        self.select_sources(src_type)

        self.start_session(src_type)

        self.session_open = True
        return self.node_id, self.restore_token

    def get_handle(self, token):
        return f"/org/freedesktop/portal/desktop/request/{self.sender_name}/{token}"

    def call_method(self, token: str, method_name: str, signature: str, options: tuple):

        response_rule = MatchRule(
            type="signal", interface="org.freedesktop.portal.Request", path=self.get_handle(token)
        )
        Proxy(message_bus, self.conn).AddMatch(response_rule)

        with self.conn.filter(response_rule) as responses:
            req = new_method_call(
                self.screencast,
                method_name,
                signature,
                options,
            )
            self.conn.send_and_get_reply(req)
            response_msg = self.conn.recv_until_filtered(responses)

        response, results = response_msg.body

        if response == 0:
            logger.debug("%s results: %s", method_name, results)
            return results

        msg = f"method '{method_name}' failed."
        raise PortalError(msg, interface="org.freedesktop.portal.ScreenCast", err_code=response)

    def create_session(self):
        options = {
            "handle_token": ("s", "create_session"),
            "session_handle_token": ("s", self.session_token),
        }

        repl = self.call_method(token="create_session", method_name="CreateSession", signature="a{sv}", options=(options,))  # noqa: S106

        self.session_handle = repl["session_handle"][1]
        logger.debug("session handle: %s", self.session_handle)

    def select_sources(self, src_type: str = "WINDOW"):
        options = {
            "handle_token": ("s", "select_sources"),
            "types": ("u", self.src_type[src_type]),
            "persist_mode": ("u", 2),
        }
        if self.restore_token[src_type] is not None:
            options["restore_token"] = ("s", self.restore_token[src_type])
        repl = self.call_method(token="select_sources", method_name="SelectSources", signature="oa{sv}", options=(self.session_handle, options))  # noqa: S106
        logger.info("Source Selected")

    def start_session(self, src_type: str = "WINDOW"):
        options = {
            "handle_token": ("s", "start"),
        }
        repl = self.call_method(token="start", method_name="Start", signature="osa{sv}", options=(self.session_handle, "", options))  # noqa: S106

        self.node_id = repl["streams"][1][0][0]

        if "restore_token" in repl:
            self.restore_token[src_type] = repl["restore_token"][1]

        logger.debug("node id: %s", self.node_id)


class ScreenShot:

    src_type = {
        "MONITOR": 1,
        "WINDOW": 2,
    }

    def __init__(self):
        self.available = self.check_available()
        self.screenshot = PORTAL.with_interface("org.freedesktop.portal.Screenshot")
        self.handle_token = "screenshot_handle_token"  # noqa: S105

    def check_available(self):
        return check_available("org.freedesktop.portal.Screenshot")

    def grab(self):
        conn = open_dbus_connection()
        sender_name = conn.unique_name[1:].replace(".", "_")
        logger.debug("sender name: %s", sender_name)

        handle = f"/org/freedesktop/portal/desktop/request/{sender_name}/{self.handle_token}"

        response_rule = MatchRule(
            type="signal", interface="org.freedesktop.portal.Request", path=handle
        )
        Proxy(message_bus, conn).AddMatch(response_rule)

        options = {
            "handle_token": ("s", self.handle_token),
            "modal": ("b", True),
            "interactive": ("b", False)
        }

        with conn.filter(response_rule) as responses:
            req = new_method_call(
                self.screenshot,
                "Screenshot",
                "sa{sv}",
                ("", options),
            )
            conn.send_and_get_reply(req)
            response_msg = conn.recv_until_filtered(responses)

        response, results = response_msg.body
        conn.close()

        if response != 0:
            # raise exception for failure
            # TODO: create custom error and/or decide wheter to retry or close the connection
            msg = f"Screenshot failed."
            raise PortalError(msg, interface="org.freedesktop.portal.Screenshot", err_code=response)
        logger.debug("ScreenShot grab results: %s", results)
        # use unquote to restore possible encoded
        filepath = unquote(urlparse(results["uri"][1]).path)
        img = Image.open(filepath)
        # remove original file
        os.remove(filepath)  # noqa: PTH107
        return img

# -------- retrieve obj serial from node id --------------
# old cffi implementation; new one found in pipewire_util c extension

# def make_registry_handle(fct_name, extra_data):

#     def cb(obj_id, permissions, obj_type, version, props):
#         if extra_data["node_id"] and obj_id != extra_data["node_id"]:
#             pipewire.lib.pw_main_loop_quit(extra_data["loop"])
#             return

#         logger.debug("object: id:%s type:%s/%s", obj_id, pipewire.ffi.string(obj_type).decode(), version)

#         for i in range(props.n_items):
#             if pipewire.ffi.string(props.items[i].key) != b"object.serial":
#                 continue
#             extra_data["result"] = pipewire.ffi.string(props.items[i].value)
#             logger.debug("%s: %s", pipewire.ffi.string(props.items[i].key), pipewire.ffi.string(props.items[i].value))
#             break

#         pipewire.lib.pw_main_loop_quit(extra_data["loop"])

#     return pipewire.ffi.new_handle({fct_name: cb})


# def get_obj_serial(node_id=None):
#     registry_listener = pipewire.ffi.new("struct spa_hook *")
#     registry_events = pipewire.ffi.new("struct pw_registry_events *")
#     registry_events.version = pipewire.lib.PW_VERSION_REGISTRY_EVENTS
#     setattr(registry_events, "global", pipewire.lib.py_cb_pw_registry_event_global)

#     pipewire.lib.pw_init(pipewire.ffi.NULL, pipewire.ffi.NULL)

#     loop = pipewire.lib.pw_main_loop_new(pipewire.ffi.NULL)
#     context = pipewire.lib.pw_context_new(pipewire.lib.pw_main_loop_get_loop(loop), pipewire.ffi.NULL, 0)

#     core = pipewire.lib.pw_context_connect(context, pipewire.ffi.NULL, 0)

#     registry = pipewire.lib.pw_core_get_registry(core, pipewire.lib.PW_VERSION_REGISTRY, 0)

#     cb_data = {
#         "loop": loop,
#         "node_id": node_id,
#         "result": None,
#     }
#     cb_handle = make_registry_handle("global", cb_data)

#     pipewire.lib.pw_registry_add_listener(registry, registry_listener, registry_events, cb_handle)

#     pipewire.lib.pw_main_loop_run(loop)

#     pipewire.lib.pw_proxy_destroy(pipewire.ffi.cast("struct pw_proxy *", registry))
#     pipewire.lib.pw_core_disconnect(core)
#     pipewire.lib.pw_context_destroy(context)
#     pipewire.lib.pw_main_loop_destroy(loop)

#     return cb_data["result"]


# -------------- access pipewire stream to get frames -------------------


class PipewireStream(threading.Thread):

    def __init__(self, node_serial):
        super().__init__()
        self.width, self.height = 0, 0
        self.loop = None
        self.node_serial = node_serial
        self.video_format: str | None = None
        self.curr_frame = None

    def stop_loop(self):
        pipewire_util.stop_stream()

    def run(self) -> None:
        self.video_format = pipewire_util.start_stream(str(self.node_serial)).upper()
        logger.info("Stream video format: %s", self.video_format)


# --------- function called from util.screenshot --------------

screencast = ScreenCast(restore_token=None)
screenshot = ScreenShot()
pipewire_stream = None

def capture_screenshot(save_path: os.PathLike | str | None = None, win = None, screen_region: tuple | None = None, img_format: str = "WebP", max_resolution: str = "1080p"):
    container = save_path or BytesIO()

    if pipewire_stream is None and screenshot.available:
        img = screenshot.grab()
    elif screencast.available:
        # construct Image from the data obtained using pipewire
        # TODO: get format from pipewire
        curr_frame = pipewire_util.get_curr_frame()

        if not curr_frame["data"]:
            logger.debug("No Frame available")
            return None

        stream_format = pipewire_stream.video_format or "BGRX"  # ty: ignore[missing-union-attribute]

        img = Image.frombytes(
            "RGB",
            (curr_frame["width"], curr_frame["height"]),
            curr_frame["data"],
            "raw",
            stream_format
        )
    else:
        return None

    if screen_region:  # noqa: SIM108
        img = img.crop(screen_region)
    else:
        # crop blackspace
        img = img.crop(img.getbbox())

    # resize based on max_resolution
    if max_resolution in resolutions:
        width, height = img.size
        resolution_limit = resolutions[max_resolution]
        if width*height > resolution_limit:
            aspect_ratio = width/height
            height = int(sqrt(resolution_limit/aspect_ratio))
            width = int(aspect_ratio * height)
            img.resize((width, height))

    img.save(container, format=img_format)
    return container

def set_sources():
    if not screencast.available:
        # TODO: inform user
        return
    if screencast.session_open:
        # TODO: inform user
        return
    screencast.restore_token["WINDOW"] = None
    screencast.new_session()
    screencast.close_session()

def start_screencapture(src_type: str = "WINDOW"):
    global pipewire_stream  # noqa: PLW0603

    if not screencast.available:
        # TODO: inform user
        return

    screencast.new_session(src_type)
    obj_serial = pipewire_util.get_obj_serial(screencast.node_id)
    pipewire_stream = PipewireStream(obj_serial)
    pipewire_stream.start()
    logger.info("Screencapture started")

def stop_screencapture():
    global pipewire_stream  # noqa: PLW0603

    if pipewire_stream is None:
        return

    pipewire_stream.stop_loop()
    pipewire_stream.join()
    pipewire_stream = None
    screencast.close_session()
    logger.info("Screencapture stopped")
