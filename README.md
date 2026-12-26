# Claude更换账号后保留并还原旧帐号对话工具

Claude更换账号后保留并还原旧帐号对话工具是 Windows 版 Claude 桌面应用的 Claude Code 技能，每轮结束后把对话、项目记忆和个人设置存到本机，换账号后可以按原标题新开对话，接着上次的进度做。

**换账号前先看存档，先不要清理旧数据。** 只有已经成功存下来的内容才能接回。真实换账号流程尚未充分实测，重要项目请另外备份。

## 能还原什么

| 内容 | 能做什么 | 限制 |
| --- | --- | --- |
| Code 对话 | 保存文字、进度摘要和压缩的原始记录。新账号可按原标题新开对话，读取历史进度 | 原会话的编号、链接和运行状态不会迁移。没有本机原文的对话无法补存 |
| 项目记忆和文件 | 补回缺失的项目记忆。临时工作区在大小限制内会尝试另存 | 普通项目文件仍在原目录。临时工作区超过 300 MiB 会跳过 |
| 个人设置 | 补充缺少的规则、设置、技能、插件文件和登记，保留已有内容并报告差异 | 大型插件可能被跳过。第三方服务可能需要重新配置 |
| 侧栏 | 根据存档尝试补回分区，给新开的对话分组和置顶 | 需要桌面版提供相应工具。模型和强度受新账号可用选项限制 |
| 登录、授权和云端内容 | 安全设置只提示差异，MCP 服务器可提示名称 | 不迁移登录凭证、设备身份或云端项目，不自动恢复权限、信任、远程控制等安全设置 |

## 安装

1. 在 Windows 上装好 Claude 桌面版，登录并打开过 Code 页。准备 [Python 3.11 或更高版本](https://www.python.org/downloads/windows/)，安装时勾选 `Add Python to PATH`。只用标准库，无需安装 Python 包。
2. 下载 `claude-account-handoff` 仓库的 ZIP 并解压，或用 Git 克隆。完全退出 Claude，包括任务栏托盘里的进程。
3. 双击 `安装.cmd`，输入一个私有的本机文件夹路径，或按回车使用 `%USERPROFILE%\Documents\Claude接力`。如果“文档”已自动同步到云端，请另选目录。
4. 打开 Claude，在 Code 页完成一轮普通对话。稍等片刻，打开存档目录里的 `总目录.md`，确认更新时间、对话标题和设置备份结果。显示暂停、失败或缺少原文时，先保留原数据，检查 `最近一次错误.txt`（如有）。

安装程序会把技能放到 `%USERPROFILE%\.claude\skills\account-handoff`，在 `%USERPROFILE%\CLAUDE.md` 加一段有标记的引导，并在 `%USERPROFILE%\.claude\settings.json` 合并 `Stop` 和 `StopFailure` 两个异步钩子。修改已有设置前会在旁边保存 `settings.json.bak-account-handoff-*`。设置读不懂时安装停止。找不到合适的 Python 时只提示安装方法。

可以重复安装。已有 `config.json` 会原样保留，存档仍用里面的路径。Python 换位置后请重新安装本工具。

## 换账号怎么接着做

1. **先不要清理。** 在旧账号确认总目录里有需要的对话，设置备份显示“已备份”或“没有变化”，再在同一台电脑、同一个 Windows 用户下换账号。
2. 在新账号的 Code 页开一个不选文件夹的对话，说 **“读取上一个账号的信息”**。这句话会让 Claude 先检查并补回缺失设置，再同步并列出旧对话。遇到确认框请看清操作再决定。
3. 等 Claude 汇报完成，完全退出 Claude，包括托盘，再打开一次。
4. 回到刚才的对话，点名要继续的旧对话，例如“接着做《样例笔记》”。Claude 会尝试新开同名对话，先根据存档说明进度，再等你决定下一步。新开对话会使用账号额度。

如果技能也被清理了，让 Claude 读取存档里的 `设置备份\恢复说明.md`。自动恢复无法启动时，可用同目录的 `恢复设置.cmd` 补回缺失设置。它不会替你打开对话。不要从来历不明的存档运行恢复工具。

## 不想存某个对话

可以对 Claude 说“以后不要存档这个对话”，让它把该对话的本机编号加到技能目录 `config.json` 的 `excluded_sessions`。也可以在文件中手动填写，键用对话 `meta.json` 里的 `session_id`，值写标题或备注。下面是配置文件的一部分。

```json
"excluded_sessions": {
  "local_example": "示例对话"
}
```

排除后停止更新，并从后续清单隐藏。**已经保存的文件不会自动清除**，项目记忆仍可能随设置备份。已归档的会话也会停止更新。若在 Claude 中主动删除对话，工具仅在确认当前账号、存在明确删除标记且所有账号都没有该会话登记时，才尝试把相应存档移到回收站。换账号本身不会触发这项清理。

## 存在哪里

实际位置看技能目录 `config.json` 的 `archive_root`，[配置样例](skill/config.example.json) 只作参考。

| 位置 | 内容 |
| --- | --- |
| `总目录.md` | 对话清单、更新时间、最近一次设置备份结果 |
| `对话存档\` | 每条对话的进度摘要、完整文字、原始记录、元数据，以及可用的项目记忆和临时工作区副本 |
| `设置备份\` | 设置快照、各账号的侧栏记录、恢复说明和独立恢复工具 |

设置快照保留最近 15 份，另保留近 30 天每天最后一份。**超出保留范围的旧快照会直接删除，不进回收站。** 如果某份旧快照无法删除，会先跳过它，继续完成本次备份。

首次使用时没有全局规则或插件登记也可以备份。上一份快照里有这些文件、本次却找不到时会暂停设置备份，避免把清理后的残缺状态当成新的基准。

项目搬家后可让 Claude 在 `moved_folders` 登记旧路径到新路径的对应关系。`channel_check` 默认留空，完全跳过通道检查。只有需要时才填入自己信任的本机 PowerShell 检查脚本的绝对路径，执行恢复时会用当前用户的权限运行它。

## 隐私

- 本工具的存档和恢复脚本在本机运行，不主动上传数据。请把存档放在仅自己可访问的本机目录，**不要分享、提交到公开仓库或放在同步盘**。
- 存档是明文，压缩文件也未加密。对话、工具输出、记忆和脚本中出现过的密钥可能跟着保存。设置文件旁的原件备份也可能含敏感信息。发现泄露请及时更换密钥。
- 让 Claude 阅读存档接续任务时，读到的内容会进入新账号的对话上下文。只在有权使用这些资料的账号上操作。

## 卸载

完全退出 Claude，双击解压目录中的 `卸载.cmd`。它移除自己登记的钩子和引导段，把安装的技能文件移到 `%USERPROFILE%\.claude\backups` 下，保留用户添加或修改过的文件，并显示存档位置。**存档保留**。重新打开 Claude 后生效。

## 已知限制

- 仅支持 Windows 版 Claude 桌面应用的 Code 页。依赖未公开的本地文件结构，应用更新后可能失效。
- 自动存档依赖钩子能正常运行。退出太快、文件被占用、权限或路径长度限制都可能让备份不完整。
- 自动测试使用模拟账号和临时文件。真实换账号、云端行为和侧栏恢复尚未充分实测。
- 这是个人项目，非 Anthropic 官方项目。使用 [MIT 许可证](LICENSE)。

## 运行测试

在仓库根目录打开 Windows PowerShell，运行下面的命令。

```powershell
python -B -X utf8 run_tests.py
```

脚本并行运行对话、设置和安装测试。模拟用户目录和存档都在 `skill\tests` 的临时子目录里。安装和卸载脚本支持 `-UserHome`、`-ArchiveRoot`、`-Quiet`，测试时会指定临时目录。可用环境变量 `HANDOFF_PREVIOUS` 指定可信的旧版 `handoff.py` 做输出对比，未提供时仅跳过这一项。

## English

Claude Account Handoff is an unofficial Windows skill for Claude Code in the Claude desktop app. It saves conversations, project memory and selected settings locally. After switching accounts, you can restore missing settings and start new conversations using the original titles and saved context. Archives are unencrypted and may contain secrets. Real account switching has not been fully tested.
