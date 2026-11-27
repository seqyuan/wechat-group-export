---
name: wechat-group-export
version: 1.0.0
display_name: 按群名导出微信聊天记录
display_name_en: Export WeChat Group Chat by Name
description: 在 macOS 上把一个微信群的全部聊天记录导出为 JSON 和 Markdown 文件。输入群名，输出文件，到此为止——不做统计、不做画像、不做报告。触发场景：(1) 用户说「导出某个群的聊天记录」「把××群的聊天导出来」「我要××群的消息」；(2) 用户想把微信群聊拿到别处用（给 AI 读、存档、自己写脚本处理）；(3) 用户说「把群聊导出成文本/JSON/Markdown」。仅限 macOS 本机微信，仅限用户自己的账号。
description_zh: 按群名把微信群聊导出成 JSON + Markdown。只做导出，不做分析。
description_en: Export a WeChat group chat to JSON and Markdown on macOS. Export only, no analysis.
agent_created: true
---

# 按群名导出微信聊天记录

一件事：**给群名，拿到聊天记录文件。**

不统计、不画像、不生成报告。导出之后要做什么，由用户决定，或交给别的 skill。

## 第一次使用

需要先抓一次数据库密钥（会关闭并重新打开微信，需重新登录）：

```bash
bash scripts/extract.sh
```

之后密钥长期有效，不用再抓。

## 日常使用

```bash
python3 scripts/export.py "群名"
```

群名可以只写一部分。匹配到多个群时，脚本会列出来让用户选。

常用参数：

| 参数 | 作用 |
|---|---|
| `--since 2026-09-01` | 只要这天之后的 |
| `--until 2026-11-01` | 只要这天之前的 |
| `--out ~/Desktop` | 输出目录，默认当前目录 |
| `--json-only` | 只出 JSON，不出 Markdown |
| `--list` | 列出全部群聊，不导出 |

## 输出

两个文件，同名不同后缀：

```
<群名>_聊天记录.json    结构化：group / count / messages[{ts, sender_name, kind, text}]
<群名>_聊天记录.md      可读文本：按日期分节，每条带发送者和时间
```

Markdown 打开就能看，也可以直接丢给 AI 读。

终端会打印条数、时间范围、文件路径。

## 群名匹配不到时

脚本按「精确 → 包含 → 模糊」三级找：

- 多个候选 → 列出群名和群 ID，让用户说得更具体
- 零候选 → 列出最接近的 3 个，或全部群名前 20 个

也可以用群 ID 直接导出：

```bash
python3 scripts/export.py "2506426604@chatroom"
```

## 边界

**只导出。** 用户没要求分析时，不要顺手做统计、画图、写报告。拿到文件路径就结束。

要分析，用别的工具，或等用户明确开口。

## 前置条件

| 项目 | 要求 |
|---|---|
| 系统 | macOS |
| 芯片 | Intel x86_64（Apple Silicon 未适配） |
| lldb | `xcode-select --install` |
| 调试限制 | `csrutil status` 显示 `Debugging Restrictions: disabled`（放开方法见下） |
| Python | 3.9+ |
| 依赖 | `zstandard`（解压长消息）。`pip install zstandard` |

放开调试限制（只需一次，需重启）：

1. 关机
2. 按电源键后立刻按住 `⌘+R`，直到出现苹果标志再松手
3. 进入「macOS 恢复」后，菜单栏【实用工具】→【终端】
4. 执行 `csrutil enable --without debug`，看到 `Successfully enabled` 后执行 `reboot`
5. 重启后 `csrutil status` 确认出现 `Debugging Restrictions: disabled`

恢复默认：同样步骤进恢复模式，命令换成 `csrutil enable`，再重启。

## 隐私

- 全程本地，不联网、不上传
- 明文库落在 `scripts/out/`，**未加密**
- 用完清理 `scripts/out/` 和 `scripts/keys.json`

## 脚本

| 文件 | 作用 |
|---|---|
| `scripts/export.py` | **主入口**：群名 → 聊天记录 |
| `scripts/extract.sh` | 首次使用：抓密钥 → 解密 |
| `scripts/refresh.sh` | 复用已有密钥重新解密（手机迁移记录后用） |
| `scripts/export_chat.py` | 底层导出（跨分片合并、zstd 解压） |
| `scripts/list_groups.py` | 底层列群 |
