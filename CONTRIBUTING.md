中文 · [English](CONTRIBUTING.en.md)

# 提交插件

把自己做的插件分享给其他 ZeroTermux-Next 用户，就是向本仓库提交一个 PR。审核通过并合入后，维护者打包并收录进应用的插件市场，条目标为社区插件并写明分享者。

## 动手之前

1. 读 [插件开发](https://github.com/hanxinhao000/ZeroTermux-Next/blob/main/doc/plugins.md) 和本仓库的 [AGENTS.md](AGENTS.md)（写给 AI 的规则，人也照此执行）。
2. 想做的功能如果扩展点做不到，先到 ZeroTermux-Next 开 issue 提议扩展点，不要在插件里绕。
3. 打算做一个市场里已有的同类插件时，先看能不能改进已有的那个。

## 提交步骤

1. Fork 本仓库，在 `plugins/<插件标识>/` 下放插件：`plugin.json`、脚本与数据文件、`README.md`、`LICENSE`。
2. 运行 `python3 tools/check.py plugins/<插件标识>`，全部通过。
3. 运行 `python3 tools/pack.py plugins/<插件标识>` 打包，在开发版应用的插件市场用“从文件安装”装上，在声明适用的发行版上把主要操作走一遍。
4. 提交 PR，按模板填写：做什么、改哪些文件、测过哪些发行版与运行方式、截图。

## 审核看什么

- 清单完整，`capabilities`、`requires` 如实声明。
- 脚本没有明显的安全或隐私问题：不收集或外传用户数据，不下载并执行远程脚本，不改与功能无关的文件。
- 改系统配置的操作能撤销，失败时恢复原样。
- 文案清楚，至少有英文；默认行为不偏向某个地区。
- 提交者亲自在应用里测过。

审核者可能要求修改；PR 长时间没有回应会被关闭，之后可以重新提交。

## 收录之后

- 更新插件：提交新 PR，提高 `version`，README 写明改了什么。
- 下架：在 issue 里说明，维护者从市场撤下。安全问题由维护者直接撤下并通知作者。
