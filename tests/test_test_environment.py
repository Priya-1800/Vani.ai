"""Prove the canonical pytest configuration blocks external connections."""
import socket
import warnings

import pytest
from pytest_socket import SocketConnectBlockedError


def test_external_connections_are_blocked_before_any_api_request():
    # RFC 5737 documentation address; no AWS or other service is contacted.
    with socket.socket() as connection:
        connection.settimeout(0.01)
        with warnings.catch_warnings(record=True):
            with pytest.raises(SocketConnectBlockedError):
                connection.connect(("192.0.2.1", 443))
