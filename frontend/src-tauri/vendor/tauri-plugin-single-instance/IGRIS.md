# Igris backport of Tauri single-instance activation

This directory contains `tauri-plugin-single-instance` 2.5.5 with the Linux
D-Bus migration from [Tauri PR #3759](https://github.com/tauri-apps/plugins-workspace/pull/3759)
at commit `f88a7fdae2e6467803a5ac7fd5cc58f066b4eb58`. Igris enables the
`default-rt` and `service` zbus features used by the backport. The source retains
the original upstream license files.

Switch back to the registry dependency after a published release includes this
migration. Run the desktop advisory check and the Linux D-Bus forwarding and
lock lifecycle tests before removing the backport.
