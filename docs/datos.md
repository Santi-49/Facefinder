# Qué guarda Facefinder y cómo se comparte

Todo está en tu ordenador, en dos archivos de base de datos (SQLite). Una base de datos son varias
tablas, como hojas de cálculo. Por el wifi y en los discos, lo que viaja son listas en formato JSON.

## La idea: fichas

Cada cosa que se comparte es una **ficha**. Todas tienen las mismas casillas:

| Casilla | Qué es | Ejemplo |
| --- | --- | --- |
| Tipo | De qué trata | Una cara |
| Cuál | Cuál de ellas | La cara de la foto 3f9a…, en este sitio |
| Qué se dice | El valor | Es Ana |
| Quién | Una persona o el programa | Una persona |
| Cuándo | El momento | 30 de diciembre, 12:40 |
| Dónde | En qué ordenador se dijo | El portátil |

Para juntar dos ordenadores basta una regla: de dos fichas sobre lo mismo, gana la que dice una persona;
si las dos son de personas, la última. Da igual en qué orden lleguen o cuántas veces.

Cada foto se reconoce por su contenido, no por su nombre ni su carpeta. Por eso las fichas valen en
todos los ordenadores.

## Qué tipos hay

| Categoría | Fichas |
| --- | --- |
| Personas | Nombre y cumpleaños de cada una, quiénes son la misma, y los grupos |
| Caras | De quién es cada cara |
| Viajes | Nombre, etiquetas, portada, los creados a mano, los que no son viajes y las fotos movidas |
| Tele | Los ajustes, los invitados, las teles y las fotos que no salen |
| Discos | Cómo se llama cada uno, y si ya no está en casa |

## Lo que no son fichas

Son datos que nadie decide. Se copian tal cual, y el más nuevo sustituye al anterior.

| Qué | Para qué |
| --- | --- |
| Lo procesado de cada foto | Para no mirarla dos veces. Unos 5 KB por foto |
| Qué fotos hay en cada ordenador | Para saber a quién pedirlas |
| Qué fotos hay en cada disco | Lo mismo. Lleva un número de versión, y vale el más alto |
| Qué se ha visto en la tele | Para no repetir |

## Cuándo viaja cada cosa

- **Por el wifi:** al abrir el programa, dos ordenadores se cuentan todas las fichas una vez. Desde
  entonces solo se mandan las nuevas: cambiar un nombre ocupa menos de 1 KB.
- **En un disco:** la carpeta oculta `.facefinder` lleva lo mismo, cifrado. Está en [los discos de casa](disco.md).
- **En la tele:** cada ordenador con permiso deja un archivo pequeño, cifrado, con lo decidido para la casa. Sin
  fotos ni caras.
- **Lo privado:** las fichas de las carpetas que no compartes no salen.

## Dónde está en el ordenador

- `faces.db`: tus fotos, caras, personas, viajes y ajustes, y las fichas.
- `house.db`: lo que han contado los demás ordenadores y discos. Si se borra, se vuelve a pedir.
