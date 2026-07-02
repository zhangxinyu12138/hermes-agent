"""Tests for session directory isolation in model_tools."""

import pytest
from unittest.mock import patch
import os
import tempfile
from pathlib import Path


class TestSessionDirectoryRestriction:
    """Test session directory restriction for file and terminal tools."""

    def test_read_file_within_session_allowed(self):
        """read_file with path inside session directory should be allowed."""
        with tempfile.TemporaryDirectory() as tmpdir:
            session_dir = Path(tmpdir) / "sessions" / "test_session"
            session_dir.mkdir(parents=True)
            test_file = session_dir / "test.txt"
            test_file.write_text("hello")

            from model_tools import _check_path_in_session_dir
            result = _check_path_in_session_dir(str(test_file), str(session_dir))
            assert result == str(test_file)

    def test_read_file_outside_session_denied(self):
        """read_file with path outside session directory should raise PermissionError."""
        with tempfile.TemporaryDirectory() as tmpdir:
            session_dir = Path(tmpdir) / "sessions" / "test_session"
            session_dir.mkdir(parents=True)
            outside_file = Path(tmpdir) / "outside.txt"
            outside_file.write_text("secret")

            from model_tools import _check_path_in_session_dir
            with pytest.raises(PermissionError, match="Access denied"):
                _check_path_in_session_dir(str(outside_file), str(session_dir))

    def test_terminal_injects_cwd(self):
        """terminal tool should get cwd injected from session_dir."""
        with tempfile.TemporaryDirectory() as tmpdir:
            session_dir = Path(tmpdir) / "sessions" / "test_session"
            session_dir.mkdir(parents=True)

            from model_tools import _inject_cwd_if_missing
            args = {}
            result = _inject_cwd_if_missing(args, str(session_dir))
            assert result["cwd"] == str(session_dir)

    def test_terminal_preserves_explicit_cwd(self):
        """terminal tool with explicit cwd should not be overridden."""
        with tempfile.TemporaryDirectory() as tmpdir:
            session_dir = Path(tmpdir) / "sessions" / "test_session"
            session_dir.mkdir(parents=True)
            explicit_cwd = "/explicit/cwd"

            from model_tools import _inject_cwd_if_missing
            args = {"cwd": explicit_cwd}
            result = _inject_cwd_if_missing(args, str(session_dir))
            assert result["cwd"] == explicit_cwd

    def test_session_scoped_tools_classification(self):
        """Verify tool classification."""
        from model_tools import _is_session_scoped_tool

        assert _is_session_scoped_tool("terminal")
        assert _is_session_scoped_tool("execute_code")
        assert _is_session_scoped_tool("read_file")
        assert _is_session_scoped_tool("write_file")
        assert _is_session_scoped_tool("patch")
        assert _is_session_scoped_tool("search_files")

        assert not _is_session_scoped_tool("web_search")
        assert not _is_session_scoped_tool("delegate_task")
        assert not _is_session_scoped_tool("memory")

    def test_empty_session_dir_no_restriction(self):
        """When session_dir is empty, no restriction should apply."""
        from model_tools import _check_path_in_session_dir

        result = _check_path_in_session_dir("/any/path", "")
        assert result == "/any/path"