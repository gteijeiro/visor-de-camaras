# Visor de cámaras

Visor de escritorio en español que se ejecuta en la computadora del usuario. La primera versión está preparada para macOS en Apple Silicon. La interfaz usa PySide6 y el reproductor usa Qt Multimedia con FFmpeg. El acceso por red local se configura desde la aplicación. La aplicación no utiliza servicios de GitHub.

## Empezar

Para ver video en vivo necesitás una cámara compatible y su usuario local. La cuenta de Imou es opcional. Para leer la microSD en macOS necesitás además el [componente de Dahua](#componente-para-la-tarjeta-microsd-en-macos). Windows y Linux están pendientes de validación.

1. Descargá el código y seguí la [instalación desde el código](#instalación-desde-el-código).
2. Agregá una cámara y probá el perfil SD antes de pasar a HD.
3. Consultá la [guía de uso](docs/uso.md) para recorrer grabaciones, filtrar eventos y abrir capturas.

| Si querés… | Consultá |
| --- | --- |
| Resolver cortes, problemas de imagen o de acceso | [Solución de problemas](docs/solucion-de-problemas.md) |
| Conectarte desde otra red | [Fuera de casa](#fuera-de-casa) y [Privacidad](SECURITY.md) |
| Entender cómo circulan el video y los datos | [Arquitectura](docs/arquitectura.md) |
| Compilar, probar o diagnosticar | [Desarrollo y pruebas](docs/desarrollo.md) |
| Proponer cambios o reutilizar el código | [Contribuciones](CONTRIBUTING.md), [licencia MIT](LICENSE) y [componentes de terceros](THIRD_PARTY_NOTICES.md) |

## Primer uso en macOS

1. Abrí **Visor de cámaras.app** y elegí **Cámaras → Agregar cámara**. Si el mosaico está vacío, también podés empezar desde **En vivo → Buscar o agregar mi primera cámara**.
2. Elegí **Buscar cámaras en mi red** para detectar equipos ONVIF o escribí la dirección de la cámara. Permití el acceso a la red local si macOS lo solicita.
3. Escribí un nombre, el usuario y la contraseña local de la cámara. El nombre detectado puede diferir del que le diste en Imou Life. **Puerto y canal** permite ajustar los valores iniciales de RTSP (554 y canal 1). Pulsá **Guardar**.
4. Volvé a **En vivo**. Si una cámara indica **Ingresar clave**, pulsá ese botón para completar su acceso. El visor espera a que guardes la clave antes de intentar conectarse.

Las cámaras locales deben admitir las rutas RTSP de Imou/Dahua que usa el visor. La cuenta de Imou Life se vincula por separado desde **Cámaras → Cuenta Imou**.

## Cómo moverte por el visor

| Pestaña | Qué podés hacer |
| --- | --- |
| **En vivo** | Mirar el mosaico, ampliar una cámara y abrir sus grabaciones o capturas. |
| **Historial** | Elegir cámara y fecha, recorrer la línea de tiempo o consultar los eventos de una cámara vinculada a Imou. |
| **Cámaras** | Agregar equipos y vincular la cuenta. Al seleccionar una cámara aparecen **Editar cámara** y **⋯ → Quitar del visor…**. |

En la Mac, **⌘1**, **⌘2** y **⌘3** abren esas pestañas en orden. Pasá el puntero por un ícono para ver su nombre. Los controles también se pueden recorrer con **Tab** y tienen nombres para lectores de pantalla.

### Ver las cámaras y elegir la calidad

**En vivo** muestra hasta cuatro cámaras por página. El selector de distribución alterna entre mosaico e individual. En cada cámara, el botón de reproducción permite iniciar o detener el video. **Grabaciones** y **Capturas** abren esa cámara directamente. Cuando falta espacio, los botones muestran sus íconos.

- **Opciones de la cámara (⋯)** reúne **Perfil de video**, **Audio** y, en los equipos locales, **Resolución…**. La resolución recibida aparece cuando llega video. Si un acceso nuevo falla antes del primer cuadro, el reintento es manual para evitar repetir contraseñas incorrectas. Si una transmisión ya establecida se corta, el visor intenta recuperarla. RTSP usa TCP para reducir la pérdida de cuadros en Wi-Fi.
- En **Perfil de video** podés alternar entre **Principal · HD** y **Secundario · SD**. **Resolución… → Ver este perfil** consulta los perfiles ONVIF y permite elegir uno existente sin modificar la cámara. El protocolo, puerto ONVIF y códec informado están en **Conexión y detalles técnicos**.
- **Cambiar resolución de la cámara** permite elegir uno de los tamaños anunciados y aplicarlo al equipo. El cambio requiere confirmación y una comprobación posterior. Puede afectar otras aplicaciones, el caudal de video y las futuras grabaciones. El visor consulta también ONVIF Media2 para conservar H.265 cuando el equipo lo admite. Si el códec anunciado difiere del recibido, usá un perfil existente o configurá el equipo desde la aplicación del fabricante. Algunas cámaras ofrecen allí más resoluciones que por ONVIF.

**Pantalla completa** o **F11** amplía el monitor. Con tres cámaras, una ocupa más espacio y las otras dos comparten el restante. Un doble clic sobre el video o las teclas **1** a **4** amplían una cámara sin reconectar las demás. **Esc** vuelve al mosaico desde la cámara ampliada y sale de pantalla completa desde el mosaico. **Llenar celdas** permite recortar los bordes en pantalla. **Controles** revela el menú **⋯** de cada cámara. Si una celda angosta no muestra **Grabaciones**, buscá esa opción en su menú. El perfil elegido, el modo de visualización y la página se conservan. Para ver el video, la Mac debe permanecer despierta.

## Grabaciones y eventos

1. Desde **En vivo**, pulsá **Grabaciones** en la cámara local que querés consultar. Se abre **Historial** en esa cámara y, con el acceso a la microSD disponible, en el día de hoy. También podés entrar por la pestaña **Historial** y elegir la cámara allí.
2. La fecha, las flechas de día y el ícono **Actualizar grabaciones** están junto al selector de cámara. Hacé clic en una franja de la línea temporal o arrastrá el cabezal y soltalo en la hora que querés ver.
3. Las lupas **+** y **−** cambian la escala. Las flechas de la línea desplazan la vista y **Ver el día completo** vuelve a las 24 horas. Con foco en la línea, las flechas del teclado recorren los tramos y **Mayús** con las flechas avanza o retrocede un minuto.
4. El video sigue hasta el final del catálogo de ese día. Si hay un hueco, pasa a la siguiente grabación y muestra la hora real del salto. Si la tarjeta tarda, conserva el último cuadro. **Pausa**, **Detener** y **Audio** están junto al video. Al salir de Historial termina la secuencia.
5. En **Más opciones de grabaciones (⋯)** encontrás **Lista de grabaciones…**, **Abrir archivo de video…**, **Volver a hoy** y **Origen del video**. El origen **Tarjeta microSD · acceso local** muestra la línea de tiempo. **Grabador compatible · CGI / RTSP** permite buscar por catálogo, por archivo o por hora en equipos compatibles.

En **Historial → Grabaciones**, el selector de velocidad junto al audio permite elegir **1×**, **2×** o **4×** antes de reproducir o mientras mirás el video. La línea de tiempo conserva esa velocidad al pasar al siguiente tramo.

En la línea de tiempo de la microSD, al elegir **2×** o **4×** Visor abre una sesión de reproducción en la propia cámara y le pide la velocidad elegida. El reproductor de la Mac lee los datos mientras llegan. Usa el acceso local guardado para esa cámara. Durante la sesión, el proceso ofrece el video a Qt mediante una dirección temporal de un solo lector en la propia Mac (127.0.0.1). Si elegís un punto sin video, empieza en la primera grabación posterior que figure ese día.

A **1×**, o cuando el equipo necesita el modo por tramos, Visor prepara un bloque inicial de unos 12 segundos y hasta dos bloques por adelantado. En reproducción rápida este modo ajusta el tamaño de los bloques siguientes según cuánto tarde la cámara en entregarlos.

Si la tarjeta tarda en entregar video y aparecen pausas, abrí **⋯ → Lista de grabaciones…**, elegí un archivo y pulsá **Reproducir**. Visor carga ese archivo completo y después podés recorrerlo a 2× o 4×.

### Índice local de la microSD

Cuando llega el primer cuadro de video de una cámara local, Visor empieza a consultar en segundo plano los índices de las cámaras locales configuradas. Primero busca las grabaciones de hoy en todas ellas. Los registros incluyen el horario, el tipo de movimiento o grabación y las marcas de persona que publique cada equipo. Para las fotos conserva la referencia local. No descarga imágenes ni videos para precargarlos.

La línea de tiempo, la galería y la lista de grabaciones comparten los mismos datos. Las consultas recientes se resuelven en memoria. SQLite guarda los índices en el equipo para el próximo inicio, sin instalar un servidor. Si la tarjeta tarda o no hay conexión, una copia anterior puede consultarse con su fecha de actualización. **Actualizar** solicita una lectura nueva. Abrir una imagen o reproducir video sí requiere acceso a la cámara.

Mientras la app está abierta, el visor busca novedades del día aproximadamente cada cinco minutos para las grabaciones y cada quince para personas y fotos. Procesa una consulta de metadatos por vez y da prioridad a las descargas de reproducción. Recorre gradualmente los 30 días anteriores y amplía en bloques cuando sigue encontrando archivos cerca del extremo más antiguo, hasta un año. También podés elegir cualquier otra fecha manualmente. La primera lectura depende de la tarjeta, y una cámara desconectada o una consulta parcial pueden dejar huecos.

En **Historial → ⋯ → Registro local…** podés ver lo que el visor llegó a registrar, filtrar por movimientos o personas y consultar días anteriores sin conectarte. Conserva los registros observados sin vencimiento. Cuando el equipo deja de informar un archivo en un catálogo completo, su referencia queda como **Solo en el registro**. Esto no recupera el video de una tarjeta sobrescrita. Quitar una cámara del visor también elimina su índice local después de la confirmación.

### Capturas y fotos de avisos

Desde **En vivo → Capturas**, la galería abre en la cámara elegida y la fecha de hoy. También está disponible en pantalla completa. Al cerrarla, volvés a la misma vista y los videos en vivo siguen activos. **Historial → Capturas** abre la galería con la fecha de la línea temporal.

En **Vistas previas de eventos**, hacé clic en una hora para obtener el primer fotograma de esa grabación. También podés usar **Ver imagen** para la fila seleccionada. **Fotos de la microSD** muestra las fotos individuales que la cámara haya publicado. **Actualizar capturas** vuelve a consultar el catálogo y el ícono de carpeta **Abrir foto guardada** abre una imagen que ya tengas en el equipo. El visor elimina el archivo temporal al terminar la lectura.

La imagen exacta que acompaña al aviso de Imou se identifica en el [mensaje de alarma](https://open.imoulife.com/book/04-capabilities/06.alarm-messages/04-message-detail.html). Esta versión no sincroniza esas miniaturas. La vista previa local puede mostrar un instante distinto.

### Marcas de persona

El visor consulta el índice local de la cámara y solo muestra **Persona** si el equipo devuelve una etiqueta explícita de detección humana. Una barra sobre una grabación indica que hubo una detección en algún momento del archivo. Un punto representa la hora de una captura. Los avisos genéricos de movimiento conservan su propia marca. Si el índice por persona devuelve cero archivos, el visor comprueba también las etiquetas de hasta 48 archivos del intervalo, sin descargar imágenes. El resultado indica si esa revisión quedó parcial. Una consulta vacía, parcial o no admitida no permite descartar que hayan pasado personas. El video sigue disponible aunque el equipo no exponga la clasificación.

Imou también documenta los [tipos de grabación local](https://open.imoulife.com/book/04-capabilities/record/file/list/invoke.html) y su [historial de avisos de persona](https://open.imoulife.com/book/04-capabilities/06.alarm-messages/03-message-search.html). La línea de tiempo se alimenta de la tarjeta por la red local y no importa las notificaciones de la cuenta.

Este acceso usa la clave local de la cámara que ya tiene el visor. No requiere Imou Life, una cuenta de nube ni OAuth. La Mac debe poder llegar a la cámara, en casa o por una VPN propia. La compatibilidad depende del firmware y de los permisos de reproducción del usuario de la cámara. El acceso directo a la tarjeta está implementado en macOS. Cada descarga temporal admite hasta 512 MiB y requiere un margen libre de 128 MiB. Si un tramo largo excede el límite, elegí uno más corto.

- **Historial → Eventos Imou** muestra los eventos devueltos por la cuenta autorizada y permite consultar páginas adicionales. Los tipos de evento, la disponibilidad histórica y la retención dependen del equipo y del servicio. La aplicación no graba automáticamente ni recupera material borrado.
- La reproducción de grabaciones de **Imou Cloud**, el audio bidireccional y el control motorizado PTZ quedan fuera de esta versión.

## Fuera de casa

**VPN.** Conectá la Mac a una VPN que enrute hacia la subred de las cámaras. Se usa la misma entrada del catálogo que en casa. El descubrimiento multicast puede no atravesar la VPN, por lo que conviene guardar la cámara en casa o ingresar su dirección directamente. El visor no configura el router ni abre puertos a internet.

### Ingresar con Imou desde la Mac o el celular

1. Abrí **Cámaras → Cuenta Imou → Ingresar con Imou…**. En el primer uso, **Configurar proyecto** permite guardar la configuración personal de Imou Open Platform. Se necesita un proyecto OAuth aprobado con una página H5 de autorización, sus claves, el centro de datos y la URL HTTPS del receptor registrado por el propietario del proyecto. Una cuenta normal de Imou Life sirve para iniciar sesión una vez que el visor tiene esa configuración.
2. Seleccioná **Ingresar en el navegador** para usar la Mac o **Mostrar QR para el celular** para abrir en el teléfono la misma página oficial. El QR se genera en memoria y no se envía a un servicio externo. Ingresá tus credenciales solo en Imou y revisá el nombre del proyecto antes de autorizarlo.
3. Imou envía el código a la dirección de notificación del proyecto. Copiá el código o la URL recibida desde tu receptor, pegalo en el visor y elegí **Completar ingreso**. Esta versión no publica un receptor ni abre puertos. Escanear el QR por sí solo no completa la vinculación.
4. Seleccioná las cámaras de la cuenta que querés importar. Si ya existe un vínculo guardado, podés usar **Cámaras → Cuenta Imou → Importar cámaras de Imou…**. **Administrar vínculo** reúne las opciones de configuración y desvinculación. Las cámaras de red local que ya agregaste se conservan. El vivo remoto se inicia con **Ver**.

La autorización y la configuración se guardan en el Llavero de macOS (en otros sistemas, en memoria). La configuración con claves propias está pensada para uso personal en un equipo de confianza. No incluyas claves de un proyecto compartido en el paquete distribuido. Nunca compartas contraseñas, códigos ni URL de retorno por chat. Imou controla la duración del permiso y la cuota de video. Consultá la [guía oficial de OAuth](https://open.imoulife.com/book/02-concepts/04.oauth-authorization.html).

El generador QR incluido es [qrcodegen de Project Nayuki](https://pypi.org/project/qrcodegen/1.8.0/), versión 1.8.0. El archivo original conserva su licencia MIT.

## Instalación desde el código

La validación se hizo con Python 3.14 y PySide6 6.12.1 en macOS. En Windows y Linux se puede ejecutar el mismo código con un Python compatible y el backend multimedia de Qt. Esos sistemas todavía no se validaron.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

En Windows usá `.venv\Scripts\python.exe` para los últimos dos comandos. En macOS, para generar una app local, usá un Python de tipo framework y las herramientas de compilación de Apple. Podés instalar Qt en una carpeta exclusiva del visor sin modificar las dependencias de otras aplicaciones:

```sh
python3 -m pip install --only-binary=:all: --target "$HOME/Library/Application Support/VisorLocal/runtime/qt-6.12.1" -r requirements.txt
python3 build_mac.py
```

Para conservar el acceso del visor al Llavero entre actualizaciones, la primera compilación firmada puede seleccionar un certificado de desarrollo ya instalado con la variable `VISOR_SIGN_IDENTITY` (huella SHA-1 del certificado público). Las compilaciones siguientes reutilizan el certificado del visor instalado en `~/Applications`. Si falta el certificado seleccionado, la compilación se detiene. Un equipo de desarrollo sin identidad seleccionada puede generar un paquete con firma ad hoc.

El resultado está en `dist/Visor de cámaras.app` y `dist/Visor de cámaras.zip`. El paquete lleva una firma local y depende del mismo entorno Python/PySide6 usado al construirlo. No está notarizado ni es un instalador universal.

### Componente para la tarjeta microSD en macOS

El componente propietario de Dahua se instala localmente por separado. El repositorio contiene el código de integración y las huellas públicas de la versión admitida. Desde la [distribución oficial de Dahua para macOS](https://dahuawiki.com/SmartPSS_Lite), montá la imagen de SmartPSS Lite ARM64 1.003.0000003.0.R.241015 y pasá la carpeta `Contents/Frameworks` de su paquete al instalador. No hace falta ejecutar SmartPSS Lite.

```sh
python3 install_sd_runtime.py "/ruta/a/SmartPSSLite.app/Contents/Frameworks"
```

El instalador comprueba el SHA-256 y la firma de Dahua con macOS. Copia solo la biblioteca autorizada. Un proceso auxiliar con tiempo y tamaño limitados comprueba el archivo y hace la consulta local con las credenciales del visor. No guarda videos en el repositorio.

## Datos y privacidad

El catálogo se guarda en la carpeta de datos de la aplicación que asigna el sistema operativo. Las claves y la autorización Imou van al Llavero de macOS. En otros sistemas se conservan en memoria y hay que volver a ingresarlas tras cerrar la aplicación. Las URL de video generadas por Imou solo se usan en memoria. El visor no lee la sesión de Imou Life. El acceso directo RTSP está pensado para una red de confianza o una VPN.

## Verificación local

```sh
python3 -m unittest discover -s tests -v
python3 tests/rtsp_loopback.py
```

En macOS, `Visor --check-sd 1 AAAA-MM-DD` cuenta grabaciones de la primera cámara local. Con `--verify-sd` también descarga una muestra corta y comprueba que Qt reciba dos cuadros. Devuelve un resumen sin imágenes ni credenciales.

`Visor --sd-events 1 AAAA-MM-DD` compara las categorías generales del catálogo y los registros con una etiqueta explícita de persona. Solo informa estados y cantidades.

`Visor --verify-sequence 1 AAAA-MM-DD` prueba con el reproductor de la instalación los cambios desde una sola selección en la línea. Con solo fecha busca un hueco en el catálogo para probar el salto. También admite fecha y hora para probar un punto grabado específico. Informa cuadros y tiempos relativos, sin reproducir audio ni mostrar imágenes.

`Visor --verify-native-replay 1 4` solicita a la primera cámara 36 segundos del catálogo de hoy a 4× y mide el tiempo de entrega y los cuadros decodificables. `Visor --verify-native-timeline 1 4` comprueba desde la línea de tiempo cuándo aparece el primer cuadro y a qué velocidad avanza el reloj de la grabación. También admite `2` o `2-4` para medir a 2× o cambiar la velocidad durante la reproducción. Con `4-next` busca dos archivos consecutivos y comienza diez segundos antes del cambio.

`Visor --check-snapshots 1 AAAA-MM-DD` cuenta las fotos que publica la tarjeta. `Visor --verify-event-preview 1 AAAA-MM-DD` verifica si se puede obtener un fotograma de una grabación de evento sin guardar una foto ni mostrar su contenido.

El ejecutable también admite `--check-recordings 1` para consultar los servicios de la primera cámara local del catálogo y probar si anuncia video para un tramo de hace una hora. Podés pasar una hora local concreta después del índice, en formato `AAAA-MM-DDTHH:MM:SS`. El diagnóstico solo devuelve estados y metadatos, sin mostrar claves ni reproducir video.

Las pruebas incluyen catálogo, detección ONVIF, selector de grabaciones, eventos paginados, autorización simulada, reproducción y reconexión. La prueba de integración levanta una cámara RTSP de prueba en loopback y necesita permiso para abrir un puerto local. Para verificar una instalación real hay que probar ambos perfiles, interrumpir y recuperar Wi-Fi, comprobar un tramo grabado y contrastar los eventos del día con Imou Life. Ninguna prueba requiere una cuenta de GitHub o Imou.
