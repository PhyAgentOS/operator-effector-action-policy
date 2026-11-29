# Third-party notices

The repository's original Python code, configuration examples, build scripts,
tests, and documentation are licensed under Apache License 2.0 unless a file
states otherwise. No third-party code is vendored into this source repository.

## Runtime dependencies

Runtime dependencies are installed from package distributions and retain their
respective licenses:

- `dora-rs`: MIT
- `forge-msgs`: Apache-2.0
- `forge-tool`: Apache-2.0
- `pyarrow`: Apache-2.0
- `PyYAML`: MIT

Transitive dependencies (including `numpy` under BSD-3-Clause) retain the
licenses declared by their distributions. Consult `uv.lock` and installed
package metadata for the complete dependency graph.

## Build dependencies and binary releases

PyInstaller (GPL-2.0-or-later with the PyInstaller Bootloader Exception) is
used only in the `build` dependency group to produce optional standalone
executables and is not distributed in source form by this repository. A bundled
executable embeds Python, direct runtime dependencies, and transitive native
libraries (such as PyArrow and NumPy) and may carry additional notice or
redistribution obligations beyond source distribution. Review the complete
bundled artifact and all included package licenses before publishing binary
releases.
