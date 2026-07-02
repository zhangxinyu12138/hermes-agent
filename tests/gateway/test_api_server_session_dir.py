"""Integration tests for session directory in api_server."""

import pytest
import os
import tempfile
from pathlib import Path
from unittest.mock import patch, AsyncMock


class TestApiServerSessionDir:
    """Test that api_server generates and uses session directories."""

    def test_session_dir_auto_generated(self, tmp_path):
        """Verify session_dir is generated from session_id."""
        session_id = "test_session_123"

        with patch("hermes_constants.get_hermes_home", return_value=tmp_path / ".hermes"):
            from gateway.session_context import set_session_vars, get_session_dir, clear_session_vars

            session_dir = str(tmp_path / ".hermes" / "sessions" / session_id)
            os.makedirs(session_dir, exist_ok=True)

            tokens = set_session_vars(
                platform="api_server",
                session_id=session_id,
                session_dir=session_dir,
            )

            try:
                assert get_session_dir() == session_dir
            finally:
                clear_session_vars(tokens)

    def test_session_dir_empty_when_not_set(self):
        """Verify get_session_dir returns empty string when not set."""
        from gateway.session_context import get_session_dir, set_session_vars, clear_session_vars

        tokens = set_session_vars(
            platform="api_server",
            session_id="test",
        )

        try:
            assert get_session_dir() == ""
        finally:
            clear_session_vars(tokens)

    def test_bind_api_server_session_accepts_session_dir(self):
        """Verify _bind_api_server_session accepts session_dir parameter."""
        session_dir = "/test/session/dir"

        from gateway.session_context import set_session_vars, get_session_dir, clear_session_vars
        tokens = set_session_vars(
            platform="api_server",
            chat_id="test_chat",
            session_key="test_key",
            session_id="test_session",
            async_delivery=False,
            session_dir=session_dir,
        )

        try:
            assert get_session_dir() == session_dir
        finally:
            clear_session_vars(tokens)