"""Home Assistant test setup."""

import sys

if sys.platform == "win32":
    # The Windows event loop needs a TCP socket pair, which the HA test plugin
    # blocks; the camera is faked in these tests anyway.
    import pytest_socket

    pytest_socket.disable_socket = lambda *args, **kwargs: None
    pytest_socket.socket_allow_hosts = lambda *args, **kwargs: None
