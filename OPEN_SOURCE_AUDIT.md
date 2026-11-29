# Open-source release audit

Repository: `PhyAgentOS/operator-effector-action-policy`
Package: `effector-action-policy-node` `2.0.0`

## Decision

The audited release is suitable for open-source publication. Project-owned
code, configuration examples, build scripts, tests, and documentation are
licensed under Apache-2.0. Zero third-party source code is vendored into this
repository; all runtime dependencies resolve from official package
distributions.

## Completed checks

- Dependency resolution succeeds with `uv sync --frozen --all-groups` against
  Forge 2.x and Dora `1.0.1` (`dora-rs>=1.0.1,<2`, `forge-msgs>=2.1.0,<3`,
  `forge-tool[dora]>=2.0.0,<3`, `pyarrow>=15`, `pyyaml>=6.0`).
- Python is pinned to `3.12` via `.python-version`, matching the CI and release
  build environments.
- All unit tests pass on Python 3.12 without physical hardware.
- `ruff check .` passes cleanly across the entire repository.
- The `effector-action-policy --help` CLI reports usage without extra
  environment setup.
- Root `config.example.yaml` documents every configuration field and is covered
  by automated configuration validation tests.
- `detect-secrets` and public-tree grep checks report zero credentials, private
  hostnames, or machine-specific paths in the publishable source tree.
- No file approaches GitHub's 100 MiB limit; `uv.lock` is lightweight text.
- Deterministic Ubuntu 20.04 standalone binary packaging with PyInstaller is
  defined in `.github/workflows/build-ubuntu20.yml`.
- GitHub Actions CI, issue templates, pull-request template, contribution
  guide, license notices, and security policy are included.

## License findings

- Project-owned Python source, configuration examples, scripts, tests, and
  documentation: Apache-2.0.
- Zero vendored third-party components.
- Direct runtime dependencies retain the licenses declared by their
  distributions:
  - `dora-rs`: MIT
  - `forge-msgs`: Apache-2.0
  - `forge-tool`: Apache-2.0
  - `pyarrow`: Apache-2.0
  - `PyYAML`: MIT
- PyInstaller is a build-only dependency under GPL-2.0-or-later with its
  special exception for bundled application code.

See `THIRD_PARTY_NOTICES.md` for dependency and binary-distribution notices.

## Known limitations

- This node is a Tool/Action policy router (`effector.controller`): it enforces
  per-effector `min_opening_m`, `max_opening_m`, and `max_effort_n` declared in
  configuration and routes validated `GripperCommandGoal` messages to
  downstream controllers, which own servo execution and hardware stall control.
- Shutdown requests cancellation for active goals before unregistering the
  endpoint lease, but cancellation admission does not guarantee a
  controller-confirmed terminal state; active-goal shutdown is explicitly
  reported as ambiguous (`OUTCOME_UNKNOWN`). An operator-accessible emergency
  stop is required near physical robots.
- Dexterous-hand `set_posture` and `set_joints` operation slots validate their
  typed arguments and return `EFFECTOR_UNSUPPORTED_OPERATION` until a hand
  driver transport is connected.
- CI and unit tests use fake Dora nodes and do not command physical hardware.
- PyInstaller binary releases bundle runtime and transitive native libraries
  and require artifact-level license and security review prior to binary
  distribution.
- Private vulnerability reporting in `.github/ISSUE_TEMPLATE/config.yml`
  targets `https://github.com/PhyAgentOS/operator-effector-action-policy/security/advisories/new`.
- This audit is an engineering review, not legal advice, penetration testing,
  or safety certification.

## Publication model

This repository begins its public history as a Forge 2.x native release at
version `2.0.0`.
