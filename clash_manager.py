"""Bounded mihomo control and persistent local overrides for the Feishu butler."""

import copy
import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

TEST_URL = "https://www.gstatic.com/generate_204"
RULE_TYPES = ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD")
GROUP_TYPES = ("select", "url-test", "fallback", "load-balance")
BUILTINS = {"DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE"}
MAX_RULES = 200
MAX_GROUPS = 40
MAX_LOCAL_PROXIES = 32
MAX_LOCAL_PROXY_BYTES = 256 * 1024
PAGE_SIZE = 12
IMPORT_NO_CHANGE = "规则相同，无需修改；未新增撤销记录。"


class ClashError(Exception):
    """A message safe to show to the administrator; never includes YAML secrets."""


class StaleState(ClashError):
    pass


class ApiUnavailable(ClashError):
    pass


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def name_value(value):
    value = str(value).strip()
    if not value or len(value) > 160 or any(c in value for c in ",\r\n\x00"):
        raise ClashError("名称不能为空、超过 160 字符或包含逗号和换行。")
    return value


def domain_value(kind, value):
    value = str(value).strip().lower()
    if kind not in RULE_TYPES:
        raise ClashError("仅支持完整域名、域名后缀和域名关键词。")
    if kind == "DOMAIN-KEYWORD":
        if not value or len(value) > 253 or any(c.isspace() or c in ",/:*\\\x00" for c in value):
            raise ClashError("关键词不能为空，也不能包含空格、逗号、路径或通配符。")
        return value
    value = value.rstrip(".")
    try:
        value = value.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise ClashError("域名格式无效。") from error
    if len(value) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in value.split(".")
    ):
        raise ClashError("请输入域名，不要包含协议、端口、路径或通配符。")
    return value


def empty_policy():
    return {"rules": [], "groups": {}}


def empty_state():
    return {"version": 1, "generation": "initial", "policy": empty_policy(), "history": []}


class ClashManager:
    def __init__(self, root="/workspace/clash", api="http://127.0.0.1:9090"):
        self.root = Path(root)
        self.source = self.root / "config.yaml"
        self.state_dir = self.root / ".butler"
        self.state_file = self.state_dir / "state.json"
        self.local_proxies = self.state_dir / "proxies.local.yaml"
        self.effective = self.state_dir / "effective.yaml"
        self.api_url = api.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.lock = threading.RLock()
        self.measure_lock = threading.Lock()
        self.delays = {}
        self.last_applied = None
        self.last_sync_error = ""

    def _path(self, path):
        root = self.root.resolve(strict=True)
        target = path.resolve()
        if root != self.root.absolute() or not target.is_relative_to(root):
            raise ClashError("Clash 路径存在链接或越界，请先核对部署路径。")
        for parent in [path, *path.parents]:
            if parent == self.root.parent:
                break
            if parent.is_symlink():
                raise ClashError("Clash 管理文件不能使用符号链接。")
        return target

    def _source(self):
        try:
            import yaml

            self._path(self.source)
            with self.source.open("rb") as stream:
                raw = stream.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise ClashError("Clash 配置超过 8 MiB，暂不编辑。")
            base = yaml.safe_load(raw)
            if (
                not isinstance(base, dict)
                or not isinstance(base.get("rules", []), list)
                or not isinstance(base.get("proxy-groups", []), list)
            ):
                raise ClashError("Clash 配置的 rules/proxy-groups 格式无效。")
            if (
                not isinstance(base.get("proxies", []), list)
                or not isinstance(base.get("proxy-providers", {}), dict)
                or not isinstance(base.get("profile", {}), dict)
                or any(
                    not isinstance(g, dict) or not isinstance(g.get("name"), str)
                    for g in base.get("proxy-groups", [])
                )
            ):
                raise ClashError("Clash 配置的节点、规则组或订阅提供者格式无效。")
            local_raw, local_nodes = self._local_proxies(base)
            if local_raw:
                base["proxies"] = list(base.get("proxies", [])) + local_nodes
                raw += b"\0local-proxies\0" + local_raw
            return raw, base
        except ImportError as error:
            raise ClashError("管家缺少 PyYAML 依赖。") from error
        except (OSError, ValueError) as error:
            raise ClashError("无法读取 Clash 配置。") from error
        except yaml.YAMLError as error:
            raise ClashError("Clash YAML 解析失败，请检查原配置。") from error

    def _local_proxies(self, base):
        import yaml

        self._path(self.local_proxies)
        try:
            with self.local_proxies.open("rb") as stream:
                raw = stream.read(MAX_LOCAL_PROXY_BYTES + 1)
        except FileNotFoundError:
            return b"", []
        except OSError as error:
            raise ClashError("本地节点文件无法读取，已停止应用。") from error
        try:
            if len(raw) > MAX_LOCAL_PROXY_BYTES:
                raise ValueError("local proxy file too large")
            local = yaml.safe_load(raw)
            if not isinstance(local, dict) or set(local) != {"proxies"}:
                raise ValueError("invalid local proxy document")
            nodes = local["proxies"]
            if not isinstance(nodes, list) or len(nodes) > MAX_LOCAL_PROXIES:
                raise ValueError("invalid local proxy list")
            names = BUILTINS | {"GLOBAL"} | {
                item["name"]
                for item in [*base.get("proxies", []), *base.get("proxy-groups", [])]
                if isinstance(item, dict) and isinstance(item.get("name"), str)
            }
            for node in nodes:
                if (
                    not isinstance(node, dict)
                    or not isinstance(node.get("name"), str)
                    or node.get("type") != "wireguard"
                ):
                    raise ValueError("invalid local WireGuard node")
                name = name_value(node["name"])
                if name != node["name"] or name in names:
                    raise ValueError("local node name collision")
                names.add(name)
            return raw, nodes
        except (ValueError, TypeError, yaml.YAMLError) as error:
            raise ClashError("本地节点文件格式无效、名称冲突或超过限制，已停止应用。") from error

    def _state(self):
        self._path(self.state_file)
        if not self.state_file.exists():
            return empty_state()
        try:
            with self.state_file.open("rb") as stream:
                raw = stream.read(2 * 1024 * 1024 + 1)
            if len(raw) > 2 * 1024 * 1024:
                raise ValueError("state too large")
            state = json.loads(raw)
            if (
                state.get("version") != 1
                or not isinstance(state.get("policy"), dict)
                or not isinstance(state.get("history"), list)
            ):
                raise ValueError("invalid state")
            policies = [state["policy"], *(item["policy"] for item in state["history"])]
            if len(state["history"]) > 10 or any(
                not isinstance(p, dict)
                or not isinstance(p.get("rules"), list)
                or not isinstance(p.get("groups"), dict)
                for p in policies
            ):
                raise ValueError("invalid policy")
            return state
        except (ValueError, OSError, AttributeError, KeyError, TypeError) as error:
            raise ClashError("自定义设置无法读取，已停止修改以保留原文件。") from error

    def snapshot(self):
        with self.lock:
            raw, base = self._source()
            state = self._state()
            revision = digest(raw + b"\0" + encoded(state))[:20]
            return {"base": base, "state": state, "revision": revision, "base_hash": digest(raw)}

    def api(self, path, method="GET", data=None, timeout=5):
        _, base = self._source()
        secret = base.get("secret", "")
        headers = {"Content-Type": "application/json"}
        if secret:
            headers["Authorization"] = "Bearer " + str(secret)
        request = urllib.request.Request(
            self.api_url + path,
            data=encoded(data) if data is not None else None,
            method=method,
            headers=headers,
        )
        try:
            with self.opener.open(request, timeout=timeout) as response:
                payload = response.read(16 * 1024 * 1024 + 1)
                if len(payload) > 16 * 1024 * 1024:
                    raise ClashError("控制接口响应过大。")
                return json.loads(payload) if payload else {}
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                raise ClashError("控制接口认证失败，请检查本机 Clash secret。") from error
            raise ClashError(f"Clash 控制接口返回 HTTP {error.code}。") from error
        except OSError as error:
            raise ApiUnavailable("Clash 控制接口不可用或响应超时。") from error
        except ValueError as error:
            raise ClashError("Clash 控制接口返回了无效数据。") from error

    def proxies(self):
        return self.api("/proxies").get("proxies", {})

    def mode(self):
        config = self.api("/configs", timeout=2)
        value = config.get("mode") if isinstance(config, dict) else None
        if not isinstance(value, str) or value.lower() not in {"rule", "global", "direct"}:
            raise ClashError("无法确认当前模式，请刷新检查控制接口。")
        return value.lower()

    def set_mode(self, mode):
        if not isinstance(mode, str) or mode not in {"rule", "global", "direct"}:
            raise ClashError("仅支持规则、全局和直连模式。")
        with self._exclusive():
            try:
                previous = self.mode()
            except ApiUnavailable:
                raise ClashError("请先开启 Clash 并确认控制接口可用，再切换模式。") from None
            if previous != mode:
                self.api("/configs", "PATCH", {"mode": mode})
            if self.mode() != mode:
                raise ClashError("模式切换尚未确认，请刷新查看实际模式。")
        return mode

    def select(self, group, node):
        group, node = name_value(group), name_value(node)
        info = self.proxies().get(group, {})
        if info.get("type") != "Selector" or node not in info.get("all", []):
            raise ClashError("所选节点不在当前手动选择组中，请刷新。")
        self.api("/proxies/" + urllib.parse.quote(group, safe=""), "PUT", {"name": node})
        if self.proxies().get(group, {}).get("now") != node:
            raise ClashError("节点切换尚未确认，请刷新后核对。")
        return True

    def delay(self, node, proxies=None):
        cached = self.delays.get(node)
        if cached:
            return cached
        info = (self.proxies() if proxies is None else proxies).get(node, {})
        history = info.get("history") or []
        if history:
            latest = history[-1]
            return {
                "delay": latest.get("delay") or None,
                "time": latest.get("time", ""),
                "source": "内核记录",
            }
        return None

    def measure(self, names):
        if not self.measure_lock.acquire(blocking=False):
            raise ClashError("已有测速任务在进行，请稍后再试。")
        try:
            proxies = self.proxies()
            names = list(dict.fromkeys(names))
            if not names or len(names) > PAGE_SIZE or any(name not in proxies for name in names):
                raise ClashError(f"每次可测 1 至 {PAGE_SIZE} 个当前存在的节点。")

            def one(node):
                stamp = time.strftime("%H:%M:%S")
                if node in ("REJECT", "REJECT-DROP", "PASS", "COMPATIBLE"):
                    result = {"delay": None, "time": stamp, "source": "不测速"}
                else:
                    query = urllib.parse.urlencode({"url": TEST_URL, "timeout": 3000})
                    try:
                        reply = self.api(
                            "/proxies/" + urllib.parse.quote(node, safe="") + "/delay?" + query, timeout=4
                        )
                        value = reply.get("delay")
                        result = {
                            "delay": value if isinstance(value, (int, float)) and value > 0 else None,
                            "time": stamp,
                            "source": "本次测速",
                        }
                    except ClashError:
                        result = {"delay": None, "time": stamp, "source": "超时/不可达"}
                self.delays[node] = result
                return node, result

            with ThreadPoolExecutor(max_workers=3) as pool:
                return dict(pool.map(one, names))
        finally:
            self.measure_lock.release()

    def groups(self, snapshot=None):
        snapshot = snapshot or self.snapshot()
        groups = {
            g["name"]: copy.deepcopy(g)
            for g in snapshot["base"].get("proxy-groups", [])
            if isinstance(g, dict) and isinstance(g.get("name"), str)
        }
        groups.update(copy.deepcopy(snapshot["state"]["policy"].get("groups", {})))
        return groups

    def targets(self, snapshot=None):
        snapshot = snapshot or self.snapshot()
        return sorted({"DIRECT", "REJECT", *self.groups(snapshot)})

    def transfer(self, request):
        if __package__:
            from .clash_transfer import export_rules, plan_import, validate_transfer_request
        else:
            from clash_transfer import export_rules, plan_import, validate_transfer_request

        request = validate_transfer_request(request)
        operation = request["operation"]
        if operation == "apply":
            note = self.change("rules-import", request, request.get("revision", ""))
            return {"note": note, "changed": note != IMPORT_NO_CHANGE}
        snapshot = self.snapshot()
        rules = snapshot["state"]["policy"]["rules"]
        if operation == "context":
            return {"revision": snapshot["revision"], "targets": self.targets(snapshot), "count": len(rules)}
        if operation == "export":
            return {"content": export_rules(rules), "count": len(rules)}
        if snapshot["revision"] != request.get("revision"):
            raise StaleState("配置已变化，请重新开始导入并预览。")
        return plan_import(
            rules, self.targets(snapshot), request["text"], request["mode"],
            request.get("mapping"), request.get("choices"),
        )

    def _validate_policy(self, policy, base):
        rules, overrides = policy.get("rules"), policy.get("groups")
        if (
            not isinstance(rules, list)
            or not isinstance(overrides, dict)
            or len(rules) > MAX_RULES
            or len(overrides) > MAX_GROUPS
        ):
            raise ClashError("自定义规则最多 200 条，规则组覆盖最多 40 个。")
        groups = {
            g["name"]: g
            for g in base.get("proxy-groups", [])
            if isinstance(g, dict) and isinstance(g.get("name"), str)
        }
        groups.update(overrides)
        nodes = {
            p["name"]
            for p in base.get("proxies", [])
            if isinstance(p, dict) and isinstance(p.get("name"), str)
        }
        providers = set(base.get("proxy-providers", {}))
        ids = set()
        for rule in rules:
            if (
                not isinstance(rule, dict)
                or set(rule) != {"id", "kind", "value", "target"}
                or not isinstance(rule.get("id"), str)
                or not re.fullmatch(r"[a-f0-9]{12}", rule["id"])
            ):
                raise ClashError("自定义规则格式错误。")
            if rule["id"] in ids:
                raise ClashError("规则编号重复。")
            ids.add(rule["id"])
            rule["value"] = domain_value(rule["kind"], rule["value"])
            if rule["target"] not in {"DIRECT", "REJECT", *groups}:
                raise ClashError("规则目标不存在，请先创建规则组或选择直连。")
        for name, group in overrides.items():
            if name_value(name) in BUILTINS or name == "GLOBAL" or name in nodes:
                raise ClashError("规则组名称与节点或内置策略冲突。")
            if (
                not isinstance(group, dict)
                or group.get("name") != name
                or group.get("type") not in GROUP_TYPES
            ):
                raise ClashError("规则组名称或类型无效。")
            members, uses = group.get("proxies", []), group.get("use", [])
            include_all = any(
                group.get(key) is True
                for key in ("include-all", "include-all-proxies", "include-all-providers")
            )
            if (
                not isinstance(members, list)
                or not isinstance(uses, list)
                or len(members) > 512
                or len(uses) > 50
                or (not members + uses and not include_all)
            ):
                raise ClashError("规则组至少需要一个节点、子组或订阅提供者。")
            if any(not isinstance(item, str) for item in members + uses):
                raise ClashError("规则组成员必须是名称文本。")
            if len(set(members)) != len(members) or len(set(uses)) != len(uses):
                raise ClashError("规则组成员不能重复。")
            if any(member not in nodes | set(groups) | BUILTINS for member in members):
                raise ClashError("成员不存在；订阅提供的节点请通过“订阅提供者”字段引用。")
            if any(provider not in providers for provider in uses):
                raise ClashError("订阅提供者不存在。")
        active, finished = set(), set()

        def visit(name):
            if name in active:
                raise ClashError("规则组之间存在循环引用。")
            if name in finished:
                return
            active.add(name)
            for member in groups[name].get("proxies", []):
                if member in groups:
                    visit(member)
            active.remove(name)
            finished.add(name)

        for name in groups:
            visit(name)

    def _render(self, base, policy):
        import yaml

        self._validate_policy(policy, base)
        output = copy.deepcopy(base)
        output["rules"] = [f"{r['kind']},{r['value']},{r['target']}" for r in policy["rules"]] + list(
            base.get("rules", [])
        )
        overrides = policy["groups"]
        groups = [copy.deepcopy(overrides.get(g.get("name"), g)) for g in base.get("proxy-groups", [])]
        old_names = {g.get("name") for g in groups}
        groups.extend(copy.deepcopy(g) for name, g in overrides.items() if name not in old_names)
        output["proxy-groups"] = groups
        # Keep core-supported node selection persistence through config reloads.
        output.setdefault("profile", {})["store-selected"] = True
        return yaml.safe_dump(output, allow_unicode=True, sort_keys=False).encode("utf-8")

    @contextmanager
    def _exclusive(self):
        with self.lock:
            self._path(self.state_dir)
            self.state_dir.mkdir(mode=0o700, exist_ok=True)
            if os.name == "posix":
                self.state_dir.chmod(0o700)
            self._path(self.state_dir / "lock")
            fd = os.open(
                self.state_dir / "lock", os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600
            )
            try:
                if os.name == "posix":
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                yield
            except BlockingIOError as error:
                raise ClashError("另一项配置修改正在进行，请稍后重试。") from error
            finally:
                os.close(fd)

    def _write(self, target, data):
        self._path(target)
        temporary = target.with_name("." + target.name + ".new")
        self._path(temporary)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                if os.name == "posix":
                    os.fchmod(stream.fileno(), 0o600)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()

    def _validate_file(self, candidate):
        binary = self.root / "mihomo"
        temp = self.state_dir / "tmp"
        self._path(temp)
        temp.mkdir(mode=0o700, exist_ok=True)
        env = dict(os.environ, TMPDIR=str(temp), TMP=str(temp), TEMP=str(temp))
        try:
            result = subprocess.run(
                [str(binary), "-t", "-d", str(self.root), "-f", str(candidate)],
                cwd=self.root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=20,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise ClashError("配置校验程序不可用或超时，未应用修改。") from error
        if result.returncode:
            raise ClashError("mihomo 配置校验失败，未应用修改；请检查成员、订阅和规则引用。")

    def _running(self):
        try:
            self.api("/version", timeout=2)
            return True
        except ApiUnavailable:
            if self._engine_identity():
                raise ClashError(
                    "mihomo 进程仍在运行但控制接口不可用，已停止应用，请先恢复控制接口。"
                ) from None
            return False

    def _reload(self, path):
        import yaml

        config = yaml.safe_load(path.read_bytes())
        config["mode"] = self.mode()
        self.api(
            "/configs?force=true", "PUT", {"payload": yaml.safe_dump(config, allow_unicode=True)}, timeout=8
        )

    def _apply(self, snapshot, new_state):
        state_data = encoded(new_state)
        if len(state_data) > 2 * 1024 * 1024:
            raise ClashError("自定义设置及撤销历史超过 2 MiB，未应用修改。")
        candidate = self.state_dir / "candidate.yaml"
        self._path(self.effective)
        previous = self.effective.read_bytes() if self.effective.exists() else None
        self._write(candidate, self._render(snapshot["base"], new_state["policy"]))
        try:
            self._validate_file(candidate)
            if self.snapshot()["revision"] != snapshot["revision"]:
                raise StaleState("配置已被其他操作更新，请刷新后重新编辑。")
            online = self._running()
            self._path(self.effective)
            os.replace(candidate, self.effective)
            attempted = False
            try:
                if online:
                    attempted = True
                    self._reload(self.effective)
                self._write(self.state_file, state_data)
            except Exception as error:
                if previous is not None:
                    self._write(self.effective, previous)
                elif self.effective.exists():
                    self.effective.unlink()
                if attempted:
                    try:
                        self._reload(self.effective if previous is not None else self.source)
                    except ClashError:
                        raise ClashError(
                            "应用失败，旧设置已保留，但运行配置回滚未确认；请检查 Clash 状态。"
                        ) from error
                raise ClashError("应用失败，已恢复之前的设置。") from error
            self.last_applied = (self.snapshot()["revision"], self._engine_identity()) if online else None
            return "已保存并应用，新连接按新规则匹配。" if online else "已保存；Clash 启动后管家会自动应用。"
        finally:
            if candidate.exists():
                candidate.unlink()

    def change(self, action, payload, revision):
        with self._exclusive():
            snapshot = self.snapshot()
            if snapshot["revision"] != revision:
                raise StaleState("卡片已过期或配置已变化，请刷新后再修改。")
            state = copy.deepcopy(snapshot["state"])
            policy = state["policy"]
            previous = copy.deepcopy(policy)
            rules = policy["rules"]
            if action == "rules-import":
                if __package__:
                    from .clash_transfer import plan_import
                else:
                    from clash_transfer import plan_import

                plan = plan_import(
                    rules, self.targets(snapshot), payload["text"], payload["mode"],
                    payload.get("mapping"), payload.get("choices"),
                )
                if not plan["ready"] or plan["hash"] != payload.get("plan_hash"):
                    raise StaleState("导入预览未完成或已变化，请重新预览。")
                candidate_rules = [dict(r, id=r.get("id") or uuid.uuid4().hex[:12]) for r in plan["rules"]]
                def semantic(items):
                    return [(r["kind"], r["value"], r["target"]) for r in items]

                if semantic(candidate_rules) == semantic(rules):
                    return IMPORT_NO_CHANGE
                policy["rules"] = candidate_rules
            elif action == "rule-save":
                rule = {
                    "id": payload.get("id") or uuid.uuid4().hex[:12],
                    "kind": payload["kind"],
                    "value": domain_value(payload["kind"], payload["value"]),
                    "target": payload["target"],
                }
                if payload.get("id"):
                    index = next((i for i, item in enumerate(rules) if item["id"] == payload["id"]), None)
                    if index is None:
                        raise StaleState("规则已不存在，请刷新。")
                    rules[index] = rule
                else:
                    rules.insert(0, rule)
            elif action in ("rule-delete", "rule-move"):
                index = next((i for i, item in enumerate(rules) if item["id"] == payload.get("id")), None)
                if index is None:
                    raise StaleState("规则已不存在，请刷新。")
                if action == "rule-delete":
                    rules.pop(index)
                else:
                    move = int(payload.get("direction", 0))
                    if move not in (-1, 1) or not 0 <= index + move < len(rules):
                        raise ClashError("该规则无法继续向这个方向移动。")
                    rules[index], rules[index + move] = rules[index + move], rules[index]
            elif action == "group-save":
                name = name_value(payload["name"])
                original = payload.get("original", "")
                if original and original != name:
                    raise ClashError("编辑已有组时不修改组名；如需改名请新建组并调整引用。")
                existing = self.groups(snapshot).get(original, {})
                if original and not existing:
                    raise StaleState("该规则组已不存在，请刷新。")
                group = copy.deepcopy(existing)
                if existing.get("type") != payload["type"]:
                    for key in (
                        "url",
                        "interval",
                        "lazy",
                        "tolerance",
                        "strategy",
                        "max-failed-times",
                        "expected-status",
                    ):
                        group.pop(key, None)
                group.update(name=name, type=payload["type"], proxies=list(payload.get("proxies", [])))
                group.pop("use", None)
                if payload.get("use"):
                    group["use"] = list(payload["use"])
                if group["type"] != "select":
                    for key, default in (("url", TEST_URL), ("interval", 300), ("lazy", True)):
                        group.setdefault(key, default)
                if group["type"] == "load-balance":
                    group.setdefault("strategy", "consistent-hashing")
                if not original and name in self.groups(snapshot):
                    raise ClashError("同名组已存在，请通过编辑入口修改。")
                policy["groups"][name] = group
            elif action == "group-delete":
                name = payload.get("name")
                if name not in policy["groups"]:
                    raise ClashError("订阅原有组不直接删除；此操作仅删除本地自定义或恢复本地覆盖。")
                policy["groups"].pop(name)
            elif action == "rollback":
                if not state["history"]:
                    raise ClashError("还没有可以撤销的配置修改。")
                policy = copy.deepcopy(state["history"][-1]["policy"])
                state["history"] = state["history"][:-1]
                state["policy"] = policy
            else:
                raise ClashError("无法识别的配置操作。")
            self._validate_policy(policy, snapshot["base"])
            if action != "rollback":
                state["history"] = (
                    state["history"] + [{"time": time.strftime("%Y-%m-%d %H:%M:%S"), "policy": previous}]
                )[-10:]
            state["generation"] = uuid.uuid4().hex
            return self._apply(snapshot, state)

    def _engine_identity(self):
        identity = []
        if os.name != "posix":
            raise ClashError("Clash 配置应用仅支持容器内 Linux 环境。")
        binary = (self.root / "mihomo").resolve()
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                if (entry / "exe").resolve() == binary:
                    start = (entry / "stat").read_text().rpartition(")")[2].split()[19]
                    identity.append((entry.name, start))
            except (OSError, IndexError):
                continue
        return tuple(identity)

    def reconcile(self, force=False):
        if not self.state_file.exists():
            return
        with self._exclusive():
            snapshot = self.snapshot()
            identity = self._engine_identity()
            signature = (snapshot["revision"], identity)
            if not force and signature == self.last_applied:
                return
            if not self._running():
                self.last_applied = None
                return
            self._apply(snapshot, snapshot["state"])
            self.last_applied = signature
            self.last_sync_error = ""

    def start_reconcile(self):
        def loop():
            while True:
                try:
                    self.reconcile()
                except Exception as error:
                    self.last_sync_error = (
                        str(error)
                        if isinstance(error, ClashError)
                        else "自定义规则同步失败，请检查本机配置。"
                    )
                time.sleep(30)

        threading.Thread(target=loop, daemon=True, name="clash-overrides").start()

    def connections(self):
        result = []
        for connection in (self.api("/connections").get("connections") or [])[:50]:
            metadata = connection.get("metadata") or {}
            result.append(
                {
                    "host": metadata.get("host") or metadata.get("destinationIP", ""),
                    "rule": connection.get("rule", ""),
                    "payload": connection.get("rulePayload", ""),
                    "chains": list(connection.get("chains") or []),
                }
            )
        return result
