# Solución de problemas

[Guía de uso](uso.md) · [Instalación](../README.md)

Antes de cambiar la configuración de una cámara, identificá qué falla. Probá una sola cámara en **En vivo → Individual**. Si el video funciona y el historial falla, revisá el origen de las grabaciones y los permisos de reproducción. Si la falla aparece solo fuera de la red local, empezá por la conexión remota.

## Conexión y permisos

### La búsqueda no encuentra cámaras

1. Comprobá que el equipo esté conectado a una red desde la que puedas llegar a la cámara. Las redes de invitados pueden aislar los dispositivos.
2. En macOS, revisá el permiso de **Red local** en **Privacidad y seguridad** para la aplicación que estás usando.
3. Probá **Cámaras → Agregar cámara** y escribí la dirección manualmente. La búsqueda automática depende de ONVIF y del tráfico de descubrimiento que permita la red.
4. Si cambió la dirección del dispositivo, actualizala en **Cámaras → Editar cámara**. Comprobá también el puerto RTSP y el canal.

### Se solicita la contraseña o el Llavero vuelve a pedir acceso

- Para una entrada local, verificá el usuario y la contraseña configurados en el dispositivo. Si cambiaste la clave, reemplazala en **Editar cámara**. Dejar el campo vacío mantiene la clave guardada.
- En macOS, comprobá que el Llavero esté desbloqueado. Si reconocés la aplicación y la entrada solicitante, **Permitir siempre** autoriza futuras lecturas de ese elemento por esa aplicación. Otra instalación o un cambio de firma puede generar una nueva solicitud.
- En otros sistemas, las credenciales se conservan en memoria y hay que volver a ingresarlas al reiniciar Visor.

### Funciona en casa y falla desde otra red

Para una entrada local, conectá primero la VPN y verificá que incluya una ruta hacia la red de las cámaras. Probá la dirección que funciona dentro de esa red. Si el video se entrecorta, probá **Secundario · SD**. No hace falta publicar los puertos de la cámara en Internet.

Para una entrada importada desde Imou, pulsá **Ver** y comprobá la autorización de la cuenta y los permisos del proyecto para ese canal.

## Video en vivo

### Aparece «Formato incompatible» o «No se pudo conectar» en HD

1. Elegí **Perfil de video → Secundario · SD** en una sola cámara. Si tampoco funciona, revisá la dirección, el usuario, la contraseña, el puerto, el canal y la disponibilidad de RTSP.
2. Si SD funciona, probá **Principal · HD** sin otros videos abiertos. Compará el resultado en la red local y a través de la VPN si la usás. El mensaje por sí solo no permite distinguir un problema de ancho de banda de uno de formato.
3. En **⋯ → Resolución…**, revisá los perfiles y **Conexión y detalles técnicos**. Si el equipo ofrece otro perfil, elegilo con **Ver este perfil**. Anotá el códec y la resolución si necesitás informar la falla.
4. Si un perfil queda interrumpido, esperá la reconexión o usá **Detener** y **Ver** para volver a pedir el video. Mantené despierto el equipo durante la visualización.

Si falta una resolución, revisá qué tamaños ofrece ese perfil por ONVIF. Los modos de una aplicación del fabricante pueden diferir de los que expone el equipo. **Aplicar resolución y ver** cambia la cámara para otros usuarios y puede modificar las grabaciones futuras. Para una prueba de visualización alcanza con cambiar de perfil.

### Se cortan los bordes o faltan controles

Desactivá **Llenar celdas** para ver el cuadro entero. En pantalla completa, activá **Controles** y abrí **⋯** en la celda. Si estás viendo una sola cámara ampliada, pulsá **Esc** para volver al mosaico.

## Grabaciones de la tarjeta

### El historial está vacío o solo aparece «Ver tramo»

1. Elegí la entrada **local** de la cámara y una fecha en la que haya grabaciones. Comprobá la fecha, la hora y la zona horaria de la cámara y del equipo.
2. En **Historial → ⋯ → Origen del video**, elegí **Tarjeta microSD · acceso local**. Si se solicita NetSDK, seguí la [instalación para macOS](../README.md). El componente se instala por separado. Si el instalador rechaza el archivo, verificá la versión y arquitectura indicadas y conservá las comprobaciones de firma e integridad.
3. Comprobá que la cámara reconozca la tarjeta, esté configurada para grabar y permita al usuario local consultar y reproducir los archivos. Pulsá **Actualizar grabaciones**.
4. Probá **⋯ → Lista de grabaciones…** con la misma fecha. Si usás **Grabador compatible · CGI / RTSP**, el dispositivo debe admitir las consultas de grabaciones por ese método además del video en vivo.

### Hay un registro pero el video no abre

Revisá si aparece **Copia local** o **Solo en el registro**. Actualizá las grabaciones con la cámara conectada y probá un tramo reciente a **1×**. Una entrada antigua puede seguir en el índice cuando la tarjeta ya sobrescribió el archivo.

Si falla un tramo largo, probá desde la línea de tiempo para cargar el video por bloques. Al seleccionar una grabación completa en la lista, el límite por descarga temporal es de 512 MiB y se necesita además un margen libre de 128 MiB en disco.

### Hay pausas entre tramos o 4× avanza más lento de lo esperado

1. Probá el mismo punto a **1×** y **2×** con una sola cámara y dentro de la red local. Si hay un hueco en la línea, el salto a la siguiente hora grabada es esperado.
2. Si solo ocurre al acelerar, la cámara puede estar entregando los datos a velocidad normal. Visor intenta solicitar el avance rápido al dispositivo y, si hace falta, usa bloques temporales. A **4×**, un bloque de 12 segundos se consume en unos tres segundos.
3. Probá **Lista de grabaciones… → Reproducir** con un tramo corto. Esta vía espera la descarga completa y permite comparar la reproducción local con la transmisión progresiva.

## Movimientos, personas y fotos

### Faltan días, movimientos o detecciones de personas

Abrí un video local en **En vivo** y esperá la primera imagen para que empiece la carga del historial. Los días más recientes se consultan primero. Para una fecha específica, abrila en **Historial** y pulsá **Actualizar grabaciones**. En **Registro local…**, elegí **Todos los registros** para descartar que un filtro oculte datos.

Un evento de movimiento puede carecer de una clasificación de persona. Visor muestra esa clasificación cuando la informa la cámara. Una consulta parcial o un modelo que no expone esos datos puede dejar marcas sin mostrar. Si buscás un aviso de la cuenta, revisá **Eventos Imou** en la entrada importada.

Si aparece un aviso de que el índice se conserva en memoria, comprobá el espacio libre y los permisos de escritura de la carpeta de datos de la aplicación. Los registros nuevos guardados solo en memoria pueden perderse al cerrar Visor.

### La captura es distinta del aviso del teléfono

**Vistas previas de eventos** extrae un cuadro del video. **Fotos de la microSD** consulta fotos guardadas por la cámara. Revisá la fecha y pulsá **Actualizar capturas**. Si la cámara solo conserva video, probá la vista previa. La imagen original de una notificación de Imou puede estar disponible únicamente en el servicio del fabricante.

## Cuenta Imou

### Escaneé el QR y Visor sigue esperando

El QR abre el inicio de sesión oficial. Tras autorizar el acceso, usá el código o la dirección de retorno que recibió el receptor HTTPS de tu proyecto y pulsá **Completar ingreso** en Visor. Si hay un error, revisá que el centro de datos, la página H5 y la dirección de retorno coincidan con el proyecto aprobado. Si el código venció, iniciá otra autorización.

Si solo tenés una cuenta de Imou Life, podés empezar por el [acceso local](uso.md#agregar-una-cámara-local). El ingreso con QR también requiere un proyecto OAuth autorizado.

### Puedo importar cámaras pero no aparecen eventos

En **Historial**, seleccioná el canal importado, abrí **Eventos Imou**, elegí el día y pulsá **Consultar**. Revisá **Ver más** si hay más resultados. Comprobá los permisos del proyecto, las cuotas y el período de retención disponible para esa cuenta. Los eventos de la cuenta y los archivos locales de la tarjeta provienen de consultas independientes.

## Cómo informar un problema sin revelar datos privados

Incluí la versión de Visor y del sistema operativo, la arquitectura del equipo, el tipo de acceso, los pasos para reproducir el problema y el resultado esperado. Para fallas de video, indicá si ocurren en SD, HD o ambos, el códec y la velocidad de reproducción. Transcribí únicamente la parte del error que describa el problema.

Omití nombres de cámaras, direcciones de red, identificadores y números de serie. No adjuntes grabaciones, fotos, registros completos, bases de datos, archivos de configuración, códigos QR, enlaces de autorización, contraseñas ni claves del proyecto.
