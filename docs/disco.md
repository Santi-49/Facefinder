# La tele sin ordenador: cómo probarlo

Todavía no está en la interfaz. Hace falta la aplicación de la tele 1.8 y Facefinder desde el código.

1. Conecta el disco al ordenador. Puede ser el mismo de las fotos: solo se escribe en
   `Android\data\es.facefinder.tv\files\Facefinder`.
2. Mira cuánto ocuparía. Esto no escribe nada:

   ```bash
   uv run --no-sync faces disk E:\
   ```

3. Cópialo. Se puede cortar con Ctrl+C o quitando el disco: al repetirlo sigue por donde iba.

   ```bash
   uv run --no-sync faces disk E:\ --apply
   ```

4. Conecta el disco a la tele y abre Facefinder allí una vez.
5. Apaga el ordenador. Cuando se acaban las fotos guardadas, la tele sigue con las del disco.
6. Enciende el ordenador. En un minuto la tele vuelve a él.
7. Añade una foto nueva con el ordenador encendido. La tele la trae por la red al minuto de abrir
   Facefinder, y después cada seis horas.

Salen las mismas fotos que cuando no hay invitados. En el disco no hay nombres, caras ni invitados:
solo las copias, con su lugar y su fecha si se enseñan en la tele. Quien tenga el disco puede verlas.

Si hay invitados y se apaga el ordenador, la tele se queda en negro en vez de enseñar las del disco.
Pero si la tele se apaga y se enciende sin el ordenador, no sabe que los hay y las enseña.

## Qué hay que mirar en una tele de verdad

- Que la aplicación pueda leer y escribir en esa carpeta cuando la ha creado el ordenador.
- Que la tele no borre la carpeta al desinstalar o actualizar la aplicación.
- Que la copia de un vídeo se vea bien.
