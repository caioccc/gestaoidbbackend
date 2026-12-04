# Hooks locais

- `pre-commit`: `manage.py check`, `makemigrations --check` e testes em
  paralelo sem cobertura — rápido para o dia a dia.
- `pre-push`: cobertura completa (`./scripts/run_coverage.sh`, piso de 80%).

Ative neste clone:

```bash
git config core.hooksPath .githooks
```

Para pular uma execução pontual: `SKIP_PRECOMMIT=1` ou `SKIP_PREPUSH=1`.
