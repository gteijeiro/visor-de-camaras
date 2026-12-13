# Arquitectura de Visor

[Inicio](../README.md) · [Entorno y pruebas](desarrollo.md) · [Cómo contribuir](../CONTRIBUTING.md)

Visor es una aplicación de escritorio. [`app.py`](../app.py) inicia Qt, abre el índice local y crea la ventana. `Window` administra el catálogo de cámaras y las pestañas. Cada `Tile` controla un video en vivo. `History` coordina la línea de tiempo y el reproductor de grabaciones.

## Recorrido de los datos

| Operación | Código que interviene | Resultado |
| --- | --- | --- |
| Agregar una cámara local | `discovery.py`, `camera_library.py`, `cameras.py`, `vault.py` | Descubrimiento ONVIF o alta manual, parámetros de conexión y clave guardados por separado. |
| Ver en vivo | `Tile`, `cameras.live_url`, `player.VideoPlayer` | Qt Multimedia decodifica RTSP sobre TCP. El primer cuadro válido dispara la precarga del catálogo. |
| Elegir calidad o resolución | `modes_ui.py`, `encoder_modes.py`, `encoder_media2.py`, `stream_codec.py` | Se puede elegir un perfil existente. La operación que cambia el codificador del equipo requiere confirmación. |
| Explorar grabaciones | `timeline_history.DayArchive`, `sd_timeline.SDTimeline`, `sd_archive_ui.py` | La selección del usuario se traduce en un intervalo disponible del día local. |
| Consultar capturas | `photos_ui.py`, `photo_preview.py`, `sd_archive.py` | El visor lee la captura publicada en la tarjeta o prepara una vista previa a partir del video. |
| Consultar un grabador compatible | `local_records.py`, `records_ui.py`, `recording_probe.py` | Catálogo CGI y comprobación de reproducción RTSP por archivo o por intervalo. |
| Vincular Imou | `cloud_ui.py`, `login_project.py`, `login_callback.py`, `qr_login.py`, `imou_cloud.py` | El usuario autoriza un proyecto OAuth. El cliente obtiene dispositivos, direcciones de video en vivo y eventos según los permisos. |

## Índice local

[`ArchiveService`](../archive_service.py) comparte las consultas de la línea temporal, la lista y la galería. Agrupa pedidos coincidentes por cámara, fecha y tipo de registro. Da prioridad a las consultas explícitas y suspende las consultas especulativas durante una transferencia de video o fotografía. Los resultados recientes se mantienen en memoria.

[`ArchiveCache`](../archive_cache.py) conserva en SQLite los intervalos, tipos de eventos, marcas de persona y referencias de fotos. Una consulta completa puede retirar archivos de la lista de disponibles. Una respuesta parcial conserva la información previa. `catalog_log_ui.py` permite consultar también las observaciones históricas. El catálogo de la cámara determina qué medios se pueden recuperar en el momento de reproducir.

## Reproducción desde la microSD

[`sd_archive.py`](../sd_archive.py) comprueba el componente nativo y encarga cada operación a un proceso separado, [`netsdk_worker.py`](../netsdk_worker.py). El proceso recibe una solicitud por entrada estándar y responde con JSON. El SDK se carga dentro de ese proceso. La instalación local del componente se describe en la [guía de desarrollo](desarrollo.md).

- **1× y modo por tramos.** El visor descarga un archivo temporal por intervalo. Prepara hasta dos tramos siguientes mientras reproduce el actual. Los resultados pertenecen a la selección que los solicitó. Una nueva selección cancela las descargas pendientes.
- **2× y 4× en la línea temporal.** `DayArchive.continuous_recording` reúne intervalos contiguos o superpuestos hasta un hueco, la medianoche o diez minutos. `TimelineStream` organiza la transferencia. [`native_replay.py`](../native_replay.py) solicita el avance rápido al equipo. [`ProgressiveReplay`](../progressive_replay.py) permite que Qt lea el archivo mientras crece mediante HTTP de un solo lector en la interfaz de bucle local. La ruta es aleatoria y temporal.
- **Continuidad.** El cursor de la sesión acelerada se calcula con las marcas de tiempo de los cuadros mostrados. Si el equipo entrega un intervalo incompleto, el visor puede recuperar el tramo pendiente desde la última posición observada. Un rechazo de credenciales o permisos detiene el intento.

## Concurrencia y cierre

`app.work` ejecuta tareas en un grupo de hilos y consulta el resultado desde un temporizador de Qt asociado al widget. La reproducción progresiva tiene su propio ciclo de vida. Al detenerla, el visor corta la lectura local y cancela el productor. Los objetos `ClipLease` y `StreamLease` administran los temporales. Al modificar esta lógica, probá el cierre mientras hay una transferencia activa y la llegada tardía de resultados de una selección anterior.

## Datos locales

| Ubicación lógica | Contenido |
| --- | --- |
| `QStandardPaths.AppDataLocation` → `cameras.json` | Nombres, direcciones, usuarios, identificadores, canales y perfiles. |
| `QStandardPaths.AppLocalDataLocation` → `indice/catalogo.sqlite3` | Histórico de actividad local. Si falla la apertura, Visor intenta usar SQLite en memoria y, como último recurso, consulta la tarjeta directamente. |
| `QSettings` | Preferencias de visualización. |
| `vault.py` | Llavero en macOS y memoria durante la sesión en los demás sistemas. |
| Directorios temporales de la aplicación | Grabaciones en curso y archivos auxiliares. |

El catálogo y el índice pueden revelar ubicaciones y hábitos de uso. Para reproducir un fallo, generá datos sintéticos como se explica en [Cómo contribuir](../CONTRIBUTING.md).
