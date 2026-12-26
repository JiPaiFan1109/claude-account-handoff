"""用项目内的临时用户和伪造数据运行实际安装入口。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from common import FakeComputer, SKILL


REPO = Path(SKILL).parent


class Installer(FakeComputer):
    home_name = "用户 O'Brien & 50% $demo"

    def setUp(self):
        super().setUp()
        self.env.update(TEMP=self.top, TMP=self.top, PATH=str(Path(sys.executable).parent) + os.pathsep + self.env["PATH"])
        self.settings_file = Path(self.claude) / "settings.json"
        self.guide = Path(self.home) / "CLAUDE.md"
        self.config = Path(self.skill) / "config.json"
        self.hook = {"type": "command", "command": sys.executable, "async": True,
                     "args": ["-I", "-B", str(Path(self.skill) / "handoff.py"), "hook"]}
        self.env["PYTHONUTF8"] = "1"

    def setup_tool(self, action="install", archive=None, *, batch=False, fail=False, env=None):
        if batch:
            cmd = ["cmd.exe", "/d", "/c", r".\安装.cmd" if action == "install" else r".\卸载.cmd"]
        else:
            shell = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            cmd = [str(shell), "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", action + ".ps1"]
        cmd += ["-UserHome", self.home, "-Quiet"]
        if archive:
            cmd += ["-ArchiveRoot", str(archive)]
        result = subprocess.run(cmd, env=env or self.env, cwd=REPO, input=b"", capture_output=True, timeout=90)
        text = (result.stdout + result.stderr).decode("utf-8", "replace")
        self.assertEqual(result.returncode != 0, fail, text)
        self.assertNotIn("Traceback", text)
        return text

    def test_install_repeat_and_uninstall(self):
        other = {"type": "command", "command": "python other-handoff.py hook"}
        prior = [other, {**self.hook, "args": ["other.py"]}, {**self.hook, "async": False}]
        original = {"language": "中文", "hooks": {"Stop": [{"hooks": prior}], "StopFailure": [],
                    "Notification": [{"hooks": [other]}]}, "permissions": {"deny": ["example"]}}
        self.put(self.settings_file, original)
        original_bytes = self.settings_file.read_bytes()
        prefix = "\ufeff# 用户规则\r\n保留原来的内容".encode()
        self.put(self.guide, prefix)
        self.assertIn("已安装", self.setup_tool(archive=self.archive, batch=True))
        backups = list(Path(self.claude).glob("settings.json.bak-account-handoff-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original_bytes)
        first = self.tree(self.home)
        self.setup_tool(archive=Path(self.top) / "不应启用")
        self.assertEqual(first, self.tree(self.home))
        self.assertFalse((Path(self.top) / "不应启用").exists())
        settings = self.get_json(self.settings_file)
        for event in ("Stop", "StopFailure"):
            added = settings["hooks"][event][-1]["hooks"]
            self.assertEqual(added, [self.hook])
        self.assertEqual(settings["hooks"]["Stop"][0]["hooks"], prior)
        self.assertEqual(self.guide.read_text("utf8").count("<!-- account-handoff:begin -->"), 1)
        self.assertTrue(self.guide.read_bytes().startswith(prefix))
        suffix = "\r\n## 后来加的内容\r\n".encode()
        self.guide.write_bytes(self.guide.read_bytes() + suffix)
        self.put(Path(self.archive) / "已有存档.txt", "保留")
        archive_before = self.tree(self.archive)
        self.assertIn(self.archive, self.setup_tool("uninstall", batch=True))
        self.assertFalse(Path(self.skill).exists())
        self.assertEqual(self.get_json(self.settings_file), original)
        self.assertEqual(self.guide.read_bytes(), prefix + suffix)
        self.assertEqual(self.tree(self.archive), archive_before)
        before = self.tree(self.top)
        self.setup_tool("uninstall")
        self.assertEqual(self.tree(self.top), before)

    def test_default_path_first_snapshot_and_optional_loss(self):
        self.archive = os.path.join(self.home, "Documents", "Claude接力")
        self.saved = os.path.join(self.archive, "设置备份")
        other = os.path.join(self.top, "模拟另一个主目录")
        self.setup_tool(env={**self.env, "USERPROFILE": other, "HOME": other})
        self.assertFalse(os.path.exists(os.path.join(other, ".claude")))
        self.assertEqual(self.get_json(self.config), {"archive_root": self.archive, "moved_folders": {},
                                                     "excluded_sessions": {}, "channel_check": ""})
        rules = Path(self.claude) / "CLAUDE.md"
        plugins = Path(self.claude) / "plugins" / "installed_plugins.json"
        self.assertFalse(rules.exists() or plugins.exists())
        self.assertIn("已备份", self.settings("backup"))
        self.assertIn("没有变化", self.settings("backup"))
        self.put(rules, "# 例子")
        self.put(plugins, {"plugins": {}})
        self.assertIn("已备份", self.settings("backup"))
        before = self.tree(Path(self.saved) / "快照")
        for path in (rules, plugins):
            saved = path.read_bytes()
            path.unlink()
            if path == plugins:
                (Path(self.saved) / "状态.json").unlink()
            result = json.loads(self.settings("backup"))
            self.assertEqual(result["status"], "没有备份")
            self.assertIn(path.relative_to(self.claude).as_posix(), result["missing"])
            self.assertEqual(self.tree(Path(self.saved) / "快照"), before)
            path.write_bytes(saved)

    def test_custom_path_and_republish(self):
        self.archive = os.path.join(self.top, "资料 [测试] O'Brien")
        self.saved = os.path.join(self.archive, "设置备份")
        self.setup_tool(archive=self.archive)
        recovery = Path(self.saved)
        instructions = recovery / "恢复说明.md"
        cmd = recovery / "恢复设置.cmd"
        for path in (self.guide, Path(self.skill) / "SKILL.md", Path(self.skill) / "恢复说明.md", instructions, cmd):
            self.assertNotIn("{{", path.read_text("utf8"))
        self.assertIn(self.archive, self.guide.read_text("utf8"))
        self.assertIn(self.archive, (Path(self.skill) / "SKILL.md").read_text("utf8"))
        self.assertIn(self.archive.replace("'", "''"), instructions.read_text("utf8"))
        self.assertIn(sys.executable, instructions.read_text("utf8"))
        self.assertIn(sys.executable, cmd.read_text("utf8"))
        initial = self.tree(recovery)
        self.conversation("sample01", [b'{"type":"user","message":{"content":"sample"}}\n'])
        hook = self.get_json(self.settings_file)["hooks"]["Stop"][0]["hooks"][0]
        self.assertEqual(hook, self.hook)
        result = subprocess.run([hook["command"], *hook["args"]], shell=False, cwd=self.top,
                                env=self.env, capture_output=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("设置备份：已备份", (Path(self.archive) / "总目录.md").read_text("utf8"))
        self.assertEqual(len(json.loads(self.handoff("list", "--all"))["conversations"]), 1)
        self.assertIn("sample", (Path(self.folder_of("sample01")) / "完整对话.md").read_text("utf8"))
        instructions.unlink()
        cmd.unlink()
        self.assertIn("没有变化", self.settings("backup"))
        for name, data in initial.items():
            self.assertEqual((recovery / name).read_bytes(), data)
        self.wipe()
        self.settings("restore", "--check", spare=True, code=2)
        result = subprocess.run(["cmd.exe", "/d", "/c", r".\恢复设置.cmd"], cwd=recovery, env=self.env,
                                capture_output=True, input=b"\n", timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("没有遗漏", result.stdout.decode("utf8"))
        self.settings("restore", "--check")
        self.assertEqual(self.get_json(self.config)["archive_root"], self.archive)
        self.assertFalse((Path(self.home) / "Documents" / "Claude接力").exists())

    def test_existing_config_and_user_files_stay(self):
        self.put(self.config, json.dumps({"archive_root": self.archive, "excluded_sessions": {"local_x": "样例"}}))
        cfg = self.config.read_bytes()
        extra = Path(self.skill) / "自己写的.md"
        self.put(extra, "保留")
        self.setup_tool(archive=Path(self.top) / "其他")
        self.assertIn(self.archive, self.guide.read_text("utf8"))
        self.assertEqual(self.config.read_bytes(), cfg)
        self.setup_tool("uninstall")
        self.assertEqual(self.config.read_bytes(), cfg)
        self.assertEqual(extra.read_text("utf8"), "保留")
        self.assertFalse((Path(self.skill) / "SKILL.md").exists())

    def test_invalid_inputs_change_nothing(self):
        for bad in ("{", '{"hooks": {}, "hooks": {}}', '{"hooks":{"Stop":{}}}', '[]'):
            self.put(self.settings_file, bad)
            before = self.tree(self.top)
            self.assertIn("settings.json", self.setup_tool(archive=self.archive, fail=True))
            self.assertEqual(self.tree(self.top), before)
        self.put(self.settings_file, {})
        self.put(self.guide, "请保留\n<!-- account-handoff:begin -->\n")
        before = self.tree(self.top)
        self.assertIn("标记", self.setup_tool(archive=self.archive, fail=True))
        self.assertEqual(self.tree(self.top), before)

    def test_missing_python_leaves_home_alone(self):
        before = self.tree(self.top)
        message = self.setup_tool(fail=True, env={**self.env, "PATH": self.top})
        self.assertIn("Python 3.11", message)
        self.assertIn("python.org", message)
        self.assertEqual(self.tree(self.top), before)

    def test_preexisting_hook_is_not_owned(self):
        prior = {"hooks": {"Stop": [{"hooks": [self.hook]}]}}
        self.put(self.settings_file, prior)
        self.setup_tool(archive=self.archive)
        self.assertEqual(self.get_json(self.settings_file)["hooks"]["Stop"], prior["hooks"]["Stop"])
        self.setup_tool("uninstall")
        self.assertEqual(self.get_json(self.settings_file), prior)

    def test_upgrade_only_replaces_owned_hooks(self):
        legacy = f'"{sys.executable}" -I -B "{self.skill}\\handoff.py" hook'
        old = {"type": "command", "command": legacy, "async": True}
        extra = {**old, "timeout": 60}
        self.put(Path(self.skill) / ".installed.json", {"commands": {"Stop": legacy, "StopFailure": legacy}})
        self.put(self.settings_file, {"hooks": {"Stop": [{"hooks": [extra, old]}],
                                                "StopFailure": [{"hooks": [old, self.hook]}]}})
        self.setup_tool(archive=self.archive)
        hooks = self.get_json(self.settings_file)["hooks"]
        self.assertEqual(hooks["Stop"], [{"hooks": [extra]}, {"hooks": [self.hook]}])
        self.assertEqual(hooks["StopFailure"], [{"hooks": [self.hook]}])
        self.setup_tool("uninstall")
        self.assertEqual(self.get_json(self.settings_file)["hooks"],
                         {"Stop": [{"hooks": [extra]}], "StopFailure": [{"hooks": [self.hook]}]})

    def test_optional_channel(self):
        self.install_skill({"channel_check": ""})
        self.install_settings()
        self.settings("backup")
        script = os.path.join(self.skill, "settings_backup.py")
        self.assertNotIn("通道", self.run_script(script, "restore"))
        self.assertNotIn("channel", json.loads(self.run_script(script, "restore", "--json")))
        check = self.put(os.path.join(self.top, "test.ps1"), "Write-Output 'sample-check'\nexit 7\n")
        self.install_skill({"channel_check": check})
        self.settings("backup")
        self.assertNotIn("channel", json.loads(self.run_script(script, "restore", "--check", "--json")))
        self.assertEqual(json.loads(self.run_script(script, "restore", "--json"))["channel"],
                         {"code": 7, "text": "sample-check"})
        self.assertNotIn("通道", self.settings("restore"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
