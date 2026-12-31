---
version: alpha
name: La hoja de contactos
description: El aspecto de Facefinder en el ordenador, el móvil y la tele.
colors:
  light:
    paper: "#FFFFFF"
    wash: "#EFF0F1"
    line: "#DCDFE1"
    edge: "#848A8F"
    mute: "#585E63"
    ink: "#121314"
    film: "#0C0D0E"
    print: "#EDEEEF"
    pencil: "#D4281A"
  dark:
    paper: "#17181A"
    wash: "#26282B"
    line: "#383B3F"
    edge: "#7A8085"
    mute: "#A6ABAF"
    ink: "#EEEFF0"
    film: "#000000"
    print: "#EDEEEF"
    pencil: "#FF5A43"
typography:
  section: { fontFamily: Sofia Sans Semi Condensed, fontSize: 23px, fontWeight: 650, lineHeight: 1.1 }
  title: { fontFamily: Sofia Sans Semi Condensed, fontSize: 40px, fontWeight: 650, lineHeight: 1.05, letterSpacing: -0.01em }
  heading: { fontFamily: Sofia Sans Semi Condensed, fontSize: 22px, fontWeight: 650, lineHeight: 1.2 }
  body: { fontFamily: Sofia Sans Semi Condensed, fontSize: 18px, fontWeight: 400, lineHeight: 1.4 }
  small: { fontFamily: Sofia Sans Semi Condensed, fontSize: 16px, fontWeight: 400, lineHeight: 1.35 }
  edge-print: { fontFamily: Sofia Sans Semi Condensed, fontSize: 16px, fontWeight: 600, lineHeight: 30px }
rounded: { frame: 0px, control: 6px, sheet: 0px, person: 50% }
spacing: { frame: 4px, xs: 8px, sm: 12px, md: 20px, lg: 32px, xl: 56px }
---

# DESIGN.md

## Overview

Una **hoja de contactos** de laboratorio, de las que se hacían en papel con todas las fotos del
carrete en tiras negras, y el **lápiz graso rojo** con el que se rodeaban las que se querían.

Encaja porque es lo mismo que hace Facefinder: tener todas las fotos delante, buscar a alguien y
rodearlo. Una hoja de contactos no necesita explicaciones. El orden del carrete es el orden de la
vida, lo impreso en el borde dice cuándo fue y el círculo rojo dice qué se ha elegido.

La usa gente que no es técnica, en su casa. Tiene que estar tranquila y entenderse sin leer. Lo
único que llama la atención son las fotos y lo que uno mismo ha marcado.

De aquí sale una sola idea, y manda sobre lo demás: **el papel es del programa, el negro es de las
fotos y el rojo es tuyo.**

## Colors

- **Papel** (`paper`): blanco frío de papel fotográfico. No es crema.
- **Tinta** (`ink`): el texto y los botones principales. Un botón principal es tinta maciza.
- **Película** (`film`): solo hay negro donde hay fotos. Una tira negra significa «aquí hay fotos»
  en todas las pantallas, y por eso no hace falta decirlo.
- **Lápiz** (`pencil`): marca lo que has elegido tú: una persona, una foto, los años, la página en
  la que estás. Nunca adorna, nunca avisa de un error y nunca es el fondo de un botón corriente. La
  excepción es «Salir del directo», que también es algo que has encendido tú y que no se debe olvidar.
- En oscuro el papel se apaga, y las tiras siguen siendo lo más negro.
- Los avisos van en ocre. Un disco desconectado no es una alarma.

El color de todo lo demás lo ponen las fotos.

## Typography

Una sola letra, **Sofia Sans Semi Condensed**, de rótulo municipal. Recuerda a lo que va impreso en
el borde de la película, y al ser estrecha deja usar tamaños mayores en el mismo sitio: 18 px en el
ordenador y nunca menos de 15. En la tele, nada baja de 24 px en una pantalla de 1080.

No hay mayúsculas espaciadas, ni letra de máquina de escribir, ni cursivas.

## Layout

La disposición sustituye a las etiquetas. Si algo se entiende por dónde está, no se escribe.

- **Ordenador:** las secciones están en una columna a la izquierda, grandes. La marcada hace de
  título, así que la página no lo repite. El resto es para las fotos.
- **Fotos:** arriba, a quién. A la derecha, la regla de los años, de arriba abajo como el propio
  carrete. En medio, las tiras. Las fotos tienen todas el mismo tamaño, y los meses se siguen unos
  a otros en la misma tira.
- **Personas:** se ven todas las caras, con su grupo encima. Solo si son muchas se pliegan.
- **Viajes:** cada viaje es una tira con varias de sus fotos, no una tarjeta con una portada.
- **Mapa:** ocupa la página entera.
- **Lo que se configura:** dos columnas. A la izquierda qué es; a la derecha, lo que hay.
- **Móvil:** una columna. Lo que se toca con el pulgar, abajo.
- **Tele:** la foto nunca queda tapada si le sobra sitio: se arrima a la derecha, y el lugar y la
  fecha van en el margen negro, como una nota al borde.

## Elevation & Depth

Ninguna. Es papel. Lo que se abre encima llega hasta el borde de la pantalla y lleva una línea.
Nada tiene sombra.

## Shapes

- **Una foto es un fotograma:** esquinas rectas, siempre en su tira negra. También los recortes de
  caras mientras se están revisando.
- **Una persona es un círculo:** es la forma que deja el lápiz al rodear una cara.
- **Un botón** tiene 6 px. No hay píldoras.
- **La marca del lápiz** es un trazo a mano que no cierra del todo.

## Motion & Micro-interaction

El trazo del lápiz aparece en 120 ms. Nada crece al pasar por encima ni entra deslizándose. Las
fotos de la tele se funden. Con «reducir movimiento», nada se mueve.

## Voice & Content Strategy

Evita etiquetas y descripciones secundarias innecesarias. Deja que la disposición lo explique.

- Un título solo se escribe si sin él no se sabría qué se mira.
- Las explicaciones van en la «i», no debajo de cada cosa.
- Lo que hace falta para decidir se queda: qué se pierde, cuánto tarda, si las fotos se tocan.

## Do's and Don'ts

- **Sí:** deja que una tira acabe donde acaban las fotos. El blanco que queda es papel.
- **Sí:** usa el rojo tan poco que se vea desde la puerta.
- **No:** agujeros de película, esquinas rotas, manchas, ni papel viejo. Es la idea, no un disfraz.
- **No:** tarjetas. Una línea y el sitio bastan para separar.
- **No:** rojo para errores ni para botones. Un número solo es rojo si cuenta lo que has elegido.
- **No:** pongas un rótulo encima de algo que ya se entiende.
