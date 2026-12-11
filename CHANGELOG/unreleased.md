# Unreleased

## Added

- Tab `layout:` expressions describe pane splits using `1`, `|`, `-`, and
  parentheses. Pane definitions are mapped in expression order and translated
  to herdr-spreader branching layouts.

## Fixed

- Preserve pane `wait_for:` metadata when inheriting setup commands, including
  for container panes.

## Changed

- Updated the YAML reference for current herdr-spreader layout fields.
