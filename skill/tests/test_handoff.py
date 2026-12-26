# -*- coding: utf-8 -*-
import gzip
import json
import os
import random
import re
import shutil
import sys
import time
import unittest

from unittest.mock import patch

from common import ACCOUNT, ORG, SKILL, FakeComputer

SID = "12345678-0000-4000-8000-000000000001"
NEW = "cccccccc-1111-4222-8333-444444444444"
FRESH = "99999999-0000-4000-8000-000000000009"


def message(n, role, text, **more):
    tools = more.pop("tools", [])
    content = [{"type": "text", "text": text}] + [{"type": "tool_use", "name": k, "input": v} for k, v in tools] if role == "assistant" else text
    return (json.dumps({"type": role, "uuid": "00000000-0000-4000-8000-%012x" % n, "timestamp": "2024-01-02T%02d:%02d:00.000Z" % (n // 60 % 24, n % 60),
                        "message": {"role": role, "content": content}, **more}, ensure_ascii=False) + "\n").encode("utf-8")


def sample():
    """一段有代表性的对话：任务清单、压缩摘要、旁支、重复行、工具结果和很长的内容。"""
    out, n = [b'{"type":"queue-operation"}\n'], 0
    for i in range(60):
        n += 1
        out.append(message(n, "user", "第 %d 个要求 😀 " % i + "字" * (i * 97 % 2300)))
        n += 1
        tools = [("Edit", {"file_path": "示例项目\\文件%d.txt" % (i % 50)})]
        if i % 7 == 0:
            tools.append(("mcp__ccd_turn__update_plan", {"items": [{"content": "步骤%d-%d" % (i, k), "status": s} for k, s in
                                                                    enumerate(("in_progress", "pending", "pending"))]}))
        elif i % 7 == 2:
            tools.append(("mcp__ccd_turn__update_plan", {"advance": True}))
        elif i % 7 == 4:
            tools.append(("mcp__ccd_turn__update_plan", {"done": [2], "start": 3}))
        out.append(message(n, "assistant", "回复 %d\n" % i + "答" * (i * 331 % 7000), tools=tools))
        out.append((json.dumps({"type": "user", "uuid": "r%d" % i, "message": {"content": [{"type": "tool_result", "content": "x" * 500}]}}) + "\n").encode())
        if i % 9 == 0:
            out.append(message(5000 + i, "assistant", "旁支内容", isSidechain=True))
        if i % 11 == 0:
            out.append(out[-3])  # 同一条消息写了两次
        if i in (20, 45):
            out.append(message(6000 + i, "user", "压缩摘要 %d " % i + "要" * 9000, isCompactSummary=True))
        if i % 13 == 0:
            out.append(message(7000 + i, "user", "系统附带的说明", isMeta=True))
    return out


class Handoff(FakeComputer):
    def setUp(self):
        super().setUp()
        self.install_skill()

    def texts(self, folder):
        return [self.get(os.path.join(folder, n)).decode() for n in ("完整对话.md", "进度摘要.md")]

    def test_growing_archive_equals_one_pass(self):
        lines = sample()
        whole = b"".join(lines)
        src = self.conversation(SID, lines)
        self.handoff("sync")
        folder = self.folder_of(SID)
        expected = self.texts(folder)
        self.assertEqual(self.unpacked(folder), whole)
        self.assertIn("步骤56-", expected[1])
        self.assertNotIn("旁支内容", expected[0])
        self.assertNotIn("系统附带", expected[0])
        # 换一台“空电脑”，分很多次存，每次断在随机位置（包括半行和半个汉字）
        self.archive = os.path.join(self.top, "archive2")
        self.install_skill()
        rnd = random.Random(5)
        for cut in sorted(rnd.randrange(1, len(whole)) for _ in range(9)) + [len(whole)]:
            self.put(src, whole[:cut])
            self.handoff("sync")
            packed = self.unpacked(self.folder_of(SID))
            self.assertEqual(packed, whole[:cut][:len(packed)])
            self.assertLess(cut - len(packed), 30000)
        folder2 = self.folder_of(SID)
        self.assertEqual(self.unpacked(folder2), whole)
        self.assertEqual(self.texts(folder2)[0], expected[0])
        self.assertEqual(self.texts(folder2)[1], expected[1])
        self.assertEqual(json.loads(self.handoff("sync"))["updated"], [])

    def test_same_text_as_previous_version(self):
        old = os.environ.get("HANDOFF_PREVIOUS")
        if not old:
            self.skipTest("没有指定旧版脚本")
        self.conversation(SID, sample())
        self.handoff("sync")
        new = self.texts(self.folder_of(SID))
        self.archive = os.path.join(self.top, "archive2")
        self.put(os.path.join(self.top, "old", "handoff.py"), self.get(old))
        self.put(os.path.join(self.top, "old", "config.json"), {"archive_root": self.archive})
        self.run_script(os.path.join(self.top, "old", "handoff.py"), "sync")
        self.assertEqual(new, self.texts(self.folder_of(SID)))

    def test_continues_archive_made_by_previous_version(self):
        lines = sample()
        src = self.conversation(SID, lines[:100])
        self.handoff("sync")
        folder = self.folder_of(SID)
        os.remove(os.path.join(folder, "解析进度.json"))  # 旧版没有这个文件
        gz = os.path.join(folder, "原始记录.jsonl.gz")
        first = gzip.compress(b"".join(lines[:100]), 5)
        self.put(gz, first)
        self.put(src, b"".join(lines))
        self.handoff("sync")
        self.assertTrue(self.get(gz).startswith(first), "应接着往后加，而不是整份重压")
        self.assertEqual(self.unpacked(folder), b"".join(lines))

    def test_interrupted_write_is_repaired(self):
        lines = sample()
        src = self.conversation(SID, lines[:80])
        self.handoff("sync")
        folder = self.folder_of(SID)
        for name in ("原始记录.jsonl.gz", "完整对话.md"):
            with open(os.path.join(folder, name), "ab") as f:
                f.write(b"\x1f\x8b half written")
        self.put(src, b"".join(lines))
        self.handoff("sync")
        self.assertEqual(self.unpacked(folder), b"".join(lines))
        self.assertNotIn("half written", self.texts(folder)[0])
        # 存档本身缺了一截时整份重做
        self.put(os.path.join(folder, "原始记录.jsonl.gz"), b"\x1f\x8b broken")
        self.put(src, b"".join(lines) + message(9001, "user", "最后一条"))
        self.handoff("sync")
        self.assertIn("最后一条", self.unpacked(folder).decode())
        self.assertEqual(self.texts(folder)[0].count("第 3 个要求"), 1)

    def test_rewritten_transcript_is_archived_again(self):
        src = self.conversation(SID, sample())
        self.handoff("sync")
        other = [message(1, "user", "换了内容"), message(2, "assistant", "好的")]
        self.put(src, b"".join(other))
        self.handoff("sync")
        folder = self.folder_of(SID)
        self.assertEqual(self.unpacked(folder), b"".join(other))
        self.assertNotIn("第 3 个要求", self.texts(folder)[0])

    def test_new_title_keeps_text(self):
        lines = sample()
        self.conversation(SID, lines[:60], title="旧标题")
        self.handoff("sync")
        before = self.texts(self.folder_of(SID))[0]
        self.record(SID, title="新标题：第二版")
        self.handoff("sync")
        folder = self.folder_of(SID)
        self.assertTrue(os.path.basename(folder).startswith("新标题：第二版"))
        after = self.texts(folder)[0]
        self.assertEqual(after.split("\n", 1), ["# 新标题：第二版（完整对话文字）", before.split("\n", 1)[1]])

    def test_project_memory_is_copied(self):
        src = self.conversation(SID, sample()[:5])
        memory = os.path.join(os.path.dirname(src), "memory")
        self.put(os.path.join(memory, "MEMORY.md"), "- 记忆一\n")
        self.handoff("sync")
        copy = os.path.join(self.folder_of(SID), "项目记忆", "MEMORY.md")
        self.assertEqual(self.get(copy).decode(), "- 记忆一\n")
        self.assertIn("项目记忆", self.texts(self.folder_of(SID))[1])
        self.put(os.path.join(memory, "MEMORY.md"), "- 记忆一\n- 记忆二\n")  # 对话本身没有变
        self.handoff("sync")
        self.assertIn("记忆二", self.get(copy).decode())
        rows = json.loads(self.handoff("list", "--all"))["conversations"]
        self.assertEqual(rows[0]["memory_copy"], os.path.dirname(copy))
        self.wipe()
        self.handoff_from_spare_copy()
        self.assertIn("记忆二", self.get(copy).decode(), "清理之后存档里的记忆还在")

    def test_failed_memory_recycle_keeps_old_file_and_continues(self):
        h = self.module()
        src = self.conversation(SID, [message(1, "user", "这轮仍要存档")])
        rec = {"cliSessionId": SID, "_account": ACCOUNT, "title": "记忆清理测试", "cwd": self.project}
        self.put(os.path.join(os.path.dirname(src), "memory", "MEMORY.md"), "当前记忆")
        folder = h.archive_folder(rec)[0]
        memory = os.path.join(folder, "项目记忆")
        blocked = self.put(os.path.join(memory, "a.md"), "保留旧副本")
        other = self.put(os.path.join(memory, "b.md"), "可回收")
        moved = os.path.join(self.top, "已回收.md")

        def recycle(path):
            if path == blocked:
                raise OSError("此磁盘无法回收")
            os.rename(path, moved)

        failed = []
        with patch.object(h, "recycle", side_effect=recycle) as attempted:
            self.assertTrue(h.archive(rec, src, failed))
        self.assertEqual([call.args[0] for call in attempted.call_args_list], [blocked, other])
        self.assertEqual(failed, [])
        self.assertEqual(self.get(blocked).decode(), "保留旧副本")
        self.assertEqual(self.get(moved).decode(), "可回收")
        self.assertEqual(self.get(os.path.join(memory, "MEMORY.md")).decode(), "当前记忆")
        self.assertIn("这轮仍要存档", self.texts(folder)[0])

    def handoff_from_spare_copy(self):
        spare = os.path.join(self.top, "spare", "handoff.py")
        self.put(spare, self.get(os.path.join(SKILL, "handoff.py")))
        self.put(os.path.join(self.top, "spare", "config.json"), {"archive_root": self.archive})
        return self.run_script(spare, "sync")

    def test_archives_survive_cleaning(self):
        self.conversation(SID, sample())
        self.handoff("sync")
        before = self.tree(self.folder_of(SID))
        self.wipe()
        self.handoff_from_spare_copy()
        self.assertEqual(self.tree(self.folder_of(SID)), before)

    def test_only_current_project_transcripts_are_used(self):
        original = self.conversation(SID, sample())
        self.wipe()
        self.install_skill()
        self.record(SID)
        self.assertEqual(json.loads(self.handoff("sync"))["no_transcript"], ["测试对话"])
        current = self.conversation(SID, [message(1, "user", "现有项目正文")])
        self.assertEqual(current, original)
        self.assertEqual(json.loads(self.handoff("sync"))["updated"], ["测试对话"])
        self.assertEqual(self.unpacked(self.folder_of(SID)), self.get(current))

    def test_list_shows_what_the_current_account_lacks(self):
        other = "99999999-0000-4000-8000-000000000009"
        self.conversation(SID, sample()[:9], title="当前账号的")
        self.conversation(other, sample()[:9], title="旧账号的", account="cccccccc-1111-4222-8333-444444444444")
        self.handoff("sync")
        self.env["CLAUDE_CODE_SESSION_ID"] = SID
        titles = lambda *a: [m["title"] for m in json.loads(self.handoff("list", *a))["conversations"]]
        self.assertEqual(titles(), ["旧账号的"])
        self.assertEqual(sorted(titles("--all")), ["当前账号的", "旧账号的"])
        # 清理后重新登录同一个账号，原来的对话已经不在应用里，也要列出来
        self.wipe()
        fresh = "77777777-0000-4000-8000-000000000007"
        self.install_skill()
        self.conversation(fresh, sample()[:3], title="新开的")
        self.env["CLAUDE_CODE_SESSION_ID"] = fresh
        self.assertEqual(sorted(titles()), ["当前账号的", "旧账号的"])

    def test_settings_are_saved_with_conversations(self):
        self.install_settings()
        self.conversation(SID, sample()[:9])
        r = json.loads(self.handoff("sync"))
        self.assertTrue(r["settings"].startswith("已备份"), r)
        self.assertEqual(r["failed"], [])
        self.assertTrue(os.path.isfile(os.path.join(self.saved, "恢复设置.cmd")))
        self.assertTrue(os.path.isfile(os.path.join(self.saved, "桌面版", ACCOUNT[:8] + ".json")))
        self.assertIn("设置备份：已备份", self.get(os.path.join(self.archive, "总目录.md")).decode())

    def test_switch_without_wipe(self):
        self.switch(False)

    def test_switch_after_wipe(self):
        self.switch(True)

    def switch(self, wipe):
        self.install_settings()
        title = "接力  同名"
        self.conversation(SID, [message(1, "user", "未完工作")], title=title, isStarred=True)
        # 桌面编号通常不同于 cliSessionId。
        old = os.path.join(self.desktop, "claude-code-sessions", ACCOUNT, ORG, "local_" + SID + ".json")
        local = os.path.join(os.path.dirname(old), "local_desktop.json")
        self.put(local, {**self.get_json(old), "sessionId": "local_desktop"})
        os.remove(old)
        self.conversation("bbbbbbbb", [message(2, "user", "另一个任务")], title=title, lastActivityAt=1)
        scratch = os.path.join(self.top, "scratch-workspaces", "w")
        self.put(os.path.join(scratch, "draft.md"), "初稿")
        self.record("bbbbbbbb", title=title, cwd=scratch, lastActivityAt=1)
        desktop_config = os.path.join(self.desktop, "claude_desktop_config.json")
        scope = {"groups": [{"id": "g", "name": "工作"}], "assignments": {"code:local_desktop": "g"}}
        self.put(desktop_config, {"preferences": {"epitaxyPrefs": {"dframe-group-scopes": {ACCOUNT + "/org": scope}}}})
        self.env["CLAUDE_CODE_SESSION_ID"] = SID
        self.assertTrue(json.loads(self.handoff("sync"))["settings"].startswith("已备份"))
        saved = os.path.join(self.saved, "桌面版", ACCOUNT[:8] + ".json")
        layout = self.get_json(saved)["current"]
        self.assertEqual(layout["section_by_session"], {"local_desktop": "工作"})
        self.assertEqual(layout["pinned_session_ids"], ["local_desktop"])
        self.put(os.path.join(scratch, "draft.md"), "最后保存的内容")
        self.handoff("sync")
        shutil.rmtree(scratch)
        if wipe:
            self.wipe()
            self.put(os.path.join(self.claude, "settings.json"), {"env": {"NEW": "1"}})
            self.put(os.path.join(self.claude, "plugins", "installed_plugins.json"), {})
            self.settings("restore", "--check", spare=True, code=2)
            self.settings("restore", spare=True)
            self.assertEqual(self.get_json(os.path.join(self.claude, "settings.json"))["env"], {"NEW": "1", "MY_FLAG": "1"})
        self.put(desktop_config, {"preferences": {}})
        self.put(os.path.join(self.desktop, "config.json"), {"lastKnownAccountUuid": NEW})
        self.env.pop("CLAUDE_CODE_SESSION_ID")
        self.settings("restore", "--check")
        self.assertEqual(json.loads(self.handoff("sync"))["failed"], [])
        result = json.loads(self.handoff("list"))
        self.assertEqual((result["current_account"], result["previous_account"]), (NEW, ACCOUNT))
        self.assertEqual(self.get_json(saved)["current"], layout)
        self.env["CLAUDE_CODE_SESSION_ID"] = FRESH
        self.assertEqual(json.loads(self.handoff("list"))["current_account"], NEW)
        self.conversation(FRESH, [message(3, "user", "读取上一个账号的信息")], account=NEW, lastActivityAt=1899000000000)
        self.assertEqual(json.loads(self.handoff("sync"))["failed"], [])
        rows = json.loads(self.handoff("list"))["conversations"]
        self.assertEqual([r["title"] for r in rows], [title, title])
        self.assertEqual((rows[0]["session_id"], rows[0]["pinned"], rows[0]["cwd"]), ("local_desktop", True, self.project))
        self.assertTrue(os.path.isfile(os.path.join(rows[0]["memory_copy"], "MEMORY.md")))
        self.assertFalse(rows[1]["cwd_exists"])
        self.assertEqual(self.get(os.path.join(rows[1]["workspace_copy"], "draft.md")).decode(), "最后保存的内容")
        self.assertTrue(os.path.isfile(os.path.join(self.memory, "load.md")))
        self.assertIn("tool@shop", self.get_json(os.path.join(self.claude, "plugins", "installed_plugins.json"))["plugins"])
        self.assertIn("Stop", self.get_json(os.path.join(self.claude, "settings.json"))["hooks"])
        self.settings("restore", "--check")
        self.handoff("hook")
        self.assertFalse(os.path.isfile(os.path.join(self.archive, "最近一次错误.txt")))

    def test_unknown_identity_and_metadata_refresh(self):
        self.conversation(SID, [message(1, "user", "旧")], lastActivityAt=None)
        self.conversation(FRESH, [message(2, "user", "新")], account=NEW, lastActivityAt=1)
        self.handoff("sync")
        result = json.loads(self.handoff("list"))
        self.assertIsNone(result["current_account"])
        self.assertEqual([r["account"] for r in result["conversations"]], [ACCOUNT, NEW])
        self.record(FRESH, account=NEW, lastActivityAt="2026-12-24T19:00:00Z")
        self.handoff("sync")
        self.assertEqual(json.loads(self.handoff("list"))["conversations"][0]["account"], NEW)
        self.env["CLAUDE_CODE_SESSION_ID"] = "local_" + FRESH
        self.assertEqual(json.loads(self.handoff("list"))["previous_account"], ACCOUNT)
        self.env["CLAUDE_CODE_SESSION_ID"] = "没有登记"
        self.assertIsNone(json.loads(self.handoff("list"))["current_account"])
        self.install_skill({"moved_folders": {self.project: os.path.join(self.top, "搬走了")}})
        row = json.loads(self.handoff("list"))["conversations"][0]
        self.assertFalse(row["cwd_exists"])
        self.assertTrue(row["cwd"].endswith("搬走了"))

    def test_prune_requires_current_owner_marker_and_no_registration(self):
        self.conversation(SID, [message(1, "user", "保留")])
        self.handoff("sync")
        moved = []
        h = self.module(recycle=moved.append)
        root = os.path.join(self.desktop, "claude-code-sessions")
        record = os.path.join(root, ACCOUNT, ORG, "local_" + SID + ".json")
        with patch.dict(os.environ, CLAUDE_CODE_SESSION_ID=FRESH):
            os.remove(record)
            self.assertEqual(h.prune(), ([], []))
            self.record(FRESH, account=NEW)
            self.put(os.path.join(root, NEW, ORG, "deleted_" + SID), "")
            self.assertEqual(h.prune(), ([], []))
            self.put(os.path.join(root, ACCOUNT, ORG, "deleted_" + SID), "")
            self.assertEqual(h.prune(), ([], []))
            self.record(FRESH)
            os.remove(os.path.join(root, NEW, ORG, "local_" + FRESH + ".json"))
            self.put(record, "{写了一半")
            self.assertEqual(h.prune(), ([], []))
            os.remove(record)
            self.assertEqual(h.prune(), (["测试对话"], []))
            self.assertEqual(moved, [self.folder_of(SID)])

    def test_exclusions_and_unusable_workspace(self):
        self.install_settings()
        self.install_skill({"excluded_sessions": {"local_" + SID: "排除"}})
        self.conversation(SID, [message(1, "user", "跳过")], title="保密", isStarred=True)
        self.conversation(FRESH, [message(2, "user", "正常")])
        scratch = os.path.join(self.top, "scratch-workspaces", "w")
        self.put(os.path.join(scratch, ".env"), "不应存档")
        self.record(FRESH, cwd=scratch)
        self.handoff("sync")
        rows = json.loads(self.handoff("list", "--all"))["conversations"]
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["workspace_copy"])
        self.assertNotIn("保密", self.get(os.path.join(self.saved, "桌面版", ACCOUNT[:8] + ".json")).decode())
        self.put(os.path.join(scratch, "a.md"), "文件")
        self.handoff("sync")
        workspace = json.loads(self.handoff("list"))["conversations"][0]["workspace_copy"]
        self.assertEqual(os.listdir(workspace), ["a.md"])
        shutil.rmtree(workspace)
        self.assertIsNone(json.loads(self.handoff("list"))["conversations"][0]["workspace_copy"])

    def test_settings_failure_does_not_stop_conversations(self):
        self.install_settings()
        self.put(os.path.join(self.archive, "设置备份"), "这里本该是文件夹")
        self.conversation(SID, sample()[:9])
        r = json.loads(self.handoff("sync"))
        self.assertEqual(r["updated"], ["测试对话"])
        self.assertTrue(r["settings"].startswith("失败"))

    def test_workspace_skips_bad_files_and_retries(self):
        h = self.module()
        scratch = os.path.join(self.top, "scratch-workspaces", "w")
        src = self.conversation(SID, [message(1, "user", "保存工作区")])
        rec = {"cliSessionId": SID, "_account": ACCOUNT, "title": "工作区", "cwd": scratch}
        for n in range(4):
            self.put(os.path.join(scratch, "%d.md" % n), "内容%d" % n)
        # 按实际遍历顺序模拟首项占用、第二项无法取大小、第三项不能检查链接。
        busy, unreadable, inaccessible, last = [p for _, p in h.settings_backup.walk(scratch, [])]
        folder = h.archive_folder(rec)[0]
        workspace = os.path.join(folder, "工作区")
        prior = self.put(os.path.join(workspace, os.path.basename(busy)), "上次的内容")
        os.utime(prior, (1, 1))
        copy, size, link = shutil.copy2, os.path.getsize, h.settings_backup.is_link

        def copy_file(p, q):
            if p == busy:
                self.put(q, "只写了一半")
                raise PermissionError
            return copy(p, q)

        def file_size(p):
            if p == unreadable:
                raise PermissionError
            return size(p)

        def check_link(p):
            if p == inaccessible:
                raise PermissionError(13, "无法读取", p)
            return link(p)

        failed = []
        with patch.object(shutil, "copy2", copy_file), patch.object(os.path, "getsize", file_size), \
                patch.object(h.settings_backup, "is_link", check_link):
            h.archive(rec, src, failed)
        self.assertEqual(len(failed), 1)
        self.assertIn("跳过 3 项", failed[0])
        for path in (busy, unreadable, inaccessible):
            self.assertIn(os.path.basename(path), failed[0])
        self.assertEqual(self.get(prior).decode(), "上次的内容")
        self.assertEqual(self.get(os.path.join(workspace, os.path.basename(last))), self.get(last))
        self.assertEqual(len(os.listdir(workspace)), 2)
        self.assertEqual(self.get_json(os.path.join(folder, "meta.json"))["workspace_copy"], workspace)
        failed.clear()
        h.archive(rec, src, failed)
        self.assertEqual(failed, [])
        self.assertEqual(self.tree(workspace), self.tree(scratch))

    def test_busy_hook_leaves_a_note_and_goes(self):
        import msvcrt
        self.conversation(SID, sample()[:9])
        note = os.path.join(self.archive, ".待存档")
        os.makedirs(self.archive)
        with open(os.path.join(self.archive, ".lock"), "a+") as f:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            start = time.time()
            self.handoff("hook")
            self.assertLess(time.time() - start, 15)
            self.assertTrue(os.path.exists(note))
            self.assertFalse(os.path.exists(os.path.join(self.archive, "对话存档")))
        error = self.put(os.path.join(self.archive, "最近一次错误.txt"), "以前的错误")
        self.handoff("hook")
        self.assertFalse(os.path.exists(note))
        self.assertEqual(self.texts(self.folder_of(SID))[0].count("## 用户"), 2)
        self.assertFalse(os.path.exists(error), "全部存好后旧错误应当清掉")

    # ---------- 在同一个进程里模拟中途被打断和同时运行 ----------

    def module(self, **replaced):
        """载入脚本，把存档位置和要替换的函数换掉，测试结束后还原。"""
        sys.path.insert(0, SKILL)
        import handoff
        os.makedirs(self.archive, exist_ok=True)
        for name, value in {"ROOT": self.archive, "CONFIG": {}, "HOME": self.home, "LOCAL": self.env["LOCALAPPDATA"],
                            "ROAMING": self.env["APPDATA"], **replaced}.items():
            self.addCleanup(setattr, handoff, name, getattr(handoff, name))
            setattr(handoff, name, value)
        return handoff

    def test_noted_work_is_done_after_release(self):
        note, calls = os.path.join(self.archive, ".待存档"), []

        def sync():
            calls.append(os.path.exists(note))
            if len(calls) < 3:
                open(note, "w").close()  # 存档途中另一个对话也结束了一轮
            return {"failed": []}
        handoff = self.module(sync=sync)
        for run in (handoff.take_turns, lambda: handoff.take_turns(90)):  # 自动存档和手动存档都要补做
            calls.clear()
            open(note, "w").close()
            self.assertEqual(run(), {"failed": []})
            self.assertEqual(calls, [False, False, False])
            self.assertFalse(os.path.exists(note))

    def test_stuck_note_does_not_loop_forever(self):
        calls = []
        handoff = self.module(sync=lambda: calls.append(1) or {"failed": []})
        with open(os.path.join(self.archive, ".待存档"), "w"):  # 一直被别的程序占着，删不掉
            self.assertEqual(handoff.take_turns(), {"failed": []})
        self.assertEqual(len(calls), 20)

    def interrupted(self, handoff, src, title, where):
        """在 where 这一步被强制结束。"""
        rec = {"cliSessionId": SID, "_account": ACCOUNT, "title": title, "cwd": self.project}
        original = getattr(handoff, where)

        def stop(path, *a):
            if where != "write_text" or path.endswith("解析进度.json"):
                raise KeyboardInterrupt
            return original(path, *a)
        setattr(handoff, where, stop)
        with self.assertRaises(KeyboardInterrupt):
            handoff.archive(rec, src, [])
        setattr(handoff, where, original)

    def check_whole(self, handoff, src, title, content):
        rec = {"cliSessionId": SID, "_account": ACCOUNT, "title": title, "cwd": self.project}
        failed = []
        self.assertTrue(handoff.archive(rec, src, failed))
        self.assertEqual(failed, [])
        folder = self.folder_of(SID)
        self.assertEqual(self.unpacked(folder), content)
        text = self.texts(folder)[0]
        fresh = handoff.fresh()
        clean = os.path.join(self.top, "一次写完.md")
        handoff.append_md(clean, fresh, title, handoff.read_new(src, len(content), fresh))
        self.assertEqual(text, self.get(clean).decode())
        os.remove(clean)

    def test_interrupted_rebuild_and_rename(self):
        handoff, lines = self.module(), sample()
        for lost, where in (("完整对话.md", "write_text"), ("原始记录.jsonl.gz", "append_md"), (None, "write_text")):
            with self.subTest(lost=lost, where=where):
                src = self.conversation(SID, lines[:40])
                self.check_whole(handoff, src, "短", b"".join(lines[:40]))
                self.put(src, b"".join(lines[:80]))
                self.check_whole(handoff, src, "短", b"".join(lines[:80]))
                self.put(src, b"".join(lines[:120]))
                title = "短"
                if lost:
                    os.remove(os.path.join(self.folder_of(SID), lost))
                else:
                    title = "换成一个长得多的新标题"
                self.interrupted(handoff, src, title, where)
                self.put(src, b"".join(lines))
                self.check_whole(handoff, src, title, b"".join(lines))
                handoff.shutil.rmtree(os.path.join(self.archive, "对话存档"))

    def test_conversation_that_starts_empty(self):
        lines = sample()
        for begin in (b"", lines[1][:50]):
            src = self.conversation(SID, [begin])
            self.handoff("sync")
            for n in (30, 90, len(lines)):
                self.put(src, b"".join(lines[:n]))
                self.handoff("sync")
                self.assertEqual(self.unpacked(self.folder_of(SID)), b"".join(lines[:n]))

    def test_half_emoji_does_not_stop_archiving(self):
        half = "被截断的表情 \ud83d"
        lines = [(json.dumps({"type": r, "uuid": "00000000-0000-4000-8000-%012x" % n, "timestamp": "", "message": {"content": half + str(n)}}) + "\n").encode()
                 for n, r in enumerate(("user", "assistant", "user"))]
        src = self.conversation(SID, lines[:2])
        path = os.path.join(self.desktop, "claude-code-sessions")
        for base, _, names in os.walk(path):
            for n in names:
                self.put(os.path.join(base, n), json.dumps({**self.get_json(os.path.join(base, n)), "title": "标题 \ud83d 结尾"}))
        self.assertEqual(json.loads(self.handoff("sync"))["failed"], [])
        self.assertEqual(json.loads(self.handoff("sync"))["updated"], [])
        self.put(src, b"".join(lines))
        r = json.loads(self.handoff("sync"))
        self.assertEqual((r["failed"], len(r["updated"])), ([], 1))
        self.assertEqual(self.texts(self.folder_of(SID))[0].count("被截断的表情"), 3)
        self.assertEqual(len(json.loads(self.handoff("list", "--all"))["conversations"]), 1)

    def test_broken_config_stops_everything(self):
        self.conversation(SID, sample()[:9])
        self.put(os.path.join(self.skill, "config.json"), "{坏的")
        self.handoff("sync", code=1)
        self.handoff("list", code=1)
        self.assertFalse(os.path.exists(self.archive))
        self.put(os.path.join(self.skill, "config.json"), "[]")
        self.handoff("sync", code=1)
        self.install_settings()
        self.install_skill({"excluded_sessions": None})
        self.handoff("sync", code=1)
        self.assertFalse(os.path.exists(self.archive))
        self.assertIn("没有备份", self.settings("backup"))
        self.assertEqual(self.snapshots(), [])
        self.assertFalse(os.path.exists(os.path.join(self.archive, "对话存档")))

    def test_missing_archive_file_is_made_again(self):
        self.conversation(SID, sample())
        self.handoff("sync")
        for name in ("原始记录.jsonl.gz", "完整对话.md"):
            path = os.path.join(self.folder_of(SID), name)
            before = self.get(path) if name.endswith(".md") else self.unpacked(self.folder_of(SID))
            os.remove(path)
            self.assertEqual(json.loads(self.handoff("sync"))["updated"], ["测试对话"])
            self.assertEqual(self.get(path) if name.endswith(".md") else self.unpacked(self.folder_of(SID)), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
