# -*- coding: utf-8 -*-
"""Claude 个人设置的备份与恢复。换账号或清理 ~/.claude 之后，用它把设置补回来。

用法:
  settings_backup.py backup           设置有变化时存一份快照（handoff.py 每轮结束会自动调用）
  settings_backup.py restore --check  只看少了什么，不改任何文件；有缺失时退出码为 2
  settings_backup.py restore          补回缺少的部分，已有的内容不覆盖，可重复运行
  settings_backup.py list             列出所有快照
restore 可加 --from 年月日-时分秒 指定较早的快照，加 --json 输出完整结果。

Claude 的登录信息、令牌、设备编号不备份也不恢复。权限和沙箱之类的安全设置只提示，由用户自己决定。
"""
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import zipfile
import zlib
from collections import Counter
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
CLAUDE = os.path.join(HOME, ".claude")
LIMIT = 150 * 1024 * 1024  # 一份快照最多装这么多；从小的装起，装不下的技能或插件只记名称
KEEP = 15
EMPTY_GRACE = 24 * 60 * 60  # 插件登记或多组记忆突然清零时，给恢复留出一天
UNFINISHED = "恢复未完成.txt"
BROKEN = (OSError, ValueError, KeyError, EOFError, zlib.error, zipfile.BadZipFile)  # 快照损坏时可能出现的错误

# ~/.claude 里属于用户自己的内容
OWN = ("CLAUDE.md", "settings.json", "settings.local.json", "keybindings.json", "skills", "agents", "commands",
       "rules", "hooks", "output-styles", "themes", "workflows", "scheduled-tasks", "local-plugins",
       "plugins/installed_plugins.json", "plugins/known_marketplaces.json", "plugins/marketplaces", "plugins/cache")
# 登录、缓存和运行记录。两张表里都没有的，小的说明和脚本照样备份，其余只记名称，恢复时提醒
OTHER = {"projects", "plugins", ".claude.json", ".credentials.json", ".last-cleanup", "backups", "cache", "daemon",
         "debug", "dev-mods", "downloads", "file-history", "history.jsonl", "ide", "image-cache", "jobs", "logs", "paste-cache",
         "plans", "session-env", "sessions", "shell-snapshots", "spares", "state", "stats-cache.json", "statsig",
         "tasks", "teams", "telemetry", "todos", "uploads", "usage-data"}
PLAIN = {".md", ".txt", ".sh", ".ps1", ".cmd", ".bat", ".py", ".js", ".mjs", ".ts"}
# 缺了其中任何一个，说明刚清理过或正在恢复，这时备份会把好的内容顶掉
OPTIONAL = ("CLAUDE.md", "plugins/installed_plugins.json")  # 仅在上一份快照里有时才必需
NEEDED = ("settings.json", "skills/account-handoff/config.json",
          "skills/account-handoff/SKILL.md", "skills/account-handoff/handoff.py",
          "skills/account-handoff/settings_backup.py", "skills/account-handoff/恢复说明.md")
PARSED = ("settings.json", "plugins/installed_plugins.json", "plugins/known_marketplaces.json", "skills/account-handoff/config.json")
SKIPPED = {"links": "是链接，没有跟进去", "large": "太大", "broken": "内容读不懂", "secret": "是密钥或环境文件", "unknown": "不认识的内容"}

LOGIN_NAME = re.compile(r"^ANTHROPIC_|(?:^|[_.-])(?:TOKEN|API_?KEY|KEY|SECRET|PASSWORD|PASSWD|CREDENTIALS?|COOKIE|AUTH|AUTHORIZATION)"
                        r"(?:[_.-]|$)", re.I)
LOGIN_CAMEL = re.compile(r"[a-z](?:Token|Key|Secret|Password|Credentials?)$")
LOGIN_VALUE = re.compile(r"\bsk-[\w-]{16,}|\bgh[pousr]_\w{20,}|\bgithub_pat_\w{20,}|\beyJ[\w-]{10,}\.[\w-]{10,}\."
                         r"|\bBearer\s+\S{12,}|\bAKIA[0-9A-Z]{16}\b|\bcr_\w{20,}|https?://[^/\s@\"']+@")
LOGIN_PAIR = re.compile(r"(?:token|key|secret|password|passwd)[\"']?\s*[=:]\s*[\"']?[^\s\"'$%{(<]{8,}", re.I)  # 命令里的 NAME=值
LOGIN_URL = re.compile(rb"(https?://)[^/\s@\"']+@")
LOGIN_FILE = re.compile(r"\.env(?!\.(?:example|sample|template)$)(?:\..+)?|\.?credentials.*|\.netrc|id_(?:rsa|ed25519|ecdsa)"
                        r"|.+\.(?:pem|key|p12|pfx)", re.I)
LOGIN_SETTING = {"apiKeyHelper", "awsAuthRefresh", "awsCredentialExport", "gcpAuthRefresh", "otelHeadersHelper",
                 "proxyAuthHelper", "forceLoginMethod", "forceLoginOrgUUID"}
SECURITY = re.compile(r"permission|sandbox|bypass|danger|trust|allow|den(?:y|ied)|approv|automode|inbound|managed"
                      r"|mcpjson|projectmcp|remotecontrol|disableallhooks|unsafely", re.I)


# 桌面版配置里只留用户能在设置页调的几项，其余多是内部缓存、组织编号和设备名
DESKTOP = re.compile(r"ccRemoteControl|remoteControlStay|cowork(?:Browser|Preferred|WebSearch|ScheduledTasks)|ccdScheduledTasks"
                     r"|dockBounce|notification|keepAwake|autoArchive|branchPrefix|promptSuggestion|outputStyle")


# ---------- 文件 ----------

def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def parse(data):
    """文件内容变成 JSON 对象；空文件当作 {}，读不懂时报错。"""
    text = (data or b"").decode("utf-8-sig")
    value = json.loads(text) if text.strip() else {}
    if not isinstance(value, dict):
        raise ValueError("不是 JSON 对象")
    return value


def dump(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8", "replace")  # 标题可能带半个表情


def write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def read(path):
    """文件内容；文件不存在时返回 None。"""
    try:
        with open(path, "rb") as f:
            return f.read()
    except (FileNotFoundError, NotADirectoryError):
        return None


def sha(data):
    return hashlib.sha256(data).hexdigest()


def under(base, rel):
    return os.path.join(base, *rel.split("/"))


def inside(path, folder):
    path, folder = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))
    return path == folder or path.startswith(folder + os.sep)


def configuration():
    """技能和备用工具都只认同目录的配置，读不懂时不能猜存档位置。"""
    config = load_json(os.path.join(HERE, "config.json"))
    archive = config.get("archive_root") if isinstance(config, dict) else None
    if isinstance(archive, str) and os.path.isabs(archive) and os.path.splitdrive(archive)[0]:
        return config
    raise ValueError("找不到备份位置：%s 缺失或读不懂" % os.path.join(HERE, "config.json"))


def root():
    return os.path.join(configuration()["archive_root"], "设置备份")


def is_link(path):
    return bool(getattr(os.lstat(path), "st_file_attributes", 0) & 0x400)


def walk(top, links, onerror=None):
    """top 下的所有文件（相对路径用 /）。链接只记下来，不跟进去。"""
    def skip(path):
        try:
            if not is_link(path):
                return False
            links.append(path)
        except OSError as exc:
            if not onerror:
                raise
            onerror(exc)
        return True

    if not os.path.lexists(top):
        return
    if skip(top):
        return
    if os.path.isfile(top):
        yield "", top
        return
    for base, dirs, names in os.walk(top, onerror=onerror):
        for d in list(dirs):
            if d in (".in_use", "__pycache__") or skip(os.path.join(base, d)):
                dirs.remove(d)
        for n in names:
            p = os.path.join(base, n)
            if n.endswith(".tmp") or ".bak-restore-" in n or n == ".lock" or n.endswith(".lock") and ".git" in base.split(os.sep):
                continue
            if not skip(p):
                yield os.path.relpath(p, top).replace("\\", "/"), p


# ---------- 备份 ----------

def strip_login(value, dropped, name=""):
    """去掉设置里的登录信息；去掉了哪些只记名称。"""
    if isinstance(value, dict):
        out, before = {}, len(dropped)
        for k, v in value.items():
            where = "%s.%s" % (name, k) if name else k
            if k in LOGIN_SETTING or isinstance(v, str) and (LOGIN_NAME.search(k) or LOGIN_CAMEL.search(k) or has_login(v)):
                dropped.append(where)
                continue
            kept = strip_login(v, dropped, where)
            if kept or not v:  # 内容全是登录信息的一组，整组去掉
                out[k] = kept
        if name and ("type" in value and len(dropped) > before or "hooks" in value and "hooks" not in out):
            return {}  # 钩子和状态栏命令缺了一截就不能用，整条不要
        return out
    if isinstance(value, list):
        out = []
        for i, v in enumerate(value):
            where = "%s[%d]" % (name, i)
            if isinstance(v, str) and has_login(v):
                dropped.append(where)
                continue
            kept = strip_login(v, dropped, where)
            if kept or not v:
                out.append(kept)
        return out
    return value


def has_login(text):
    return bool(LOGIN_VALUE.search(text) or LOGIN_PAIR.search(text))


def without_login(name, data, dropped):
    """要放进快照的内容。"""
    if name in ("claude/settings.json", "claude/settings.local.json"):
        found = []
        data = dump(strip_login(parse(data), found))
        dropped += found if name == "claude/settings.json" else ["settings.local.json 的 " + x for x in found]
    elif name.startswith("claude/plugins/") and (name.count("/") == 2 or "/.git/" in name and "/.git/objects/" not in name):
        if name.endswith("/.git/config"):
            data = re.sub(rb"(?im)^.*extraheader.*\n?", b"", data)
        data = LOGIN_URL.sub(rb"\1", data)
    return data


def collect():
    """要备份的文件 {包内路径: 本机路径}，以及没有备份的条目。"""
    files, skipped, units, room = {}, {k: [] for k in SKIPPED}, {}, LIMIT
    for top in OWN:
        for rel, p in walk(under(CLAUDE, top), skipped["links"]):
            if LOGIN_FILE.fullmatch(os.path.basename(p)):
                skipped["secret"].append(p)
            else:
                unit = top + ("/" + rel.split("/")[0] if rel else "")
                units.setdefault(unit, {})["claude/" + top + ("/" + rel if rel else "")] = p
    size = {unit: sum(map(os.path.getsize, found.values())) for unit, found in units.items()}
    for unit in sorted(units, key=lambda u: (size[u], u)):
        room -= size[unit]
        if room < 0:
            skipped["large"].append(under(CLAUDE, unit))
        else:
            files.update(units[unit])
    files = dict(sorted(files.items()))
    projects = os.path.join(CLAUDE, "projects")
    for slug in sorted(os.listdir(projects)) if os.path.isdir(projects) else []:
        for rel, p in walk(os.path.join(projects, slug, "memory"), skipped["links"]):
            if LOGIN_FILE.fullmatch(os.path.basename(p)):
                skipped["secret"].append(p)
            else:
                files["memory/%s/%s" % (slug, rel)] = p
    known = OTHER | {t.split("/")[0] for t in OWN}
    for n in sorted(os.listdir(CLAUDE)):
        p = os.path.join(CLAUDE, n)
        if n in known or ".bak" in n or n.endswith((".tmp", ".lock")):
            continue
        if (os.path.isfile(p) and not is_link(p) and os.path.getsize(p) < 1 << 20
                and os.path.splitext(n)[1].lower() in PLAIN and not LOGIN_FILE.fullmatch(n)):
            files["claude/" + n] = p
        else:
            skipped["unknown"].append(p)
    entry = os.path.join(HOME, "CLAUDE.md")
    if os.path.isfile(entry):
        files["home/CLAUDE.md"] = entry
    return files, {k: [os.path.relpath(p, HOME) for p in v] for k, v in skipped.items()}


def project_folders():
    """记忆文件夹名 -> 原来的项目文件夹。名字里的汉字和符号都变成了横线，只能从对话原文里找回。"""
    out, projects = {}, os.path.join(CLAUDE, "projects")
    for slug in os.listdir(projects) if os.path.isdir(projects) else []:
        if not os.path.isdir(os.path.join(projects, slug, "memory")):
            continue
        for name in os.listdir(os.path.join(projects, slug)):
            if not name.endswith(".jsonl") or slug in out:
                continue
            with open(os.path.join(projects, slug, name), "rb") as f:
                for raw in re.findall(rb'"cwd":\s*("(?:[^"\\]|\\.)*")', f.read(1 << 20)):
                    cwd = json.loads(raw)
                    if slug_of(cwd) == slug:
                        out[slug] = cwd
                        break
    return out


def earlier_folders(last):
    """对话原文过期清掉以后，沿用上一份快照里记下的位置。"""
    try:
        return open_snapshot(last[0])[0]["projects"] if last else {}
    except BROKEN:
        return {}


def mcp_names(user):
    """自己添加过的 MCP 服务器（全局的和只给某个项目用的）。只记名称，设置里常带密钥。"""
    groups = [user] + [p for p in (user.get("projects") or {}).values() if isinstance(p, dict)]
    return sorted({n for g in groups for n in g.get("mcpServers") or {}})


def slug_of(folder):
    return re.sub(r"[^A-Za-z0-9]", "-", folder)


def missing_parts(required):
    out = [n for n in required if not os.path.isfile(under(CLAUDE, n)) or not os.path.getsize(under(CLAUDE, n))]
    for n in PARSED:
        if n not in out and os.path.exists(under(CLAUDE, n)) and not isinstance(load_json(under(CLAUDE, n)), dict):
            out.append(n + "（内容读不懂）")
    if not out:
        config = load_json(under(CLAUDE, "skills/account-handoff/config.json"))
        if (not config.get("archive_root") or not isinstance(config.get("excluded_sessions", {}), dict)
                or not isinstance(config.get("moved_folders", {}), dict)):
            out.append("接力配置或对话排除清单")
        if "Stop" not in archive_events(load_json(under(CLAUDE, "settings.json"))):
            out.append("settings.json 里的自动存档")
        # 目录可以在登记文件未变时消失，所以在“没有变化”的快捷判断之前检查。
        installed = load_json(under(CLAUDE, "plugins/installed_plugins.json"), {}).get("plugins", {})
        if not isinstance(installed, dict):
            out.append("插件登记格式")
        else:
            for key, records in installed.items():
                if not isinstance(records, list) or any(not isinstance(r, dict) for r in records):
                    out.append("插件登记 " + key)
                elif any(r.get("installPath") and not os.path.isdir(r["installPath"]) for r in records):
                    out.append("插件目录 " + key)
    return out


def archive_events(settings):
    hooks = settings.get("hooks") or {}
    events = set()
    for event in ("Stop", "StopFailure"):
        for group in hooks.get(event) or []:
            for h in group.get("hooks") or []:
                command = str(h.get("command", "")) + " " + str(h.get("args", ""))
                if "handoff.py" in command and "hook" in command:
                    events.add(event)
    return events


def essentials(content):
    """清理后常被重建为空对象的登记、钩子和整组消失的记忆。只比较名称。"""
    settings = parse(content.get("claude/settings.json"))
    installed = parse(content.get("claude/plugins/installed_plugins.json")).get("plugins") or {}
    shops = parse(content.get("claude/plugins/known_marketplaces.json"))
    return sorted({"hooks." + k for k in archive_events(settings)}
                  | {"enabledPlugins." + k for k in settings.get("enabledPlugins") or {}}
                  | {"插件 " + k for k, v in installed.items() if v}
                  | {"插件市场 " + k for k in shops}
                  | {"/".join(k.split("/")[:2]) for k in content if k.startswith("memory/")}
                  | {"/".join(k.split("/")[:5]) for k in content if k.startswith("claude/plugins/cache/")}
                  | {"/".join(k.split("/")[:4]) for k in content if k.startswith("claude/plugins/marketplaces/")}
                  | {"/".join(k.split("/")[:3]) for k in content if k.startswith("claude/local-plugins/")})


def cleared_groups(previous, current):
    """个别卸载和删除照常备份。只对整类消失的情况短暂等待。"""
    groups = []
    for prefix, minimum, label in (("插件 ", 1, "插件登记"), ("memory/", 2, "项目记忆")):
        if (sum(k.startswith(prefix) for k in previous) >= minimum
                and not any(k.startswith(prefix) for k in current)):
            groups.append(label)
    return groups


def wait_for_recovery(groups, latest, state, state_path):
    """按上一份快照和消失的类别计时，反复同步、修改其他设置均不延长等待。"""
    if not groups:
        return False
    now = time.time()
    pending = state.get("pending_clear", {})
    since = pending.get("since", {}) if pending.get("snapshot") == latest else {}
    times = {key: min(since.get(key, now), now) for key in groups}
    if all(now - start >= EMPTY_GRACE for start in times.values()):
        return False
    updated = {"snapshot": latest, "since": times}
    if pending != updated:
        state["pending_clear"] = updated
        write(state_path, dump(state))
    return True


def snapshots(base):
    folder = os.path.join(base, "快照")
    names = os.listdir(folder) if os.path.isdir(folder) else []
    return [os.path.join(folder, n) for n in sorted(names, reverse=True) if re.fullmatch(r"\d{8}-\d{6}\.zip", n)]


def recycle(path):
    """移到回收站；失败时抛出异常，原文件保留。"""
    import ctypes
    from ctypes import wintypes
    path = os.path.abspath(path)
    drive = os.path.splitdrive(path)[0]
    if not drive or ctypes.windll.kernel32.GetDriveTypeW(drive + os.sep) != 3:
        raise OSError("只在本机固定磁盘上使用回收站")
    longest = max([len(path)] + [len(os.path.join(b, n)) for b, ds, fs in os.walk(path) for n in ds + fs])
    if longest > 255:
        raise OSError("路径过长，无法移到回收站")

    class Op(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAborted", wintypes.BOOL),
                    ("hMap", ctypes.c_void_p), ("title", wintypes.LPCWSTR)]
    buf = ctypes.create_unicode_buffer(os.path.abspath(path) + "\0")  # 结尾需要两个空字符
    # 删除；允许撤销(0x40) | 不询问(0x10) | 静默(0x4) | 不弹错误窗(0x400) | 永久删除前要求警告(0x4000)
    op = Op(None, 3, ctypes.cast(buf, wintypes.LPCWSTR), None, 0x4454, False, None, None)
    code = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if code or op.fAborted or os.path.exists(path):
        raise OSError("移到回收站失败，代码 %s" % code)


def thin(base):
    """保留最近的若干份，加上近 30 天每天最后一份。"""
    days, limit = set(), (datetime.now() - timedelta(days=30)).strftime("%Y%m%d")
    for i, p in enumerate(snapshots(base)):
        day = os.path.basename(p)[:8]
        if i >= KEEP and (day in days or day < limit):
            try:
                os.remove(p)
            except OSError:
                pass  # 旧快照被占用时先保留，不能阻止新快照写入状态。
        days.add(day)


def render(template, archive, python, skill):
    """Markdown 里的普通路径和 PowerShell 单引号字符串分别处理。"""
    fields = {"ARCHIVE_ROOT": archive, "SKILL_DIR": skill, "PYTHON_PS": python,
              "SKILL_PS": skill, "TOOL_PS": os.path.join(archive, "设置备份", "tool", "settings_backup.py")}

    def replace(match):
        name = match[1]
        return fields[name].replace("'", "''") if name.endswith("_PS") else fields[name]
    return re.sub(r"{{([A-Z_]+)}}", replace, template.decode("utf-8-sig")).encode("utf-8")


def recovery_files(config, python, skill, instructions):
    """安装和后续发布共用。备用工具只需要位置和可选的检查脚本。"""
    archive = config["archive_root"]
    cmd = ('@echo off\r\nsetlocal DisableDelayedExpansion\r\nchcp 65001 >nul\r\n'
           '"%s" -I -B "%%~dp0tool\\settings_backup.py" restore\r\n'
           'set "rc=%%errorlevel%%"\r\necho.\r\npause\r\nexit /b %%rc%%\r\n') % python.replace("%", "%%")
    return {"tool/settings_backup.py": read(os.path.abspath(__file__)),
            "tool/config.json": dump({"archive_root": archive, "channel_check": config.get("channel_check", "")}),
            "恢复说明.md": render(instructions, archive, python, skill),
            "恢复设置.cmd": cmd.encode("utf-8")}


def publish(base):
    """即使没有新快照，也补回丢失的恢复工具和已经填好路径的说明。"""
    info = load_json(os.path.join(HERE, ".installed.json"), {})
    template = read(under(HERE, "templates/恢复说明.md.in")) or read(os.path.join(HERE, "恢复说明.md"))
    for rel, data in recovery_files(configuration(), info.get("python") or sys.executable, HERE, template).items():
        if data and read(under(base, rel)) != data:
            write(under(base, rel), data)


@contextmanager
def settings_lock(base):
    """备份、恢复共用一把锁。--check 只读，不创建锁文件。"""
    import msvcrt
    os.makedirs(base, exist_ok=True)
    with open(os.path.join(base, ".settings.lock"), "a+b") as f:
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        yield


def backup(base=None):
    base = base or root()
    if inside(base, CLAUDE):
        raise ValueError("备份位置不能在 .claude 里面：" + base)
    with settings_lock(base):
        return backup_locked(base)


def backup_locked(base):
    if os.path.exists(os.path.join(base, UNFINISHED)):
        return {"status": "没有备份", "reason": "上次恢复没有做完，由 Claude 再运行一次 restore"}
    state_path, last = os.path.join(base, "状态.json"), snapshots(base)
    state = load_json(state_path, {}) or {}
    latest = os.path.basename(last[0]) if last else None
    previous_files = state.get("optional") if state.get("snapshot") == latest else None
    if last and previous_files is None:
        try:
            saved = pick(base, None, [])[1][1]
        except SystemExit as e:
            raise ValueError("旧快照均无法核对，保留原文件") from e
        previous_files = [n for n in OPTIONAL if saved.get("claude/" + n, b"").strip()]
    required = NEEDED + tuple(n for n in OPTIONAL if n in (previous_files or []))
    lacking = missing_parts(required)
    if lacking:
        return {"status": "没有备份", "reason": "当前设置不完整，保留原来的备份", "missing": lacking}
    files, skipped = collect()
    stamp = {}
    for name, p in files.items():
        st = os.stat(p)
        stamp[name] = [st.st_size, st.st_mtime_ns]
    user = load_json(os.path.join(HOME, ".claude.json"), {}) or {}
    servers = mcp_names(user)
    signature = sha(dump([stamp, skipped, servers]))
    if last and state.get("snapshot") == latest and state.get("signature") == signature and not state.get("pending_clear"):
        if os.path.basename(HERE) != "tool":
            publish(base)
        return {"status": "没有变化", "snapshot": os.path.basename(last[0])}

    dropped, content = [], {}
    for name, p in files.items():
        data = read(p)
        if data is None:
            return {"status": "没有备份", "reason": "备份时文件消失，保留原来的备份", "missing": [name]}
        try:
            content[name] = without_login(name, data, dropped)
        except ValueError:
            skipped["broken"].append(name)
    critical = essentials(content)
    previous = state.get("essentials") if state.get("snapshot") == latest else None
    if last and previous is None:
        try:
            previous = essentials(pick(base, None, [])[1][1])
        except SystemExit as e:
            raise ValueError("旧快照均无法核对，保留原文件") from e
    removed = sorted(set(previous or []) - set(critical))
    lacking = [k for k in removed if k.startswith("hooks.")]
    lacking += ["claude/" + n for n in required if not content.get("claude/" + n, b"").strip()]
    if "hooks.Stop" not in critical:
        lacking.append("settings.json 里的自动存档")
    # 仍有对应登记而整组文件消失，和同时移除登记及文件的正常卸载分开处理。
    if removed:
        installed = parse(content.get("claude/plugins/installed_plugins.json")).get("plugins", {})
        shops = parse(content.get("claude/plugins/known_marketplaces.json"))
        paths = [r.get("installPath") for records in installed.values() for r in records]
        paths += [r.get("installLocation") for r in shops.values() if isinstance(r, dict)]
        for key in removed:
            if key.startswith(("claude/plugins/cache/", "claude/plugins/marketplaces/", "claude/local-plugins/")):
                if any(p and inside(p, under(CLAUDE, key.removeprefix("claude/"))) for p in paths):
                    lacking.append(key)
    if lacking or skipped["broken"]:
        return {"status": "没有备份", "reason": "设置或登记不完整，保留原来的备份", "missing": lacking + skipped["broken"]}
    cleared = cleared_groups(previous or [], critical)
    if wait_for_recovery(cleared, latest, state, state_path):
        return {"status": "没有备份", "reason": "、".join(cleared) + "清空，最多等 24 小时，补齐即恢复", "removed": removed}
    if os.path.basename(HERE) != "tool":
        publish(base)
    digest = sha(dump([{n: sha(d) for n, d in content.items()}, skipped, dropped, servers]))
    if not last or state.get("snapshot") != latest or state.get("content") != digest:
        manifest = {
            "version": 1, "created": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "home": HOME,
            "files": {n: {"sha256": sha(d), "mtime": os.stat(files[n]).st_mtime} for n, d in content.items()},
            "projects": {**earlier_folders(last), **project_folders()}, "login_removed": dropped, "skipped": skipped,
            "suspect": [n for n, d in content.items() if not n.startswith("claude/plugins/") and LOGIN_VALUE.search(d.decode("utf-8", "ignore"))],
            "mcp_servers": servers,
            "trusted": sorted(k for k, v in (user.get("projects") or {}).items()
                              if isinstance(v, dict) and v.get("hasTrustDialogAccepted")),
        }
        when = datetime.now()
        if latest:
            when = max(when, datetime.strptime(latest, "%Y%m%d-%H%M%S.zip") + timedelta(seconds=1))
        path = os.path.join(base, "快照", when.strftime("%Y%m%d-%H%M%S") + ".zip")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("清单.json", dump(manifest))
            for name, data in content.items():
                z.writestr(name, data)
        write(path, buffer.getvalue())
        open_snapshot(path)  # 读回来核对一遍，有问题直接报错
        thin(base)
        result = {"status": "已备份", "snapshot": os.path.basename(path), "files": len(content)}
    else:
        result = {"status": "没有变化", "snapshot": os.path.basename(last[0])}
    write(state_path, dump({"signature": signature, "content": digest, "snapshot": result["snapshot"],
                            "optional": [n for n in OPTIONAL if content.get("claude/" + n, b"").strip()],
                            "essentials": critical, "checked": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}))
    if removed:
        result["removed"] = removed
    return result


def save_desktop(records, base=None, active=None):
    """桌面版里跟着账号走的东西，每个账号存一份：分区、置顶、常用模型和开关。"""
    folder = os.path.join(base or root(), "桌面版")
    records = sorted(records, key=lambda r: -(r.get("lastActivityAt") or 0))
    for account in {r["_account"] for r in records}:
        path = os.path.join(folder, account[:8] + ".json")
        if active is not None and active != account and os.path.exists(path):
            continue  # 别用当前登录人的偏好覆盖旧账号的分区、预设和常用选项
        mine = [r for r in records if r["_account"] == account]
        by_id = {r.get("sessionId"): r for r in mine}
        data = mine[0]["_base"]
        config = load_json(os.path.join(data, "claude_desktop_config.json"), {}) or {}
        basic = load_json(os.path.join(data, "config.json"), {}) or {}
        presets = (load_json(os.path.join(data, "ccd-session-presets.json"), {}) or {}).get("byAccount") or {}
        prefs = config.get("preferences") or {}
        ui = prefs.get("epitaxyPrefs") or {}
        order = {k: i for i, k in enumerate((ui.get("dframe-local-slice") or {}).get("pinnedOrder") or [])}
        sections, section_by_session = [], {}
        for key, scope in (ui.get("dframe-group-scopes") or {}).items():
            if key.split("/")[0] != account:
                continue
            for g in scope.get("groups") or []:
                ids = [k.split(":", 1)[-1] for k, v in (scope.get("assignments") or {}).items() if v == g.get("id")]
                sections.append({"name": g.get("name"), "conversations": [by_id[i].get("title") for i in ids if i in by_id]})
                section_by_session.update({i: g.get("name") for i in ids if i in by_id})
        starred = sorted((r for r in mine if r.get("isStarred")), key=lambda r: order.get("code:" + str(r.get("sessionId")), 999))
        usual = Counter((r.get("model"), r.get("effort"), r.get("permissionMode")) for r in mine[:10]).most_common(1)[0][0]
        now = json.loads(dump({  # 转一遍再比较，和存下来的写法一致
            "sections": sections, "pinned": [r.get("title") for r in starred],
            "section_by_session": section_by_session, "pinned_session_ids": [r.get("sessionId") for r in starred],
            "usual": dict(zip(("model", "effort", "permission_mode"), usual)),
            "settings": {"theme": basic.get("userThemeMode"), "language": basic.get("locale"),
                         **{k: v for k, v in strip_login(prefs, []).items() if DESKTOP.match(k) and isinstance(v, (bool, int, str))}},
            "mcp_servers": sorted(config.get("mcpServers") or {}),
            "presets": [{"name": p.get("name"), "settings": strip_login(p.get("settings"), [])}
                        for p in (presets.get(account) or {}).get("presets") or []],
        }))
        old = load_json(path, {}) or {}
        was, history = old.get("current") or {}, old.get("history") or []
        if was == now:
            continue
        if layout(was) - layout(now):  # 变少了。清理后重新登录同一个账号就是这样，把原来的留下
            history = [{**was, "until": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}] + history
        write(path, dump({"account": account, "updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                          "current": now, "history": history[:10]}))


def layout(state):
    return ({("分区", s.get("name")) for s in state.get("sections") or []}
            | {("置顶", t) for t in state.get("pinned") or []}
            | set((state.get("section_by_session") or {}).items())
            | {("置顶编号", i) for i in state.get("pinned_session_ids") or []})


# ---------- 恢复 ----------

def open_snapshot(path):
    """读出快照并逐个核对校验值。"""
    with zipfile.ZipFile(path) as z:
        manifest = json.loads(z.read("清单.json"))
        content = {n: z.read(n) for n in manifest["files"]}
    for name, data in content.items():
        if ".." in name.split("/") or ":" in name or sha(data) != manifest["files"][name]["sha256"]:
            raise ValueError("快照内容不对：" + name)
    return manifest, content


def pick(base, wanted, notes):
    for path in snapshots(base):
        if wanted and not os.path.basename(path).startswith(wanted):
            continue
        try:
            return path, open_snapshot(path)
        except BROKEN as e:
            notes.append("快照 %s 读不出来，已改用更早的一份（%s）" % (os.path.basename(path), type(e).__name__))
    sys.exit("没有可用的设置快照。" + "；".join(notes))


def rule_sections(text):
    """按“## 标题”分段，代码块里的 # 不算标题。第一段是标题之前的内容。"""
    parts, code = [["", []]], False
    for line in text.replace("\r\n", "\n").split("\n"):
        if re.match(r"\s*(```|~~~)", line):
            code = not code
        if not code and re.match(r"#{1,2}\s", line):
            parts.append([line.strip(), []])
        parts[-1][1].append(line)
    return [(h, "\n".join(ls).strip()) for h, ls in parts if "\n".join(ls).strip()]


def merge_rules(now, saved, changes, differ, blocked):
    """按小节补上缺少的规则。标题相同而内容不同的，保留现在的。"""
    have, flat, front, back = dict(rule_sections(now)), now.replace("\r\n", "\n"), [], []
    for heading, body in rule_sections(saved):
        if body in flat:
            continue
        if heading in have:
            differ.append(heading or "开头")
        else:
            (back if heading else front).append((heading, body))
    if not front and not back:
        return now
    text = "\n\n".join([b for _, b in front] + [flat.strip()] + [b for _, b in back]) + "\n"
    after = rule_sections(text)
    names = [h or "开头" for h, _ in front + back]
    if any(x not in after for x in rule_sections(now) + front + back):  # 例如现有内容里有没闭合的代码块
        blocked += names
        return now
    changes += names
    return text.replace("\n", "\r\n") if "\r\n" in now else text


def has_hook(groups, group):
    """现有的钩子已经包含这一组。备份里的可能少几条，带登录信息的那些没有存。"""
    if not isinstance(group, dict):
        return group in groups

    def parts(g):
        return [[h.get("command"), h.get("args"), h.get("url"), h.get("prompt")] for h in g.get("hooks") or [] if isinstance(h, dict)]
    return any(isinstance(g, dict) and (g.get("matcher") or "") == (group.get("matcher") or "")
               and all(h in parts(g) for h in parts(group)) for g in groups)


def merge_settings(now, saved, changes, differ, name=""):
    for k, v in saved.items():
        where = "%s.%s" % (name, k) if name else k
        if k not in now:
            now[k] = v
            changes.append(where)
        elif isinstance(v, dict) and isinstance(now[k], dict):
            merge_settings(now[k], v, changes, differ, where)
        elif isinstance(v, list) and isinstance(now[k], list):
            extra = [x for x in v if not (has_hook(now[k], x) if name == "hooks" else x in now[k])]
            if extra:
                now[k] = now[k] + extra
                changes.append(where)
        elif now[k] != v:
            differ.append(where)
    return now


def take_security(saved, now, found, name=""):
    """把权限之类的安全设置从备份里拿出来，只提示，不恢复。"""
    for k in list(saved):
        where, current = "%s.%s" % (name, k) if name else k, now.get(k) if isinstance(now, dict) else None
        if SECURITY.search(k):
            if saved.pop(k) != current:
                found.append(where)
        elif isinstance(saved[k], dict) and saved[k] and k != "enabledPlugins":
            take_security(saved[k], current, found, where)
            if not saved[k]:
                del saved[k]


def merge_plugins(now, saved, changes, differ):
    """只补缺失的登记。即使目录暂时不可用，也不能拿旧账号的版本覆盖现有登记。"""
    have, old = now.setdefault("plugins", {}) if "plugins" in saved else now, saved.get("plugins", saved)
    for key, record in old.items():
        current = have.get(key)
        if record and not current:
            have[key] = record
            changes.append(key)
        elif record and current != record:
            differ.append(key)
    if "version" in saved and "version" not in now:
        now["version"] = saved["version"]
        changes.append("version")
    return now


def plan(manifest, content):
    """算出要写哪些文件，不动手。读不懂的内容只提示，不影响其他文件。"""
    actions, report = {}, {"blocked": [], "busy": [], "added": [], "merged": {}, "different": [], "security": []}
    originals = {}
    old_home = manifest["home"]

    def rehome(data):
        if old_home.lower() == HOME.lower():
            return data
        text = data.decode("utf-8")
        return text.replace(json.dumps(old_home)[1:-1], json.dumps(HOME)[1:-1]).replace(
            old_home.replace("\\", "/"), HOME.replace("\\", "/")).encode("utf-8")

    def current(target):
        """准备写的内容也算：几个旧位置可能对应同一个新位置。"""
        if target not in originals:
            originals[target] = read(target)
        return actions[target][0] if target in actions else originals[target]

    def put(name, target, data, mtime=None):
        if current(target) != data:  # 已经一样就不算缺，否则永远补不完
            actions[target] = (data, name, mtime, originals[target])
            report["added"].append(name)

    def file(name, target, data, mtime):
        have = current(target)
        if have is None:
            put(name, target, data, mtime)
        elif have != data:
            report["different"].append(name)

    def merged(name, target, have, data, changes, differ):
        if changes and data != have:
            actions[target] = (data, name, None, originals[target])
            report["merged"][name] = changes
        report["different"] += ["%s：%s" % (name, d) for d in differ]

    def rules(name, target, data, mtime):
        have, changes, differ, blocked = current(target) or b"", [], [], []
        if not have.strip():
            return put(name, target, data)
        text = merge_rules(have.decode("utf-8-sig"), data.decode("utf-8-sig"), changes, differ, blocked)
        merged(name, target, have, text.encode("utf-8"), changes, differ)
        report["blocked"] += ["%s：%s（补进去会打乱现有内容，没有动）" % (name, b) for b in blocked]

    def registry(name, target, data, mtime):
        have, data, changes, differ = current(target) or b"", rehome(data), [], []
        now, saved = parse(have), parse(data)
        if "/settings" in name:
            take_security(saved, now, report["security"])
            data = dump(saved)
        if not have.strip():
            return put(name, target, data) if saved else None
        now = merge_settings(now, saved, changes, differ) if "/settings" in name else merge_plugins(now, saved, changes, differ)
        merged(name, target, have, dump(now), changes, differ)

    def index(name, target, data, mtime):
        have = current(target)
        if have is None or not have.strip() and data.strip():
            return put(name, target, data, mtime)
        lines = have.decode("utf-8-sig").splitlines()
        extra = [x for x in data.decode("utf-8-sig").splitlines() if x.strip() and x not in lines]
        merged(name, target, have, ("\n".join(lines + extra) + "\n").encode("utf-8"), ["%d 条" % len(extra)] if extra else [], [])

    def attempt(work, name, target, data, mtime):
        try:
            work(name, target, data, mtime)
        except OSError:
            report["busy"].append(name)
            report["blocked"].append(name + "（无法读取，可能被占用）")
        except (ValueError, TypeError, AttributeError):
            report["blocked"].append(name + "（现在的内容读不懂，没有动）")

    # 登记文件排在后面写，写到它们时技能和插件的文件已经到位
    special = {"claude/CLAUDE.md": rules, "claude/plugins/known_marketplaces.json": registry,
               "claude/plugins/installed_plugins.json": registry, "claude/settings.local.json": registry, "claude/settings.json": registry}
    mtime = {n: f["mtime"] for n, f in manifest["files"].items()}
    for name, data in content.items():
        top, _, rel = name.partition("/")
        if name not in special and top != "memory":
            attempt(file, name, under(HOME if top == "home" else CLAUDE, rel), data, mtime[name])

    try:
        moved = parse(content.get("claude/skills/account-handoff/config.json")).get("moved_folders") or {}
    except ValueError:
        moved = {}
    known = {n.split("/")[1] for n in content if n.startswith("memory/")}
    for name in (n for n in content if n.startswith("memory/")):
        _, slug, rel = name.split("/", 2)
        folder, places = manifest["projects"].get(slug), [slug]
        for old, new in moved.items():
            if folder and (folder.lower() == old.lower() or folder.lower().startswith(old.lower() + "\\")):
                # 项目搬过家：备份里没有新位置的记忆时，在新位置也放一份，否则打开项目读不到
                places += {slug_of(new + folder[len(old):])} - known
                break
        for place in places:
            attempt(index if rel == "MEMORY.md" else file, "memory/%s/%s" % (place, rel),
                    under(os.path.join(CLAUDE, "projects", place, "memory"), rel), content[name], mtime[name])

    for name, work in special.items():
        if name in content:
            attempt(work, name, under(CLAUDE, name.split("/", 1)[1]), content[name], None)
    return actions, report


def apply(actions):
    """逐个写入，返回没写成的。"""
    stamp, failed = datetime.now().strftime("%Y%m%d-%H%M%S-%f"), []
    for target, (data, label, mtime, expected) in actions.items():
        tmp = target + ".restore-" + stamp + ".tmp"
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(tmp, "xb") as f:
                f.write(data)
            if mtime:
                os.utime(tmp, (mtime, mtime))
            if expected is None:
                os.rename(tmp, target)  # Windows 上目标已出现时失败，不覆盖
            else:
                if read(target) != expected:
                    raise OSError("文件已变动")
                write("%s.bak-restore-%s" % (target, stamp), expected)
                if read(target) != expected:
                    raise OSError("文件已变动")
                os.replace(tmp, target)
        except OSError as e:
            failed.append("%s（%s）" % (label, type(e).__name__))
            try:
                os.remove(tmp)
            except OSError:
                pass
    return failed


def kind(name):
    """包内路径属于哪一类、叫什么。"""
    p = name.split("/")
    if p[0] == "memory":
        return "项目记忆", p[1]
    if p[0] == "home":
        return "主文件夹里的入口说明", ""
    if p[1] == "plugins":
        return "插件", "/".join(p[3:5]) if p[2] == "cache" else " ".join(p[2:4])
    if p[1] in ("skills", "local-plugins") and len(p) > 3:
        return "技能" if p[1] == "skills" else "插件", p[2]
    return {"CLAUDE.md": "规则 CLAUDE.md", "settings.json": "设置 settings.json"}.get(p[1], p[1]), ""


def group(names):
    """把一长串文件名归成几类，给人看。"""
    count = Counter(" ".join(filter(None, k if k[0] == "技能" else k[:1])) for k in map(kind, names))
    return "、".join(k if n == 1 else "%s（%d 个文件）" % (k, n) for k, n in count.items())


def only_in_older(base, path, manifest):
    """较早的快照里有、这份里整组都没有的内容：可能是用户自己删的，也可能是哪次没有恢复完整。"""
    have, out = {kind(n) for n in manifest["files"]}, {}
    for p in snapshots(base):
        if p < path:
            try:
                with zipfile.ZipFile(p) as z:
                    names = json.loads(z.read("清单.json"))["files"]
            except BROKEN:
                continue
            for k in {kind(n) for n in names} - have:
                out.setdefault(" ".join(filter(None, k)), os.path.basename(p)[:-4])
    return out


def check_channel(checker):
    if not isinstance(checker, str) or not os.path.isabs(checker) or not os.path.isfile(checker):
        return {"code": -1, "text": "找不到通道检查脚本，没有验证通道。"}
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "RemoteSigned", "-File", checker], timeout=150,
                           stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace")
        return {"code": r.returncode, "text": r.stdout.strip() or r.stderr.strip() or "未收到检查结果"}
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"code": -1, "text": "没有查成：%s" % type(e).__name__}


def restore_files(base, check, wanted):
    notes, unfinished = [], os.path.join(base, UNFINISHED)
    pending = (read(unfinished) or b"").decode("utf-8-sig", "replace").splitlines()
    if pending and re.fullmatch(r"\d{8}-\d{6}", pending[0]):
        if wanted and wanted.removesuffix(".zip") != pending[0]:
            sys.exit("上次恢复还未完成，请先用 restore 继续原快照。")
        wanted = pending[0]
    path, (manifest, content) = pick(base, wanted, notes)
    actions, report = plan(manifest, content)
    count = len(actions)
    report.update(snapshot=os.path.basename(path)[:-4], created=manifest["created"], notes=notes, failed=[],
                  older=only_in_older(base, path, manifest),
                  **{k: manifest.get(k) for k in ("login_removed", "mcp_servers", "skipped", "trusted", "suspect")})
    report["paused"] = os.path.exists(unfinished)
    if check:
        return report, count
    if actions or report["busy"] or report["paused"]:
        write(unfinished, (report["snapshot"] + "\n自动备份暂停，由 Claude 再运行 restore 续补。\n").encode("utf-8"))
        for attempt in range(3):
            report["failed"] = apply(actions)
            if actions or attempt:
                time.sleep(0.2)
            actions, after = plan(manifest, content)
            report["blocked"], report["busy"] = after["blocked"], after["busy"]
            for key in ("different", "security"):
                report[key] = list(dict.fromkeys(report[key] + after[key]))
            if not actions and not report["busy"]:
                report["failed"] = []
                break
            time.sleep(0.3)
        if not actions and not report["busy"] and not report["failed"]:
            os.remove(unfinished)
    report["paused"] = os.path.exists(unfinished)
    report["left"] = [a[1] for a in actions.values()]
    return report, count


def restore(check, wanted=None, as_json=False, channel=True):
    base = root()
    with nullcontext() if check else settings_lock(base):
        report, count = restore_files(base, check, wanted)
    checker = configuration().get("channel_check") if not check and channel else None
    if checker:
        if not as_json:
            print("正在检查协作通道，要十几秒……\n", flush=True)
        report["channel"] = check_channel(checker)
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        show(check, report, count)
    return 2 if check and count or report["paused"] or report.get("left") or report["failed"] or report["blocked"] else 0


def show(check, r, count):
    def some(names, n=8):
        return "、".join(names[:n]) + (" 等 %d 处" % len(names) if len(names) > n else "")

    print("使用的备份：%s" % r["created"])
    for n in r["notes"]:
        print("  " + n)
    if r["blocked"]:
        print("没能补上，需要处理：" + "、".join(r["blocked"]))
    if r["paused"]:
        print("上次恢复没有做完，自动备份停着。由 Claude 再运行一次 restore 继续。")
    if not count and not r["blocked"] and not r["paused"]:
        print("设置都在，没有需要补回的内容。")
    if r["added"]:
        print("%s：%s" % ("缺少" if check else "尝试补回", group(r["added"])))
    for name, changes in r["merged"].items():
        print("%s 里%s：%s" % (name.split("/", 1)[1], "缺少" if check else "尝试补上", "、".join(changes)))
    if count and not check:
        if r["left"] or r["failed"]:
            names = r["failed"] + [n for n in r["left"] if not any(f.startswith(n + "（") for f in r["failed"])]
            print("复查：还有 %d 处没有补上。由 Claude 复查后续补：%s" % (len(names), some(names)))
        else:
            print("复查：" + ("其余的都补好了。" if r["blocked"] else "没有遗漏。"))
    if r["different"]:
        plugin = [n for n in r["different"] if n.startswith("claude/plugins/") and n.count("/") > 2]
        rest = [n for n in r["different"] if n not in plugin]
        print("和备份不同、保留现在内容：" + "、".join(filter(None, [some(rest), "插件文件 %d 个" % len(plugin) if plugin else ""])))
    if r["security"]:
        print("安全设置没有自动恢复，由你决定：" + "、".join(r["security"]))
    if r["older"]:
        print("更早的备份里还有这些，现在的备份里没有（可能是你自己删掉的）：" + some(["%s（%s）" % x for x in r["older"].items()]))
    if r["mcp_servers"]:
        print("以前自己添加的 MCP 服务器需要重新添加：" + "、".join(r["mcp_servers"]))
    relay = [x for x in r["login_removed"] if x.startswith("env.ANTHROPIC_")]
    if relay:
        print("中转服务的登录信息没有备份。如需使用，请按服务提供方的说明重新配置。")
    if len(relay) < len(r["login_removed"]):
        print("这些设置里有登录信息，没有备份：" + some([x for x in r["login_removed"] if x not in relay]))
    for reason, names in r["skipped"].items():
        if names:
            print("没有备份（%s）：%s" % (SKIPPED.get(reason, reason), some(names)))
    if r["suspect"]:
        print("这些文件里有像密钥的内容，已照原样备份在本机：" + some(r["suspect"]))
    if not check:
        if r.get("channel"):
            print("\n协作通道检查（退出码 %s）：\n%s" % (r["channel"]["code"], r["channel"]["text"]))
        if not r["paused"] and not r["blocked"]:
            print("\n接着恢复界面和对话，全部做完并复查后再请用户完全退出并重开一次 Claude。")


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    cmd = args[0] if args else ""
    try:
        if cmd == "backup":
            print(json.dumps(backup(), ensure_ascii=False, indent=2))
        elif cmd == "list":
            for p in snapshots(root()):
                print("%s  %.1f MB" % (os.path.basename(p)[:-4], os.path.getsize(p) / 1048576))
        elif cmd == "restore":
            wanted = args[args.index("--from") + 1] if "--from" in args[:-1] else None
            sys.exit(restore("--check" in args, wanted, "--json" in args, "--no-channel" not in args))
        else:
            sys.exit(__doc__)
    except (OSError, ValueError) as e:
        sys.exit("没有完成：%s" % e)


if __name__ == "__main__":
    main()
