# AGENTS.md

本文件写给在 ZeroTermux-Plugin 里制作或修改插件的 AI 编程工具，人类贡献者也适用。开始任何工作前先读完本文件和下面列出的文档。为提交 PR 工作时，还要读完本仓库和 ZeroTermux-Next 整个项目的文档与源码（不含构建产物和第三方内容），弄清应用和已有插件已经做了什么再动手，不重做已有的功能。

## 项目

ZeroTermux-Plugin 存放 [ZeroTermux-Next](https://github.com/hanxinhao000/ZeroTermux-Next) 的插件源码：官方插件和社区插件都在这里提交、审核，审核通过后由维护者打包并收录进应用的插件市场。ZeroTermux-Next 是 Android 上的 Linux 环境管理工具；插件不含 Android 代码，行为都是在用户的 Linux 环境里运行的脚本，界面由应用按插件的声明绘制。

本仓库只放插件。想改应用本身（包括新增扩展点），去 ZeroTermux-Next 开 issue。

## 必读

| 文档 | 内容 |
| --- | --- |
| [插件开发](https://github.com/hanxinhao000/ZeroTermux-Next/blob/main/doc/plugins.md) | 扩展点、`plugin.json`、脚本协议、包结构。这是协议的唯一依据，本仓库不重复 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 提交与审核流程 |
| 本文件“仓库地图”“插件约定” | 目录怎么放、写到什么程度才算完成 |

协议与本文件冲突时，以插件开发文档为准，并在本仓库提 issue 指出。

## 仓库地图

```
ZeroTermux-Plugin/
├── AGENTS.md                本文件
├── README.md                英文简介；doc/readme/ 下是其他语言
├── CONTRIBUTING.md          提交与审核流程（中文）；CONTRIBUTING.en.md 英文
├── plugins/
│   └── <插件标识>/          一个插件一个目录，目录名就是 plugin.json 的 id
│       ├── plugin.json      清单
│       ├── README.md        给用户和审核者看：做什么、改哪些文件、适用哪些发行版、怎么撤销
│       ├── LICENSE          这个插件的许可证全文，与 plugin.json 的 license 一致
│       ├── scripts/         脚本
│       ├── pages/           页面文件（由应用的组件拼成）
│       ├── panels/          面板结构文件
│       └── colors/ keys/    纯数据文件（配色、按键）
├── tools/                   打包与检查工具（不进插件包）
└── .github/                 PR 与 issue 模板、CI
```

- 插件标识：官方插件用 `dev.zerotermux.<名字>`；社区插件用作者自己控制的反域名，如 `io.github.<GitHub 用户名>.<名字>`。不要用别人的名字或 `dev.zerotermux.` 前缀。
- 一个插件目录里只放这个插件运行需要的文件和它的 README、LICENSE；不放构建产物、`.ztplugin` 包、测试用的大文件。

## 构建与检查

```bash
python3 tools/check.py plugins/<插件标识>   # 按协议检查清单、路径、数据文件
python3 tools/pack.py plugins/<插件标识>    # 生成 build/<插件标识>-<版本>.ztplugin
```

- 每次改动都要通过 `check.py`；CI 对每个 PR 跑同样的检查。
- 打出的包要装进开发版应用里实际用一遍（“插件”页顶栏“添加插件”里的“从文件安装”），在插件声明适用的每一类发行版上至少走一遍主要操作：成功、出错、取消都要走到。只看代码不算验证。
- 脚本可以脱离应用手动试：按插件开发文档“在本机测试”，设好环境变量、从标准输入喂请求 JSON。

## 插件约定

- **先用协议已有的东西。** 文字用文本对象，界面用页面、面板、信息行、环境操作这些扩展点，页面只能由应用提供的组件拼成；协议做不到的，去 ZeroTermux-Next 提议扩展点，不要在脚本里绕（例如打印 ANSI 控制字符画界面、在 `$HOME` 里藏状态文件代替插件数据目录）。
- **界面先得到许可。** 插件要有页面、设置、面板或菜单项时，先得到界面与交互设计者 @gougego 的许可（讨论在哪里都可以），没有许可就不做。能自动完成的不做成页面；ZeroTermux-Next 已有的功能（例如 root 检测）不在插件里重做。
- **能力如实声明。** `capabilities`、`requires` 写脚本真实会做的事；用不到的不写，用到的不漏。声明的能力和用到的扩展点都会列在安装确认页与插件详情的“影响范围”里，更新时新增的会单独列出。`modify-environment` 只在确实要改环境的名称、运行配置或登录 Shell 时声明，每次修改应用都会先请用户确认。
- **改系统配置的操作要能撤销。** 改文件前备份到 `$ZT_PLUGIN_DATA`，失败时自动恢复原样；README 写清改了哪些文件、怎么手动恢复。
- **不下载并执行远程脚本。** 需要第三方脚本时，把固定版本的副本放进插件目录，在 README 写明出处、版本和许可证；`curl | sh` 一律不收。
- **面向所有地区与语言。** 默认值不偏向某个国家或地区；脚本输出的文字按 `ZT_LOCALE` 选择语言，`plugin.json` 的文本对象至少有 `en`，最好覆盖应用的六种界面语言（`en`、`zh`、`fr`、`id`、`ja`、`ko`）。
- **只依赖 POSIX sh。** 脚本用 `/bin/sh` 运行，Alpine 只有 busybox：不用 bash 语法；JSON 用应用提供的 `zt.sh`（`. "$ZT_PLUGIN_LIB"`）输出，不手拼。确实需要 bash、curl 等命令时在 `requires` 里声明。
- **只为确实存在的需求写代码。** 不写兜底链条，不吞错误：出错就用 `zt_fail` 给出一句用户看得懂的话，细节写标准错误。
- 注释写“为什么”，不复述代码。

## 文案

- 文案用正式、直白的书面语：标签用名词，按钮用动词短语，一词一义，不露错误码和内部标识。不用感叹号、破折号、emoji，不用“轻松”“智能”“一键”“无缝”之类的空话。
- 面板、确认句、错误句都是给第一次用的人看的：说清会发生什么、要多久、能不能撤销。

## 提交

- 一个 PR 只做一个插件的一件事；新插件单独一个 PR。
- 提交前检查暂存的文件，只包含这件事需要的改动；不提交 `.ztplugin` 包、构建目录、密钥和个人临时文件。
- 改了行为就同时改 `version`（语义化版本）和插件 README。
- 可以用 AI 完成改动，但提交 PR 的人必须亲自在应用里验证过，并对改动负责。
