# Cómo contribuir a Visor

Para empezar, consultá la [guía de desarrollo y pruebas](docs/desarrollo.md) y el [mapa de componentes](docs/arquitectura.md). El [README](README.md) describe los flujos de uso que deben seguir funcionando.

## Informar un problema

Indicá la versión de Visor, el sistema operativo, la arquitectura y el tipo de conexión o de grabación. Incluí los pasos para reproducirlo, qué esperabas y qué ocurrió. Si se trata de video, distinguí la demora hasta el primer cuadro de las pausas durante la reproducción.

> Ejemplo con datos ficticios. En **Historial**, elijo una grabación continua de prueba y cambio de 2× a 4× a los 12 segundos. Espero que el reloj siga desde ese punto. En su lugar, vuelve al inicio del archivo.

En una conversación pública usá nombres ficticios, direcciones reservadas para ejemplos como `camara.invalid` y tiempos relativos. Mantené en privado las imágenes, grabaciones, ubicaciones, horarios reales, cuentas, números de serie, direcciones de red, códigos QR, credenciales y enlaces de acceso. Los registros completos, el catálogo y la base de datos pueden contener varios de esos datos a la vez.

## Preparar un cambio

1. Creá una rama para el cambio y reproducí el problema con una cámara simulada o un catálogo temporal.
2. Conservá los nombres accesibles y los controles de teclado al modificar la interfaz. Ejecutá las operaciones de red y disco fuera del hilo de Qt cuando puedan bloquear la ventana.
3. Si corregís una regresión que la suite actual no detecta, agregá un caso sintético en `tests/`. Para probar respuestas de cámara, simulá la capa de transporte. Para cambios en el índice, verificá una segunda apertura y la recuperación tras una consulta incompleta.
4. Ejecutá las [pruebas pertinentes](docs/desarrollo.md). Si cambia la instalación o un flujo de uso, actualizá la guía correspondiente.
5. Revisá `git status --short`, `git diff --cached` y `git diff --cached --check`. Incluí sólo código, documentación y datos sintéticos. Excluí paquetes compilados, bibliotecas propietarias, entornos locales, certificados y archivos de dispositivos.

En la propuesta de cambio, explicá el efecto visible para quien usa la aplicación, la forma de verificarlo, el entorno probado y cualquier limitación conocida. Diferenciá los resultados de pruebas simuladas y los obtenidos con equipos físicos. Para documentar una integración nueva, enlazá las fuentes públicas del fabricante y conservá los avisos de licencia de terceros.
