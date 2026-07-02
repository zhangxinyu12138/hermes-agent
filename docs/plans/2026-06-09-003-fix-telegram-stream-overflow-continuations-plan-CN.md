---
title: "fix: 防止 Telegram 流式回复在第一个溢出块后结束"
status: active
date: 2026-06-09
type: fix
target_repo: hermes-agent
origin: 用户报告的 Telegram 主题截图
---

# fix: 防止 Telegram 流式回复在第一个溢出块后结束

## 摘要

修复 Telegram 网关中的一个 bug，其中长的流式助手回复在第一个溢出块后在主题中显示为中途停止。报告的截图显示，长的 Hermes 响应在 `Nehemiah - Coding` Telegram 主题中结束于 `- The visible tool-call summary`，随后用户注意到上一条消息未完成对该 Telegram 主题的流式传输。

该计划针对流式编辑溢出路径，而非通用模型生成。已完成的助手响应必须要么通过所有延续消息完整到达 Telegram，要么为网关回退路径留下足够的状态来传递剩余内容，而不是在部分传递后将轮次标记为完成。

---

## 问题框架

Telegram 将消息文本限制为 4096 个 UTF-16 代码单元。Hermes 通过编辑消息来流式传输网关响应，当流式消息增长超过限制时，将溢出分割成额外的 Telegram 消息。适配器已有针对超大编辑的分割和传递路径，但部分延续失败契约很弱：如果块 1 编辑成功但后续延续失败，适配器仍可报告操作成功。流消费者可能会将最终响应标记为已传递，即使可见主题只包含第一部分。

这在 Telegram 论坛主题中尤为明显，因为长的最终响应可以分割在工具进度气泡下方，而缺失的延续看起来就像流式传输中途停止。

---

## 需求

- R1. 长的流式 Telegram 回复必须通过溢出块保留所有最终内容。
- R2. 如果在第一个溢出编辑落地后任何延续块失败，网关不得将最终响应标记为完全传递。
- R3. 延续块必须保持路由到与原始响应相同的 Telegram 主题/线程。
- R4. 修复必须避免在所有溢出块成功传递时重复发送完整答案。
- R5. 测试必须覆盖报告的失败形态：超过 Telegram 限制的最终流式回复，第一个编辑成功，延续失败，不得被视为完成。

---

## 关键技术决策

- 将溢出传递视为全有或全无完成。`_edit_overflow_split` 只应在每个计划的块都到达 Telegram 时返回成功的最终传递结果。部分传递是一种独特的下游代码可以恢复的结果。
- 通过 `SendResult.raw_response` 携带部分溢出元数据，而不是添加新的公共数据类字段，除非实现证明现有结果形状不足。流消费者已在适配器编辑后检查 `SendResult`，因此小的原始响应契约可以将更改限制在范围内。
- 让流消费者负责最终传递的真实性。适配器知道哪些块落地，但消费者拥有 `_final_response_sent`、`_final_content_delivered`、`_fallback_prefix` 和回退最终发送行为。
- 保持在 Telegram 适配器辅助函数内进行路由。延续发送应继续使用 `_thread_kwargs_for_send(...)` 以及元数据派生的 `message_thread_id` 和回复锚点，以保持论坛主题行为一致。

---

## 高级技术设计

```mermaid
sequenceDiagram
    participant C as GatewayStreamConsumer
    participant T as TelegramAdapter.edit_message
    participant B as Telegram Bot API

    C->>T: finalize/edit long accumulated response
    T->>B: edit original message with chunk 1
    loop remaining chunks
        T->>B: send continuation in same topic/thread
    end
    alt all chunks delivered
        T-->>C: success, last message id, continuation ids
        C->>C: mark final response delivered
    else any continuation failed
        T-->>C: partial overflow failure with delivered prefix metadata
        C->>C: do not mark final delivered
        C->>B: fallback sends missing tail or full final response safely
    end
```

---

## 实现单元

### U1. 为 Telegram 编辑分割添加部分溢出契约

**目标：** 使 `TelegramAdapter._edit_overflow_split` 区分完整的溢出传递和部分传递。

**需求：** R1, R2, R4

**依赖：** 无

**文件：**
- `gateway/platforms/telegram.py`
- `tests/gateway/test_telegram_send.py` 或已涵盖 `edit_message` 溢出行为的现有 Telegram 适配器测试模块

**方法：**
- 当每个块都传递成功时保持成功路径不变：返回 `SendResult(success=True, message_id=<last chunk>, continuation_message_ids=(...))`。
- 当第一个编辑后的延续失败时，返回明确指示部分传递而非普通成功的结果。优先使用 `success=False`、`retryable=True` 和 `raw_response` 元数据，如已传递块计数、总块计数、最后传递的消息 ID 和可见的已传递前缀。
- 保留日志记录，但不依赖日志作为唯一信号。调用方必须能够判断发生了部分传递。
- 确保第一个编辑的块和所有成功的延续块仍包含现有的 Markdown/纯文本回退行为。

**遵循的模式：**
- `TelegramAdapter.edit_message` 和 `_edit_overflow_split` 中的现有溢出处理。
- `gateway/platforms/base.py` 中现有的 `SendResult` 语义，特别是 `retryable`、`raw_response` 和 `continuation_message_ids`。

**测试场景：**
- 所有延续都成功的超大最终编辑返回成功、最后延续 ID 和所有延续 ID。
- 第一个延续发送失败的超大最终编辑返回部分溢出失败，不报告成功。
- 一个延续成功而后续延续失败的超大最终编辑在原始元数据中报告最后传递的延续 ID 和已传递计数。
- 延续 MarkdownV2 格式化失败仍会在被视为传递失败之前重试纯文本。

**验证：** 适配器测试证明完整的溢出保持成功，部分溢出可被调用方观察。

### U2. 教流消费者从部分溢出恢复

**目标：** 确保部分 Telegram 溢出不会设置 `_final_response_sent` 或 `_final_content_delivered`，除非完整响应到达用户。

**需求：** R1, R2, R4, R5

**依赖：** U1

**文件：**
- `gateway/stream_consumer.py`
- `tests/gateway/test_stream_consumer.py` 或专注于新的 `tests/gateway/test_stream_consumer_telegram_overflow.py`

**方法：**
- 在 `_send_or_edit` 中，当 `adapter.edit_message(...)` 返回部分溢出失败时，更新消费者状态以反映最后可见的前缀/消息，并为缺失内容进入回退传递。
- 避免将 `_already_sent` 视为最终传递。部分可见消息可以为真而最终传递为假。
- 如果可用，使用已传递的前缀元数据，以便 `_send_fallback_final(...)` 仅发送缺失的尾部。如果实现在 Markdown 格式化后认为前缀不可靠，优先将完整的最终响应作为新的回退消息发送，而不是静默丢弃尾部。
- 当适配器传递所有块时，保持 `continuation_message_ids` 的现有成功处理。

**遵循的模式：**
- `GatewayStreamConsumer._send_or_edit` 和 `_send_fallback_final` 中的现有回退模式。
- 围绕 `_final_response_sent`、`_final_content_delivered` 和 `_fallback_prefix` 的现有注释，用于先前的部分传递回归。

**测试场景：**
- 溢出并收到完整成功编辑分割的最终流式响应设置最终传递标志，不调用回退。
- 适配器报告部分溢出的最终流式响应不会立即设置最终传递标志。
- 部分溢出后，回退传递发送剩余尾部，然后仅在回退发送成功后才将最终内容标记为已传递。
- 如果回退传递也失败，消费者将最终传递保持为假，以便网关的非流式最终发送安全路径仍可运行。

**验证：** 流消费者测试通过模拟第一个块可见和延续失败来重现截图形态，然后断言最终答案未被抑制。

### U3. 为溢出和回退延续保留 Telegram 主题/线程路由

**目标：** 确保溢出恢复消息落在同一 Telegram 论坛主题或 DM 主题回退上下文中。

**需求：** R3

**依赖：** U1, U2

**文件：**
- `gateway/platforms/telegram.py`
- `gateway/stream_consumer.py`
- `tests/gateway/test_stream_consumer_thread_routing.py`
- 相关的 Telegram 适配器路由测试（如果现有覆盖更接近）

**方法：**
- 保持将 `metadata` 传递到每个溢出延续和回退发送。
- 在有效的地方保持回复锚点，但不要让缺失的回复锚点为普通论坛主题丢弃 `message_thread_id`。
- 对于私有 DM 主题回退元数据，保留适配器注释中记录的在更严格的锚点行为。

**遵循的模式：**
- `TelegramAdapter._thread_kwargs_for_send(...)`。
- 围绕 Telegram 主题恢复和流消费者线程路由的现有测试。

**测试场景：**
- 溢出延续包括论坛主题的 `message_thread_id`。
- `reply message not found` 后延续重试在允许时保持论坛主题路由。
- 部分溢出回退发送接收与原始流消费者传递的相同元数据。

**验证：** 线程路由断言检查模拟机器人调用并确认所有延续/回退消息携带预期的主题元数据。

### U4. 添加问题证据和 PR 正文可追溯性

**目标：** 使上游问题和 PR 清楚地追踪用户可见的 bug 和验证证据。

**需求：** R5

**依赖：** U1, U2, U3

**文件：**
- 通过 `gh issue create` 创建的 GitHub 问题正文
- 使用 `.github/PULL_REQUEST_TEMPLATE.md` 的 PR 正文

**方法：**
- 使用截图证据创建 GitHub 问题：`Nehemiah - Coding` Telegram 主题中的长消息停止于 `- The visible tool-call summary`，用户回复说上一条消息未完成对该 Telegram 主题的流式传输。
- 将受影响的组件引用为 Gateway，平台为 Telegram。
- 在 PR 正文中，用 `Fixes #...` 链接问题，描述分割传递契约更改，并包含截图或如果 GitHub 上传可用则附加它。
- 完全遵循 `CONTRIBUTING.md` 和仓库 PR 模板。

**遵循的模式：**
- `.github/ISSUE_TEMPLATE/bug_report.yml`
- `.github/PULL_REQUEST_TEMPLATE.md`

**测试场景：**
- 测试预期：无，这是跟踪器和 PR 文档工作。

**验证：** GitHub 问题存在，包含截图证据或明确的截图引用，PR 正文链接问题并列出运行的测试。

---

## 范围边界

### 范围内

- Telegram 流式响应溢出分割和恢复。
- 部分溢出传递的流消费者最终传递真实性。
- 溢出和回退延续发送的主题/线程元数据保留。
- 围绕适配器和流消费者行为的重点单元测试。

### 范围外

- 更改 `run_agent.py` 中的模型流式传输语义。
- 重做 Telegram 草稿流式传输，这是 DM 独有的，不是截图中的论坛主题路径。
- 更改 Discord、Slack、WhatsApp 或 Matrix 的一般平台消息分割，除非必须为 Telegram 修复纠正共享辅助函数。
- 更改工具进度显示设置或终端进度渲染。

### 推迟到后续工作

- 所有消息传递平台的网关传递完整性更广泛的可见性。
- 针对先前截断响应的用户面向重发/恢复命令。

---

## 风险与缓解

- 风险：回退恢复重复已可见的第一个块。缓解：在可靠的地方使用已传递的前缀元数据，并为无重复的完整成功行为添加测试。
- 风险：在丢弃无效回复锚点时保留论坛主题路由很容易回归。缓解：为 `message_thread_id` 和回复行为包含模拟机器人调用断言。
- 风险：MarkdownV2 格式化可以改变可见/原始前缀比较。缓解：保持回退保守；重复内容比静默丢失内容好，但测试应保持公共路径仅尾部。

---

## 来源与研究

- 用户提供的截图位于 `/root/.hermes/image_cache/img_f664e68f6ddf.jpg`。
- `gateway/stream_consumer.py` 流式编辑、溢出、回退和最终传递状态处理。
- `gateway/platforms/telegram.py` Telegram 发送/编辑溢出分割和主题路由辅助函数。
- `gateway/platforms/base.py` `SendResult` 契约和共享消息分块辅助函数。
- `tests/gateway/test_stream_consumer.py`、`tests/gateway/test_stream_consumer_thread_routing.py` 和 Telegram 适配器测试，用于重点回归覆盖。

---

## 验证策略

- 运行重点的 Telegram 适配器溢出测试。
- 运行重点的流消费者溢出/回退测试。
- 运行受元数据更改影响的主题路由测试。
- 运行围绕 Telegram 发送/编辑、流消费者和运行进度的网关测试子集（如果触及）。
- 在创建 PR 之前，确保 `git diff` 仅包含此 bug 的计划、实现、测试和 PR/问题相关文档。