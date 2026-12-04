# Domain Rule Transfer (prepared 2026-12-04)

Rules now have an independent two-button row: 导入规则 / 导出规则.
Use /clash import or /clash export. Export sends only ordered custom
domain rules as clash-domain-rules.yaml. Import accepts UTF-8 YAML/TXT
up to 512 KiB, previews merge/replace, requires target mapping/conflict
choices and confirmation, and records one undo entry. Replace needs
a second confirmation; no-op creates no history. Sessions are private
user/chat-bound and expire after five idle minutes. File permissions
must be verified for the existing App before mobile acceptance.

Install all five shared clash_*.py modules together with the updated
adapter. This source package is not a deployment receipt. Do not
publish a Tencent manifest or restart an instance without deployment
authorization. Preserve user rules, groups, subscriptions and mode.

# cloudstudio-ops

腾讯 Cloud Studio 免费空间(eitan/icgsqq)的**自动部署通道**。

容器内的飞书命令机器人每分钟轮询本仓库的 `manifest.json`,发现版本号变化时
自动下载文件列表中的内容,经 sha256 与语法校验后应用到 `/workspace/`。

- 仓库内容仅限部署脚本,**不含任何密钥**(机器人凭证在容器本地的
  feishu-bot-config.json 中,已排除在仓库之外)
- 文件先落 `.new` 再原子替换,校验失败保持原文件不动
- `manifest.json` 的 `restart: "bot"` 表示应用后由守护进程自动重启机器人

| 文件 | 用途 |
|---|---|
| `feishu-bot.py` | 飞书命令机器人(命令执行、状态、Clash 节点测速和分流管理、代理开关、cc-connect 供应商/模型切换、自动部署轮询) |
| `run-new-api.sh` | new-api 与机器人的启动脚本(preview.yml 调用) |
| `tencent-proxy` | Clash/agent 代理一键开关(`on`/`off`/`status`),由 clash 卡片调用 |
| `set-agent-proxy.py` | 读写 `cc-connect/config.toml` 的 agent 代理变量,供 `tencent-proxy` 调用 |
| `manifest.json` | 部署清单:版本号 + 文件哈希 |
| `clash_manager.py` | Clash 自定义规则、规则组、校验、热加载、撤销与持久化 |
| `clash_cards.py` | 节点延迟、规则/规则组表单、连接查看与后台回调 |

扩展版 Clash 管理的使用方式、依赖、保存位置、部署前提和测试见 [CLASH.md](CLASH.md)。
腾讯容器1于 2026-12-02 经原通道部署版本 20；实装与验收范围见 CLASH.md，飞书中发送 `clash` 使用。
