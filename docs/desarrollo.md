# Desarrollo y pruebas

[Inicio](../README.md) · [Arquitectura](arquitectura.md) · [Cómo contribuir](../CONTRIBUTING.md)

Los comandos parten de la raíz del repositorio. El entorno validado es macOS en Apple Silicon con Python 3.14 y PySide6 6.12.1. El código de interfaz también contempla otros sistemas, cuya compatibilidad queda por verificar. El empaquetador y el acceso nativo a la microSD requieren macOS.

## Ejecutar desde el código

Usá un entorno virtual para aislar las dependencias. [`requirements.txt`](../requirements.txt) fija la versión de `PySide6_Addons`, que instala los componentes de Qt necesarios para el reproductor.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python app.py
```

En Windows, creá el entorno con `py -3 -m venv .venv` y reemplazá `.venv/bin/python` por `.venv\Scripts\python.exe`. Usá `app.py --fullscreen` para abrir en pantalla completa o `app.py --history 1` para ir al historial de la primera cámara local.

El entorno virtual aísla las bibliotecas de Python. La aplicación usa las mismas ubicaciones de configuración que otras instalaciones de Visor de ese usuario. Para probar cambios que modifiquen el catálogo, usá datos temporales como en [las pruebas del índice](../tests/test_catalog_workflow.py).

## Pruebas con datos sintéticos

La suite genera datos en directorios temporales y simula los servicios externos. Se puede ejecutar sin cuentas ni cámaras físicas.

```sh
QT_QPA_PLATFORM=offscreen .venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m unittest discover -s tests -p 'test_timeline_stream.py' -v
.venv/bin/python tests/rtsp_loopback.py
```

La primera orden ejecuta la suite completa. La segunda aísla el cambio de velocidad, la continuidad y la cancelación. La tercera inicia una cámara RTSP simulada en el propio equipo, entrega video de 128 × 96, corta la conexión y comprueba la recuperación. También verifica que una clave rechazada se intente una sola vez.

Algunas pruebas usan puertos efímeros de bucle local. La prueba de la interfaz binaria de NetSDK compila una biblioteca de prueba en sistemas POSIX con `cc`. Revisá los casos omitidos en el informe antes de atribuir cobertura al entorno.

## Construir el paquete local para macOS

1. Usá una instalación de Python de tipo *framework* y las herramientas de línea de comandos de Apple. Ejecutá el empaquetador fuera del entorno virtual.
2. Instalá las dependencias en el directorio de ejecución de Visor y compilá.

```sh
python3 -m pip install --only-binary=:all: --target "$HOME/Library/Application Support/VisorLocal/runtime/qt-6.12.1" -r requirements.txt
python3 build_mac.py
"dist/Visor de cámaras.app/Contents/MacOS/Visor" --check-package
```

[`build_mac.py`](../build_mac.py) compila el lanzador, copia los módulos enumerados en `MODULES`, genera el ícono y comprueba las importaciones desde el paquete. Si agregás un módulo que la aplicación carga en ejecución, incorporalo a esa lista. El resultado en `dist/` depende de Python y Qt instalados en la máquina de compilación.

La primera compilación admite la huella SHA-1 pública de un certificado local mediante `VISOR_SIGN_IDENTITY`. El empaquetador reutiliza la identidad del visor ya instalado en `~/Applications`. Si falta esa identidad, se detiene para proteger la continuidad del acceso al Llavero. En una máquina nueva también admite firma ad hoc.

Para probar la microSD real, obtené por separado la distribución autorizada de SmartPSS Lite ARM64 indicada en el [README](../README.md). Con la imagen montada, pasá la carpeta de bibliotecas de la aplicación a [`install_sd_runtime.py`](../install_sd_runtime.py).

```sh
python3 install_sd_runtime.py "/ruta/a/SmartPSSLite.app/Contents/Frameworks"
```

El instalador contrasta las huellas de [`netsdk-runtime-sha256.json`](../netsdk-runtime-sha256.json) y la firma del fabricante. El SDK propietario queda fuera del repositorio.

## Diagnósticos opcionales con una cámara autorizada

Los siguientes argumentos corresponden al ejecutable `Visor` dentro de la aplicación compilada. Necesitan una cámara local ya configurada y su acceso. El índice empieza en 1. Para elegir una fecha, usá `AAAA-MM-DD` o `AAAA-MM-DDTHH:MM:SS` en hora local cuando corresponda. En los comandos de tarjeta, la fecha omitida selecciona hoy.

| Argumentos de ejemplo | Qué permiten comprobar |
| --- | --- |
| `--check-recordings 1` | Servicios de grabación y disponibilidad de reproducción por RTSP. Acepta fecha con hora. |
| `--check-sd 1` | Cantidad de grabaciones de la tarjeta. |
| `--verify-sd 1` | Descarga breve y decodificación de dos cuadros. |
| `--sd-events 1` | Recuento por categoría y marcas explícitas de persona. |
| `--check-snapshots 1` | Cantidad de fotos publicadas por la tarjeta. |
| `--verify-event-preview 1` | Obtención de un fotograma para la vista previa. |
| `--verify-sequence 1` | Continuidad desde una sola selección y salto de huecos cuando el catálogo lo permite. |
| `--verify-native-replay 1 4` | Tiempo de entrega y cuadros decodificados para una muestra de 36 segundos. Admite `1`, `2` o `4`. |
| `--verify-native-timeline 1 4` | Primer cuadro y velocidad de avance del reloj. Admite `2`, `4`, `2-4` para cambiar en curso y `4-next` para cruzar entre dos archivos consecutivos. |

Para medir el rendimiento, registrá por separado la espera inicial y el avance del reloj durante la reproducción. Una muestra insuficiente puede devolver `sin_intervalo`. Elegí una cámara con grabaciones de la duración requerida. Para compartir el resultado, resumí únicamente el estado, los tiempos relativos y las cantidades.

### Importación local de accesos

`--import-camera-access` **modifica el catálogo y el Llavero**. Con la ventana cerrada, [`camera_access.py`](../camera_access.py) acepta por entrada estándar no interactiva una lista JSON UTF-8 de hasta 32 equipos y 64 KiB. Cada registro requiere los campos `host`, `port`, `channel`, `username` y `password`. Los equipos deben existir en el catálogo local y coincidir por dirección, puerto y canal. Usá una tubería privada y mantené las credenciales fuera de argumentos, archivos del proyecto y registros de terminal. La prueba [`test_camera_access.py`](../tests/test_camera_access.py) demuestra el formato con un almacén simulado.
