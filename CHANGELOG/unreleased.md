# Unreleased

## Added

- Add `--app` to apply layouts to the Herdr desktop app using `herdr-app`
  and `hc`. The spreader backend remains the default.
- Add experimental `workspace-action: rerun` and `--workspace-action rerun`
  to rerun pane commands in existing workspaces for both backends, with
  tab and pane count checks and foreground process checks.

- Tab `layout:` expressions describe pane splits using `1`, `|`, `-`, and
  parentheses. Pane definitions are mapped in expression order and translated
  to herdr-spreader branching layouts.

## Fixed

- Allow pane layout expressions to create panes without explicit definitions;
  those panes inherit parent setup commands.

- Expand host environment variables in app-mode paths and container declarations.

- Preserve pane `wait_for:` metadata when inheriting setup commands, including
  for container panes.

## Changed

- Separate shared YAML preprocessing from the Herdr App and spreader
  backends.
- Set the development version to `0.2.0.dev3`.

- Updated the YAML reference for current herdr-spreader layout fields.
