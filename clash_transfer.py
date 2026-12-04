"""Portable domain-rule files and deterministic, side-effect-free import plans."""

import copy
import json

import yaml
from yaml.events import AliasEvent, CollectionEndEvent, CollectionStartEvent

if __package__:
    from .clash_manager import MAX_RULES, ClashError, digest, domain_value, encoded, name_value
else:
    from clash_manager import MAX_RULES, ClashError, digest, domain_value, encoded, name_value

MAX_FILE_BYTES = 512 * 1024
MAX_REQUEST_BYTES = 1024 * 1024
FILE_NAME = "clash-domain-rules.yaml"
FORMAT = "clash-domain-rules"


class StrictLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if not isinstance(key, str) or key in result:
            raise ClashError("YAML 字段重复或格式无效。")
        result[key] = loader.construct_object(value_node)
    return result


StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def parse_rules(text):
    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_FILE_BYTES:
        raise ClashError("规则文件不能超过 512 KiB。")
    text = text.lstrip("\ufeff").strip()
    if not text:
        raise ClashError("规则内容为空；清空自定义规则请使用明确的 rules: [] 文件并选择替换。")
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
    if not lines:
        raise ClashError("文件没有规则内容。")
    if lines[0].startswith(("DOMAIN,", "DOMAIN-SUFFIX,", "DOMAIN-KEYWORD,")):
        entries = lines
    else:
        try:
            depth = count = 0
            for event in yaml.parse(text):
                count += 1
                if isinstance(event, CollectionStartEvent):
                    depth += 1
                if isinstance(event, CollectionEndEvent):
                    depth -= 1
                if isinstance(event, AliasEvent) or depth > 4 or count > 1500:
                    raise ClashError("规则 YAML 不支持别名、深层嵌套或超大结构。")
            document = yaml.load(text, Loader=StrictLoader)
        except yaml.YAMLError:
            raise ClashError("规则 YAML 格式错误，请检查缩进和规则列表。") from None
        if isinstance(document, list):
            entries = document
        elif isinstance(document, dict):
            if set(document) not in ({"rules"}, {"format", "version", "rules"}):
                raise ClashError("仅接受域名规则文件，不接受整份 Clash 配置或额外字段。")
            if "format" in document and (
                document["format"] != FORMAT
                or type(document["version"]) is not int
                or document["version"] != 1
            ):
                raise ClashError("不支持的规则文件格式或版本。")
            entries = document["rules"]
        else:
            raise ClashError("请提供 YAML 规则列表或每行一条 Clash 域名规则。")
    if not isinstance(entries, list) or len(entries) > MAX_RULES:
        raise ClashError("单次文件最多包含 200 条规则。")
    result = []
    for index, line in enumerate(entries, 1):
        try:
            if not isinstance(line, str) or len(line) > 600 or len(line.split(",")) != 3:
                raise ClashError("应为 类型,域名或关键词,目标策略。")
            kind, value, target = (part.strip() for part in line.split(","))
            target = name_value(target)
            if any(ord(char) < 32 or ord(char) == 127 for char in target):
                raise ClashError("目标名称包含控制字符。")
            result.append({"kind": kind, "value": domain_value(kind, value), "target": target})
        except ClashError as error:
            raise ClashError(f"第 {index} 条：{error}") from None
    return result


def export_rules(rules):
    lines = [f"{r['kind']},{r['value']},{r['target']}" for r in rules]
    document = {"format": FORMAT, "version": 1, "rules": lines}
    text = yaml.safe_dump(document, allow_unicode=True, sort_keys=False)
    parse_rules(text)
    return text


def rule_key(rule):
    return rule["kind"] + ":" + rule["value"]


def plan_import(current, targets, text, mode="merge", mapping=None, choices=None):
    if not isinstance(mode, str) or mode not in {"merge", "replace"}:
        raise ClashError("请选择合并或替换导入。")
    incoming = parse_rules(text)
    mapping = {} if mapping is None else mapping
    choices = {} if choices is None else choices
    if not isinstance(mapping, dict) or not isinstance(choices, dict):
        raise ClashError("目标映射或冲突选择格式无效。")
    if len(mapping) > MAX_RULES or len(choices) > MAX_RULES:
        raise ClashError("导入选择超过数量限制。")
    if any(not isinstance(k, str) or not isinstance(v, str) for k, v in [*mapping.items(), *choices.items()]):
        raise ClashError("导入选择必须是文本。")
    source_targets = {r["target"] for r in incoming}
    if set(mapping) - source_targets or any(v not in targets for v in mapping.values()):
        raise ClashError("映射目标不存在，请重新选择。")
    for rule in incoming:
        rule["target"] = mapping.get(rule["target"], rule["target"])
    missing = sorted({r["target"] for r in incoming} - set(targets))
    result = copy.deepcopy(current) if mode == "merge" else []
    by_key = {}
    for rule in incoming:
        by_key.setdefault(rule_key(rule), []).append(rule)
    if set(choices) - set(by_key):
        raise ClashError("冲突选择已失效，请重新预览。")
    conflicts, duplicates, added, updated, kept = [], 0, 0, 0, 0
    for key, items in by_key.items():
        existing = [r for r in result if rule_key(r) == key]
        incoming_targets = list(dict.fromkeys(r["target"] for r in items))
        duplicates += len(items) - len(incoming_targets)
        existing_targets = list(dict.fromkeys(r["target"] for r in existing))
        conflict = len(incoming_targets) > 1 or bool(existing and existing_targets != incoming_targets)
        if conflict:
            options = (["keep"] if existing else []) + ["target:" + t for t in incoming_targets]
            selected = choices.get(key)
            if selected not in options:
                conflicts.append({"key": key, "existing": existing_targets, "incoming": incoming_targets})
                continue
            if selected == "keep":
                kept += len(items)
                continue
            target = selected.removeprefix("target:")
        else:
            target = incoming_targets[0]
        if existing:
            if not conflict:
                duplicates += 1
            else:
                # Duplicate matchers can exist in older state. Resolve them together,
                # preserving their positions instead of leaving a shadowing old target.
                for rule in existing:
                    rule["target"] = target
                updated += len(existing)
        else:
            result.append(dict(items[0], target=target))
            added += 1
    if mode == "replace":
        resolved = {rule_key(rule): rule["target"] for rule in result}
        result = [
            dict(rule, target=resolved[rule_key(rule)]) for rule in incoming if rule_key(rule) in resolved
        ]
        added, duplicates = len(result), 0
    too_many = len(result) > MAX_RULES
    ready = not missing and not conflicts and not too_many
    plan = {
        "mode": mode,
        "input_count": len(incoming),
        "rules": result,
        "missing": missing,
        "conflicts": conflicts,
        "duplicates": duplicates,
        "added": added,
        "updated": updated,
        "kept": kept,
        "total": len(result),
        "removed": len(current) if mode == "replace" else 0,
        "too_many": too_many,
        "ready": ready,
    }
    # The confirmation binds every displayed decision, including source order.
    plan["hash"] = digest(encoded(plan))
    return plan


def validate_transfer_request(request):
    if not isinstance(request, dict) or set(request) - {
        "operation",
        "text",
        "mode",
        "mapping",
        "choices",
        "revision",
        "plan_hash",
    }:
        raise ClashError("无效的规则传输请求。")
    action = request.get("operation")
    allowed = {"context", "export", "preview", "apply"}
    if not isinstance(action, str) or action not in allowed:
        raise ClashError("未知规则传输动作。")
    if action in {"context", "export"} and set(request) != {"operation"}:
        raise ClashError("只读传输请求不接受额外参数。")
    if len(json.dumps(request, ensure_ascii=False).encode()) > MAX_REQUEST_BYTES:
        raise ClashError("规则请求过大。")
    if action in {"preview", "apply"}:
        parse_rules(request.get("text"))
        if request.get("mode") not in {"merge", "replace"}:
            raise ClashError("无效的导入方式。")
        for key in ("revision", "plan_hash"):
            value = request.get(key, "")
            if not isinstance(value, str) or len(value) > 64:
                raise ClashError("无效的预览版本。")
    return request
