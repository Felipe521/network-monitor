"""Lê o estado do Wi-Fi pelo framework CoreWLAN e imprime JSON.

Roda como processo separado (ver ``wifi.py``): as chamadas passam por
``ctypes`` direto ao runtime Objective-C, e isolar isso em outro processo
garante que uma eventual falha nativa nunca derrube o monitor.

Diferente do ``system_profiler``, esta leitura não dispara varredura de redes
vizinhas (que levaria ~12 s e ainda perturbaria a latência medida).
"""

import ctypes
import ctypes.util
import json
import sys


def read() -> dict:
    objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
    ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreWLAN.framework/CoreWLAN")
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]

    def msg(obj, selector, restype=ctypes.c_void_p):
        fn = ctypes.CFUNCTYPE(restype, ctypes.c_void_p, ctypes.c_void_p)(("objc_msgSend", objc))
        return fn(obj, objc.sel_registerName(selector))

    def text(obj):
        if not obj:
            return None
        raw = msg(obj, b"UTF8String", ctypes.c_char_p)
        return raw.decode("utf-8", "replace") if raw else None

    client = msg(objc.objc_getClass(b"CWWiFiClient"), b"sharedWiFiClient")
    iface = msg(client, b"interface") if client else None
    if not iface:
        return {"available": False}
    out = {
        "available": True,
        "interface": text(msg(iface, b"interfaceName")),
        "power": bool(msg(iface, b"powerOn", ctypes.c_bool)),
        "ssid": text(msg(iface, b"ssid")),
        "bssid": text(msg(iface, b"bssid")),
        "rssi": int(msg(iface, b"rssiValue", ctypes.c_long)),
        "noise": int(msg(iface, b"noiseMeasurement", ctypes.c_long)),
        "tx_rate": float(msg(iface, b"transmitRate", ctypes.c_double)),
        "phy": int(msg(iface, b"activePHYMode", ctypes.c_long)),
        "security": int(msg(iface, b"security", ctypes.c_long)),
        "channel": None, "band": None, "width": None,
    }
    channel = msg(iface, b"wlanChannel")
    if channel:
        out["channel"] = int(msg(channel, b"channelNumber", ctypes.c_long))
        out["band"] = int(msg(channel, b"channelBand", ctypes.c_long))
        out["width"] = int(msg(channel, b"channelWidth", ctypes.c_long))
    return out


if __name__ == "__main__":
    try:
        json.dump(read(), sys.stdout)
    except Exception as exc:  # qualquer falha vira "indisponível" no processo pai
        json.dump({"available": False, "error": str(exc)}, sys.stdout)
