"""Network Monitor — monitoramento local de rede para macOS e Windows.

Backend em Python puro (somente biblioteca padrão). Veja docs/ARQUITETURA.md.
"""

import sys

__version__ = "1.1.0"
APP_NAME = "Network Monitor"
USER_AGENT = "NetworkMonitor/%s (%s; local)" % (
    __version__, "Windows" if sys.platform == "win32" else "macOS" if sys.platform == "darwin" else sys.platform)
