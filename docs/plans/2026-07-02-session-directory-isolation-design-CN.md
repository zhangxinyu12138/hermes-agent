# 会话目录隔离设计

## 状态

已提议

## 问题

使用 `/v1/chat/completions` API 时，所有工具（文件操作、终端、execute_code）都有权访问整个文件系统。会话之间没有隔离——在一个会话中调用的工具可以读取/写入系统上任何位置的文件。

## 目标

自动将所有会话作用域的工具限制在从 `session_id` 派生的会话特定目录内操作。这提供：

1. **安全性**：防止跨会话文件访问
2. **隔离**：每个会话都有自己的沙盒目录
3. **透明性**：客户端无需 API 更改

## 设计

### 会话目录路径

```
$HERMES_HOME/sessions/{session_id}/
```

- `HERMES_HOME` 是配置感知型的（通过 `get_hermes_home()`）
- `session_id` 来自 `X-Hermes-Session-Id` 头或从对话指纹自动派生
- 目录在第一次文件操作时自动创建

### 架构

```
POST /v1/chat/completions
        ↓
session_id 已可用（来自头或派生）
        ↓
自动生成 session_dir = $HERMES_HOME/sessions/{session_id}/
        ↓
set_session_vars(session_dir=session_dir)
        ↓
handle_function_call() 检查工具名称和参数
        ↓
┌─ terminal/execute_code → 注入 cwd=session_dir
├─ 文件工具 (read_file/write_file/patch/search_files) → 检查路径前缀
└─ 其他工具 → 无限制
```

### 实现细节

#### 1. 会话目录的 ContextVar (`gateway/session_context.py`)

添加 `SESSION_DIR` ContextVar 和辅助函数：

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

#### 2. 统一工具拦截 (`model_tools.py`)

在 `handle_function_call()` 中，解析参数后：

```python
def handle_function_call(function_name, function_args, task_id=None):
    session_dir = get_session_dir()

    if session_dir and _is_session_scoped_tool(function_name):
        function_args = _restrict_tool_to_session_dir(
            function_name, function_args, session_dir
        )
```

其中：

- `_is_session_scoped_tool()` 对以下工具返回 `True`：`terminal`、`execute_code`、`read_file`、`write_file`、`patch`、`search_files`、`read_multiple_files`、`insert_content_at_line`、`apply_diff`

- `_restrict_tool_to_session_dir()`：
  - 对于 `terminal`/`execute_code`：注入 `cwd=session_dir`
  - 对于文件工具：检查 `path.startswith(session_dir)`，如果不满足则用 `PermissionError` 拒绝

#### 3. 会话目录设置 (`gateway/platforms/api_server.py`)

在创建代理之前的 `_run_agent()` 中：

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

### 工具分类

#### 终端工具（cwd 注入）
- `terminal`
- `execute_code`

#### 文件工具（路径前缀检查）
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

#### 其他工具（无限制）
- `web_search`、`browser_navigate`、`delegate_task`、`memory` 等

### 错误处理

当文件工具尝试访问会话目录外的路径时：

```json
{
  "error": {
    "message": "Access denied: path '/etc/passwd' is outside session directory '/home/user/.hermes/sessions/ses_abc123/'",
    "type": "invalid_request_error",
    "code": "session_directory_violation"
  }
}
```

### 边缘情况

1. **无 session_id**：跳过限制（无上下文，行为与之前相同）
2. **相对路径**：在检查前缀之前解析为绝对路径
3. **符号链接**：检查解析后的路径，而不是符号链接本身
4. **目录遍历攻击**：在检查之前规范化 `../` 组件

## 需要修改的文件

1. `gateway/session_context.py` - 添加 SESSION_DIR ContextVar
2. `gateway/platforms/api_server.py` - 在 `_run_agent()` 中生成并设置 session_dir
3. `model_tools.py` - 在 `handle_function_call()` 中添加会话目录限制逻辑

## 测试

1. 文件工具访问会话目录内的文件 → 允许
2. 文件工具访问会话目录外的文件 → 拒绝
3. 终端工具 → cwd 设置为会话目录
4. Execute_code 工具 → cwd 设置为会话目录
5. 非文件/终端工具 → 正常工作
6. 无 session_id 的请求 → 无限制

## 向后兼容性

- 如果未提供 `session_id`（匿名请求），则不应用限制
- 现有 API 客户端无需更改
- 对于非会话限制模式，保留所有现有功能