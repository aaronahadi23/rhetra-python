# Subtask O — Public alpha release checklist

> Only run this after Subtask N's `docs/dogfood/weekly-report.md` says ✅ SHIP.

## 1. Reserve the `rhetra` name on real PyPI

If `rhetra` isn't already reserved on https://pypi.org/project/rhetra/:

```bash
# Build a placeholder 0.0.0 if needed
git checkout -b name-reservation
sed -i 's/version = "0.1.0a1"/version = "0.0.0"/' pyproject.toml
python -m build

TWINE_USERNAME=__token__ \
TWINE_PASSWORD="$PYPI_TOKEN" \
python -m twine upload dist/rhetra-0.0.0*
git checkout main
```

## 2. Promote 0.1.0a1 from TestPyPI → real PyPI

```bash
TWINE_USERNAME=__token__ \
TWINE_PASSWORD="$PYPI_TOKEN" \
bash scripts/publish-pypi.sh
```

After upload, verify from a clean machine:

```bash
pip install --pre rhetra==0.1.0a1
python -c "import rhetra; print(rhetra.__version__)"  # 0.1.0a1
```

The `--pre` flag is required because 0.1.0a1 is an alpha. Public stable (`0.1.0` without `--pre`) ships in Phase 14B after the first external customer integrates.

## 3. README "alpha" warning

The README's first paragraph already states this is alpha. Confirm before publish:

> **Alpha — API may change.** This release exists to validate the integration loop with four internal customers before the first external pilot.

## 4. Publish docs.rhetra.io publicly (no announcement)

Aaron deploys the `docs/` content via Mintlify (or Vercel + a static SSG of choice). The Subtask L pages are already merged.

The DNS for `docs.rhetra.io` is added, the site is reachable, but **no public announcement** until Phase 14B. The point of "publish but don't announce" is to make the URL real for the first warm-intro pilot conversation.

## 5. Submit to the MCP registry

The MCP registry lists discoverable servers at https://github.com/modelcontextprotocol/servers (or whichever directory becomes canonical). Open a PR adding `rhetra-mcp`:

```yaml
# Sample registry entry (shape varies by registry)
- name: rhetra-mcp
  homepage: https://docs.rhetra.io/adapters/mcp
  install: pip install --pre 'rhetra[mcp]'
  command: rhetra-mcp
  description: Durable governance for autonomous agents
  env:
    - RHETRA_API_KEY
    - RHETRA_BASE_URL
```

Reference: [docs/adapters/mcp.md](../adapters/mcp.md).

## 6. LangGraph integration registry

If the LangGraph community maintains an integrations index, open a PR linking to `rhetra.adapters.langgraph` with the `RhetraGuard` example.

Until announced (Phase 14B), keep the registry entry minimal — link only.

## 7. After O

Roll into Phase 14B planning:
- First external customer pilot
- Public stable `0.1.0` (no `--pre` flag)
- LangChain callback adapter
- CrewAI / AWS Bedrock Agents adapters
- Edge decision cache (after a formal cache-key audit)
- TypeScript SDK
- CLI (`rhetra check ...`)
