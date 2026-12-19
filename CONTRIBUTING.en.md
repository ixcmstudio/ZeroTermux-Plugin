[中文](CONTRIBUTING.md) · English

# Submitting a plugin

To share a plugin with other ZeroTermux-Next users, open a pull request against this repository. Once it is reviewed and merged, a maintainer packages it and lists it in the app's plugin list as a community plugin, credited to you.

## Before you start

1. Read [Plugin development](https://github.com/hanxinhao000/ZeroTermux-Next/blob/main/doc/plugins.en.md) and this repository's [AGENTS.md](AGENTS.md) (rules written for AI tools, which people follow too).
2. When using AI tools, have them read all documents and source code of this repository and of the whole ZeroTermux-Next project (excluding build output and third-party content) before starting, so they know what the app and existing plugins already do, and have them work critically: first ask why the plugin is needed and whether the app or an existing plugin already does it, instead of writing what was asked straight away. Plugins written without reading the project will be closed.
3. If no extension point can do what you need, propose one in a ZeroTermux-Next issue instead of working around it in the plugin.
4. If the market already has a similar plugin, consider improving that one first.
5. If the plugin has pages, settings, panels, or menu items, discuss them with the UI and interaction designer [@gougego](https://github.com/gougego) and build them only after getting approval. The discussion can happen in an issue or elsewhere; in the pull request, say where the approval was given and link to it when there is a link. Interface added without approval will have to be removed, or the pull request will be closed. What can be done automatically is not made into a page, and features ZeroTermux-Next already has (root detection, for example) are not rebuilt in a plugin.

## Steps

1. Fork this repository and put the plugin in `plugins/<plugin id>/`: `plugin.json`, scripts and data files, `README.md`, and `LICENSE`.
2. Run `python3 tools/check.py plugins/<plugin id>` until it passes.
3. Run `python3 tools/pack.py plugins/<plugin id>`, install the package in a development build: on the Plugins tab, tap "Add plugin" in the top bar and use "Install from file", and go through the main actions on every distribution the plugin declares.
4. Open a pull request and fill in the template: what the plugin does, which files it changes, which distributions and runtimes you tested, and screenshots if it has an interface.

## What review checks

- The manifest is complete, and `capabilities` and `requires` state what the scripts really do.
- The scripts have no obvious security or privacy problems: they do not collect or send user data, do not download and run remote scripts, and do not touch files unrelated to the feature.
- Actions that change system configuration can be undone and restore the original state when they fail.
- The wording is clear and available in English at least, and default behavior does not favor one region.
- The pull request explains why the plugin is needed, with sufficient evidence: on which device, environment, and app version the problem occurs, which parts of the app and existing plugins were checked, and why they cannot do it.
- The submitter tested the plugin in the app.

Reviewers may ask for changes. Pull requests without a reply for a long time are closed; you can submit again later.

## After the plugin is listed

- To update it, open a new pull request with a higher `version` and describe the change in the README.
- To withdraw it, say so in an issue and a maintainer removes it from the market. Maintainers remove plugins with security problems directly and notify the author.
