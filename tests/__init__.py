"""Testes automatizados do Network Monitor (somente biblioteca padrão).

Rodar tudo:  ./scripts/test.sh   ou   python3 -m unittest discover -s tests -t .
"""

import logging

# Os testes provocam falhas de propósito; os avisos resultantes não precisam ir para o terminal.
logging.getLogger("netmon").addHandler(logging.NullHandler())
