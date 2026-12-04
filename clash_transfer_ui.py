"""In-memory, private-chat-bound import sessions shared by the five bot adapters."""

import secrets
import threading
import time

if __package__:
    from .clash_cards import (
        button,
        card,
        form,
        input_field,
        markdown,
        paginate,
        plain,
        row,
        safe,
        select_field,
    )
    from .clash_manager import ClashError, encoded
    from .clash_transfer import FILE_NAME, MAX_FILE_BYTES
else:
    from clash_cards import (
        button,
        card,
        form,
        input_field,
        markdown,
        paginate,
        plain,
        row,
        safe,
        select_field,
    )
    from clash_manager import ClashError, encoded
    from clash_transfer import FILE_NAME, MAX_FILE_BYTES

SESSION_SECONDS = 300
MAX_PASTE_CHARS = 1000


def is_transfer(value):
    return isinstance(value, dict) and str(value.get("a", "")).startswith("clash:transfer-")


class RuleTransferUI:
    def __init__(self, backend, label, allow_control=True, clock=time.monotonic):
        self.backend, self.label = backend, label
        self.allow_control, self.clock = allow_control, clock
        self.sessions = {}
        self.lock = threading.RLock()

    def _owner(self, owner):
        if (
            not isinstance(owner, tuple)
            or len(owner) != 2
            or any(not isinstance(part, str) or not part or len(part) > 128 for part in owner)
        ):
            raise ClashError("无法确认用户和私聊，请重新发送 /clash import。")
        return owner

    def _prune(self):
        now = self.clock()
        self.sessions = {key: item for key, item in self.sessions.items() if item["expires"] > now}

    def _draft(self, owner, value=None):
        self._prune()
        draft = self.sessions.get(self._owner(owner))
        if draft is None or (
            value is not None and (value.get("t") != draft["token"] or value.get("v") != draft["version"])
        ):
            raise ClashError("导入卡片已过期或内容已变化，请重新发送 /clash import。")
        draft["expires"] = self.clock() + SESSION_SECONDS
        return draft

    def _values(self, draft):
        return {"t": draft["token"], "v": draft["version"]}

    def _result(self, title, elements, color="blue", **extra):
        return {"card": card(title, elements, self.label, color), **extra}

    def _input(self, draft):
        values = self._values(draft)
        field = input_field("content", "粘贴 YAML 或每行一条 Clash 域名规则", multiline=True, required=True)
        field["max_length"] = MAX_PASTE_CHARS
        paste = form([field], "transfer-paste", **values)
        paste["elements"][-1]["text"] = plain("预览粘贴内容")
        return self._result(
            "导入域名规则",
            [
                markdown(
                    "当前方式：**" + ("合并" if draft["mode"] == "merge" else "替换全部自定义规则") + "**\n"
                "请在当前私聊发送 YAML/TXT 文件，或粘贴最多 1000 字符。文件上限 512 KiB，最多 200 条。\n"
                    "5 分钟未操作后过期。上传和预览不会修改规则，最终确认后才应用。\n"
                    "合并保留原规则顺序，新规则追加；替换按文件顺序生成自定义规则列表。"
                ),
                row(
                    button("合并导入", "transfer-mode", s="merge", **values),
                    button("替换导入", "transfer-mode", s="replace", **values),
                ),
                paste,
                row(button("取消导入", "transfer-cancel", **values)),
            ],
            "orange" if draft["mode"] == "replace" else "blue",
        )

    def _request(self, draft, operation):
        return {
            "operation": operation,
            "text": draft["text"],
            "mode": draft["mode"],
            "mapping": draft["mapping"],
            "choices": draft["choices"],
            "revision": draft["revision"],
        }

    def _plan(self, draft):
        draft["plan"] = self.backend.transfer(self._request(draft, "preview"))
        draft["stage"] = "preview"
        draft["version"] += 1
        draft["expires"] = self.clock() + SESSION_SECONDS

    def _preview(self, draft, page=1):
        plan, values = draft["plan"], self._values(draft)
        elements = [
            markdown(
                f"文件 {plan['input_count']} 条；新增 {plan['added']}；更新 {plan['updated']}；"
                f"重复跳过 {plan['duplicates']}；保留现有 {plan['kept']}。\n"
                f"待映射目标 {len(plan['missing'])} 个，待解决冲突 {len(plan['conflicts'])} 项。\n"
                "以下是当前预计结果；尚未应用。规则从上到下匹配，新规则在合并模式下追加到末尾。"
            )
        ]
        if draft["mode"] == "replace":
            elements.append(
                markdown(f"替换会用文件列表替换现有 {draft['count']} 条自定义规则；订阅规则和规则组保持。")
            )
        if plan["missing"]:
            source = plan["missing"][0]
            targets = draft["targets"]
            field = select_field("target", [(name, name) for name in targets], targets[0])
            if len(targets) > 100 or len(encoded(field)) > 12000:
                field = input_field("target", "填写本机已有目标名称", required=True)
            mapping = form(
                [markdown("目标 **" + safe(source) + "** 在本机不存在，请选择映射："), field],
                "transfer-map",
                g=source,
                **values,
            )
            mapping["elements"][-1]["text"] = plain("采用映射并重新预览")
            elements.append(mapping)
        elif plan["conflicts"]:
            conflict = plan["conflicts"][0]
            options = [("keep", "保留现有目标")] if conflict["existing"] else []
            options += [("target:" + name, "采用 " + name) for name in conflict["incoming"]]
            field = select_field("choice", options, options[0][0])
            if len(options) > 100 or len(encoded(field)) > 12000:
                field = input_field("choice", "填写 target:目标名称，或 keep 保留现有", required=True)
            choice = form(
                [
                    markdown(
                        "冲突：**"
                        + safe(conflict["key"])
                        + "**\n现有目标："
                        + safe("、".join(conflict["existing"]) or "无", 1500)
                        + "\n文件目标："
                        + safe("、".join(conflict["incoming"]), 1500)
                    ),
                    field,
                ],
                "transfer-choice",
                k=conflict["key"],
                **values,
            )
            choice["elements"][-1]["text"] = plain("采用选择并重新预览")
            elements.append(choice)
        if plan["too_many"]:
            elements.append(
                markdown("预计总数超过 200 条，不能提交。请取消并减少文件规则，或重新选择替换导入。")
            )
        items, page, pages = paginate(plan["rules"], page)
        elements.append(markdown(f"**预计最终顺序：共 {plan['total']} 条，第 {page}/{pages} 页**"))
        for index, rule in enumerate(items, (page - 1) * 6 + 1):
            elements.append(
                markdown(
                    f"{index}. {safe(rule['kind'])} · {safe(rule['value'])}\n目标：{safe(rule['target'])}"
                )
            )
        navigation = []
        if page > 1:
            navigation.append(button("上一页", "transfer-page", p=page - 1, **values))
        if page < pages:
            navigation.append(button("下一页", "transfer-page", p=page + 1, **values))
        if navigation:
            elements.append(row(*navigation))
        if plan["ready"]:
            action = "transfer-confirm" if draft["mode"] == "replace" else "transfer-apply"
            elements.append(
                row(
                    button(
                        "确认替换…" if draft["mode"] == "replace" else "确认导入",
                        action,
                        "danger" if draft["mode"] == "replace" else "primary",
                        **values,
                    )
                )
            )
        elements.append(
            row(
                button("重新输入", "transfer-edit", **values), button("取消导入", "transfer-cancel", **values)
            )
        )
        return self._result("导入规则预览", elements, "orange" if not plan["ready"] else "blue")

    def upload_ticket(self, owner):
        with self.lock:
            draft = self._draft(owner)
            if not self.allow_control or draft["stage"] != "input":
                raise ClashError("请先打开导入界面，再发送规则文件。")
            return self._values(draft)

    def receive_file(self, owner, ticket, data):
        with self.lock:
            draft = self._draft(owner, ticket)
            if not self.allow_control or draft["stage"] != "input":
                raise ClashError("请先打开导入界面。")
            if not isinstance(data, bytes) or len(data) > MAX_FILE_BYTES:
                raise ClashError("规则文件超过 512 KiB。")
            try:
                draft["text"] = data.decode("utf-8-sig")
            except UnicodeError:
                raise ClashError("规则文件必须使用 UTF-8 编码。") from None
            self._plan(draft)
            return self._preview(draft)

    def execute(self, value, fields, owner):
        with self.lock:
            return self._execute(value, fields or {}, self._owner(owner))

    def _execute(self, value, fields, owner):
        action = value.get("a", "").removeprefix("clash:transfer-")
        if action == "export":
            result = self.backend.transfer({"operation": "export"})
            return self._result(
                "导出域名规则",
                [
                    markdown(
                        f"共 {result['count']} 条自定义域名规则，顺序已保留。文件可用于备份或其他管家导入。"
                    ),
                    row(button("返回规则", "rules")),
                ],
                file={"name": FILE_NAME, "content": result["content"]},
            )
        if not self.allow_control:
            raise ClashError("当前为只读模式，不能导入规则。")
        if action == "import":
            self._prune()
            if owner not in self.sessions and len(self.sessions) >= 32:
                raise ClashError("导入会话过多，请稍后重试。")
            context = self.backend.transfer({"operation": "context"})
            draft = dict(
                context,
                token=secrets.token_hex(16),
                version=1,
                stage="input",
                mode="merge",
                mapping={},
                choices={},
                text="",
                expires=self.clock() + SESSION_SECONDS,
            )
            self.sessions[owner] = draft
            return self._input(draft)
        draft = self._draft(owner, value)
        if action == "cancel":
            del self.sessions[owner]
            return self._result("导入已取消", [markdown("规则未修改。"), row(button("返回规则", "rules"))])
        if action == "edit":
            draft.update(stage="input", mapping={}, choices={}, text="", version=draft["version"] + 1)
            draft["expires"] = self.clock() + SESSION_SECONDS
            return self._input(draft)
        if action == "mode" and draft["stage"] == "input":
            if value.get("s") not in {"merge", "replace"}:
                raise ClashError("无效的导入方式。")
            draft.update(mode=value["s"], version=draft["version"] + 1)
            draft["expires"] = self.clock() + SESSION_SECONDS
            return self._input(draft)
        if action == "paste" and draft["stage"] == "input":
            text = fields.get("content")
            if not isinstance(text, str) or len(text) > MAX_PASTE_CHARS:
                raise ClashError("粘贴内容最多 1000 字符；较长内容请上传文件。")
            draft["text"] = text
            self._plan(draft)
            return self._preview(draft)
        if draft["stage"] not in {"preview", "confirmed"}:
            raise ClashError("请先提供规则并完成预览。")
        if action == "map" and draft["stage"] == "preview":
            source, target = value.get("g"), fields.get("target")
            if source not in draft["plan"]["missing"] or target not in draft["targets"]:
                raise ClashError("目标映射无效。")
            draft["mapping"][source] = target
            draft["choices"] = {}
            self._plan(draft)
            return self._preview(draft)
        if action == "choice" and draft["stage"] == "preview":
            key, choice = value.get("k"), fields.get("choice")
            conflict = next((c for c in draft["plan"]["conflicts"] if c["key"] == key), None)
            allowed = ["keep"] if conflict and conflict["existing"] else []
            allowed += ["target:" + name for name in conflict["incoming"]] if conflict else []
            if choice not in allowed:
                raise ClashError("冲突选择无效。")
            draft["choices"][key] = choice
            self._plan(draft)
            return self._preview(draft)
        if action == "page":
            page = value.get("p", 1)
            if type(page) is not int or not 1 <= page <= 34:
                raise ClashError("无效页码。")
            return self._preview(draft, page)
        if not draft["plan"]["ready"]:
            raise ClashError("请先解决全部映射、冲突及数量问题。")
        if action == "confirm" and draft["mode"] == "replace":
            draft.update(stage="confirmed", version=draft["version"] + 1)
            return self._result(
                "确认替换全部自定义规则",
                [
                    markdown(
                        f"将当前 {draft['count']} 条自定义规则替换为预览中的 {draft['plan']['total']} 条。\n"
                        "原列表中未包含的规则会移除；订阅规则、规则组和模式保持。"
                    ),
                    row(
                        button("确认替换", "transfer-apply", "danger", **self._values(draft)),
                        button("取消", "transfer-cancel", **self._values(draft)),
                    ),
                ],
                "orange",
            )
        if action == "apply":
            if draft["mode"] == "replace" and draft["stage"] != "confirmed":
                raise ClashError("替换导入必须再次确认。")
            request = dict(self._request(draft, "apply"), plan_hash=draft["plan"]["hash"])
            # Consume before the call: an ambiguous timeout must never replay a write.
            del self.sessions[owner]
            result = self.backend.transfer(request)
            plan = draft["plan"]
            if result.get("changed") is False:
                return self._result(
                    "规则无需修改",
                    [
                        markdown(safe(result["note"])),
                        row(button("查看规则", "rules")),
                    ],
                )
            return self._result(
                "规则导入完成",
                [
                    markdown(safe(result["note"], 1000)),
                    markdown(
                        f"新增 {plan['added']}，更新 {plan['updated']}，重复跳过 {plan['duplicates']}，"
                        f"最终 {plan['total']} 条。\n"
                        "域名分流仅在规则模式下对新连接生效。可通过撤销修改撤销本批导入。"
                    ),
                    row(button("查看规则", "rules"), button("撤销修改", "confirm-rollback")),
                ],
                "green",
            )
        raise ClashError("未知导入操作，请重新打开导入界面。")
