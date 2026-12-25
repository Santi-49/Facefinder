"""Write what the photos worth seeing look like, and what those of papers and screens do.

    uv run python tools/build_kinds.py data/models

It leaves two groups of vectors in kinds.npz, so that the program does not need to load the model
that understands words just for this.
"""

import sys
from pathlib import Path

import numpy as np

from facefinder.look import Words

GOOD = (
    "gente", "un paisaje", "la playa", "una montaña con nieve", "una ciudad", "un edificio",
    "un animal", "un perro", "comida en una mesa", "una flor", "una puesta de sol", "un barco",
    "un parque de atracciones", "una fiesta", "un monumento", "un coche", "el interior de una casa",
    "un cuadro en un museo", "un niño jugando", "un castillo", "una tarta",
)  # fmt: skip
PLAIN = (
    "una captura de pantalla", "un documento con texto", "un recibo", "una factura",
    "una página de un libro", "apuntes escritos a mano", "un código QR", "la pantalla de un móvil",
    "la pantalla de un ordenador", "un formulario", "un mensaje de texto", "una etiqueta con texto",
    "un billete de avión", "una tabla con números", "un mapa con texto",
)  # fmt: skip

words = Words(Path(sys.argv[1]))
target = Path(__file__).parents[1] / "src" / "facefinder" / "static" / "kinds.npz"
groups = {
    name: np.array([words.describe(text) for text in texts], np.float16)
    for name, texts in (("good", GOOD), ("plain", PLAIN))
}
np.savez_compressed(target, **groups)
