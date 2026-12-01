"""Opt-in real Windows mihomo smoke test, isolated below this repository's .cache."""

import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from clash_manager import ClashManager, GROUP_TYPES
import yaml

VERSION = "v1.19.34"
ARCHIVE_SHA256 = "cd6738d4648cc1a5f48049a1343b697ab510889d648f045c5c780fc1ab443a79"
ASSET = f"mihomo-windows-amd64-compatible-{VERSION}.zip"
AREA = ROOT / ".cache" / "mihomo-validation"


def checked(path):
    resolved = path.resolve()
    if ROOT.resolve() != ROOT or not resolved.is_relative_to(ROOT):
        raise RuntimeError("output path escapes repository")
    for parent in [path, *path.parents]:
        if parent == ROOT.parent:
            break
        if parent.exists() and (parent.is_symlink() or getattr(parent.lstat(), "st_file_attributes", 0) & 1024):
            raise RuntimeError("output path contains reparse point")
    return resolved


class NativeManager(ClashManager):
    def __init__(self, root, api, binary, process):
        super().__init__(root, api)
        self.binary, self.process = binary, process

    def _engine_identity(self):
        return ((str(self.process.pid), "smoke-test"),) if self.process.poll() is None else ()

    def _validate_file(self, candidate):
        subprocess.run([str(self.binary), "-t", "-d", str(self.root), "-f", str(candidate)],
                       cwd=ROOT, env=os.environ.copy(), capture_output=True, timeout=20, check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)


def main():
    if os.name != "nt":
        raise SystemExit("This smoke harness is for the Windows development machine only.")
    checked(AREA).mkdir(parents=True, exist_ok=True)
    for key in ("TMP", "TEMP", "TMPDIR"):
        os.environ[key] = str(AREA)
    tempfile.tempdir = str(AREA)
    archive = checked(AREA / ASSET)
    binary = checked(AREA / "mihomo.exe")
    if not archive.exists():
        subprocess.run(["curl.exe", "-fLsS", "--max-time", "180", "--output", str(archive),
                        f"https://github.com/MetaCubeX/mihomo/releases/download/{VERSION}/{ASSET}"],
                       cwd=ROOT, check=True, timeout=190)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != ARCHIVE_SHA256:
        raise RuntimeError("archive checksum mismatch")
    with zipfile.ZipFile(archive) as source:
        entries = [entry for entry in source.infolist() if entry.filename.endswith(".exe")]
        if len(entries) != 1 or entries[0].file_size > 100 * 1024 * 1024:
            raise RuntimeError("unexpected executable archive")
        binary.write_bytes(source.read(entries[0]))
    with tempfile.TemporaryDirectory(dir=AREA) as directory:
        root = checked(Path(directory))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        config = {
            "mixed-port": 0, "port": 0, "socks-port": 0, "allow-lan": False, "mode": "rule",
            "external-controller": f"127.0.0.1:{port}", "secret": "smoke-fixture-secret",
            "dns": {"enable": False}, "tun": {"enable": False},
            "proxy-groups": [{"name": "Proxy", "type": "select", "proxies": ["DIRECT", "REJECT"]}],
            "rules": ["MATCH,DIRECT"], "profile": {"store-selected": True},
        }
        source = checked(root / "config.yaml")
        source.write_text(yaml.safe_dump(config), encoding="utf-8")
        original = source.read_bytes()
        log = checked(root / "core.log").open("wb")
        process = subprocess.Popen([str(binary), "-d", str(root), "-f", str(source)], cwd=ROOT,
                                   stdout=log, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            manager = NativeManager(root, f"http://127.0.0.1:{port}", binary, process)
            for attempt in range(50):
                if process.poll() is not None:
                    raise RuntimeError("isolated core failed to start")
                try:
                    version = manager.api("/version", timeout=0.3)
                    break
                except Exception:
                    time.sleep(0.1)
            else:
                raise RuntimeError("isolated controller did not become ready")
            manager.select("Proxy", "REJECT")
            for kind in GROUP_TYPES:
                manager.change("group-save", {"name": "Group-" + kind, "type": kind, "proxies": ["DIRECT", "REJECT"]},
                               manager.snapshot()["revision"])
                assert "Group-" + kind in manager.proxies()
            for kind in ("DOMAIN", "DOMAIN-SUFFIX", "DOMAIN-KEYWORD"):
                manager.change("rule-save", {"kind": kind, "value": "example.com", "target": "Group-select"},
                               manager.snapshot()["revision"])
            assert manager.api("/rules")["rules"][0]["type"] == "DomainKeyword"
            assert manager.proxies()["Proxy"]["now"] == "REJECT", "selection not preserved across reload"
            manager.change("rollback", {}, manager.snapshot()["revision"])
            assert manager.api("/rules")["rules"][0]["type"] == "DomainSuffix"
            config["rules"] = ["DOMAIN,new.example,DIRECT", "MATCH,DIRECT"]
            source.write_text(yaml.safe_dump(config), encoding="utf-8")
            before = source.read_bytes()
            manager.reconcile()
            assert any(r["payload"] == "new.example" for r in manager.api("/rules")["rules"])
            assert source.read_bytes() == before and before != original
            print(json.dumps({"core": version.get("version"), "result": "PASS",
                              "checks": ["authenticated API", "four group types", "three domain rule types",
                                         "hot reload", "selection persistence", "undo", "subscription merge"]}))
        finally:
            process.terminate()
            try:
                process.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate(timeout=5)
            log.close()


if __name__ == "__main__":
    main()
