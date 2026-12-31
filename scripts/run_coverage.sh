#!/usr/bin/env bash
# Executa a suíte do backend com cobertura e falha abaixo de 80%.
# Uso:
#   scripts/run_coverage.sh                  # suíte completa
#   scripts/run_coverage.sh accounts core    # módulos específicos
set -euo pipefail

cd "$(dirname "$0")/.."

# Usa o virtualenv local quando existir; caso contrário, o Python do PATH.
if [ -n "${PYTHON_BIN:-}" ]; then
  PYTHON="$PYTHON_BIN"
elif [ -x ".venv/bin/python" ]; then
  PYTHON=".venv/bin/python"
else
  PYTHON="python"
fi

"$PYTHON" -m coverage erase
"$PYTHON" -m coverage run --source=accounts,core,finance,library,music,events,boletim,scheduling \
  manage.py test "$@"
"$PYTHON" -m coverage report --fail-under=80
