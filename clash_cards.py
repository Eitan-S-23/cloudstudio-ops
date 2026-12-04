"""Feishu Card 2.0 views and bounded asynchronous Clash actions."""

import html
import threading
import time

if __package__:
    from .clash_manager import GROUP_TYPES, PAGE_SIZE, ClashError, StaleState, encoded
else:
    from clash_manager import GROUP_TYPES, PAGE_SIZE, ClashError, StaleState, encoded

RULE_LABELS = {"DOMAIN": "完整域名", "DOMAIN-SUFFIX": "域名及子域名", "DOMAIN-KEYWORD": "域名关键词"}
GROUP_LABELS = {
    "select": "手动选择",
    "url-test": "自动选低延迟",
    "fallback": "故障切换",
    "load-balance": "负载均衡",
}
MODE_LABELS = {"rule": "规则模式", "global": "全局模式", "direct": "直连模式"}


def plain(value):
    return {"tag": "plain_text", "content": str(value)}


def safe(value, limit=300):
    value = html.escape(str(value)[:limit], quote=False)
    for char in ("\\", "`", "*", "_", "[", "]", "~"):
        value = value.replace(char, "\\" + char)
    return value


def markdown(value):
    return {"tag": "markdown", "content": value}


def button(label, action, style="default", *, disabled=False, **values):
    result = {
        "tag": "button",
        "text": plain(label),
        "type": style,
        "width": "fill",
        "behaviors": [{"type": "callback", "value": {"a": "clash:" + action, **values}}],
    }
    if disabled:
        result.update(disabled=True, disabled_tips=plain("请先开启 Clash，或确认控制权限。"))
    return result


def row(*buttons):
    # Two columns per mobile row instead of squeezing every action onto one line.
    return {
        "tag": "column_set",
        "flex_mode": "bisect" if len(buttons) > 1 else "stretch",
        "columns": [
            {"tag": "column", "width": "weighted", "weight": 1, "elements": [item]} for item in buttons
        ],
    }


def card(title, elements, subtitle="", color="blue"):
    header = {"title": plain(title), "template": color}
    if subtitle:
        header["subtitle"] = plain(subtitle)
    return {
        "schema": "2.0",
        "config": {"update_multi": True, "enable_forward": False},
        "header": header,
        "body": {"elements": elements},
    }


def home_card(manager, state, label, note="", *, local=False, allow_control=True, can_switch=True):
    running, ready = state.get("mihomo_running"), False
    mode, error = "", state.get("error", "")
    if running is not False:
        try:
            mode = manager.mode()
            running, ready = True, True
        except ClashError:
            pass
    attached, total = state.get("attached", 0), state.get("total", 0)
    if error or running is None:
        status, color = "⚠️ 状态未知", "orange"
    elif not running:
        status, color = ("⚠️ 内核已停止，agent 仍挂代理", "orange") if attached else ("🔴 代理已关闭", "grey")
    elif not ready:
        status, color = "⚠️ 控制接口不可用", "orange"
    elif not local and not attached:
        status, color = "⚠️ agent 未接入代理", "orange"
    elif not local and total and attached < total:
        status, color = "⚠️ 代理部分接入", "orange"
    elif mode == "direct":
        status, color = "🔴 代理已关闭（直连）", "grey"
    else:
        status, color = "🟢 代理已开启", "green"
    mode_text = MODE_LABELS.get(mode, "未运行" if running is False else "未知（读取失败）")
    core_text = "✅ 运行中" if running else "⏹ 已停止" if running is False else "未知"
    lines = [
        f"**{status}**",
        f"**当前模式：** {mode_text}",
        f"**Clash 内核：** {core_text}",
        f"**控制接口：** {'✅ 就绪' if ready else '不可用'}",
    ]
    if not local:
        lines.append(
            f"**agent 接入：** {attached}/{total} 个" if total else f"**agent 接入：** {attached} 个"
        )
    if mode == "direct":
        lines.append("经过 Clash 的请求全部直连，内核继续运行。")
    elements = [markdown("\n".join(lines))]
    if note:
        elements.append(markdown(safe(note, 1200)))
    for problem in (error, manager.last_sync_error):
        if problem:
            elements.append(markdown(safe(problem, 900)))
    if not allow_control:
        elements.append(markdown("当前为只读模式。"))
    elements.append(row(
        button("🟢 开启代理", "proxy", "primary", s="on", disabled=not allow_control or not can_switch),
        button("🔴 关闭代理", "proxy", "danger", s="off", disabled=not allow_control or not can_switch),
    ))
    elements.append(markdown("**切换模式** · 当前模式已标记"))

    def mode_button(value):
        return button(
            ("✓ " if mode == value else "") + MODE_LABELS[value], "mode",
            "primary" if mode == value else "default", s=value, disabled=not ready or not allow_control,
        )

    elements += [
        row(mode_button("rule"), mode_button("global")),
        row(mode_button("direct"), button("全局节点", "nodes", g="GLOBAL", disabled=not ready)),
        row(button("域名规则", "rules"), button("规则组", "groups")),
        row(
            button("当前连接", "connections"),
            button("撤销修改", "confirm-rollback", disabled=not allow_control),
        ),
        row(button("刷新状态", "home"), button("使用说明", "help")),
    ]
    if ready:
        try:
            proxies = manager.proxies()
            global_node = proxies.get("GLOBAL", {}).get("now", "未选择")
            elements.append(markdown(f"**全局出口：** {safe(global_node)}（仅全局模式使用）"))
            groups = [(name, info) for name, info in proxies.items() if info.get("all") and name != "GLOBAL"]
            for name, info in groups[:6]:
                elements += [
                    markdown(f"**{safe(name)}**\n当前节点：{safe(info.get('now', '-'))}"),
                    row(button("节点与测速", "nodes", g=name)),
                ]
            if len(groups) > 6:
                elements.append(button("全部规则组", "groups"))
        except ClashError as problem:
            elements.append(markdown(safe(problem)))
    return card(label + " · Clash", elements, "代理状态与模式控制", color)


def input_field(name, label, value="", multiline=False, required=False):
    return {
        "tag": "input",
        "name": name,
        "label": plain(label),
        "label_position": "top",
        "default_value": value,
        "placeholder": plain(label),
        "width": "fill",
        "max_length": 1000,
        "required": required,
        "input_type": "multiline_text" if multiline else "text",
    }


def select_field(name, options, selected):
    return {
        "tag": "select_static",
        "name": name,
        "required": True,
        "width": "fill",
        "initial_option": selected,
        "options": [{"text": plain(label), "value": value} for value, label in options],
    }


def form(elements, action, **values):
    submit = button("校验并保存", action, "primary", **values)
    submit.update(name="submit", form_action_type="submit")
    return {"tag": "form", "name": "clash_form", "elements": [*elements, submit]}


def paginate(items, page, size=6):
    pages = max(1, (len(items) + size - 1) // size)
    page = min(pages, max(1, int(page or 1)))
    return items[(page - 1) * size : page * size], page, pages


def navigation(action, page, pages, **values):
    items = []
    if page > 1:
        items.append(button("上一页", action, p=page - 1, **values))
    items.append(button("首页", "home"))
    if page < pages:
        items.append(button("下一页", action, p=page + 1, **values))
    return row(*items)


class ClashConsole:
    def __init__(self, manager, home, proxy_action, switch_note=None):
        self.manager, self.home, self.proxy_action = manager, home, proxy_action
        self.switch_note = switch_note or "代理开关会按原有流程重启 cc-connect，正在进行的对话可能中断。"
        self.job_lock = threading.Lock()
        self.event_lock = threading.Lock()
        self.seen = {}
        self.transfers = None
        self.allow_control = True

    def configure_transfers(self, label, allow_control=True):
        if __package__:
            from .clash_transfer_ui import RuleTransferUI
        else:
            from clash_transfer_ui import RuleTransferUI
        self.transfers = RuleTransferUI(self.manager, label, allow_control)
        self.allow_control = allow_control

    def start(self, value, fields, reply, event_id="", owner=("", ""), send_file=None, file_input=None):
        """Called only after owner authorization; no network or disk in the callback."""
        with self.event_lock:
            now = time.monotonic()
            self.seen = {key: stamp for key, stamp in self.seen.items() if now - stamp < 600}
            if event_id and event_id in self.seen:
                return "这项操作已接收，请查看回复。"
            if not self.job_lock.acquire(blocking=False):
                return "已有 Clash 操作进行中，请稍后再试。"
            if event_id:
                self.seen[event_id] = now
                if len(self.seen) > 512:
                    self.seen.pop(next(iter(self.seen)))

        def run():
            try:
                try:
                    if file_input is not None:
                        if self.transfers is None:
                            raise ClashError("规则文件导入尚未配置。")
                        ticket = self.transfers.upload_ticket(owner)
                        payload = self.transfers.receive_file(owner, ticket, file_input())
                    elif str(value.get("a", "")).startswith("clash:transfer-"):
                        if self.transfers is None:
                            raise ClashError("规则文件传输尚未配置。")
                        payload = self.transfers.execute(value, fields, owner)
                    else:
                        payload = {"card": self.render(value, fields)}
                    if payload.get("file"):
                        attachment = payload["file"]
                        if send_file is None or not send_file(
                            attachment["name"], attachment["content"].encode()
                        ):
                            raise ClashError("规则附件发送未确认，请重新导出。")
                    result = payload["card"]
                except ClashError as error:
                    result = card(
                        "Clash 操作未完成",
                        [markdown(safe(error, 900)), row(button("刷新首页", "home"))],
                        color="orange",
                    )
                except Exception:
                    result = card(
                        "Clash 操作未完成",
                        [
                            markdown("处理失败，请刷新后检查配置；未展示内部配置或凭证。"),
                            row(button("刷新首页", "home")),
                        ],
                        color="red",
                    )
                reply(result)
            finally:
                self.job_lock.release()

        threading.Thread(target=run, daemon=True, name="clash-console").start()
        return "已接收，完成后会在此回复。"

    def nodes(self, group, page=1, measure=False):
        proxies = self.manager.proxies()
        info = proxies.get(group, {})
        if not info.get("all"):
            raise ClashError("规则组不存在或没有可展示的成员，请刷新。")
        nodes, page, pages = paginate(info["all"], page, PAGE_SIZE)
        if measure:
            self.manager.measure(nodes)
        elements = [
            markdown("延迟为本机到测试地址的 HTTP 探测耗时，不代表下载速度。每次最多测 12 项，3 路并发。")
        ]
        for node in nodes:
            delay = self.manager.delay(node, proxies)
            detail = "未测速"
            if delay:
                detail = f"{delay['delay']} ms" if delay.get("delay") else "不可达/无结果"
                detail += " · " + safe(delay.get("time", ""), 60) + " · " + safe(delay.get("source", ""))
            elements.append(markdown(f"{'当前 · ' if node == info.get('now') else ''}{safe(node)}\n{detail}"))
            if info.get("type") == "Selector":
                elements.append(
                    button(
                        "当前已选" if node == info.get("now") else "选择节点",
                        "select",
                        g=group,
                        n=node,
                        p=page,
                        style="primary" if node == info.get("now") else "default",
                    )
                )
        elements += [
            row(button("测本页", "measure", g=group, p=page), button("刷新", "nodes", g=group, p=page)),
            navigation("nodes", page, pages, g=group),
        ]
        return card("全局节点" if group == "GLOBAL" else group, elements,
                    f"第 {page}/{pages} 页 · {len(info['all'])} 项 · {info.get('type', '')}")

    def rules(self, page=1, note="", base=False):
        snapshot = self.manager.snapshot()
        source = snapshot["base"].get("rules", []) if base else snapshot["state"]["policy"]["rules"]
        items, page, pages = paginate(source, page)
        elements = [markdown(safe(note, 1000))] if note else []
        elements.append(
            markdown(
                "Clash 处于规则（rule）模式时，按从上到下首条匹配生效。"
                "自定义规则排在订阅规则之前；只影响经过本机 Clash 的新连接。"
            )
        )
        if not base:
            elements.append(
                row(button("添加规则", "rule-form", style="primary"), button("订阅规则", "base-rules"))
            )
            elements.append(row(button("导入规则", "transfer-import", disabled=not self.allow_control),
                                button("导出规则", "transfer-export")))
        if not items:
            elements.append(markdown("暂无规则。"))
        for index, item in enumerate(items, (page - 1) * 6 + 1):
            if base:
                elements.append(markdown(f"{index}. {safe(item, 650)}"))
                continue
            values = {"id": item["id"], "rev": snapshot["revision"], "p": page}
            elements.append(
                markdown(
                    f"{index}. {RULE_LABELS[item['kind']]} · {safe(item['value'])}\n"
                    f"目标：{safe(item['target'])}"
                )
            )
            actions = [button("编辑", "rule-form", **values), button("删除", "confirm-rule-delete", **values)]
            if index > 1:
                actions.append(button("上移", "rule-move", direction=-1, **values))
            if index < len(source):
                actions.append(button("下移", "rule-move", direction=1, **values))
            elements.append(row(*actions))
        elements.append(navigation("base-rules" if base else "rules", page, pages))
        return card(
            "订阅规则（只读）" if base else "域名分流规则",
            elements,
            f"第 {page}/{pages} 页 · 共 {len(source)} 条",
        )

    def rule_form(self, rule_id=""):
        snapshot = self.manager.snapshot()
        rule = next((item for item in snapshot["state"]["policy"]["rules"] if item["id"] == rule_id), None)
        if rule_id and rule is None:
            raise StaleState("规则已被删除，请刷新。")
        rule = rule or {"kind": "DOMAIN-SUFFIX", "value": "", "target": "DIRECT"}
        targets = self.manager.targets(snapshot)
        selected = rule["target"] if rule["target"] in targets else "DIRECT"
        target_field = select_field("target", [(name, name) for name in targets], selected)
        if len(targets) > 100 or len(encoded(target_field)) > 12000:
            target_field = input_field("target", "目标规则组 / DIRECT / REJECT", selected, required=True)
        elements = [
            markdown(
                "完整域名只匹配该域名；域名后缀同时包含子域名；关键词匹配域名中包含的文字。新规则放在最前面。"
            ),
            form(
                [
                    markdown("匹配方式"),
                    select_field("kind", list(RULE_LABELS.items()), rule["kind"]),
                    input_field("value", "例如 example.com 或关键词", rule["value"], required=True),
                    markdown("目标：DIRECT 直连，REJECT 拒绝，其余为规则组。"),
                    target_field,
                ],
                "rule-save",
                id=rule_id,
                rev=snapshot["revision"],
            ),
            row(button("返回规则", "rules")),
        ]
        if selected != rule["target"]:
            elements.insert(0, markdown("原目标 " + safe(rule["target"]) + " 已不存在，请重新选择后保存。"))
        return card("编辑域名规则" if rule_id else "添加域名规则", elements)

    def groups(self, page=1, note=""):
        snapshot = self.manager.snapshot()
        groups = self.manager.groups(snapshot)
        items, page, pages = paginate(list(groups), page)
        elements = [markdown(safe(note, 1000))] if note else []
        elements.append(
            row(button("新建组", "group-form", style="primary"), button("可用成员", "candidates"))
        )
        for name in items:
            group = groups[name]
            local = name in snapshot["state"]["policy"]["groups"]
            elements.append(
                markdown(
                    f"**{safe(name)}**\n{GROUP_LABELS.get(group.get('type'), safe(group.get('type')))} · "
                    f"{'本地自定义' if local else '订阅原有'}\n"
                    f"{len(group.get('proxies', []))} 个固定成员 · {len(group.get('use', []))} 个订阅提供者"
                )
            )
            actions = [button("查看节点", "nodes", g=name), button("编辑", "group-form", g=name)]
            if local:
                actions.append(button("删除覆盖", "confirm-group-delete", g=name, rev=snapshot["revision"]))
            elements.append(row(*actions))
        elements.append(navigation("groups", page, pages))
        return card("规则组管理", elements, f"第 {page}/{pages} 页 · 共 {len(groups)} 组")

    def candidates(self, page=1):
        snapshot = self.manager.snapshot()
        entries = ["内置: DIRECT", "内置: REJECT"]
        entries += ["组: " + name for name in self.manager.groups(snapshot)]
        entries += [
            "节点: " + p["name"]
            for p in snapshot["base"].get("proxies", [])
            if isinstance(p, dict) and p.get("name")
        ]
        entries += ["订阅提供者: " + name for name in snapshot["base"].get("proxy-providers", {})]
        items, page, pages = paginate(entries, page, 20)
        return card(
            "可用成员名称",
            [
                markdown("表单中填写冒号后的完整名称，每行一项。订阅提供的动态节点通过提供者字段引用。"),
                markdown("\n".join(safe(item) for item in items)),
                navigation("candidates", page, pages),
            ],
            f"第 {page}/{pages} 页",
        )

    def group_form(self, name=""):
        snapshot = self.manager.snapshot()
        existing = self.manager.groups(snapshot).get(name)
        if name and not existing:
            raise StaleState("规则组已不存在，请刷新。")
        existing = existing or {"type": "select", "proxies": ["DIRECT"]}
        if existing["type"] not in GROUP_TYPES:
            raise ClashError("该组类型暂不支持表单编辑；支持 select、url-test、fallback、load-balance。")
        elements = [
            markdown(
                "成员与订阅提供者每行一个名称，含空格的名称保持完整。编辑原有组会保存本地覆盖，删除覆盖可恢复订阅版本。"
            ),
            markdown(
                "原有筛选、自动纳入成员等高级设置保持原值。自动模式默认每 300 秒检测，按内核 lazy 行为执行。"
            ),
            form(
                [
                    input_field("name", "组名（编辑时保持不变）", name, required=True),
                    markdown("选择方式"),
                    select_field("type", list(GROUP_LABELS.items()), existing["type"]),
                    markdown("成员编辑方式（同时作用于下面两个字段）"),
                    select_field(
                        "mode",
                        [
                            ("keep", "保持成员"),
                            ("add", "新增成员"),
                            ("remove", "移除成员"),
                            ("replace", "替换全部成员"),
                        ],
                        "keep" if name else "replace",
                    ),
                    input_field(
                        "proxies", "节点、子组或 DIRECT，每行一项", "" if name else "DIRECT", multiline=True
                    ),
                    input_field("use", "订阅提供者名称，每行一项", multiline=True),
                ],
                "group-save",
                g=name,
                rev=snapshot["revision"],
            ),
            row(button("可用成员", "candidates"), button("返回列表", "groups")),
        ]
        return card("编辑规则组" if name else "新建规则组", elements, name)

    def confirm(self, action, value):
        snapshot = self.manager.snapshot()
        revision = value.get("rev", snapshot["revision"])
        if revision != snapshot["revision"]:
            raise StaleState("卡片已过期，请刷新后再操作。")
        if action == "rule-delete":
            item = next((r for r in snapshot["state"]["policy"]["rules"] if r["id"] == value.get("id")), None)
            if not item:
                raise StaleState("规则不存在，请刷新。")
            message = f"删除规则：{safe(item['value'])} → {safe(item['target'])}"
        elif action == "group-delete":
            name = value.get("g", "")
            original = any(g.get("name") == name for g in snapshot["base"].get("proxy-groups", []))
            message = ("移除本地覆盖并恢复订阅组：" if original else "删除自定义组：") + safe(name)
            message += "\n仍被引用的自定义组无法删除，请先修改相关规则和子组引用。"
        else:
            history = snapshot["state"]["history"]
            if not history:
                raise ClashError("还没有可以撤销的修改。")
            message = "撤销最近一次规则或规则组修改。订阅内容、节点手动选择和代理开关不在撤销范围内。"
        values = {key: value[key] for key in ("id", "g", "p") if key in value}
        return card(
            "确认配置修改",
            [
                markdown(message),
                row(
                    button("确认", action, style="danger", rev=revision, **values), button("返回首页", "home")
                ),
            ],
            color="orange",
        )

    def connections(self, page=1):
        items, page, pages = paginate(self.manager.connections(), page)
        lines = [
            f"{safe(item['host'])}\n命中：{safe(item['rule'])} {safe(item['payload'])}\n"
            f"链路：{safe(' → '.join(item['chains']), 600)}"
            for item in items
        ]
        if not lines:
            lines = ["当前没有活跃连接。"]
        return card(
            "当前连接与规则命中",
            [
                markdown(
                    "仅展示当前前 50 条连接的域名/IP、规则和代理链路，不读取正文。历史短连接可能已消失。"
                ),
                *[markdown(line) for line in lines],
                navigation("connections", page, pages),
                button("刷新连接", "connections", p=page),
            ],
            f"第 {page}/{pages} 页",
        )

    def help(self):
        return card(
            "Clash 使用说明",
            [
                markdown(
                    "发送 clash 打开首页。\nclash rules：域名规则\nclash groups：规则组\n"
                    "clash import：导入自定义域名规则\nclash export：导出自定义域名规则文件\n"
                    "clash connections：当前连接\n"
                    "clash nodes 组名：查看节点\nclash test 组名：测速第一页\nclash undo：确认撤销最近修改\n"
                    "clash on / off / status：原有代理开关\n\n"
                    "clash mode rule / global / direct：切换规则、全局、直连模式\n"
                    "clash nodes GLOBAL：选择全局出口\n"
                    "模式切换不重启服务，仅影响经过 Clash 的新连接；规则编辑会保留当前模式。"
                    "内核重启后按启动配置运行，可在首页查看并重新选择模式。\n\n"
                    "规则和组编辑均在卡片表单完成。保存前先校验，通过后热加载；已有长连接通常继续使用原链路。"
                    "自定义设置单独保存，订阅更新或内核重启后通常在 30 秒内恢复；同步失败会显示在首页。"
                    + self.switch_note
                ),
                row(button("首页", "home")),
            ],
        )

    def text_action(self, args):
        if not args:
            return {"a": "clash:home"}
        head = args[0].lower()
        if head in {"import", "export", "导入", "导出"} and len(args) != 1:
            return {"a": "clash:help"}
        if head in ("mode", "模式"):
            aliases = {"规则": "rule", "全局": "global", "直连": "direct"}
            mode = aliases.get(args[1], args[1].lower()) if len(args) == 2 else ""
            return {"a": "clash:mode", "s": mode} if mode in MODE_LABELS else {"a": "clash:help"}
        aliases = {
            "import": "transfer-import",
            "导入": "transfer-import",
            "export": "transfer-export",
            "导出": "transfer-export",
            "status": "home",
            "状态": "home",
            "rules": "rules",
            "规则": "rules",
            "groups": "groups",
            "规则组": "groups",
            "connections": "connections",
            "连接": "connections",
            "undo": "confirm-rollback",
            "撤销": "confirm-rollback",
            "help": "help",
            "帮助": "help",
            "on": "proxy",
            "开": "proxy",
            "开启": "proxy",
            "启用": "proxy",
            "off": "proxy",
            "关": "proxy",
            "关闭": "proxy",
            "停用": "proxy",
            "nodes": "nodes",
            "test": "measure",
            "测速": "measure",
        }
        action = aliases.get(head, "help")
        return {
            "a": "clash:" + action,
            "g": " ".join(args[1:]),
            "s": "on" if head in ("on", "开", "开启", "启用") else "off",
        }

    def render(self, value, fields=None):
        action = value.get("a", "").removeprefix("clash:")
        page, group = value.get("p", 1), value.get("g", "")
        if action == "home":
            return self.home()
        if action == "mode":
            mode = self.manager.set_mode(value.get("s"))
            return self.home("已切换为" + MODE_LABELS[mode] + "，已回读确认。")
        if action == "proxy":
            sub = value.get("s")
            if sub not in ("on", "off"):
                return self.home()
            ok, note = self.proxy_action(sub)
            if not ok:
                raise ClashError("代理开关未完成，请刷新查看实际状态。")
            if sub == "on":
                self.manager.reconcile(force=True)
                if self.manager.mode() == "direct":
                    note = "Clash 已开启；当前为直连模式，请求全部直连。"
            return self.home(note)
        if action == "help":
            return self.help()
        if action in ("nodes", "measure", "select"):
            if not group:
                return self.groups(note="请先选择规则组，再查看或测试该组节点。")
            if action == "select":
                self.manager.select(group, value.get("n", ""))
            return self.nodes(group, page, measure=action == "measure")
        if action in ("rules", "base-rules"):
            return self.rules(page, base=action == "base-rules")
        if action == "rule-form":
            return self.rule_form(value.get("id", ""))
        if action == "groups":
            return self.groups(page)
        if action == "group-form":
            return self.group_form(group)
        if action == "candidates":
            return self.candidates(page)
        if action == "connections":
            return self.connections(page)
        if action in ("confirm-rule-delete", "confirm-group-delete", "confirm-rollback"):
            return self.confirm(action.removeprefix("confirm-"), value)
        payload = dict(value)
        if action in ("rule-save", "group-save"):
            required = ("kind", "value", "target") if action == "rule-save" else ("name", "type", "mode")
            if not isinstance(fields, dict) or any(
                not isinstance(fields.get(k), str) or not fields[k].strip() for k in required
            ):
                raise ClashError("表单内容不完整，请重新打开编辑卡片。")
            if any(not isinstance(v, str) or len(v) > 1000 for v in fields.values()):
                raise ClashError("表单字段过长或格式错误。")
            payload.update({k: fields[k].strip() for k in required})
        if action == "group-save":
            snapshot = self.manager.snapshot()
            if snapshot["revision"] != value.get("rev"):
                raise StaleState("配置已变化，请重新打开编辑卡片。")
            existing = self.manager.groups(snapshot).get(group, {})
            mode = payload.pop("mode")
            if mode not in ("keep", "add", "remove", "replace"):
                raise ClashError("未知成员编辑方式。")
            payload["original"] = group
            for key in ("proxies", "use"):
                old = existing.get(key, [])
                new = list(
                    dict.fromkeys(line.strip() for line in fields.get(key, "").splitlines() if line.strip())
                )
                payload[key] = (
                    old
                    if mode == "keep"
                    else (
                        list(dict.fromkeys(old + new))
                        if mode == "add"
                        else ([n for n in old if n not in new] if mode == "remove" else new)
                    )
                )
        if action == "group-delete":
            payload["name"] = group
        if action not in ("rule-save", "rule-delete", "rule-move", "group-save", "group-delete", "rollback"):
            raise ClashError("未知 Clash 操作，请刷新首页。")
        note = self.manager.change(action, payload, value.get("rev", ""))
        if action.startswith("group-"):
            return self.groups(page, note)
        return self.rules(page, note)
