# HDlivecam para Home Assistant

[English](README.md)

Integración local para las cámaras Wi-Fi baratas que usan la app **HDlivecam** (plataforma
Huiyun / Hemeng). Sin nube ni contenedores aparte: Home Assistant habla con la cámara en tu red y
da su vídeo como un **RTSP** normal para Frigate, go2rtc, VLC o la tarjeta de cámara de Home Assistant.

Probada con una YGT T730 (firmware `YGT.HYW_T730_5-v230515.1717`). Otras cámaras de la misma app
seguramente funcionan: abre una incidencia con lo que veas.

## Qué trae

- **Directo** (entidad `camera`) y un servidor RTSP: `rtsp://<IP de Home Assistant>:8564/cam`
  (H.264 1920×1080 o 640×360, con el micrófono de la cámara en G.711).
  A la cámara sólo se le pide vídeo mientras alguien lo está viendo.
- **Sensores**: batería, enchufada, tarjeta SD libre/ocupada/capacidad, grabando en SD, minutos sin
  grabar, última y primera grabación, días grabados, hora de la cámara y su desfase, red y señal
  Wi-Fi, IP, firmware.
- **Ajustes**:
  - *SD calidad*: lo que graba la cámara en su tarjeta, HD 1920×1080 (unos 15 GB al día) o VGA 640×360.
  - *Audio del directo*: el micrófono en el directo, sí o no (no cambia lo que se graba en la SD).
  - *Poner en hora*: la cámara pierde la hora en cada corte de luz y, sin Internet, no la recupera.
    El sensor *Reloj desfasado* se enciende cuando va más de 2 minutos mal.
  - *Número en la imagen* + *Mostrar número en la imagen*: ver abajo.
- **Descubrimiento automático**: Home Assistant encuentra la cámara en tu red.
  Si cambia de IP, la integración la vuelve a encontrar.

### Número en la imagen

Estas cámaras pintan la fecha y la hora en el vídeo y su firmware no sabe pintar otro texto. Así
que la integración puede mostrar un número **donde va la hora**: escríbelo en *Número en la imagen*
(`HH:MM`, de `00:00` a `23:59`, por ejemplo una temperatura `21:05`) y enciende *Mostrar número en
la imagen*. Cada 20 segundos se le pone ese valor al reloj de la cámara, así que las horas y los
minutos se quedan quietos y sólo corren los segundos.

Mientras está encendido, el reloj de la cámara va mal, y también la hora que se graba en los vídeos
de su tarjeta SD (Frigate y Home Assistant usan su propia hora). Home Assistant avisa en
*Ajustes → Reparaciones*. Al apagarlo se le devuelve la hora real.

## La cámara en tu Wi-Fi

Antes, la cámara tiene que estar en tu Wi-Fi (2,4 GHz). Usa la app HDlivecam o
[HDlivecam Wi-Fi](https://github.com/rubenups/hdlivecam-provision): una pequeña app Android que lo hace
100 % en local, sin la app del fabricante ni ninguna cuenta; útil tras un reset o un cambio de Wi-Fi.

Si tu router le bloquea Internet a la cámara, desbloquéala mientras le configuras la Wi-Fi: una cámara
recién reseteada necesita salir una vez a Internet para quedarse en tu red. Después puedes volver a
bloqueársela; la integración funciona sin Internet.

## Instalación

### HACS

1. HACS → ⋮ → *Repositorios personalizados* → `https://github.com/rubenups/hdlivecam-ha`, tipo *Integración*.
2. Descarga *HDlivecam* y reinicia Home Assistant.

### A mano

Copia `custom_components/hdlivecam` en la carpeta `custom_components` de la configuración de
Home Assistant y reinicia.

## El código de propietario

**Normalmente no hace falta.** Sin Internet, la cámara acepta sola la integración, así que la
configuración termina sin pedir nada. Sólo necesitas el código de propietario si tu cámara todavía
tiene Internet, porque entonces comprueba al dueño contra la nube del fabricante.

La app le manda a la cámara un código corto (16 caracteres) cada vez que se conecta. No caduca (sólo
cambia si vuelves a emparejar la cámara) y viaja sin cifrar por tu red local, así que se puede sacar
una vez de una captura del móvil:

1. En el Android con la app HDlivecam, instala
   [PCAPdroid](https://play.google.com/store/apps/details?id=com.emanuelef.remote_capture) (sin root).
2. En PCAPdroid elige *Apps objetivo* → HDlivecam y volcado a *archivo PCAP*. Empieza la captura.
3. Abre unos segundos el directo de la cámara en la app (el móvil tiene que estar en la misma red
   que la cámara). Para la captura.
4. Pasa el `.pcap` a un ordenador con Python 3 y ejecuta:

   ```
   python tools/hdlivecam_code.py PCAPdroid_xxx.pcap
   ```

   Saca el id de la cámara y el **código de propietario** (y los dos ids, que normalmente no hacen falta).

No compartas el código: con él, cualquiera en tu red puede ver la cámara.

## Configuración

*Ajustes → Dispositivos y servicios*: la cámara sale como descubierta (o *Añadir integración →
HDlivecam*, que busca en tu red). Elígela: sin Internet, se conecta sola. Sólo una cámara que
todavía tiene Internet pide el código de propietario (más abajo).

Opciones (*Configurar*): cada cuánto se lee la cámara (5 minutos), el servidor RTSP (sí/no,
puerto, usuario y contraseña) y la calidad del directo (principal 1920×1080 o substream 640×360).

## Frigate

Usa el servidor RTSP de la integración (si pusiste usuario y contraseña en las opciones, añade
`usuario:contraseña@` a la dirección). En el `config.yml` de Frigate:

```yaml
go2rtc:
  streams:
    hdlivecam:
      - rtsp://IP_DE_HOME_ASSISTANT:8564/cam         # la integración
      - "ffmpeg:hdlivecam#audio=aac"                  # copia del audio en AAC para el navegador

cameras:
  hdlivecam:
    ffmpeg:
      inputs:
        - path: rtsp://127.0.0.1:8554/hdlivecam       # por go2rtc: un solo stream desde Home Assistant
          input_args: preset-rtsp-restream
          roles:
            - detect
            - record
      output_args:
        record: preset-record-generic-audio-aac       # G.711 -> AAC (el MP4 no admite G.711)
    detect:
      enabled: true
      width: 1280
      height: 720
      fps: 5
    motion:
      mask:
        fecha_camara:                                 # la fecha y hora que pinta la cámara
          friendly_name: Fecha de la cámara
          enabled: true
          coordinates: 0,0,0.28,0,0.28,0.11,0,0.11
    record:
      enabled: true
```

- Antes de Frigate 0.18 la máscara son sólo sus coordenadas: `mask: 0,0,0.28,0,0.28,0.11,0,0.11`.
- La máscara importa: la hora pintada cambia cada segundo y Frigate la tomaría como movimiento.
- Si Frigate va justo de CPU, elige el substream en las opciones de la integración.
- El go2rtc de Frigate tiene el directo abierto siempre, así que la cámara está siempre mandando
  vídeo a Home Assistant; los sensores se leen por la misma sesión.
- Los avisos del principio como `aac: Too many bits ... clamping` o `Non-monotonic DTS` no importan.

## Seguridad

La integración sólo le manda a la cámara estas órdenes: leer su configuración, la tarjeta SD, la
red, el reloj, el calendario y la línea de tiempo de grabaciones; poner la hora; cambiar la calidad
de grabación de la SD; y pedir el directo. Las órdenes de este protocolo que formatean la tarjeta o
reinician la cámara las rechaza el propio código (`hemeng/protocol.py`, `ALLOWED_COMMANDS`).

## Límites

- Sin movimiento (PTZ), sin eventos de movimiento de la cámara, sin ver lo grabado en la SD (de momento).
- La cámara acepta pocas sesiones a la vez. Con la app abierta en el móvil y Home Assistant con el
  directo, un tercer cliente puede quedarse fuera un momento.
- El Wi-Fi no se configura aquí: mira [La cámara en tu Wi-Fi](#la-cámara-en-tu-wi-fi).

## Aviso

Sin relación con Huiyun, Hemeng ni la app HDlivecam. El protocolo local se ha sacado del tráfico
entre la cámara y su app, sólo para usar tu propia cámara sin la nube. Úsalo bajo tu responsabilidad.

## Licencia

MIT
