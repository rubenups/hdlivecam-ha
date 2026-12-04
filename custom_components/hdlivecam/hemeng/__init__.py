"""Local client for the Hemeng / Huiyun cameras of the HDlivecam app (no cloud).

Standalone (standard library only), so it can also be used outside Home Assistant.
"""

from .camera import Camera, MediaHub
from .discovery import local_networks, networks_around, probe, sweep
from .protocol import Announce
from .rtsp import RtspServer
from .session import AuthError, CameraError, CameraNotFound, CommandTimeout, Credentials, Session
from .status import summarize

__all__ = [
    "Announce",
    "AuthError",
    "Camera",
    "CameraError",
    "CameraNotFound",
    "CommandTimeout",
    "Credentials",
    "MediaHub",
    "RtspServer",
    "Session",
    "local_networks",
    "networks_around",
    "probe",
    "summarize",
    "sweep",
]
