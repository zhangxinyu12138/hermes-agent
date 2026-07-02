# 会话目录隔离实现计划

> **给 Claude：** 必需的子技能：使用 superpowers:executing-plans 按任务逐步实现此计划。

**目标：** 自动将所有会话作用域的工具限制在从 `session_id` 派生的会话特定目录内操作。

**架构：** 在 `session_context.py` 中添加 `SESSION_DIR` ContextVar，在 `api_server.py` 中自动生成会话目录，并在 `model_tools.py` 中拦截所有文件/终端工具以强制执行限制。

**技术栈：** Python contextvars, pathlib.Path

---

## 任务 1：添加 SESSION_DIR ContextVar

**文件：**
- 修改：`gateway/session_context.py:51-106`

**步骤 1：读取当前 session_context.py 结构**

运行：`head -120 gateway/session_context.py`

**步骤 2：在现有变量后添加 SESSION_DIR ContextVar**

在 `gateway/session_context.py` 第 64 行（`_SESSION_ASYNC_DELIVERY`）之后：

```python
# Session-scoped working directory for tool restriction
_SESSION_DIR: ContextVar = ContextVar("HERMES_SESSION_DIR", default=_UNSET)
```

**步骤 3：将 SESSION_DIR 添加到 _VAR_MAP**

在第 106 行之后（`_VAR_MAP` 右花括号之前），添加：

```python
    "HERMES_SESSION_DIR": _SESSION_DIR,
```

**步骤 4：添加 get_session_dir() 函数**

在 `set_session_vars()` 函数之后（约第 172 行），添加：

```python
def get_session_dir() -> str:
    """获取文件/终端工具限制的会话目录。

    如果未设置会话目录则返回空字符串。
    """
    value = _SESSION_DIR.get()
    if value is _UNSET:
        return ""
    return value
```

**步骤 5：修改 set_session_vars() 签名和主体**

向 `set_session_vars()` 添加 `session_dir: str = ""` 参数，并添加：

```python
    if session_dir:
        _SESSION_DIR.set(session_dir)
```

**步骤 6：修改 clear_session_vars() 以重置 SESSION_DIR**

添加到 `var.set("")` 循环中或单独添加：

```python
    _SESSION_DIR.set("")
```

**步骤 7：运行测试验证没有破坏**

运行：`python -m pytest tests/gateway/test_session_context.py -q --no-isolate`
预期结果：PASS

**步骤 8：提交**

```bash
git add gateway/session_context.py
git commit -m "feat: add SESSION_DIR ContextVar for session directory isolation"
```

---

## 任务 2：在 api_server.py 中生成 session_dir

**文件：**
- 修改：`gateway/platforms/api_server.py:3744-3816`

**步骤 1：读取 _run_agent() 实现**

运行：`sed -n '3744,3820p' gateway/platforms/api_server.py`

**步骤 2：添加会话目录生成逻辑**

在 `_run()` 内 `_run_agent()` 中，在代理创建之前（约第 3773 行），添加：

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

**步骤 3：更新 _bind_api_server_session 签名**

检查约第 3713 行的当前签名，如不存在则添加 `session_dir` 参数：

```python
def _bind_api_server_session(
    *,
    chat_id: str = "",
    session_key: str = "",
    session_id: str = "",
    session_dir: str = "",  # NEW
) -> list:
```

**步骤 4：将 session_dir 传递给 set_session_vars()**

在 `_bind_api_server_session()` 主体中（约第 3736 行），更新 `set_session_vars()` 调用：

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

**步骤 5：验证语法**

运行：`python -m py_compile gateway/platforms/api_server.py`
预期结果：无输出（成功）

**步骤 6：提交**

```bash
git add gateway/platforms/api_server.py
git commit -m "feat(api_server): auto-generate session directory from session_id"
```

---

## 任务 3：在 model_tools.py 中添加会话目录限制

**文件：**
- 修改：`model_tools.py`

**步骤 1：读取 handle_function_call() 签名和开头**

运行：`grep -n "def handle_function_call" model_tools.py`
运行：`sed -n '<line>,<line+50>p' model_tools.py`（使用 grep 返回的实际行号）

**步骤 2：添加 get_session_dir 导入**

添加到导入部分：

```python
from gateway.session_context import get_session_dir
```

**步骤 3：定义工具分类辅助函数**

在导入之后、`handle_function_call()` 之前添加：

```python
def _is_session_scoped_tool(tool_name: str) -> bool:
    """检查工具是否操作文件系统并需要会话目录限制。"""
    session_scoped = {
        "terminal", "execute_code",
        "read_file", "write_file", "patch", "search_files",
        "read_multiple_files", "insert_content_at_line", "apply_diff",
        "move_file", "remove_file", "make_directory",
    }
    return tool_name in session_scoped


def _check_path_in_session_dir(path: str, session_dir: str) -> str:
    """验证路径在会话目录内。

    如果有效则返回解析后的绝对路径。
    如果路径超出会话目录则抛出 PermissionError。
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
    """如果终端工具未设置 cwd，则从 session_dir 注入。"""
    if "cwd" not in args or not args["cwd"]:
        args = dict(args)
        args["cwd"] = session_dir
    return args


def _restrict_tool_args(tool_name: str, args: dict, session_dir: str) -> dict:
    """将工具参数限制在会话目录内。"""
    if tool_name in ("terminal", "execute_code"):
        return _inject_cwd_if_missing(args, session_dir)

    # 文件工具：检查 path 参数
    path_params = ("path", "file_path", "target", "filepath")
    for param in path_params:
        if param in args and args[param]:
            args = dict(args)
            args[param] = _check_path_in_session_dir(args[param], session_dir)

    return args
```

**步骤 4：修改 handle_function_call() 以应用限制**

在 `handle_function_call()` 开头，解析参数之后添加：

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

**步骤 5：验证语法**

运行：`python -m py_compile model_tools.py`
预期结果：无输出（成功）

**步骤 6：提交**

```bash
git add model_tools.py
git commit -m "feat(model_tools): add session directory restriction for file/terminal tools"
```

---

## 任务 4：编写测试

**文件：**
- 创建：`tests/model_tools/test_session_directory_restriction.py`

**步骤 1：创建测试文件**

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

**步骤 2：运行测试**

运行：`python -m pytest tests/model_tools/test_session_directory_restriction.py -v --no-isolate`
预期结果：所有测试 PASS

**步骤 3：提交**

```bash
git add tests/model_tools/test_session_directory_restriction.py
git commit -m "test: add session directory restriction tests"
```

---

## 任务 5：与 api_server 的集成测试

**文件：**
- 创建：`tests/gateway/test_api_server_session_dir.py`

**步骤 1：创建集成测试**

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

**步骤 2：运行测试**

运行：`python -m pytest tests/gateway/test_api_server_session_dir.py -v --no-isolate`
预期结果：所有测试 PASS

**步骤 3：提交**

```bash
git add tests/gateway/test_api_server_session_dir.py
git commit -m "test: add api_server session_dir integration tests"
```

---

## 任务 6：运行完整测试套件

**步骤 1：运行相关测试**

运行：`scripts/run_tests.sh tests/model_tools/ tests/gateway/test_session_context.py tests/gateway/test_api_server.py -q`

预期结果：PASS（或不相关的不存在失败）

**步骤 2：如果可用，运行 lint/typecheck**

检查 `package.json` 或 `pyproject.toml` 中的 lint 命令：
运行：`grep -E "lint|typecheck" pyproject.toml | head -10`

如果可用，运行适当的命令。

---

## 变更摘要

| 文件 | 变更 |
|------|--------|
| `gateway/session_context.py` | +SESSION_DIR ContextVar, +get_session_dir(), +session_dir 参数 |
| `gateway/platforms/api_server.py` | 在 _run_agent() 中自动生成 session_dir，传递给 _bind_api_server_session() |
| `model_tools.py` | +_is_session_scoped_tool(), +_check_path_in_session_dir(), +_inject_cwd_if_missing(), +_restrict_tool_args(), +handle_function_call() 中的限制 |
| `tests/model_tools/test_session_directory_restriction.py` | 限制逻辑的单元测试 |
| `tests/gateway/test_api_server_session_dir.py` | session_dir 生成的集成测试 |

---

**计划已完成并保存到 `docs/plans/2026-07-02-session-directory-isolation-plan.md`**

两种执行选项：

**1. 子代理驱动（当前会话）** - 我按任务调度新的子代理，在任务之间进行审查，快速迭代

**2. 并行会话（独立）** - 使用 executing-plans 打开新会话，批量执行并有检查点

选择哪种方法？