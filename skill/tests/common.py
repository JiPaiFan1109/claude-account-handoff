# -*- coding: utf-8 -*-
"""测试用的模拟电脑：主文件夹、桌面版数据和存档都在临时文件夹里，不碰真实数据。"""
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ACCOUNT = "aaaaaaaa-1111-4222-8333-444444444444"
ORG = "bbbbbbbb-1111-4222-8333-444444444444"
RELAY = "sk-" + "test-0123456789abcdefghijklmn"  # 编造的，只用来确认它不会进备份。拆开写，免得这个文件自己被当成有密钥


def slug_of(folder):
    return "".join(c if c.isascii() and c.isalnum() else "-" for c in folder)


class FakeComputer(unittest.TestCase):
    home_name = "home"

    def setUp(self):
        self.top = tempfile.mkdtemp(prefix="t-", dir=os.path.dirname(os.path.abspath(__file__)))
        self.addCleanup(shutil.rmtree, self.top, ignore_errors=True)
        self.home = os.path.join(self.top, self.home_name)
        self.claude = os.path.join(self.home, ".claude")
        self.archive = os.path.join(self.top, "archive")
        self.saved = os.path.join(self.archive, "设置备份")
        self.desktop = os.path.join(self.home, "AppData", "Local", "Claude-Data", "claude_test")
        self.skill = os.path.join(self.claude, "skills", "account-handoff")
        self.project = os.path.join(self.top, "项目-demo")
        os.makedirs(self.project)
        self.env = {**os.environ, "USERPROFILE": self.home, "HOME": self.home, "PYTHONDONTWRITEBYTECODE": "1",
                    "LOCALAPPDATA": os.path.join(self.home, "AppData", "Local"),
                    "APPDATA": os.path.join(self.home, "AppData", "Roaming")}
        self.env.pop("CLAUDE_CODE_SESSION_ID", None)

    # ---------- 布置 ----------

    def put(self, path, content):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not isinstance(content, (str, bytes)):
            content = json.dumps(content, ensure_ascii=False, indent=2)
        with open(path, "wb") as f:
            f.write(content.encode("utf-8") if isinstance(content, str) else content)
        return path

    def get(self, path):
        with open(path, "rb") as f:
            return f.read()

    def get_json(self, path):
        return json.loads(self.get(path).decode("utf-8-sig"))

    def install_skill(self, config=None):
        for name in ("handoff.py", "settings_backup.py", "SKILL.md", "恢复说明.md"):
            src = os.path.join(SKILL, name)
            self.put(os.path.join(self.skill, name), self.get(src) if os.path.isfile(src) else name)
        self.put(os.path.join(self.skill, "config.json"), {"archive_root": self.archive, "moved_folders": {}, **(config or {})})

    def install_settings(self):
        """和真实电脑同样结构的一套个人设置。"""
        c = self.claude
        cache = os.path.join(c, "plugins", "cache", "shop", "tool", "1.0.0")
        self.put(os.path.join(c, "CLAUDE.md"), "# 工作原则\n\n## 中文\n- 一律用中文\n\n## 协作\n- 双方规则\n")
        self.put(os.path.join(c, "settings.json"), {
            "env": {"ANTHROPIC_AUTH_TOKEN": RELAY, "ANTHROPIC_BASE_URL": "https://relay.example", "MY_FLAG": "1"},
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "python handoff.py hook", "async": True}]}]},
            "enabledPlugins": {"tool@shop": True}, "modelSettings": {"effort": "max"}})
        self.put(os.path.join(c, "local-plugins", "review", "a.mjs"), "插件代码")
        self.put(os.path.join(cache, "main.js"), "official + patch")
        self.put(os.path.join(c, "plugins", "marketplaces", "shop", ".git", "HEAD"), "ref: refs/heads/main\n")
        self.put(os.path.join(c, "plugins", "installed_plugins.json"),
                 {"version": 2, "plugins": {"tool@shop": [{"scope": "user", "installPath": cache, "version": "1.0.0"}]}})
        self.put(os.path.join(c, "plugins", "known_marketplaces.json"),
                 {"shop": {"source": {"source": "github"}, "installLocation": os.path.join(c, "plugins", "marketplaces", "shop")}})
        self.memory = os.path.join(c, "projects", slug_of(self.project), "memory")
        self.put(os.path.join(self.memory, "MEMORY.md"), "- [负荷](load.md) — 一项一项跑\n")
        self.put(os.path.join(self.memory, "load.md"), "一项一项跑\n")
        self.put(os.path.join(self.home, "CLAUDE.md"), "入口说明\n")
        # 下面这些是登录、缓存和运行记录，不该进备份
        self.put(os.path.join(self.home, ".claude.json"), {"userID": "device-user-id", "oauthAccount": {"x": 1}, "mcpServers": {"mine": {}},
                                                           "projects": {self.project: {"hasTrustDialogAccepted": True}}})
        self.put(os.path.join(c, ".credentials.json"), {"token": RELAY})
        self.put(os.path.join(c, "telemetry", "t.json"), "{}")
        self.put(os.path.join(c, "brand-new-thing", "x.txt"), "以后版本新加的内容")

    def conversation(self, sid, lines, title="测试对话", cwd=None, account=ACCOUNT, **more):
        cwd = cwd or self.project
        src = os.path.join(self.claude, "projects", slug_of(cwd), sid + ".jsonl")
        self.put(src, b"".join(lines))
        self.record(sid, title=title, cwd=cwd, account=account, **more)
        return src

    def record(self, sid, title="测试对话", cwd=None, account=ACCOUNT, **more):
        self.put(os.path.join(self.desktop, "claude-code-sessions", account, ORG, "local_%s.json" % sid),
                 {"sessionId": "local_" + sid, "cliSessionId": sid, "title": title, "cwd": cwd or self.project,
                  "lastActivityAt": 1798000000000, "model": "test-model", "effort": "max", "permissionMode": "auto", **more})

    def wipe(self):
        """模拟清理，将测试用户的数据移到另一个目录。"""
        away = os.path.join(self.top, "removed")
        for path in (self.claude, os.path.join(self.home, ".claude.json"), os.path.dirname(self.desktop)):
            if os.path.exists(path):
                os.makedirs(away, exist_ok=True)
                shutil.move(path, os.path.join(away, os.path.basename(path)))
        return away

    # ---------- 运行 ----------

    def run_script(self, script, *args, code=0):
        r = subprocess.run([sys.executable, script, *args], env=self.env, cwd=self.top, capture_output=True, timeout=120)
        out = r.stdout.decode("utf-8")
        self.assertNotIn(b"Traceback", r.stderr, r.stderr.decode("utf-8", "replace"))  # 可以报错退出，不能崩溃
        if code is not None:
            self.assertEqual(r.returncode, code, out + r.stderr.decode("utf-8", "replace"))
        return out

    def handoff(self, *args, code=0):
        return self.run_script(os.path.join(self.skill, "handoff.py"), *args, code=code)

    def settings(self, *args, code=0, spare=False):
        """spare=True 时用备份文件夹里的那份脚本，和 .claude 被清空后的情形一样。"""
        where = os.path.join(self.saved, "tool") if spare else self.skill
        if args[0] == "restore" and "--no-channel" not in args:
            args += ("--no-channel",)
        return self.run_script(os.path.join(where, "settings_backup.py"), *args, code=code)

    def tree(self, top):
        out = {}
        for base, _, names in os.walk(top):
            if os.path.join("Microsoft", "Windows", "PowerShell") in base:
                continue  # PowerShell 首次启动时自己写的缓存，不是安装程序改的
            for n in names:
                p = os.path.join(base, n)
                out[os.path.relpath(p, top)] = self.get(p)
        return out

    def snapshots(self):
        folder = os.path.join(self.saved, "快照")
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def folder_of(self, sid, account=ACCOUNT):
        parent = os.path.join(self.archive, "对话存档", account[:8])
        found = [n for n in os.listdir(parent) if n.endswith("__" + sid[:8])]
        self.assertEqual(len(found), 1, found)
        return os.path.join(parent, found[0])

    def unpacked(self, folder):
        with gzip.open(os.path.join(folder, "原始记录.jsonl.gz")) as f:
            return f.read()
