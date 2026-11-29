# Eclésia IDB — Backend

API REST do sistema de gestão eclesial, em Django 5.2 + Django REST Framework.

## Stack

- Django 5.2, Django REST Framework, SimpleJWT
- SQLite local; PostgreSQL em produção
- Cloudinary para mídia (storage local nos testes)
- `coverage.py` para o portão de 80%

## Execução local

Siga `../INSTRUCOES_EXECUCAO_LOCAL.md` (na raiz do workspace) para configurar
`.env`, virtualenv, migrações, seeds e servidores.

## Testes

```bash
source .venv/bin/activate
python manage.py check
python manage.py makemigrations --check --dry-run
./scripts/run_coverage.sh
```

O script roda a suíte completa e falha abaixo de 80% de cobertura. Para módulos
específicos:

```bash
./scripts/run_coverage.sh accounts core
```

## Auditoria

A trilha `AuditEvent` é append-only e cobre escritas e leituras sensíveis de
todos os papéis. Consulta via Django admin (somente leitura), retenção de 12
meses e comando de expurgo:

```bash
python manage.py purge_audit_events --dry-run
python manage.py purge_audit_events --yes
```

Detalhes em `../docs/auditoria.md`.

## CI

`.github/workflows/ci.yml` executa `check`, validação de migrações, testes e
cobertura bloqueante em 80%.
