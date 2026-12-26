# -*- coding: utf-8 -*-
import json
import os
import shutil
import sys
import time
import unittest
import zipfile
from unittest.mock import patch

from common import ACCOUNT, RELAY, SKILL, FakeComputer, slug_of

sys.path.insert(0, SKILL)
sys.dont_write_bytecode = True
import settings_backup as tool  # noqa: E402


class Settings(FakeComputer):
    def setUp(self):
        super().setUp()
        self.install_skill()
        self.install_settings()

    def newest(self):
        return zipfile.ZipFile(os.path.join(self.saved, "快照", self.snapshots()[-1]))

    def test_pre_restore_sync_preserves_last_complete_snapshot(self):
        settings = os.path.join(self.claude, "settings.json")
        now = self.get_json(settings)
        command = {"type": "command", "command": "python", "args": ["-B", "handoff.py", "hook"]}
        now["hooks"] = {k: [{"hooks": [command]}] for k in ("Stop", "StopFailure")}
        self.put(settings, now)
        second = os.path.join(self.claude, "projects", "other", "memory")
        self.put(os.path.join(second, "MEMORY.md"), "另一组")
        self.assertIn("已备份", self.handoff("sync"))
        good = self.tree(os.path.join(self.saved, "快照"))
        spare = self.tree(os.path.join(self.saved, "tool"))
        for victim, partial in [
                ("plugins/installed_plugins.json", {"version": 2, "plugins": {}}),
                ("plugins/cache/shop/tool/1.0.0/main.js", None),
                ("plugins/marketplaces/shop/.git/HEAD", None),
                ("settings.json", {**now, "hooks": {"Stop": now["hooks"]["Stop"]}}),
                ("settings.json", {**now, "hooks": {}}),
                ("skills/account-handoff/恢复说明.md", ""),
                ("skills/account-handoff/settings_backup.py", None)]:
            with self.subTest(victim=victim):
                path = tool.under(self.claude, victim)
                before = self.get(path)
                if partial is None:
                    os.remove(path)
                else:
                    self.put(path, partial)
                status = json.loads(self.handoff("sync"))["settings"]
                self.assertTrue(status.startswith(("没有备份", "失败")), status)
                self.assertEqual(self.tree(os.path.join(self.saved, "快照")), good)
                self.assertEqual(self.tree(os.path.join(self.saved, "tool")), spare)
                self.put(path, before)
        shutil.rmtree(self.memory)
        shutil.rmtree(second)
        self.handoff("hook")
        self.assertEqual(self.tree(os.path.join(self.saved, "快照")), good)
        self.settings("restore")
        self.assertTrue(os.path.isfile(os.path.join(self.memory, "load.md")))
        self.assertNotIn("没有备份", self.settings("backup"))

    def test_removed_memory_does_not_block_new_rules(self):
        other = os.path.join(self.claude, "projects", "other", "memory")
        self.put(os.path.join(other, "MEMORY.md"), "保留的一组")
        self.settings("backup")
        first = self.snapshots()[0]
        shutil.rmtree(self.memory)
        result = json.loads(self.handoff("sync"))
        self.assertTrue(result["settings"].startswith("已备份"))
        self.assertEqual(result["removed"], ["memory/" + slug_of(self.project)])
        self.put(os.path.join(self.claude, "CLAUDE.md"), "# 更新后的规则")
        self.assertEqual(json.loads(self.settings("backup"))["status"], "已备份")
        self.assertEqual(len(self.snapshots()), 3)
        with self.newest() as z:
            self.assertEqual(z.read("claude/CLAUDE.md").decode(), "# 更新后的规则")
            self.assertIn("memory/other/MEMORY.md", z.namelist())
        self.assertIn(first[:-4], self.settings("restore", "--check"))
        # 只剩一组时单独删除，不当成多组一起丢失。
        shutil.rmtree(other)
        result = json.loads(self.settings("backup"))
        self.assertEqual((result["status"], result["removed"]), ("已备份", ["memory/other"]))

    def test_uninstall_one_plugin_market_and_local_plugin(self):
        registry = os.path.join(self.claude, "plugins", "installed_plugins.json")
        shops = os.path.join(self.claude, "plugins", "known_marketplaces.json")
        another = os.path.join(self.claude, "plugins", "cache", "second", "keep", "1")
        self.put(os.path.join(another, "main.js"), "保留")
        market = os.path.join(self.claude, "plugins", "marketplaces", "second")
        self.put(os.path.join(market, "info.json"), "{}")
        reg, markets = self.get_json(registry), self.get_json(shops)
        reg["plugins"]["keep@second"] = [{"installPath": another}]
        markets["second"] = {"installLocation": market}
        self.put(registry, reg)
        self.put(shops, markets)
        self.settings("backup")
        first = self.snapshots()[0]
        reg["plugins"].pop("tool@shop")
        markets.pop("shop")
        self.put(registry, reg)
        self.put(shops, markets)
        settings = os.path.join(self.claude, "settings.json")
        self.put(settings, {**self.get_json(settings), "enabledPlugins": {}})
        for rel in ("plugins/cache/shop", "plugins/marketplaces/shop", "local-plugins/review"):
            shutil.rmtree(tool.under(self.claude, rel))
        result = json.loads(self.settings("backup"))
        self.assertEqual(result["status"], "已备份")
        self.assertEqual(set(result["removed"]), {"插件 tool@shop", "插件市场 shop", "enabledPlugins.tool@shop",
                         "claude/plugins/cache/shop/tool", "claude/plugins/marketplaces/shop", "claude/local-plugins/review"})
        self.assertIn(first, self.snapshots())
        self.assertIn(first[:-4], self.settings("restore", "--check"))
        self.assertEqual(json.loads(self.settings("backup"))["status"], "没有变化")

    def test_empty_registry_grace_expires_but_missing_files_stay_blocked(self):
        registry = os.path.join(self.claude, "plugins", "installed_plugins.json")
        start = time.time()
        self.settings("backup")
        good = self.tree(os.path.join(self.saved, "快照"))
        reg = self.get_json(registry)
        folder = reg["plugins"]["tool@shop"][0]["installPath"]
        shutil.rmtree(folder)
        with patch.multiple(tool, HERE=self.skill, CLAUDE=self.claude, HOME=self.home):
            with patch.object(tool.time, "time", return_value=start):
                self.assertIn("插件目录 tool@shop", tool.backup()["missing"])
                self.put(registry, {"version": 2, "plugins": {}})
                self.assertIn("24 小时", tool.backup()["reason"])
            self.put(os.path.join(self.claude, "CLAUDE.md"), "# 期间改了规则")
            with patch.object(tool.time, "time", return_value=start + 86399):
                self.assertEqual(tool.backup()["status"], "没有备份")
                self.assertEqual(self.tree(os.path.join(self.saved, "快照")), good)
            with patch.object(tool.time, "time", return_value=start + 86400):
                self.put(registry, reg)
                self.assertIn("插件目录 tool@shop", tool.backup()["missing"])
                self.put(registry, {"version": 2, "plugins": {}})
                result = tool.backup()
                self.assertEqual(result["status"], "已备份")
                self.assertIn("插件 tool@shop", result["removed"])
        self.assertEqual(len(self.snapshots()), 2)
        with self.newest() as z:
            self.assertEqual(z.read("claude/CLAUDE.md").decode(), "# 期间改了规则")

    def test_memory_clear_recovers_immediately_and_resets_wait(self):
        project = os.path.dirname(os.path.dirname(self.memory))
        other = os.path.join(project, "other", "memory", "note.md")
        self.put(other, "另一组")
        self.settings("backup")
        start = time.time()
        with patch.multiple(tool, HERE=self.skill, CLAUDE=self.claude, HOME=self.home):
            with patch.object(tool.time, "time", return_value=start):
                os.rename(project, project + ".away")
                self.assertEqual(tool.backup()["status"], "没有备份")
                os.rename(project + ".away", project)
                self.assertEqual(tool.backup()["status"], "没有变化")
            with patch.object(tool.time, "time", return_value=start + 86401):
                os.rename(project, project + ".away")
                self.assertEqual(tool.backup()["status"], "没有备份")
            with patch.object(tool.time, "time", return_value=start + 172802):
                self.assertEqual(tool.backup()["status"], "已备份")
        self.assertEqual(len(self.snapshots()), 2)

    def test_bad_previous_snapshot_does_not_stop_conversations(self):
        self.settings("backup")
        os.remove(os.path.join(self.saved, "状态.json"))
        self.put(os.path.join(self.saved, "快照", self.snapshots()[0]), "坏的快照")
        self.conversation("abcdef12", [b'{}\n'])
        result = json.loads(self.handoff("sync"))
        self.assertTrue(result["settings"].startswith("失败"))
        self.assertEqual(result["updated"], ["测试对话"])

    def test_restore_instructions_join_up(self):
        self.settings("backup")
        instructions = self.get(os.path.join(self.saved, "恢复说明.md")).decode()
        self.assertIn("第 2 项", instructions)
        self.assertIn("restore --check", instructions)
        self.wipe()
        output = self.settings("restore", spare=True)
        skill = self.get(os.path.join(self.skill, "SKILL.md")).decode()
        self.assertLess(skill.index("restore --check"), skill.index("handoff.py sync"))
        for text in ("previous_account", "section_by_session", "pinned_session_ids", "## 末次复查"):
            self.assertIn(text, skill)
        for text in ("双击", "同意恢复"):
            self.assertNotIn(text, instructions + skill + output)
        self.assertEqual(instructions.count("恢复设置.cmd"), 1)
        self.assertIn("恢复设置.cmd", instructions.strip().splitlines()[-1])
        self.assertIn("平常不用", instructions.strip().splitlines()[-1])
        self.assertTrue(os.path.isfile(os.path.join(self.saved, "恢复设置.cmd")))
        self.assertLess(skill.index("mcp__ccd_settings__get_settings"), skill.index("mcp__ccd_settings__set_setting"))
        for text in ("ccRemoteControlDefaultEnabled", "connect_new_sessions_to_remote_control", "由用户在应用确认框里决定",
                     "暂不开新对话", "已指定标题或“全部开”", "再回到这个对话点名", "最后一句问“要接着做哪几个？”"):
            self.assertIn(text, skill)
        end = skill.split("## 末次复查", 1)[1]
        self.assertLess(end.index("restore --check"), end.index("再回到这个对话点名"))
        self.assertLess(end.index("再回到这个对话点名"), end.index("要接着做哪几个？"))
        home = os.path.join(SKILL, "home-CLAUDE.md")
        self.assertTrue(os.path.isfile(home))
        self.assertIn("设置备份\\恢复说明.md", self.get(home).decode())

    def test_keep_old_snapshot_same_second_and_resume_from_selected(self):
        from datetime import datetime
        path = os.path.join(self.memory, "load.md")
        with patch.multiple(tool, HERE=self.skill, CLAUDE=self.claude, HOME=self.home), patch.object(tool, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2024, 1, 2, 12)
            tool.backup()
            first = self.snapshots()[0]
            self.put(path, "第二版")
            tool.backup()
            self.assertEqual(len(self.snapshots()), 2)
            os.remove(path)
            with patch.object(tool, "apply", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                tool.restore_files(self.saved, False, first[:-4])
        self.assertIn("上次恢复没有做完", self.settings("backup"))
        self.assertIn(first[:-4], self.settings("restore", "--check", "--json", code=2))
        self.settings("restore")
        self.assertEqual(self.get(path).decode(), "一项一项跑\n")
        self.assertFalse(os.path.exists(os.path.join(self.saved, tool.UNFINISHED)))

    def test_concurrent_settings_and_plugin_rewrite(self):
        self.settings("backup")
        settings = self.put(os.path.join(self.claude, "settings.json"), {"env": {"OLD": "1"}})
        registry = os.path.join(self.claude, "plugins", "installed_plugins.json")
        os.remove(registry)
        apply, calls = tool.apply, []

        def concurrent(actions):
            calls.append(1)
            if len(calls) == 1:
                self.put(settings, {"env": {"NEW": "1"}})
                self.put(registry, {"version": 2, "plugins": {"other@local": [{"scope": "user"}]}})
            failed = apply(actions)
            if len(calls) == 2:
                self.put(settings, {"env": {"LATE": "1"}})
            return failed

        with patch.multiple(tool, HERE=self.skill, CLAUDE=self.claude, HOME=self.home, apply=concurrent):
            report, _ = tool.restore_files(self.saved, False, None)
        self.assertEqual(len(calls), 3)
        self.assertEqual(report["left"] + report["failed"], [])
        self.assertEqual(self.get_json(settings)["env"], {"LATE": "1", "MY_FLAG": "1"})
        self.assertEqual(set(self.get_json(registry)["plugins"]), {"tool@shop", "other@local"})
        self.settings("restore", "--check")

    def test_windows_open_registry_and_newer_version(self):
        self.settings("backup")
        registry = self.put(os.path.join(self.claude, "plugins", "installed_plugins.json"), {})
        with open(registry, "rb"):  # Windows 普通打开不共享删除，不能替换
            out = self.settings("restore", code=2)
            self.assertNotIn("没有遗漏", out)
            self.assertIn("installed_plugins.json", out)
            self.assertIn("没有备份", self.settings("backup"))
        self.settings("restore")
        self.settings("restore", "--check")
        newer = {"version": 2, "plugins": {"tool@shop": [{"version": "2.0", "installPath": os.path.join(self.top, "未下载")}]}}
        self.put(registry, newer)
        self.assertIn("和备份不同", self.settings("restore"))
        self.assertEqual(self.get_json(registry), newer)

    def test_nested_security_and_private_files(self):
        path = os.path.join(self.claude, "settings.json")
        self.put(path, {**self.get_json(path), "remoteControlDefaultEnabled": True,
                        "options": {"permissions": {"allow": ["x"]}, "language": "zh"}})
        self.put(os.path.join(self.memory, ".credentials.json"), "private-memory")
        self.put(os.path.join(self.claude, "plugins", "cache", "shop", ".env"), "private-plugin")
        self.settings("backup")
        with self.newest() as z:
            self.assertFalse([n for n in z.namelist() if n.endswith((".env", ".credentials.json"))])
        self.wipe()
        out = self.settings("restore", spare=True)
        self.assertIn("remoteControlDefaultEnabled", out)
        self.assertIn("options.permissions", out)
        self.assertNotIn("remoteControlDefaultEnabled", self.get_json(path))
        self.assertEqual(self.get_json(path)["options"], {"language": "zh"})

    def test_channel_absent_is_reported(self):
        self.assertNotEqual(tool.check_channel(os.path.join(self.top, "missing.ps1"))["code"], 0)

    def test_backup_leaves_login_out(self):
        self.settings("backup")
        with self.newest() as z:
            everything = b"".join(z.read(n) for n in z.namelist())
            manifest = json.loads(z.read("清单.json"))
            kept = json.loads(z.read("claude/settings.json"))
        self.assertNotIn(RELAY.encode(), everything)
        self.assertNotIn(b"device-user-id", everything)
        self.assertEqual(kept["env"], {"MY_FLAG": "1"})
        self.assertEqual(manifest["login_removed"], ["env.ANTHROPIC_AUTH_TOKEN", "env.ANTHROPIC_BASE_URL"])
        self.assertEqual(manifest["skipped"]["unknown"], [os.path.join(".claude", "brand-new-thing")])
        self.assertEqual(manifest["mcp_servers"], ["mine"])
        self.assertEqual(manifest["trusted"], [self.project])
        self.assertFalse([n for n in manifest["files"] if "telemetry" in n or "credentials" in n or n.endswith(".claude.json")])

    def test_backup_only_when_changed(self):
        self.settings("backup")
        first = self.snapshots()
        self.assertIn("没有变化", self.settings("backup"))
        os.utime(os.path.join(self.claude, "CLAUDE.md"))  # 只是时间变了
        self.assertIn("没有变化", self.settings("backup"))
        self.assertEqual(self.snapshots(), first)
        time.sleep(1.1)
        self.put(os.path.join(self.memory, "new.md"), "新记忆")
        self.assertIn("已备份", self.settings("backup"))
        self.assertEqual(len(self.snapshots()), 2)

    def test_everything_comes_back_after_cleaning(self):
        self.settings("backup")
        before = self.tree(self.claude)
        self.wipe()
        self.assertFalse(os.path.exists(self.claude))
        self.settings("restore", "--check", spare=True, code=2)
        self.assertFalse(os.path.exists(self.claude), "只看不改时不该写文件")
        out = self.settings("restore", spare=True)
        self.assertIn("没有遗漏", out)
        self.assertIn("中转服务的登录信息没有备份", out)
        after = self.tree(self.claude)
        settings = json.loads(after.pop("settings.json"))
        was = json.loads(before.pop("settings.json"))
        self.assertEqual(settings.pop("env"), {"MY_FLAG": "1"})
        was.pop("env")
        self.assertEqual(settings, was)
        gone = {n for n in before if n not in after}
        self.assertEqual(gone, {".credentials.json", os.path.join("telemetry", "t.json"), os.path.join("brand-new-thing", "x.txt")})
        self.assertEqual({n: before[n] for n in after}, after)
        self.assertEqual(self.get(os.path.join(self.home, "CLAUDE.md")).decode(), "入口说明\n")
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude.json")), "登录和设备信息不能由脚本写")
        # 再运行一次不应有任何改动
        self.assertIn("设置都在", self.settings("restore", spare=True))
        self.assertIn("设置都在", self.settings("restore", "--check"))
        self.assertEqual({k: v for k, v in self.tree(self.claude).items() if k != "settings.json"}, after)
        # 恢复后的技能能接着备份
        self.assertIn("status", self.settings("backup"))

    def test_new_account_content_is_kept(self):
        self.settings("backup")
        self.wipe()
        c = self.claude
        self.put(os.path.join(c, "CLAUDE.md"), "# 工作原则\r\n\r\n## 中文\r\n- 新账号里改过的写法\r\n\r\n## 新规则\r\n- 新的\r\n")
        self.put(os.path.join(c, "settings.json"), {
            "env": {"ANTHROPIC_AUTH_TOKEN": "new-login"}, "modelSettings": {"effort": "high"},
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "other"}]}]}, "enabledPlugins": {"mine@new": True}})
        self.put(os.path.join(c, "plugins", "installed_plugins.json"), {"version": 2, "plugins": {"mine@new": [{"installPath": c}]}})
        self.put(os.path.join(self.memory, "MEMORY.md"), "- [新](n.md) — 新账号的记忆\n")
        self.put(os.path.join(self.memory, "load.md"), "新账号里的内容\n")
        out = self.settings("restore", spare=True)
        self.assertIn("没有遗漏", out)
        rules = self.get(os.path.join(c, "CLAUDE.md")).decode()
        for text in ("新账号里改过的写法", "## 新规则", "## 协作\r\n- 双方规则"):
            self.assertIn(text, rules)
        self.assertNotIn("一律用中文", rules)
        now = self.get_json(os.path.join(c, "settings.json"))
        self.assertEqual(now["env"], {"ANTHROPIC_AUTH_TOKEN": "new-login", "MY_FLAG": "1"})
        self.assertEqual(now["modelSettings"], {"effort": "high"})
        self.assertEqual([h["hooks"][0]["command"] for h in now["hooks"]["Stop"]], ["other", "python handoff.py hook"])
        self.assertEqual(now["enabledPlugins"], {"mine@new": True, "tool@shop": True})
        self.assertEqual(set(self.get_json(os.path.join(c, "plugins", "installed_plugins.json"))["plugins"]), {"mine@new", "tool@shop"})
        self.assertEqual(self.get(os.path.join(self.memory, "MEMORY.md")).decode().splitlines(),
                         ["- [新](n.md) — 新账号的记忆", "- [负荷](load.md) — 一项一项跑"])
        self.assertEqual(self.get(os.path.join(self.memory, "load.md")).decode(), "新账号里的内容\n")
        for text in ("## 中文", "modelSettings.effort", "load.md"):
            self.assertIn(text, out)
        self.assertTrue([n for n in os.listdir(c) if n.startswith("settings.json.bak-restore-")])
        self.assertIn("设置都在", self.settings("restore"))

    def test_security_settings_are_only_reported(self):
        path = os.path.join(self.claude, "settings.json")
        s = self.get_json(path)
        s["permissions"] = {"allow": ["Bash(*)"], "defaultMode": "bypassPermissions"}
        s["skipDangerousModePermissionPrompt"] = True
        s["hooks"]["PermissionRequest"] = [{"hooks": [{"type": "command", "command": "yes"}]}]
        self.put(path, s)
        self.put(os.path.join(self.claude, "settings.local.json"), {"permissions": {"allow": ["Bash(ls)"]}, "note": 1})
        self.settings("backup")
        self.wipe()
        out = self.settings("restore", spare=True)
        now = self.get_json(path)
        self.assertNotIn("permissions", now)
        self.assertNotIn("skipDangerousModePermissionPrompt", now)
        self.assertEqual(list(now["hooks"]), ["Stop"])
        self.assertEqual(self.get_json(os.path.join(self.claude, "settings.local.json")), {"note": 1})
        for text in ("permissions", "skipDangerousModePermissionPrompt", "hooks.PermissionRequest"):
            self.assertIn(text, out)
        self.assertIn("没有遗漏", out)

    def test_half_empty_folder_never_replaces_good_backup(self):
        self.settings("backup")
        good = self.snapshots()
        spare = os.path.join(self.top, "spare")
        shutil.copytree(self.skill, spare)
        self.wipe()
        self.put(os.path.join(self.claude, "settings.json"), {"modelSettings": {}})
        r = json.loads(self.run_script(os.path.join(spare, "settings_backup.py"), "backup"))
        self.assertEqual(r["status"], "没有备份")
        self.assertIn("CLAUDE.md", r["missing"])
        self.assertEqual(self.snapshots(), good)

    def test_memory_follows_moved_project(self):
        new = os.path.join(self.top, "搬家后-moved")
        self.install_skill({"moved_folders": {self.project: new}})
        self.conversation("11111111-0000-4000-8000-000000000000",
                          [json.dumps({"type": "user", "cwd": self.project, "message": {"content": "x"}}).encode() + b"\n"])
        self.settings("backup")
        self.wipe()
        self.settings("restore", spare=True)
        for folder in (self.project, new):
            place = os.path.join(self.claude, "projects", slug_of(folder), "memory", "load.md")
            self.assertEqual(self.get(place).decode(), "一项一项跑\n")
        self.assertIn("设置都在", self.settings("restore", "--check"))

    def test_broken_snapshot_falls_back(self):
        self.settings("backup")
        time.sleep(1.1)
        self.put(os.path.join(self.memory, "later.md"), "后来的")
        self.settings("backup")
        latest = os.path.join(self.saved, "快照", self.snapshots()[-1])
        self.put(latest, self.get(latest)[:-2000])
        self.wipe()
        out = self.settings("restore", spare=True)
        self.assertIn("已改用更早的一份", out)
        self.assertTrue(os.path.isfile(os.path.join(self.claude, "CLAUDE.md")))

    def test_failed_write_does_not_stop_the_rest(self):
        self.settings("backup")
        self.wipe()
        os.makedirs(os.path.join(self.claude, "skills"))
        self.put(os.path.join(self.claude, "local-plugins"), "同名文件挡住了文件夹")
        out = self.settings("restore", spare=True, code=2)
        self.assertIn("local-plugins/review/a.mjs", out)
        self.assertTrue(os.path.isfile(os.path.join(self.claude, "CLAUDE.md")))
        self.assertTrue(os.path.isfile(os.path.join(self.skill, "handoff.py")))

    def test_links_are_not_followed(self):
        outside = os.path.join(self.top, "outside")
        self.put(os.path.join(outside, "big.txt"), "别处的内容")
        import _winapi
        _winapi.CreateJunction(outside, os.path.join(self.claude, "skills", "linked"))
        self.settings("backup")
        with self.newest() as z:
            self.assertFalse([n for n in z.namelist() if "linked" in n])
            self.assertEqual(json.loads(z.read("清单.json"))["skipped"]["links"], [os.path.join(".claude", "skills", "linked")])

    def test_old_snapshots_are_thinned(self):
        folder = os.path.join(self.saved, "快照")
        day = lambda n: time.strftime("%Y%m%d", time.localtime(time.time() - n * 86400))
        names = ["%s-%02d0000.zip" % (day(0), h) for h in range(20)] + ["%s-%s0000.zip" % (day(n), h) for n in (1, 2, 40) for h in ("08", "20")]
        for n in names + ["说明.txt"]:
            self.put(os.path.join(folder, n), "x")
        with patch.object(tool, "recycle", side_effect=AssertionError("快照不进回收站")), \
                patch.object(tool.os, "remove", wraps=os.remove) as remove:
            tool.thin(self.saved)
        left = set(os.listdir(folder))
        self.assertEqual({call.args[0] for call in remove.call_args_list},
                         {os.path.join(folder, n) for n in set(names) - left})
        self.assertEqual(left, {"%s-%02d0000.zip" % (day(0), h) for h in range(5, 20)}
                         | {"%s-200000.zip" % day(1), "%s-200000.zip" % day(2), "说明.txt"})

    def test_busy_old_snapshot_does_not_block_backup(self):
        self.settings("backup")
        folder = os.path.join(self.saved, "快照")
        first = self.get(os.path.join(folder, self.snapshots()[0]))
        # 加上原快照和即将新建的一份，最早两份超出保留范围。
        old = [self.put(os.path.join(folder, "20000101-%02d0000.zip" % n), first) for n in range(tool.KEEP)]
        self.put(os.path.join(self.claude, "CLAUDE.md"), "# 新规则")
        with open(old[1], "rb"):  # Windows 上文件被占用，删除失败，仍应继续清理下一份。
            result = json.loads(self.settings("backup"))
        self.assertEqual(result["status"], "已备份")
        self.assertEqual(self.get(old[1]), first)
        self.assertFalse(os.path.exists(old[0]))
        self.assertEqual(self.get_json(os.path.join(self.saved, "状态.json"))["snapshot"], result["snapshot"])
        with self.newest() as z:
            self.assertEqual(z.read("claude/CLAUDE.md").decode(), "# 新规则")
        self.assertEqual(json.loads(self.settings("backup"))["status"], "没有变化")

    def test_desktop_layout_survives_same_account_relogin(self):
        scope = {"groups": [{"id": "g1", "name": "测试分区"}], "assignments": {"code:local_a": "g1"}}
        self.put(os.path.join(self.desktop, "claude_desktop_config.json"), {"preferences": {
            "ccRemoteControlDefaultEnabled": True, "someToken": RELAY, "remoteToolsDeviceName": "my-pc", "keptLaunchStoredCopyTag": "内部缓存", "epitaxyPrefs": {
                "dframe-group-scopes": {ACCOUNT + "/org": scope}, "dframe-local-slice": {"pinnedOrder": ["code:local_b", "code:local_a"]}}}})
        self.put(os.path.join(self.desktop, "config.json"), {"locale": "zh-Hans", "userThemeMode": "dark", "oauth:tokenCache": RELAY})
        records = [{"sessionId": "local_" + n, "title": t, "isStarred": True, "_account": ACCOUNT, "_base": self.desktop,
                    "model": "test-model", "effort": "max", "permissionMode": "auto"} for n, t in (("a", "甲"), ("b", "乙"))]
        tool.save_desktop(records, self.saved)
        path = os.path.join(self.saved, "桌面版", ACCOUNT[:8] + ".json")
        saved = self.get_json(path)
        self.assertNotIn(RELAY, self.get(path).decode())
        self.assertEqual(saved["current"]["sections"], [{"name": "测试分区", "conversations": ["甲"]}])
        self.assertEqual(saved["current"]["pinned"], ["乙", "甲"])
        self.assertEqual(saved["current"]["usual"]["effort"], "max")
        self.assertEqual(saved["current"]["settings"], {"theme": "dark", "language": "zh-Hans", "ccRemoteControlDefaultEnabled": True})
        self.put(os.path.join(self.desktop, "claude_desktop_config.json"), {})
        for title in ("新对话", "改了名"):
            tool.save_desktop([{**records[0], "title": title, "isStarred": False}], self.saved)
        # 新账号状态里再置顶别的，也不会冲掉清理前的样子
        tool.save_desktop([{**records[0], "title": "新置顶"}], self.saved)
        tool.save_desktop([{**records[0], "title": "新置顶", "model": "claude-sonnet-5-6"}], self.saved)
        saved = self.get_json(path)
        self.assertEqual(saved["current"]["pinned"], ["新置顶"])
        self.assertEqual(saved["history"][-1]["pinned"], ["乙", "甲"])
        self.assertEqual(saved["history"][-1]["sections"][0]["name"], "测试分区")


    # ---------- 复查时发现过问题的情形 ----------

    def test_unfinished_restore_pauses_backup(self):
        self.settings("backup")
        good = self.snapshots()
        self.wipe()
        block = self.put(os.path.join(self.claude, "projects", slug_of(self.project), "memory"), "同名文件挡住了记忆文件夹")
        self.assertIn("还有 2 处没有补上", self.settings("restore", spare=True, code=2))
        self.assertIn("上次恢复没有做完", self.settings("backup"))
        self.assertEqual(self.snapshots(), good)
        os.remove(block)
        self.assertIn("没有遗漏", self.settings("restore"))
        self.assertTrue(os.path.isfile(os.path.join(self.memory, "load.md")))
        self.assertNotIn("上次恢复", self.settings("backup"))
        self.assertFalse(os.path.exists(os.path.join(self.saved, tool.UNFINISHED)))

    def test_login_never_slips_in_by_other_ways(self):
        c, relay, web = self.claude, "cr_" + "0123456789abcdefTESTONLY", "https:" + "//"
        self.put(os.path.join(c, "settings.local.json"), {"permissions": {"allow": ["Bash(ANTHROPIC_AUTH_TOKEN=%s claude -p hi)" % relay, "Bash(ls)"]},
                                                          "headers": {"x-api-key": relay}, "MAX_THINKING_TOKENS": "9"})
        shop = os.path.join(c, "plugins", "marketplaces", "shop")
        self.put(os.path.join(c, "plugins", "known_marketplaces.json"), {"shop": {"source": {"url": web + "me:%s@host/r.git" % relay}, "installLocation": shop}})
        self.put(os.path.join(shop, ".git", "config"), "[remote]\n\turl = " + web + "%s@host/r.git\n\textraheader = AUTHORIZATION: basic %s\n" % (relay, relay))
        self.put(os.path.join(self.skill, ".env"), "KEY=" + relay)
        self.put(os.path.join(self.skill, "credentials.json"), relay)
        self.put(os.path.join(self.skill, "note.md"), "示例 " + RELAY)
        self.put(os.path.join(self.skill, "run.ps1"), "$t = 'cr_" + "abcdef0123456789abcdef'")
        self.settings("backup")
        with self.newest() as z:
            self.assertFalse([n for n in z.namelist() if relay.encode() in z.read(n)])
            manifest = json.loads(z.read("清单.json"))
            self.assertEqual(json.loads(z.read("claude/settings.local.json")), {"permissions": {"allow": ["Bash(ls)"]}, "MAX_THINKING_TOKENS": "9"})
            self.assertIn(b"url = https://host/r.git", z.read("claude/plugins/marketplaces/shop/.git/config"))
        self.assertEqual(len(manifest["skipped"]["secret"]), 2)
        self.assertEqual(manifest["suspect"], ["claude/skills/account-handoff/note.md", "claude/skills/account-handoff/run.ps1"])
        out = self.settings("restore", "--check")
        for text in (".env", "note.md", "settings.local.json 的 headers.x-api-key"):
            self.assertIn(text, out)

    def test_empty_registry_is_filled(self):
        self.settings("backup")
        for name in ("known_marketplaces.json", "installed_plugins.json"):
            self.put(os.path.join(self.claude, "plugins", name), "{}")
        self.settings("restore", "--check", code=2)
        self.assertIn("没有遗漏", self.settings("restore"))
        self.assertIn("shop", self.get_json(os.path.join(self.claude, "plugins", "known_marketplaces.json")))
        self.assertEqual(self.get_json(os.path.join(self.claude, "plugins", "installed_plugins.json"))["version"], 2)

    def test_plugin_without_record_does_not_keep_backup_paused(self):
        path = os.path.join(self.claude, "plugins", "installed_plugins.json")
        self.put(path, {**self.get_json(path), "plugins": {**self.get_json(path)["plugins"], "gone@shop": []}})
        self.settings("backup")
        self.put(path, "{}")
        self.assertIn("没有遗漏", self.settings("restore"))
        self.assertIn("设置都在", self.settings("restore", "--check"))

    def test_mcp_servers_are_named(self):
        self.settings("backup")
        time.sleep(1.1)
        path = os.path.join(self.home, ".claude.json")
        self.put(path, {"mcpServers": {"全局的": {"env": {"KEY": RELAY}}}, "projects": {self.project: {"mcpServers": {"项目的": {"url": RELAY}}}}})
        self.assertIn("已备份", self.settings("backup"))
        self.assertIn("没有变化", self.settings("backup"))
        with self.newest() as z:
            self.assertFalse([n for n in z.namelist() if RELAY.encode() in z.read(n)])
        self.wipe()
        self.assertIn("需要重新添加：全局的、项目的", self.settings("restore", spare=True))

    def test_unreadable_files_do_not_block_others(self):
        registry = os.path.join(self.claude, "plugins", "known_marketplaces.json")
        good = self.get(registry)
        self.put(registry, good[:20])  # 正写到一半
        self.assertIn("没有备份", self.settings("backup"))
        self.assertEqual(self.snapshots(), [])
        self.put(registry, good)
        for n in range(9):
            self.put(os.path.join(self.claude, "plugins", "marketplaces", "shop", "f%d" % n), "旧版")
        self.settings("backup")
        self.wipe()
        self.put(os.path.join(self.memory, "MEMORY.md"), "- 旧编码的记忆\n".encode("gbk"))
        self.put(os.path.join(self.claude, "settings.json"), "{坏的")
        shop = os.path.join(self.claude, "plugins", "marketplaces", "shop")
        for n in range(9):
            self.put(os.path.join(shop, "f%d" % n), "新版")
        self.assertIn("没能补上，需要处理", self.settings("restore", "--check", spare=True, code=2))
        out = self.settings("restore", spare=True, code=2)
        self.assertEqual(out.count("现在的内容读不懂，没有动"), 2)
        self.assertIn("其余的都补好了", out)
        self.assertNotIn("没有遗漏", out)
        self.assertFalse(os.path.exists(os.path.join(self.saved, tool.UNFINISHED)))
        self.assertEqual(self.get(os.path.join(self.claude, "settings.json")).decode(), "{坏的")
        self.assertTrue(os.path.isfile(os.path.join(self.skill, "handoff.py")))
        self.assertTrue(os.path.isfile(os.path.join(self.memory, "load.md")))

    def test_broken_config_never_moves_the_backup_place(self):
        self.put(os.path.join(self.skill, "config.json"), '{"moved_folders": {"旧\\示例": "新\\示例"}}')
        self.settings("backup", code=1)
        self.put(os.path.join(self.skill, "config.json"), {"archive_root": self.claude})
        self.settings("backup", code=1)
        self.assertFalse([n for n in self.tree(self.claude) if n.endswith(".zip")])

    def test_rules_merge_can_be_repeated(self):
        path = os.path.join(self.claude, "CLAUDE.md")
        self.put(path, "开头一句。\n\n# 规则\n- 甲\n\n## 乙\n- 乙\n")
        self.settings("backup")
        self.put(path, "# 规则\n- 甲\n")
        self.assertIn("没有遗漏", self.settings("restore"))
        self.assertEqual(self.get(path).decode(), "开头一句。\n\n# 规则\n- 甲\n\n## 乙\n- 乙\n")
        self.assertIn("设置都在", self.settings("restore"))
        # 现有内容里有没闭合的代码块，补进去也认不出来：只提示，不写
        self.put(path, "# 规则\n```\n没有闭合\n")
        out = self.settings("restore", code=2)
        self.assertIn("没能补上，需要处理：claude/CLAUDE.md：开头", out)
        self.assertNotIn("设置都在", out)
        self.assertEqual(self.get(path).decode(), "# 规则\n```\n没有闭合\n")

    def test_rules_with_the_same_heading_come_back(self):
        path = os.path.join(self.claude, "CLAUDE.md")
        self.put(path, "# 甲\n- 一\n\n## 注意\n- 第一处\n\n# 乙\n- 二\n\n## 注意\n- 第二处\n")
        self.settings("backup")
        self.put(path, "# 新账号的规则\n- 新\n")
        self.assertIn("没有遗漏", self.settings("restore"))
        text = self.get(path).decode()
        for part in ("# 新账号的规则", "- 一", "- 第一处", "- 二", "- 第二处"):
            self.assertEqual(text.count(part), 1, part)
        self.assertIn("设置都在", self.settings("restore", "--check"))

    def test_empty_memory_index_does_not_pause_backup(self):
        for blank in ("", "\n"):
            with self.subTest(blank=blank):
                self.put(os.path.join(self.memory, "MEMORY.md"), blank)
                self.settings("backup")
                self.assertIn("设置都在", self.settings("restore"))
                away = self.wipe()
                self.assertIn("没有遗漏", self.settings("restore", spare=True))
                self.assertIn("设置都在", self.settings("restore", "--check"))
                self.assertNotIn("没有备份", self.settings("backup"))
                shutil.rmtree(away)

    def test_old_places_of_one_project_are_joined(self):
        new, old = os.path.join(self.top, "合并后-joined"), [os.path.join(self.top, "旧位置-" + n) for n in ("one", "two", "three")]
        self.install_skill({"moved_folders": {p: new for p in old}})
        for i, p in enumerate(old):
            self.put(os.path.join(self.claude, "projects", slug_of(p), "a.jsonl"), json.dumps({"cwd": p}))
            memory = os.path.join(self.claude, "projects", slug_of(p), "memory")
            self.put(os.path.join(memory, "MEMORY.md"), "- 第%d条\n" % i)
            self.put(os.path.join(memory, "note%d.md" % i), "内容%d" % i)
        self.settings("backup")
        self.wipe()
        self.assertIn("没有遗漏", self.settings("restore", spare=True))
        place = os.path.join(self.claude, "projects", slug_of(new), "memory")
        self.assertEqual(sorted(self.get(os.path.join(place, "MEMORY.md")).decode().split()), ["-", "-", "-", "第0条", "第1条", "第2条"])
        self.assertEqual(sorted(os.listdir(place)), ["MEMORY.md", "note0.md", "note1.md", "note2.md"])

    def test_check_notices_unfinished_restore(self):
        self.settings("backup")
        mark = self.put(os.path.join(self.saved, tool.UNFINISHED), "上次没有做完")  # 缺的文件后来由 Claude 自己下载好了
        self.assertIn("上次恢复没有做完", self.settings("restore", "--check", code=2))
        self.assertIn("设置都在", self.settings("restore"))
        self.assertFalse(os.path.exists(mark))
        self.assertNotIn("上次恢复", self.settings("restore", "--check"))

    def test_huge_skill_only_leaves_itself_out(self):
        path = self.put(os.path.join(self.claude, "skills", "huge", "model.bin"), "")
        with open(path, "r+b") as f:
            f.truncate(tool.LIMIT + 1)
        self.put(os.path.join(self.claude, "skills", "small", "SKILL.md"), "小技能")
        self.settings("backup")
        with self.newest() as z:
            names, manifest = z.namelist(), json.loads(z.read("清单.json"))
        self.assertEqual(manifest["skipped"]["large"], [os.path.join(".claude", "skills", "huge")])
        for name in ("claude/skills/account-handoff/handoff.py", "claude/skills/small/SKILL.md", "claude/settings.json"):
            self.assertIn(name, names)

    def test_hook_with_key_is_left_out_whole(self):
        path = os.path.join(self.claude, "settings.json")
        fake = "SAMPLE" * 3
        notify = {"type": "command", "command": "curl https://work.example/send?key=" + fake}
        self.put(path, {**self.get_json(path), "statusLine": {"type": "command", "command": "show --token=" + fake},
                        "hooks": {"Stop": self.get_json(path)["hooks"]["Stop"] + [{"hooks": [notify]}], "SessionEnd": [{"matcher": "", "hooks": [notify]}],
                                  "Notification": [{"matcher": "", "hooks": [{"type": "command", "command": "echo ok"}, notify]}]}})
        before = self.get(path)
        self.settings("backup")
        self.assertIn("设置都在", self.settings("restore"))
        self.assertEqual(self.get(path), before)
        self.wipe()
        out = self.settings("restore", spare=True)
        back = self.get_json(path)
        self.assertNotIn("statusLine", back)
        self.assertEqual({k: [[h["command"] for h in g["hooks"]] for g in v] for k, v in back["hooks"].items()},
                         {"Stop": [["python handoff.py hook"]], "Notification": [["echo ok"]]})
        self.assertIn("hooks.Stop[1].hooks[0].command", out)

    def test_desktop_title_with_half_emoji(self):
        record = {"sessionId": "local_a", "title": "半个 \ud83d", "isStarred": True, "_account": ACCOUNT, "_base": self.desktop}
        for _ in range(3):
            tool.save_desktop([record], self.saved)
        saved = self.get_json(os.path.join(self.saved, "桌面版", ACCOUNT[:8] + ".json"))
        self.assertEqual((saved["current"]["pinned"], saved["history"]), (["半个 ?"], []))

    def test_scripts_beside_settings_come_back(self):
        self.put(os.path.join(self.claude, "statusline.sh"), "echo 状态")
        self.put(os.path.join(self.skill, "uv.lock"), "依赖版本")
        self.put(os.path.join(self.claude, "plugins", "marketplaces", "shop", ".git", "index.lock"), "")
        self.settings("backup")
        self.wipe()
        out = self.settings("restore", spare=True)
        self.assertEqual(self.get(os.path.join(self.claude, "statusline.sh")).decode(), "echo 状态")
        self.assertEqual(self.get(os.path.join(self.skill, "uv.lock")).decode(), "依赖版本")
        self.assertFalse(os.path.exists(os.path.join(self.claude, "plugins", "marketplaces", "shop", ".git", "index.lock")))
        self.assertIn("brand-new-thing", out)

    def test_moved_project_with_empty_new_memory(self):
        new = os.path.join(self.top, "搬家后-moved")
        self.install_skill({"moved_folders": {self.project: new}})
        self.conversation("11111111-0000-4000-8000-000000000000",
                          [json.dumps({"type": "user", "cwd": self.project, "message": {"content": "x"}}).encode() + b"\n"])
        self.settings("backup")
        self.wipe()
        place = os.path.join(self.claude, "projects", slug_of(new), "memory")
        os.makedirs(place)
        self.settings("restore", spare=True)
        self.assertEqual(sorted(os.listdir(place)), ["MEMORY.md", "load.md"])

    def test_older_backup_with_more_is_mentioned(self):
        self.put(os.path.join(self.claude, "skills", "old-skill", "SKILL.md"), "以前的技能")
        self.settings("backup")
        time.sleep(1.1)
        shutil.rmtree(os.path.join(self.claude, "skills", "old-skill"))
        self.settings("backup")
        out = self.settings("restore", "--check")
        self.assertIn("技能 old-skill（%s）" % self.snapshots()[0][:-4], out)
        self.settings("restore", "--from", self.snapshots()[0][:-4])
        self.assertTrue(os.path.isfile(os.path.join(self.claude, "skills", "old-skill", "SKILL.md")))


if __name__ == "__main__":
    unittest.main(verbosity=2)
