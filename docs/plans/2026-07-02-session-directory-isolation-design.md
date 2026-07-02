# Session Directory Isolation Design

## Status

Proposed

## Problem

When using the `/v1/chat/completions` API, all tools (file operations, terminal, execute_code) have access to the entire filesystem. There is no isolation between sessions - a tool called in one session can read/write files anywhere on the system.

## Goal

Automatically restrict all session-scoped tools to operate within a session-specific directory, derived from `session_id`. This provides:

1. **Security**: Prevent cross-session file access
2. **Isolation**: Each session has its own sandboxed directory
3. **Transparency**: No API changes required for clients

## Design

### Session Directory Path

```
$HERMES_HOME/sessions/{session_id}/
```

- `HERMES_HOME` is profile-aware (via `get_hermes_home()`)
- `session_id` comes from `X-Hermes-Session-Id` header or auto-derived from conversation fingerprint
- Directory is auto-created on first file operation

### Architecture

```
POST /v1/chat/completions
        ↓
session_id already available (from header or derivation)
        ↓
auto-generate session_dir = $HERMES_HOME/sessions/{session_id}/
        ↓
set_session_vars(session_dir=session_dir)
        ↓
handle_function_call() inspects tool name + args
        ↓
┌─ terminal/execute_code → inject cwd=session_dir
├─ file tools (read_file/write_file/patch/search_files) → check path prefix
└─ other tools → no restriction
```

### Implementation Details

#### 1. ContextVar for Session Directory (`gateway/session_context.py`)

Add `SESSION_DIR` ContextVar and helper functions:

```python
_SESSION_DIR: ContextVar = ContextVar("HERMES_SESSION_DIR", default=_UNSET)

def set_session_dir(session_dir: str) -> None:
    _SESSION_DIR.set(session_dir)

def get_session_dir() -> str:
    value = _SESSION_DIR.get()
    if value is _UNSET:
        return ""
    return value
```

#### 2. Unified Tool Interception (`model_tools.py`)

In `handle_function_call()`, after parsing arguments:

```python
def handle_function_call(function_name, function_args, task_id=None):
    session_dir = get_session_dir()

    if session_dir and _is_session_scoped_tool(function_name):
        function_args = _restrict_tool_to_session_dir(
            function_name, function_args, session_dir
        )
```

Where:

- `_is_session_scoped_tool()` returns `True` for: `terminal`, `execute_code`, `read_file`, `write_file`, `patch`, `search_files`, `read_multiple_files`, `insert_content_at_line`, `apply_diff`

- `_restrict_tool_to_session_dir()`:
  - For `terminal`/`execute_code`: inject `cwd=session_dir`
  - For file tools: check `path.startswith(session_dir)`, reject with `PermissionError` if not

#### 3. Session Directory Setup (`gateway/platforms/api_server.py`)

In `_run_agent()` before creating agent:

```python
def _run_agent(...):
    def _run():
        # Auto-generate session directory
        from hermes_constants import get_hermes_home
        import os

        session_dir = ""
        if session_id:
            session_dir = str(get_hermes_home() / "sessions" / session_id)
            os.makedirs(session_dir, exist_ok=True)

        # Set context variable
        set_session_dir(session_dir)
        set_session_vars(session_dir=session_dir, ...)
```

### Tool Classification

#### Terminal Tools (cwd injection)
- `terminal`
- `execute_code`

#### File Tools (path prefix check)
- `read_file`
- `write_file`
- `patch`
- `search_files`
- `read_multiple_files`
- `insert_content_at_line`
- `apply_diff`
- `move_file`
- `remove_file`
- `make_directory`

#### Other Tools (no restriction)
- `web_search`, `browser_navigate`, `delegate_task`, `memory`, etc.

### Error Handling

When a file tool attempts to access path outside session directory:

```json
{
  "error": {
    "message": "Access denied: path '/etc/passwd' is outside session directory '/home/user/.hermes/sessions/ses_abc123/'",
    "type": "invalid_request_error",
    "code": "session_directory_violation"
  }
}
```

### Edge Cases

1. **No session_id**: Skip restriction (no context, behave as before)
2. **Relative paths**: Resolve to absolute before checking prefix
3. **Symbolic links**: Check resolved path, not the symlink itself
4. **Directory traversal attacks**: Normalize `../` components before check

## Files to Modify

1. `gateway/session_context.py` - Add SESSION_DIR ContextVar
2. `gateway/platforms/api_server.py` - Generate and set session_dir in `_run_agent()`
3. `model_tools.py` - Add session directory restriction logic in `handle_function_call()`

## Testing

1. File tool accessing file inside session directory → allowed
2. File tool accessing file outside session directory → rejected
3. Terminal tool → cwd set to session directory
4. Execute_code tool → cwd set to session directory
5. Non-file/terminal tools → work normally
6. Request without session_id → no restriction

## Backward Compatibility

- If `session_id` is not provided (anonymous request), no restriction is applied
- Existing API clients require no changes
- All existing functionality preserved for non-session-restricted mode