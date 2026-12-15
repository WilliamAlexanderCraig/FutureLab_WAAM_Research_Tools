# Secrets

All credentials belong in `.env`, which is git-ignored.

- Start from `.env.example`; never commit `.env` or any `.env.*` backup.
- The keys used here are `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`, `GITHUB_TOKEN`,
  `ELSEVIER_API_KEY`, `ELSEVIER_INSTTOKEN`, `WILEY_TDM_TOKEN`, `CORE_API_KEY`
  and `BRAVE_API_KEY`, plus the Cloudflare `TUNNEL_TOKEN`.
- Keep `.env` at mode `600`.
- If a key is ever exposed, revoke it at the provider and issue a new one.
- Before pushing, check what Git would add:

```sh
git add -n .
git status --ignored --short
```

No PDFs, databases, virtual environments, caches or keys should appear in the
`git add -n` output.
