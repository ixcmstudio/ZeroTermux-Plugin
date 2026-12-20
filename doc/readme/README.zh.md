[English](../../README.md) · 简体中文

# ZeroTermux-Plugin

[ZeroTermux-Next](https://github.com/hanxinhao000/ZeroTermux-Next) 的插件仓库。ZeroTermux-Next 是 Android 上的 Linux 环境管理工具。

插件可以为应用增加终端配色、扩展按键、终端菜单项、页面与面板、环境操作与信息行、新的环境类型、后台任务、服务和 MCP 工具，经用户确认后还可以修改环境的名称、运行配置和登录 Shell。插件不含 Android 代码：行为都是在你的 Linux 环境里运行的脚本，界面由应用按插件的声明绘制。

## 安装插件

在 ZeroTermux-Next 里打开“插件”页。本仓库的插件经维护者收录后出现在这里。

## 制作插件

- [插件开发](https://github.com/hanxinhao000/ZeroTermux-Next/blob/main/doc/plugins.md)：扩展点、`plugin.json`、脚本协议与包结构。
- [AGENTS.md](../../AGENTS.md)：仓库结构和每个插件都要遵守的规则。AI 编程工具请先读它。
- [提交插件](../../CONTRIBUTING.md)：怎样把插件分享给其他用户。

## 目录

```
plugins/<插件标识>/   一个插件一个目录
tools/               检查与打包工具
```

`tools/hostsim.py` 模拟宿主，运行程序和一次性脚本。它不运行声明了 `"engine": "js"` 的拦截：应用内的 JavaScript 引擎不在模拟器里，遇到这样的插件会拒绝。`tools/check.py` 仍会检查这些声明；脚本请在应用里测试。
