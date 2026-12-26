# Varios ordenadores con los mismos nombres: cómo probarlo

Todavía no está en la interfaz, y está apagado hasta que se usa. Hace falta Facefinder desde el
código en cada ordenador, y una carpeta que vean todos: de la red, de un USB o de la nube.

Se comparten los nombres, las fechas de nacimiento y de quién es cada cara. Las fotos no: cada
ordenador tiene las suyas, en la carpeta que quiera. Los «Grupo 1» sin nombre tampoco.

1. Cierra Facefinder en los dos y guarda una copia de `data/faces.db` de cada uno.
2. En el primero, y después en el segundo:

   ```bash
   uv run --no-sync faces sync Z:\Comun
   ```

3. Repítelo en el primero. Ahora los dos tienen los mismos nombres.
4. Corrige una cara en cada uno, repite el paso 2 en los dos y mira que se vean las dos correcciones.

| Para | Escribe |
| --- | --- |
| Deshacer el último intercambio | `faces sync --undo` |
| Dejar de compartir, sin perder nada | `faces sync --off`, y borra el archivo que dice |

- No manda ningún ordenador. Lo que dice una persona gana a lo que reconoce el programa. Entre dos
  personas gana lo último.
- Si dos personas se llaman igual y no se parecen, se quedan separadas y se pregunta.
- Si los relojes no coinciden, el que va atrasado no coge nada del otro y lo dice.
- Se puede cortar a mitad: o se hace entero o no se hace.
- **La carpeta común tiene nombres y datos de las caras de personas reales.** Que solo la vea tu
  familia.
