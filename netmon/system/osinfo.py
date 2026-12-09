"""Sistema operacional em uso e os textos que mudam com ele.

O monitor roda no macOS e no Windows. Cada leitura do sistema (rota, Wi-Fi,
tráfego, ping) escolhe a implementação pelo valor de ``IS_WINDOWS``; os textos
para o usuário falam "este Mac" ou "este computador" conforme o caso.
"""

import sys

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

OS_ID = "windows" if IS_WINDOWS else "macos" if IS_MAC else "other"
OS_NAME = "Windows" if IS_WINDOWS else "macOS" if IS_MAC else sys.platform

# Substantivo masculino usado nas frases: "este Mac" / "este computador".
DEVICE = "Mac" if IS_MAC else "computador"


def supported() -> bool:
    return IS_WINDOWS or IS_MAC
