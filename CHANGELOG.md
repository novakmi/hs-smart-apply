# Changelog

## 0.3.0.dev1

### Fixed

- Reject workspace names containing variables to prevent action/selection
  mismatches between raw YAML names and expanded names.
- Validate layout types (`workspaces`, `tabs`, `panes`, `env`, `locals`) and
  reject non-string `env` values instead of silently converting them.
- Reject duplicate workspace names in the `--app` backend.
- Fix tilde expansion: commands no longer expand `~` to the host home directory
  (it now resolves at runtime in the pane shell, including containers), and
  tildes introduced by local/env substitution are expanded correctly.
- Remove duplicate `hs_smart_apply` executable entry point.

### Changed

- Simplify workspace filtering in the CLI and avoid input mutation in the
  spreader backend.
- Add version drift test between `pyproject.toml` and `_version.py`.

## 0.3.0.dev0

### Changed

- Consolidate the changelog into a single file with versioned sections.
- Simplify the documentation around the AsciiDoc README and mark container
  panes and workspace rerun as experimental.

## 0.2.0.dev3

### Fixed

- Allow pane layout expressions to create panes without explicit definitions;
  those panes inherit parent setup commands.

## 0.2.0.dev2

### Fixed

- Expand host environment variables in app-mode paths and container declarations.

## 0.2.0.dev1

### Added

- Add `--app` to apply layouts to the Herdr desktop app using `herdr-app`
  and `hc`. The spreader backend remains the default.
- Add experimental `workspace-action: rerun` and `--workspace-action rerun`
  to rerun pane commands in existing workspaces for both backends, with
  tab and pane count checks and foreground process checks.

### Changed

- Separate shared YAML preprocessing from the Herdr App and spreader backends.

## 0.2.0.dev0

### Added

- Tab `layout:` expressions describe pane splits using `1`, `|`, `-`, and
  parentheses. Pane definitions are mapped in expression order and translated
  to herdr-spreader branching layouts.

### Fixed

- Preserve pane `wait_for:` metadata when inheriting setup commands, including
  for container panes.

### Changed

- Update the YAML reference for current herdr-spreader layout fields.
