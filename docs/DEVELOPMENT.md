# Development

## Building the phone package

The `SymbioLink.sis` bundled in the Python package is a build artifact of the
phone side. Rebuild it from a clone with:

```sh
sh scripts/build_native.sh    # -> phone/native/out/_symbiolink.pyd, symbiolink_usb.exe, symbiolink_updater.exe
sh scripts/build_sis.sh       # -> src/symbiolink/data/SymbioLink.sis
```

`build_native.sh` expects the toolchain next to this repository; point it
elsewhere with `SYMBIAN_SDK=/path/to/symbian-s60v3-toolchain`.
`build_sis.sh` looks for Python 2 and ensymble in the neighbouring RetroSend
checkout; override with `PY2=... ENSYMBLE=...`. The package carries
`_symbiolink.pyd` and `symbiolink_usb.exe`. It writes these files to
`src/symbiolink/data/` (all shipped in the wheel and attached to releases):

| File | Contents | Used for |
|---|---|---|
| `SymbioLink.sis` | the app package alone (same as `SymbioLink-app.sis`; Python for S60 1.4.5 is installed separately since 0.6.3) | first installs (memory card, `symdb install-app`) |
| `SymbioLink-app.sis` | the app package `0xE7A3D601` alone | self-updates |
| `SymbioLink-pys60-2.0.sis` | the same app built for the Python for S60 2.0 runtime (`PYS60=2.0 sh scripts/build_sis.sh`, see PYS60-2.0.md) | touch-screen phones (Symbian^3 / Belle), untested on hardware |
| `SymbioLink-updater.sis` | the updater package `0xE7A3D5F9` alone (`symbiolink_updater.exe`) | installed by `symdb install` before a self-update |

Bump `UPDATER_VERSION` in `build_sis.sh` only when the updater changes: the
installer skips an embedded package whose version is already installed.

### Self-update

A running PyS60 app cannot replace its own package (the installer answers
`KSWInstErrFileInUse`, -30477). `symdb install SymbioLink.sis` therefore:

0. never hands a bundle to the updater: when the SIS embeds other packages
   (the full `SymbioLink.sis`), it uses the sibling `SymbioLink-app.sis`, and
   refuses when there is none. If `SymbioLink-updater.sis` sits next to it (or
   in the installed package) it is installed first as an ordinary silent
   install (`already installed` / same version counts as ok; skip with
   `--skip-updater`);
1. pushes the app-only SIS and sends `pkg.install`; the phone answers
   `{"self": true, "detail": "handing over to the updater, reconnect in ~40 s"}`;
2. the app starts `symbiolink_updater.exe`, logs `exiting for update`, closes
   its sockets, calls `appuifw.app.set_exit()` and kills its own process;
3. the updater waits up to 30 s for the app and `symbiolink_usb.exe` to exit
   (kills them after that), refuses a SIS that contains its own package
   `0xE7A3D5F9`, installs silently with kill-app not allowed, logs the result to
   `E:\symbiolink_updater_log.txt` (or `C:\Data\`) and starts SymbioLink again;
4. `symdb` waits up to 150 s (`--wait-timeout`) for a server with a new
   version and prints `updated: old -> new`, or fails and points at the
   updater log (`symdb logcat E:\symbiolink_updater_log.txt`).

The updater is not part of the SymbioLink package, so it is never replaced
while it runs. 0.5.1 got this wrong: it handed the full bundle to the
updater, the bundle embeds the updater package, and with kill-app allowed the
installer closed the running updater (the install's own client), so the
install aborted after `installing to C:` and the phone stayed on 0.5.1. The
app also had not exited 30 s after the handover. Fixed in 0.5.2 (app-only
SIS, updater installed separately first, kill-app off, the app kills itself).
This works against a phone still on 0.5.1: the 0.5.1 updater then receives an
app-only SIS, so its kill-app option only touches the app, which is gone. Per-frame trace lines in the phone log appear only when
`C:\Data\symbiolink_debug.txt` exists at app start.

Commit the rebuilt
`src/symbiolink/data/SymbioLink.sis`, `SymbioLink-app.sis` and
`SymbioLink-updater.sis` (they are excepted from the `*.sis` ignore rule); `dist/` is only for `uv build` output.

## Tests

```sh
uv run pytest                        # framing, client, CLI, viewer (PC side)
python2 tests/test_phone_server.py   # device modules on Python 2.7
python2 tests/test_phone_link.py     # pairing, auth gate, tunnels (phone side)
sh scripts/check_py22.sh             # rejects syntax newer than Python 2.2
sh scripts/build_native.sh           # native module compiles (arm-none-symbianelf-gcc)
sh scripts/build_sis.sh              # package builds
```

`tests/test_proto.py` and `tests/test_symcast.py` also run on their own with
`python3` (the viewer test needs PyQt5 and uses `QT_QPA_PLATFORM=offscreen`).
CI runs the pytest suite; the Python 2.7 phone test runs locally only, as
GitHub's setup-python no longer provides 2.7.

The phone-side checks above run offline. The hardware results in this README were
observed by hand on the phone, not by these tests.

## Publishing

Releases go to PyPI and GitHub Releases from `.github/workflows/release.yml`
when a `v*` tag is pushed.

One-time setup on PyPI (trusted publisher, no API token): at
<https://pypi.org/manage/account/publishing/> add a pending publisher with
PyPI project `symbiolink`, owner `manojanasuri16`, repository `SymbioLink`,
workflow `release.yml`, environment `pypi`. Create the `pypi` environment in the
GitHub repository settings (Environments) as well.

Then, for each release:

1. Bump `__version__` in `src/symbiolink/__init__.py` (the package version is
   read from it).
2. Rebuild the phone package if the phone side changed
   (`sh scripts/build_sis.sh`) and commit it.
3. `git tag vX.Y.Z && git push origin vX.Y.Z`.

The workflow builds the sdist and wheel with `uv build`, creates the GitHub
Release with them plus `SymbioLink.sis`, and publishes to PyPI.
