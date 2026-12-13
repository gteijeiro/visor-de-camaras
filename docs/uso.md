# Guía de uso de Visor

[Instalación](../README.md) · [Solución de problemas](solucion-de-problemas.md)

Para empezar, elegí el acceso que necesitás. Podés agregar la misma cámara por las dos vías y elegir la entrada correspondiente en **Historial**.

| Objetivo | Acceso necesario |
| --- | --- |
| Ver video en la red local o desde una VPN ya configurada | Dirección de la cámara, usuario y contraseña locales, video RTSP compatible |
| Recorrer grabaciones, movimientos y fotos de la microSD | Entrada local, cámara compatible y complemento NetSDK para macOS instalado por separado |
| Consultar los eventos que ofrece Imou o pedir video por Internet | Cuenta Imou vinculada a través de un proyecto OAuth autorizado |
| Abrir un video o una foto que ya tenés en el equipo | Archivo local en un formato compatible |

## Agregar una cámara local

1. Abrí **Cámaras → Agregar cámara**. Si el mosaico está vacío, también podés empezar en **En vivo → Buscar o agregar mi primera cámara**.
2. Pulsá **Buscar cámaras en mi red** y elegí el dispositivo. Si conocés su dirección, podés escribirla directamente en **Dirección**. Ingresá solo la IP o el nombre de red, sin protocolo, puerto, ruta ni credenciales.
3. Completá **Nombre**, **Usuario local** y **Contraseña** con los datos de acceso al dispositivo. La cuenta de Imou Life se administra por separado.
4. Abrí **Puerto y canal** si necesitás ajustar el puerto RTSP o el canal. Los valores iniciales son 554 y 1.
5. Elegí **Guardar**. En **En vivo**, pulsá **Ver** si el video todavía está detenido. Si aparece **Ingresar clave**, completá el acceso local.

En macOS, permití a Visor acceder a la red local si el sistema lo solicita. El Llavero guarda las claves y puede pedir autorización para leerlas. Verificá qué aplicación solicita el acceso antes de aceptarlo. En los demás sistemas las claves se mantienen en memoria durante la sesión.

Para corregir datos, seleccioná la fila en **Cámaras → Editar cámara**. Dejá la contraseña vacía para conservar la que ya esté guardada. **⋯ → Quitar del visor…** elimina la entrada, la clave local y su índice en este equipo tras la confirmación. Las grabaciones originales permanecen en la tarjeta.

### Ver desde otra red

Conectá el equipo a una VPN que ya tenga acceso a la red de las cámaras. Abrí la misma entrada local en **En vivo**. Si vas a agregarla por primera vez, escribí la dirección directamente. La búsqueda automática usa ONVIF y puede quedar limitada a la red donde se hace la búsqueda. Visor usa la conexión del sistema y no configura la VPN.

## En vivo

**Mosaico** muestra hasta cuatro cámaras por página. Usá las flechas para cambiar de página o **Individual** para concentrarte en una sola. Cada cámara tiene controles para iniciar y detener el video. Pasá el puntero sobre un ícono para leer su función. Si falta espacio, buscá los controles en **⋯**.

- **Pantalla completa** o **F11** abre el monitor. En el mosaico a pantalla completa, hacé doble clic en una imagen o pulsá una tecla del **1** al **4** para ampliarla. **Esc** vuelve al mosaico y otra pulsación sale de pantalla completa.
- **Llenar celdas** recorta los bordes solo en pantalla. Desactivalo para ver el cuadro completo. **Controles** permite ocultar o mostrar las herramientas.
- **⋯ → Audio** activa o silencia el sonido de esa cámara, si el video lo incluye.
- **Grabaciones** abre el historial de hoy de esa cámara local. **Capturas** abre la galería sin salir de la vista en vivo.

En macOS, **⌘1**, **⌘2** y **⌘3** cambian a **En vivo**, **Historial** y **Cámaras**, respectivamente. En otros sistemas usá **Ctrl** con el mismo número.

### Elegir la calidad

En **Perfil de video**, probá **Principal · HD** para obtener más detalle o **Secundario · SD** para reducir el tráfico. Al empezar el video, verificá la resolución recibida en la celda. La resolución de cada perfil depende de la cámara.

En cámaras locales con ONVIF, **⋯ → Resolución…** permite revisar los perfiles disponibles. Elegí uno y pulsá **Ver este perfil** para usarlo sin modificar la cámara.

**Aplicar resolución y ver** cambia la configuración del dispositivo tras tu confirmación. Ese cambio puede afectar a otros visores y a las próximas grabaciones. Solo se ofrecen los tamaños que anuncia la cámara para ese perfil.

## Reproducir desde la microSD

El acceso directo requiere el componente opcional NetSDK para macOS indicado en la [instalación](../README.md). La cámara tiene que ofrecer acceso compatible a sus grabaciones.

1. Desde **En vivo**, pulsá **Grabaciones** en la cámara local. También podés abrir **Historial** y elegir la cámara y la fecha.
2. En **⋯ → Origen del video**, verificá que esté seleccionado **Tarjeta microSD · acceso local**.
3. Hacé clic en la hora deseada en la línea de tiempo o arrastrá el indicador y soltalo. Si elegiste un hueco, Visor busca el próximo tramo disponible de ese día.
4. Usá los controles de pausa, reproducción, detención y audio. Al terminar un tramo, Visor sigue con los siguientes del día. Si salís de **Historial**, se detiene la reproducción.

### Buscar un momento

| Control | Función |
| --- | --- |
| **+** y **−** | Ampliar o reducir la escala |
| Flechas en pantalla | Desplazar el intervalo visible |
| **Ver el día completo** | Recuperar la vista de toda la fecha |
| **←** y **→** con el foco en la línea | Recorrer los tramos |
| **Mayús + ←** o **Mayús + →** | Retroceder o avanzar un minuto |
| **⋯ → Volver a hoy** | Seleccionar la fecha actual |

La franja ámbar inferior indica movimiento. Una marca violeta superior indica que la cámara informó una persona en algún momento del tramo. El aviso puede abarcar varios segundos. Un punto violeta marca la hora de una foto. Los datos disponibles dependen de lo que reporte el dispositivo.

Para buscar por hora, abrí **⋯ → Lista de grabaciones…**, elegí la fecha, escribí la hora y pulsá **Ir a la hora**. Visor selecciona el tramo que contiene ese momento o el más cercano. Con **Reproducir**, descarga el tramo completo antes de abrirlo.

### Cambiar a 2× o 4×

Pulsá **1×** junto al audio y elegí **2×** o **4×**. Podés hacerlo antes de empezar o durante la reproducción. Al cambiar de velocidad, Visor vuelve a pedir el video desde el punto mostrado.

En la línea de tiempo, Visor intenta pedir la reproducción acelerada directamente a la cámara. Si el equipo no la admite o la transmisión se interrumpe, vuelve a cargar bloques y los reproduce más rápido en el equipo. La precarga de los siguientes bloques ayuda a mantener la continuidad. Puede haber pausas si la tarjeta o la red entregan el video más despacio de lo que se reproduce. Desde **Lista de grabaciones…**, el cambio de velocidad se aplica al archivo descargado.

### Otras fuentes de video

- **⋯ → Origen del video → Grabador compatible · CGI / RTSP** permite elegir un intervalo y pulsar **Ver tramo** si el grabador ofrece ese método de consulta. Es una función distinta de la transmisión en vivo.
- **⋯ → Abrir archivo de video…** permite reproducir una copia guardada en el equipo.

## Registro local y actualización

Cuando aparece la primera imagen en vivo de una cámara local, Visor inicia en segundo plano la lectura del historial de las cámaras locales configuradas. Empieza por hoy, continúa con los últimos 30 días y puede ampliar la búsqueda hasta un año según los registros disponibles. Podés elegir otras fechas manualmente.

El índice se guarda en una base SQLite local y los datos recientes también se mantienen en memoria. Mientras la aplicación está en uso, se buscan nuevos tramos aproximadamente cada cinco minutos y se actualizan los datos de personas y fotos cada quince. Para volver a consultar la tarjeta en el momento, pulsá **Actualizar grabaciones**.

En **Historial → ⋯ → Registro local…**, elegí un día y filtrá por **Todos los registros**, **Movimientos**, **Personas** o **Fotos**. Podés consultar los horarios sin conexión.

- **Copia local** indica que estás viendo datos guardados. Revisá cuándo se actualizaron.
- **Solo en el registro** indica que una consulta completa posterior ya no encontró esa entrada en la tarjeta.

El índice conserva referencias y horarios. Para recuperar el contenido necesitás acceso al dispositivo y que el archivo siga disponible. Si la tarjeta sobrescribe un video, su referencia no permite reconstruirlo.

## Capturas

Abrí **Capturas** en **En vivo** para ver el día de hoy o en **Historial** para usar la fecha seleccionada. Según el origen, podés elegir entre estas vistas.

| Vista | Qué muestra |
| --- | --- |
| **Vistas previas de eventos** | El primer cuadro que Visor obtiene del video del evento seleccionado |
| **Fotos de la microSD** | Imágenes que la cámara guardó en la tarjeta y ofrece para consulta |
| **Abrir foto guardada** | Una imagen que ya tenés en el equipo |

Elegí una hora y usá **Ver imagen**. **Actualizar capturas** vuelve a consultar el origen. Las fotos de las notificaciones de Imou Life no se sincronizan con Visor. La vista previa del video puede mostrar otro instante. Con una entrada de cuenta Imou solo podés abrir en la galería las fotos que ya tengas guardadas en el equipo.

## Vincular una cuenta Imou

Esta integración es opcional. Requiere un proyecto OAuth autorizado en Imou Open Platform, con su página de autorización y una dirección de retorno HTTPS registrada que pueda recibir el código. Una cuenta habitual de Imou Life por sí sola no habilita esta integración. Visor no aloja el receptor de la dirección de retorno.

1. Abrí **Cámaras → Cuenta Imou → Ingresar con Imou… → Configurar proyecto…**. Allí también podés abrir la guía oficial.
2. Seleccioná el centro de datos de tu proyecto y completá **Access Key**, **Secret Key**, **User Authorization H5 Page** y **Callback** según la consola de Imou. Pulsá **Guardar proyecto**.
3. Elegí **Ingresar en el navegador** o **Mostrar QR para el celular**. Iniciá sesión únicamente en la página oficial de Imou y autorizá el acceso.
4. Copiá el código recibido o la URL de retorno en Visor y pulsá **Completar ingreso**. Escanear el QR abre la página de autorización y todavía requiere este paso.
5. Pulsá **Importar mis cámaras**, seleccioná los canales y elegí **Agregar selección**. Para agregar más adelante otros canales, usá **Cámaras → Cuenta Imou → Importar cámaras de Imou…**.

En **En vivo**, pulsá **Ver** en la entrada importada para solicitar video remoto. En **Historial → Eventos Imou**, elegí esa entrada y una fecha, pulsá **Consultar** y usá **Ver más** para recorrer los resultados. La disponibilidad depende de las autorizaciones, las cuotas y la retención de eventos de Imou.

La integración permite consultar eventos y solicitar video en vivo. La reproducción de grabaciones de Imou Cloud, el control de movimiento de la cámara y el audio bidireccional quedan fuera de esta versión. Para consultar la microSD, agregá también la cámara local.

En **Administrar vínculo**, elegí **Desvincular cuenta de este visor…** para quitar la autorización del equipo. **Olvidar proyecto y autorización…** elimina también la configuración del proyecto en Visor.
