"""由 PowerShell 入口调用。先检查所有输入，再写入选定的用户目录。"""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile

SOURCE = Path(__file__).resolve().parent / "skill"
sys.path.insert(0, str(SOURCE))
from settings_backup import dump, is_link, read, recovery_files, render, sha

START = "<!-- account-handoff:begin -->"
END = "<!-- account-handoff:end -->"
EVENTS = ("Stop", "StopFailure")
STAMP = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
FILES = ("SKILL.md", "恢复说明.md", "settings_backup.py", "handoff.py")
TEMPLATE = "templates/恢复说明.md.in"


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("JSON 含重名字段")
    return obj


def invalid(value):
    raise ValueError("无效数值 " + value)


def load(path, data):
    if data is None:
        return {}
    try:
        obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique, parse_constant=invalid)
        if not isinstance(obj, dict):
            raise ValueError("最外层不是对象")
        return obj
    except ValueError as exc:
        raise ValueError(f"{path} 读不懂，未修改。请先检查 JSON。") from exc


def checked(path):
    for part in (path, *path.parents):
        if os.path.lexists(part) and is_link(part):
            raise ValueError(f"目标路径经过链接，未修改。请指定实际路径 {part}")
    return path


def save(path, data, before, backup=False):
    if data == before:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        if before is None:
            tmp.rename(path)  # Windows 上目标刚被创建时不会覆盖
        else:
            if backup:
                with path.with_name(path.name + ".bak-account-handoff-" + STAMP).open("xb") as f:
                    f.write(before)
            if read(path) != before:
                raise ValueError(f"文件已被其他程序改写，请重试。{path}")
            tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def update_hooks(path, data, state, desired):
    settings = load(path, data)
    original = dump(settings)
    state.setdefault("had_hooks", "hooks" in settings)
    hooks = settings.get("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(f"{path} 的 hooks 不是对象，未修改。")
    state.setdefault("had_events", [e for e in EVENTS if e in hooks])
    managed = state.setdefault("commands", {})
    for event in EVENTS:
        groups = hooks.get(event, [])
        if not isinstance(groups, list) or any(
                not isinstance(g, dict) or not isinstance(g.get("hooks"), list)
                or any(not isinstance(h, dict) for h in g["hooks"]) for g in groups):
            raise ValueError(f"{path} 的 hooks.{event} 格式异常，未修改。")
        old = managed.get(event)
        if isinstance(old, str):  # 旧安装记录只存了一整行命令，按当时写入的完整钩子匹配。
            old = {"type": "command", "command": old, "async": True}
        if old and old != desired:
            del managed[event]
            for index, group in enumerate(groups):
                if old in group["hooks"]:
                    group["hooks"].remove(old)
                    if group == {"hooks": []}:
                        del groups[index]
                    break
        if desired and not any(desired in group["hooks"] for group in groups):
            groups.append({"hooks": [desired]})
            managed[event] = desired
        if groups or event in state["had_events"]:
            hooks[event] = groups
        else:
            hooks.pop(event, None)
    if hooks or state["had_hooks"]:
        settings["hooks"] = hooks
    else:
        settings.pop("hooks", None)
    return data if dump(settings) == original else dump(settings)


def update_guide(data, state, body):
    text = (data or b"").decode("utf-8")  # 保留原文件的 BOM 和标记外的换行
    nl = "\r\n" if "\r\n" in text else "\n"
    block = START + nl + body.decode().replace("\r\n", "\n").strip().replace("\n", nl) + nl + END if body else ""
    if START in text or END in text:
        if text.count(START) != 1 or text.count(END) != 1 or text.index(START) >= text.index(END):
            raise ValueError("主目录 CLAUDE.md 的引导标记不完整或重复，未修改。")
        left, right = text.split(START)[0], text.split(END)[1]
        if not block:
            left = left.removesuffix(state.get("separator", ""))
            right = right.removeprefix(state.get("terminator", ""))
        return (left + block + right).encode()
    if not block:
        return data
    state["separator"] = nl if text and not text.endswith("\n") else ""
    state["terminator"] = nl
    return (text + state["separator"] + block + nl).encode()


def choose_config(args, home, path, data):
    if data is not None:
        config = load(path, data)
    else:
        example = SOURCE / "config.example.json"
        config = load(example, example.read_bytes())
        default = home / "Documents" / "Claude接力"
        choice = args.archive_root
        if not choice and not args.quiet:
            choice = input(f"请选择本机存档文件夹，回车使用 {default}\n").strip().strip('"')
        config["archive_root"] = str(Path(choice or default))
    archive = config.get("archive_root")
    if (not isinstance(archive, str) or not Path(archive).is_absolute()
            or not all(isinstance(config.get(k, {}), dict) for k in ("moved_folders", "excluded_sessions"))
            or not isinstance(config.get("channel_check", ""), str)):
        raise ValueError(f"请检查 {path} 中的存档绝对路径和配置格式，未修改。")
    root = Path(os.path.abspath(archive))
    if root.drive.startswith("\\\\") or root.is_relative_to(home / ".claude"):
        raise ValueError("请使用 .claude 以外的本机存档文件夹。")
    return config, checked(root)


def uninstall(skill, files):
    # 只移走清单里内容未变的文件，不递归删除目录。备份不在技能搜索路径中。
    backup = skill.parents[1] / "backups" / ("account-handoff-" + STAMP)
    for name, digest in files.items():
        path = skill / name
        if path.is_file() and (name == ".installed.json" or sha(path.read_bytes()) == digest):
            target = backup / name
            target.parent.mkdir(parents=True, exist_ok=True)
            path.rename(target)
    for folder in (skill / "templates", skill):
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    if skill.exists():
        print(f"已保留用户添加或改过的文件，请检查 {skill}")
    print(f"移出的技能文件保留在 {backup}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "uninstall"))
    parser.add_argument("home", type=Path)
    parser.add_argument("--archive-root")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()
    installing = args.action == "install"
    if not args.home.is_absolute():
        raise ValueError("请指定用户主目录的绝对路径。")
    home = checked(Path(os.path.abspath(args.home)))
    skill = checked(home / ".claude" / "skills" / "account-handoff")
    marker = checked(skill / ".installed.json")
    previous = read(marker)
    state = load(marker, previous)
    if not installing and previous is None:
        print("未找到本工具的安装记录，没有更改任何文件。")
        return
    config_path = checked(skill / "config.json")
    old_config = read(config_path)
    settings = checked(home / ".claude" / "settings.json")
    guide = checked(home / "CLAUDE.md")
    original, intro = read(settings), read(guide)
    python = sys.executable
    desired = body = None
    if installing:
        config, root = choose_config(args, home, config_path, old_config)
        desired = {"type": "command", "command": python, "async": True,
                   "args": ["-I", "-B", str(skill / "handoff.py"), "hook"]}
        body = render((SOURCE / "home-CLAUDE.md").read_bytes(), config["archive_root"], python, str(skill))
    else:
        root = load(config_path, old_config).get("archive_root") or state.get("archive_root") or args.archive_root
    merged = update_hooks(settings, original, state, desired)
    guided = update_guide(intro, state, body)
    owned = state.get("files", {})
    allowed = (*FILES, TEMPLATE, "config.json")
    if not isinstance(owned, dict) or any(n not in allowed for n in owned):
        raise ValueError("安装清单不完整，未修改。")
    for name in allowed:
        checked(skill / name)
    if installing:
        pending = []
        for name in (*FILES, TEMPLATE):
            path = skill / name
            data = (SOURCE / ("恢复说明.md" if name == TEMPLATE else name)).read_bytes()
            if name.endswith(".md"):
                data = render(data, config["archive_root"], python, str(skill))
            old = read(path)
            if old is not None and old != data and sha(old) != owned.get(name):
                raise ValueError(f"同名文件已存在且内容不同，未覆盖。{path}")
            if old is None or name in owned:
                owned[name] = sha(data)
            pending.append((path, data, old))
        if old_config is None:
            pending.append((config_path, dump(config), None))
            owned["config.json"] = sha(dump(config))
        state.update(files=owned, python=python, archive_root=str(root))
        pending.append((marker, dump(state), previous))
        instructions = (SOURCE / "恢复说明.md").read_bytes()
        for name, data in recovery_files(config, python, str(skill), instructions).items():
            path = checked(root / "设置备份" / name)
            pending.append((path, data, read(path)))
        for path, data, before in pending:
            save(path, data, before, backup=not path.is_relative_to(skill))
    else:
        checked(home / ".claude" / "backups")
    save(guide, guided, intro)
    save(settings, merged, original, backup=True)
    if installing:
        print(f"已安装。存档位置由 {config_path} 决定。\n{root}")
    else:
        uninstall(skill, {**owned, ".installed.json": None})
        print(f"已卸载，存档保留在 {root}")
    print("请完全退出 Claude（包括托盘）并重新打开。")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, EOFError) as exc:
        sys.exit(f"没有完成。{exc}")
