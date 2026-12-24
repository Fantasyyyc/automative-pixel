"""Helper: write AGENT_WIFI_TARGET, AGENT_CONNECTION_TYPE, and ADB_KEYS_PATH into .env"""
import re
import sys
from pathlib import Path

target = sys.argv[1]
envfile = Path(sys.argv[2])
adb_keys_path = sys.argv[3] if len(sys.argv) > 3 else None

txt = envfile.read_text(encoding="utf-8")

def _set(text: str, key: str, value: str) -> str:
    if re.search(rf"^{key}=", text, re.M):
        return re.sub(rf"^{key}=.*$", f'{key}="{value}"', text, flags=re.M)
    return text.rstrip() + f'\n{key}="{value}"\n'

txt = _set(txt, "AGENT_WIFI_TARGET", target)
txt = _set(txt, "AGENT_CONNECTION_TYPE", "wifi")
if adb_keys_path:
    txt = _set(txt, "ADB_KEYS_PATH", adb_keys_path)

envfile.write_text(txt, encoding="utf-8")
print(f"  [OK]  .env updated: AGENT_WIFI_TARGET={target}")
