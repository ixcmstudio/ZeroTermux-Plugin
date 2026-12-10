English · [简体中文](doc/readme/README.zh.md)

# ZeroTermux-Plugin

Plugins for [ZeroTermux-Next](https://github.com/hanxinhao000/ZeroTermux-Next), the Linux environment manager for Android.

Plugins add color schemes, extra keys, panels, environment actions, background tasks, and services to the app. They contain no Android code: their behavior is scripts that run inside your Linux environment, and the app draws their interface from what they declare.

## Install a plugin

Open the plugin market in ZeroTermux-Next. Plugins from this repository appear there once a maintainer has listed them.

## Make a plugin

- [Plugin development](https://github.com/hanxinhao000/ZeroTermux-Next/blob/main/doc/plugins.en.md): extension points, `plugin.json`, the script protocol, and package layout.
- [AGENTS.md](AGENTS.md): repository layout and the rules every plugin follows. AI coding tools should read it first.
- [Submitting a plugin](CONTRIBUTING.en.md): how to share your plugin with other users.

## Layout

```
plugins/<plugin id>/   one directory per plugin
tools/                 checking and packaging tools
```
