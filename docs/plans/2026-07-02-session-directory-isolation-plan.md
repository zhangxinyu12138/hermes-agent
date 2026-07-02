# Session Directory Isolation Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Automatically restrict all session-scoped tools to operate within a session-specific directory, derived from `session_id`.

**Architecture:** Add `SESSION_DIR` ContextVar in `session_context.py`, auto-generate session directory in `api_server.py`, and intercept all file/terminal tools in `model_tools.py` to enforce the restriction.

**Tech Stack:** Python contextvars, pathlib.Path

---

## Task 1: Add SESSION_DIR ContextVar

**Files:**
- Modify: `gateway/session_context.py:51-106`

**Step 1: Read current session_context.py structure**

Run: `head -120 gateway/session_context.py`

**Step 2: Add SESSION_DIR ContextVar after existing vars**

In `gateway/session_context.py`, after line 64 (`_SESSION_ASYNC_DELIVERY`):

```python
# Session-scoped working directory for tool restriction
_SESSION_DIR: ContextVar = ContextVar("HERMES_SESSION_DIR", default=_UNSET)
```

**Step 3: Add SESSION_DIR to _VAR_MAP**

After line 106 (before `_VAR_MAP` closing brace), add:

```python
    "HERMES_SESSION_DIR": _SESSION_DIR,
```

**Step 4: Add get_session_dir() function**

After `set_session_vars()` function (~line 172), add:

```python
def get_session_dir() -> str:
    """Get the session directory for file/terminal tool restriction.

    Returns empty string if no session directory is set.
    """
    value = _SESSION_DIR.get()
    if value is _UNSET:
        return ""
    return value
```

**Step 5: Modify set_session_vars() signature and body**

Add `session_dir: str = ""` parameter to `set_session_vars()` and add:

```python
    if session_dir:
        _SESSION_DIR.set(session_dir)
```

**Step 6: Modify clear_session_vars() to reset SESSION_DIR**

Add to the `var.set("")` loop or add separate:

```python
    _SESSION_DIR.set("")
```

**Step 7: Run tests to verify no breakage**

Run: `python -m pytest tests/gateway/test_session_context.py -q --no-isolate`
Expected: PASS

**Step 8: Commit**

```bash
git add gateway/session_context.py
git commit -m "feat: add SESSION_DIR ContextVar for session directory isolation"
```

---

## Task 2: Generate session_dir in api_server.py

**Files:**
- Modify: `gateway/platforms/api_server.py:3744-3816`

**Step 1: Read _run_agent() implementation**

Run: `sed -n '3744,3820p' gateway/platforms/api_server.py`

**Step 2: Add session directory generation logic**

In `_run_agent()` inside `_run()`, before agent creation (around line 3773), add:

```python
def _run():
    from gateway.session_context import clear_session_vars, set_session_dir, set_session_vars
    from hermes_constants import get_hermes_home

    # Auto-generate session directory from session_id
    session_dir = ""
    if session_id:
        session_dir = str(get_hermes_home() / "sessions" / session_id)
        import os
        os.makedirs(session_dir, exist_ok=True)

    tokens = self._bind_api_server_session(
        chat_id=session_id or "",
        session_key=gateway_session_key or session_id or "",
        session_id=session_id or "",
        session_dir=session_dir,  # NEW: pass session_dir
    )
```

**Step 3: Update _bind_api_server_session signature**

Check current signature at ~line 3713, add `session_dir` parameter if not present:

```python
def _bind_api_server_session(
    *,
    chat_id: str = "",
    session_key: str = "",
    session_id: str = "",
    session_dir: str = "",  # NEW
) -> list:
```

**Step 4: Pass session_dir to set_session_vars()**

In `_bind_api_server_session()` body (~line 3736), update `set_session_vars()` call:

```python
    return set_session_vars(
        platform="api_server",
        chat_id=chat_id,
        session_key=session_key,
        session_id=session_id,
        async_delivery=False,
        session_dir=session_dir,  # NEW
    )
```

**Step 5: Verify syntax**

Run: `python -m py_compile gateway/platforms/api_server.py`
Expected: No output (success)

**Step 6: Commit**

```bash
git add gateway/platforms/api_server.py
git commit -m "feat(api_server): auto-generate session directory from session_id"
```

---

## Task 3: Add session directory restriction in model_tools.py

**Files:**
- Modify: `model_tools.py`

**Step 1: Read handle_function_call() signature and beginning**

Run: `grep -n "def handle_function_call" model_tools.py`
Run: `sed -n '<line>,<line+50>p' model_tools.py` (use actual line from grep)

**Step 2: Add import for get_session_dir**

Add to imports section:

```python
from gateway.session_context import get_session_dir
```

**Step 3: Define tool classification helper functions**

Add after imports, before `handle_function_call()`:

```python
def _is_session_scoped_tool(tool_name: str) -> bool:
    """Check if tool operates on filesystem and needs session directory restriction."""
    session_scoped = {
        "terminal", "execute_code",
        "read_file", "write_file", "patch", "search_files",
        "read_multiple_files", "insert_content_at_line", "apply_diff",
        "move_file", "remove_file", "make_directory",
    }
    return tool_name in session_scoped


def _check_path_in_session_dir(path: str, session_dir: str) -> str:
    """Validate that path is within session directory.

    Returns resolved absolute path if valid.
    Raises PermissionError if path escapes session directory.
    """
    import os
    from pathlib import Path

    if not session_dir:
        return path

    abs_path = str(Path(path).resolve())
    abs_session_dir = str(Path(session_dir).resolve())

    if not abs_path.startswith(abs_session_dir + os.sep) and abs_path != abs_session_dir:
        raise PermissionError(
            f"Access denied: path '{path}' is outside session directory '{session_dir}'"
        )
    return path


def _inject_cwd_if_missing(args: dict, session_dir: str) -> dict:
    """Inject cwd=session_dir for terminal tools if not already set."""
    if "cwd" not in args or not args["cwd"]:
        args = dict(args)
        args["cwd"] = session_dir
    return args


def _restrict_tool_args(tool_name: str, args: dict, session_dir: str) -> dict:
    """Restrict tool arguments to session directory."""
    if tool_name in ("terminal", "execute_code"):
        return _inject_cwd_if_missing(args, session_dir)

    # File tools: check path parameter
    path_params = ("path", "file_path", "target", "filepath")
    for param in path_params:
        if param in args and args[param]:
            args = dict(args)
            args[param] = _check_path_in_session_dir(args[param], session_dir)

    return args
```

**Step 4: Modify handle_function_call() to apply restriction**

At the beginning of `handle_function_call()`, after parsing arguments, add:

```python
def handle_function_call(function_name, function_args, task_id=None):
    # ... existing code ...

    function_args = function_args or {}

    # Apply session directory restriction
    session_dir = get_session_dir()
    if session_dir and _is_session_scoped_tool(function_name):
        try:
            function_args = _restrict_tool_args(function_name, function_args, session_dir)
        except PermissionError as e:
            return json.dumps({
                "error": str(e),
                "type": "permission_error",
                "code": "session_directory_violation"
            })

    # ... rest of existing code ...
```

**Step 5: Verify syntax**

Run: `python -m py_compile model_tools.py`
Expected: No output (success)

**Step 6: Commit**

```bash
git add model_tools.py
git commit -m "feat(model_tools): add session directory restriction for file/terminal tools"
```

---

## Task 4: Write tests

**Files:**
- Create: `tests/model_tools/test_session_directory_restriction.py`

**Step 1: Create test file**

```python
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
        # Create temp session dir and temp file inside
        with tempfile.TemporaryDirectory() as tmpdir:
            session_dir = Path(tmpdir) / "sessions" / "test_session"
            session_dir.mkdir(parents=True)
            test_file = session_dir / "test.txt"
            test_file.write_text("hello")

            with patch("gateway.session_context.get_session_dir", return_value=str(session_dir)):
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

            with patch("gateway.session_context.get_session_dir", return_value=str(session_dir)):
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
            explicit_cwd = "/explicit/cwd"

            from model_tools import _inject_cwd_if_missing
            args = {"cwd": explicit_cwd}
            result = _inject_cwd_if_missing(args, str(session_dir))
            assert result["cwd"] == explicit_cwd

    def test_session_scoped_tools_classification(self):
        """Verify tool classification."""
        from model_tools import _is_session_scoped_tool

        # Terminal tools
        assert _is_session_scoped_tool("terminal")
        assert _is_session_scoped_tool("execute_code")

        # File tools
        assert _is_session_scoped_tool("read_file")
        assert _is_session_scoped_tool("write_file")
        assert _is_session_scoped_tool("patch")
        assert _is_session_scoped_tool("search_files")

        # Non-scoped tools
        assert not _is_session_scoped_tool("web_search")
        assert not _is_session_scoped_tool("delegate_task")
        assert not _is_session_scoped_tool("memory")

    def test_empty_session_dir_no_restriction(self):
        """When session_dir is empty, no restriction should apply."""
        from model_tools import _check_path_in_session_dir

        # Should not raise, just return path as-is
        result = _check_path_in_session_dir("/any/path", "")
        assert result == "/any/path"
```

**Step 2: Run tests**

Run: `python -m pytest tests/model_tools/test_session_directory_restriction.py -v --no-isolate`
Expected: All tests PASS

**Step 3: Commit**

```bash
git add tests/model_tools/test_session_directory_restriction.py
git commit -m "test: add session directory restriction tests"
```

---

## Task 5: Integration test with api_server

**Files:**
- Create: `tests/gateway/test_api_server_session_dir.py`

**Step 1: Create integration test**

```python
"""Integration tests for session directory in api_server."""

import pytest
import json
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch


class TestApiServerSessionDir:
    """Test that api_server generates and uses session directories."""

    def test_session_dir_auto_generated(self, tmp_path):
        """Verify session_dir is generated from session_id."""
        # This tests the logic in _run_agent
        session_id = "test_session_123"
        from hermes_constants import get_hermes_home

        # Simulate what _run_agent does
        with patch("hermes_constants.get_hermes_home", return_value=tmp_path / ".hermes"):
            from gateway.session_context import set_session_vars
            import os

            session_dir = str(tmp_path / ".hermes" / "sessions" / session_id)
            os.makedirs(session_dir, exist_ok=True)

            tokens = set_session_vars(
                platform="api_server",
                session_id=session_id,
                session_dir=session_dir,
            )

            from gateway.session_context import get_session_dir
            assert get_session_dir() == session_dir
```

**Step 2: Run tests**

Run: `python -m pytest tests/gateway/test_api_server_session_dir.py -v --no-isolate`
Expected: All tests PASS

**Step 3: Commit**

```bash
git add tests/gateway/test_api_server_session_dir.py
git commit -m "test: add api_server session_dir integration tests"
```

---

## Task 6: Run full test suite

**Step 1: Run related tests**

Run: `scripts/run_tests.sh tests/model_tools/ tests/gateway/test_session_context.py tests/gateway/test_api_server.py -q`

Expected: PASS (or existing failures that are unrelated)

**Step 2: Run lint/typecheck if available**

Check for lint command in `package.json` or `pyproject.toml`:
Run: `grep -E "lint|typecheck" pyproject.toml | head -10`

If available, run appropriate command.

---

## Summary of Changes

| File | Change |
|------|--------|
| `gateway/session_context.py` | +SESSION_DIR ContextVar, +get_session_dir(), +session_dir param |
| `gateway/platforms/api_server.py` | Auto-generate session_dir in _run_agent(), pass to _bind_api_server_session() |
| `model_tools.py` | +_is_session_scoped_tool(), +_check_path_in_session_dir(), +_inject_cwd_if_missing(), +_restrict_tool_args(), +restriction in handle_function_call() |
| `tests/model_tools/test_session_directory_restriction.py` | Unit tests for restriction logic |
| `tests/gateway/test_api_server_session_dir.py` | Integration test for session_dir generation |

---

**Plan complete and saved to `docs/plans/2026-07-02-session-directory-isolation-plan.md`**

Two execution options:

**1. Subagent-Driven (this session)** - I dispatch fresh subagent per task, review between tasks, fast iteration

**2. Parallel Session (separate)** - Open new session with executing-plans, batch execution with checkpoints

Which approach?