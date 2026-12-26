"""What the names of the files and their folders say about the photos."""

import re

# Names of folders that say nothing about what happened
DULL = re.compile(
    r"\b(varios|ni[ñn]os|ni@os|organizar|provisional|m[oó]vil|whatsapp|watsapp|img|dsc|bis"
    r"|favoritas|imagenes|media|camera|dcim|foto|fotos|sin|copia|verificar)\b",
    re.IGNORECASE,
)
# How phones and computers name what was on their screen, or the folder where they keep it. An
# iPhone only does it with the type: its camera never makes a PNG
SCREENSHOT = re.compile(
    r"screen[ _-]?shot[^/]*$|captur(as?|es) de pantalla[^/]*$|pantallazo[^/]*$"
    r"|/(screen[ _-]?shots?|captur(as?|es) de pantalla|pantallazos)/"
    r"|/(captura ?\(?\d*\)?|img_\d{4}( ?\(\d+\))?)\.png$",
    re.IGNORECASE,
)


# WhatsApp: whoever sent it may have been anywhere
SENT = re.compile(r"-wa\d+[^/]*$|whatsapp", re.IGNORECASE)


def was_sent(path: str) -> bool:
    """Tell whether a photo came through WhatsApp, so that its date does not say where it is of."""
    return bool(SENT.search(path.replace("\\", "/")))


def event_name(path: str) -> str:
    """Return what the name of a file or its folder says: '1405 MARRAKECH (7).jpg' is Marrakech."""
    folder, _, name = path.rpartition("/")
    for text in (name.rpartition(".")[0], folder.rpartition("/")[2]):
        found = re.match(r"\d{4}(?:-\d)?\s+(\D*?[^\W\d_]{3}.*?)[\s(]*\d*[\s)]*$", text)
        if found and not DULL.search(found[1]):
            words = found[1].replace("@", "ñ").split()
            small = {"de", "del", "la", "las", "el", "los", "a", "y", "en", "of", "con"}
            text = " ".join(w.lower() if w.lower() in small else w.capitalize() for w in words)
            return text[:1].upper() + text[1:]
    return ""


def is_screenshot(path: str) -> bool:
    """Tell whether the name of a file, or of a folder where it is, is that of a screenshot."""
    return bool(SCREENSHOT.search("/" + path.replace("\\", "/")))
