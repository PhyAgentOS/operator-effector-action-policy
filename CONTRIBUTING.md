# Contributing

Thank you for contributing to the Unified Effector Action Policy Node.

## Development

Use Python 3.12 and `uv`:

```bash
uv sync --frozen --all-groups
uv run pytest -q
uv run effector-action-policy --config /path/to/effectors.yaml --help
```

The `forge-tool` ToolEndpoint protocol resolves from the public
`forge-tool[dora]` distribution; it needs no environment setup. Keep changes
focused and add tests for behavior changes. Keep the Action endpoint, the
deterministic per-effector goal mapping and the Dora transport layers separate,
and keep grasp planning out of this Node. Controller execution belongs to the
downstream controller Node.

## Security and generated data

- Report vulnerabilities privately as described in `SECURITY.md`.
- Never commit credentials, private repository URLs, recordings, runtime state,
  machine-specific paths, or personal data.
- Do not run tests that command physical hardware without independent safety
  controls and an operator-accessible emergency stop.

By submitting a contribution, you agree that it is licensed under Apache
License 2.0.

## README capability summary

Changes to Node entrypoints, Endpoint operations or Tool APIs must update the root
English `README.md` and Chinese `README_zh.md` capability summaries in the same
change; keep the files separate and add reciprocal language links. Follow the [Node README contract](https://github.com/PhyAgentOS/forge/blob/master/CONTRIBUTING.md#node-readme-contract);
count Nodes, Endpoints, operations and deployment Tools separately.
