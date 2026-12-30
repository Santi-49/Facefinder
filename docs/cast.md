# El aviso de Google Cast en el móvil

Para quien ya ha registrado la aplicación en Google. Sigue el orden: cada paso descarta una causa.

1. **La aplicación de la tele es la 1.8 o posterior.** Las anteriores no decían cuánto dura cada foto,
   y Google lo pide siempre. Por eso Google Home veía algo, pero el móvil no tenía por qué.
2. **Los móviles pueden cambiar la tele.** «Salvapantallas», «Móviles y otras pantallas». Si solo
   pueden ver, la tele dice que no hay botones y puede que Google no enseñe el aviso.
3. **«La tele y los móviles», «Más opciones», «Google Cast», «Probar en la tele».** Abre la aplicación, le pregunta lo mismo
   que preguntan los móviles y dice qué falta.
4. **El móvil está preparado.** Android 6 o posterior, en el mismo wifi y sin red de invitados. En sus
   ajustes: Google, Dispositivos y uso compartido, Opciones de envío, «Controles multimedia para
   dispositivos Cast» encendido.
5. **La tele lo permite.** En Google Home, la tele, Ajustes, Reconocimiento y uso compartido, «Permitir
   que otros controlen tu contenido multimedia» encendido.
6. **Compara con otra aplicación.** Pon música con Spotify en la tele desde otro móvil. Si tampoco sale el
   aviso, es el móvil o el wifi, no Facefinder.

Para mirarlo por dentro, con la tele conectada por adb:

```bash
adb logcat -s Facefinder CastTvReceiver
```

```bash
adb shell dumpsys media_session
```

En lo segundo, la sesión `Facefinder` tiene que estar activa, con estado 3 (en marcha) y con acciones.

Fuentes: [Cast Connect](https://developers.google.com/cast/docs/android_tv_receiver/core_features) y
[avisos en el móvil](https://support.google.com/chromecast/answer/7206638).
