# Flathub checklist

The application repository is public at
<https://github.com/james2doyle/mdsplit>. Flathub builds from the manifest in
the Flathub repository, not from this repository's development manifest.

## Required app metadata

- App ID `io.github.james2doyle.MdSplit` matches the desktop file, GSettings schema,
  D-Bus service, GResource prefix, and icon names.
- Session D-Bus name + D-Bus service + `DBusActivatable=true`; custom
  `io.github.james2doyle.MdSplit.Agent1` object registered before bus-name
  acquisition; `md_split --gapplication-service`; `md_split --dbus-help`.
  `finish-args` includes `--socket=session-bus` for service mode (not system
  bus, not wildcard D-Bus names; `--own-name` alone is insufficient);
  `finish-args-arbitrary-dbus-access` is a Flatpak lint exception because app
  code still does no arbitrary D-Bus forwarding. No extra `finish-args`
  filesystem; document portal preserved; no new runtime pip; no network D-Bus;
  no WebKit/wasm. See [dbus.md](dbus.md).
- `data/io.github.james2doyle.MdSplit.metainfo.xml.in` has a valid release entry for
  the submitted version and a public screenshot URL that points at the release
  tag.
- The 128×128 scalable app icon is installed at
  `data/icons/hicolor/scalable/apps/io.github.james2doyle.MdSplit.svg` and the
  symbolic icon at
  `data/icons/hicolor/symbolic/apps/io.github.james2doyle.MdSplit-symbolic.svg`.
- The desktop file is installed in `share/applications` and declares
  `Icon=io.github.james2doyle.MdSplit`.
- The AppStream launchable ID is
  `io.github.james2doyle.MdSplit.desktop`.
- The release tag is pushed and the screenshot URL resolves, for example:

  ```text
  https://raw.githubusercontent.com/james2doyle/mdsplit/v1.0.0/docs/screenshot.png
  ```

## Manifest rules

The development manifest (`io.github.james2doyle.MdSplit.json`) uses a `dir` source
and is suitable for local builds only. Flathub requires a pinned source:

```json
"sources": [
  {
    "type": "archive",
    "url": "https://github.com/james2doyle/mdsplit/archive/refs/tags/v1.0.0.tar.gz",
    "sha256": "..."
  }
]
```

Use [releasing.md](releasing.md) to create the same archive-and-SHA manifest
locally, then replace the archive path with the public URL for the Flathub
submission. Do not use a branch, a moving tag, or `type: "dir"`.

The module should build with:

```json
"buildsystem": "meson",
"config-opts": ["--libdir=lib", "--buildtype=release"]
```

Keep the bundled `libspelling` module pinned to a released tarball and leave
introspection enabled (`-Dintrospection=enabled`); the Python app imports the
`Spelling` GI namespace at runtime.

Keep `runtime-version` aligned with the GNOME runtime the app targets. The
current manifest uses `org.gnome.Platform` / `org.gnome.Sdk` 51.

## Permissions

Current finish arguments:

| Permission | Why |
| --- | --- |
| `--share=ipc` | X11 shared-memory transport |
| `--share=network` | Optional remote images; no background networking |
| `--socket=fallback-x11` | X11 fallback |
| `--socket=wayland` | Wayland |
| `--device=dri` | GTK rendering |
| `--filesystem=home` | CLI file arguments, recent/session paths, and user dictionaries under home |

`--share=network` applies to the whole sandbox because Flatpak has no
per-feature network permission. It is kept for optional remote images, which
are disabled by default and only load HTTP(S) URLs after the user enables them;
the app runs no background networking. The manifest is plain JSON with no
comment syntax, so permissions are justified here instead.

`--filesystem=home` lets paths under the home directory, including command-line
file arguments and recent or session entries, open directly. The app does not
enumerate or scan the home directory. Files outside home still open through the
file chooser/document portal. Custom spell-check dictionaries under
`~/.local/share/hunspell` are inside home and therefore visible; other
dictionary locations need an override, as described in
[troubleshooting](troubleshooting.md#spell-checking-is-unavailable).

## Validate before submitting

From the repository root:

```sh
meson compile -C build
python3 scripts/test.py
```

CI already runs:

```sh
flatpak-builder-lint --exceptions \
  --user-exceptions .flatpak-exceptions.json \
  manifest <manifest>
flatpak-builder-lint --exceptions \
  --user-exceptions .flatpak-exceptions.json \
  repo repo
```

The local exception covers `finish-args-home-filesystem-access`, which the app
needs for command-line paths and recent or session files under home. The app is
distributed from its own Flatpak repository; a Flathub submission would need
the same permission exception approved there. The exception file only affects
this repository's lint run and does not weaken the sandbox.

Build and install the bundle locally:

```sh
flatpak-builder --user --install --force-clean build-flatpak <manifest>
flatpak run io.github.james2doyle.MdSplit
```

Then verify:

- the window and About dialog show the app icon;
- the desktop entry launches the app;
- the demo document loads when no file is passed;
- remote images are off by default and work when enabled;
- spell checking works with the bundled libspelling and the runtime's hunspell
  dictionaries;
- the AppStream screenshot URL opens at the tagged commit;
- the release version matches `meson.build`, `pyproject.toml`, and the
  AppStream release entry.

## Submission

Follow the current Flathub new-app process and open a pull request against the
Flathub repository with the pinned manifest. Flathub rebuilds and signs the
artifact; the `.flatpak` produced by [releasing.md](releasing.md) is for local
testing and GitHub Releases, not the Flathub submission itself.

If Flathub review requests changes to the manifest, keep this repository's
development manifest and release notes in sync, but do not weaken the pinned
source or the runtime version just to make a local build pass.
