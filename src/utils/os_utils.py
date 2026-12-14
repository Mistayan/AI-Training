import os
from enum import Enum


class OsType(Enum):
    WIN= "win"
    LINUX="unix"
    IOS="darwin"

def gen_file(filename: str, save_dir="plots"):
    "facet_plot.png"

    if not os.path.exists(save_dir):
        os.mkdir(save_dir)
    if os.path.exists(os.path.join(save_dir, filename)):
        fname = ''
        fext = '.txt'
        if filename.__contains__('.'):
            fname, fext = filename.split(".")
        for i in range(999):
            fn = f"{fname}-{i}.{fext}"
            if not os.path.exists(os.path.join(save_dir, fn)):
                filename = fn
                break
    return os.path.join(save_dir, filename)


def utf8_console() -> None:
    """Make stdout/stderr UTF-8 (replacing what cannot be encoded).

    pytactx prints emoji; on a Windows console using a legacy code page (cp1252...) that raises
    ``UnicodeEncodeError`` and kills the bot. Call this first in entry points.
    """
    import sys

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
