# wechat-group-export

给一个群名，拿到这个群的聊天记录。

只做导出。不统计、不画像、不生成报告。

```
python3 scripts/export.py "生信技能树"
```

```
<群名>_聊天记录.json    结构化
<群名>_聊天记录.md      可读文本
```

## 安装

```bash
git clone https://github.com/seqyuan/wechat-group-export.git \
  ~/.workbuddy/skills/wechat-group-export
```

也可以直接把文件夹拖进 `~/.workbuddy/skills/`。

## 第一次使用

```bash
cd ~/.workbuddy/skills/wechat-group-export
bash scripts/extract.sh
```

会关闭微信、等它重启、在登录时抓住数据库密钥。需要你手动登录一次（可能要手机扫码）。

密钥长期有效，之后不用再抓。

## 日常使用

```bash
python3 scripts/export.py "群名"                    # 全部
python3 scripts/export.py "群名" --since 2026-09-01  # 只要近三个月
python3 scripts/export.py "群名" --out ~/Desktop     # 换个输出位置
python3 scripts/export.py --list                     # 看看有哪些群
```

群名可以只写一部分。匹配到多个群时会列出来让你选。

## 输出格式

`<群名>_聊天记录.md`：

```markdown
# 某某群

> 1137 条消息　|　2026-11-01 ~ 2026-11-08

## 2026-11-01

**张三** 09:12

消息内容

**李四** 09:15 〔链接〕 一篇文章的标题
```

`<群名>_聊天记录.json`：

```json
{
  "group": "某某群",
  "count": 1137,
  "messages": [
    {"ts": 1794000000, "sender_name": "张三", "kind": "文本", "text": "消息内容"}
  ]
}
```

## 前置条件

| 项目 | 要求 |
|---|---|
| 系统 | macOS |
| 芯片 | Intel x86_64（Apple Silicon 未适配） |
| lldb | `xcode-select --install` |
| 调试限制 | `csrutil status` 显示 `Debugging Restrictions: disabled` |
| 依赖 | `python3 -m pip install zstandard` |

放开调试限制（只需一次，需重启）：

1. 关机
2. 按下电源键后立刻按住 `⌘+R`，直到出现苹果标志再松手
3. 进入「macOS 恢复」后，点菜单栏【实用工具】→【终端】
4. 执行：

   ```bash
   csrutil enable --without debug
   ```

5. 看到 `Successfully enabled System Integrity Protection` 后，执行：

   ```bash
   reboot
   ```

重启后在普通终端验证：

```bash
csrutil status
```

需要出现这一行：

```
Debugging Restrictions: disabled
```

只放开调试限制，文件系统、Kext 签名、NVRAM 保护不动。

恢复默认：同样步骤进恢复模式，命令换成 `csrutil enable`，再重启。

## 隐私

全程本地，不联网。解密后的明文库在 `scripts/out/`，未加密，用完请清理：

```bash
rm -rf scripts/out scripts/keys.json
```

## 免责声明

仅用于导出并分析**你自己设备、你自己账号**的聊天记录。请勿用于获取他人数据或违反微信用户协议。使用后果由使用者承担。

## License

MIT
