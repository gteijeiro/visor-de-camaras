"""Build a movable .app for this Mac using its installed framework Python and PySide6.

Run python3 build_mac.py. Only source modules explicitly listed below are copied.
For a stable signature on this Mac, select an installed code-signing identity
with VISOR_SIGN_IDENTITY=<40-hex SHA1 fingerprint>. Later builds reuse the
verified leaf certificate from ~/Applications/Visor de cámaras.app. Without
a configured or previously installed signer the development build is ad hoc.
This is a local package, not notarized or self-contained.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import sysconfig
import tempfile

ROOT = Path(__file__).resolve().parent
NAME = "Visor de cámaras"
QT_VERSION = "6.12.1"
QT_LOCAL = Path("Library/Application Support/VisorLocal/runtime") / ("qt-" + QT_VERSION)
MODULES = (
    "app",
    "ui_controls",
    "viewer_theme",
    "camera_library",
    "monitor_layout",
    "cameras",
    "camera_access",
    "encoder_modes",
    "encoder_media2",
    "stream_codec",
    "modes_ui",
    "imou_cloud",
    "cloud_ui",
    "login_project",
    "login_callback",
    "qr_login",
    "qrcodegen",
    "discovery",
    "local_records",
    "history_check",
    "sd_check",
    "photos_ui",
    "photo_preview",
    "photo_check",
    "sequence_check",
    "sd_timeline",
    "timeline_history",
    "sd_archive",
    "archive_cache",
    "archive_service",
    "archive_view_data",
    "catalog_log_ui",
    "sd_archive_ui",
    "netsdk_worker",
    "native_replay",
    "native_replay_check",
    "progressive_replay",
    "timeline_stream",
    "recording_probe",
    "recording_diag_onvif",
    "records_ui",
    "player",
    "vault",
)

# Keep the native application identity for the Dock, TCC and Keychain while Python runs.
# dlopen lets a Finder user see an actionable message if the chosen runtime is removed.
LAUNCHER = r"""
#import <Cocoa/Cocoa.h>
#include <dlfcn.h>
#include <stdarg.h>
int warn_user(const char *details) {
    if (!getenv("VISOR_CHECK_PACKAGE")) {
        NSAlert *alert = [NSAlert new];
        alert.messageText = @"No se pudo abrir el visor";
        alert.informativeText = [NSString stringWithUTF8String:details];
        [alert runModal];
    }
    fprintf(stderr, "%s\n", details);
    return 1;
}
int main(int argc, char **argv) {
    @autoreleasepool {
        BOOL check = argc == 2 && !strcmp(argv[1], "--check-package");
        BOOL importing = argc == 2 && !strcmp(argv[1], "--import-camera-access");
        BOOL fullscreen = argc == 2 && !strcmp(argv[1], "--fullscreen");
        BOOL history = (argc >= 2 && argc <= 4) && !strcmp(argv[1], "--check-recordings");
        BOOL openHistory = (argc == 2 || argc == 3) && !strcmp(argv[1], "--history");
        BOOL listSD = argc >= 2 && argc <= 4 && !strcmp(argv[1], "--check-sd");
        BOOL verifySD = argc >= 2 && argc <= 4 && !strcmp(argv[1], "--verify-sd");
        BOOL sdEvents = argc >= 2 && argc <= 4 && !strcmp(argv[1], "--sd-events");
        BOOL sequence = argc >= 2 && argc <= 4 && !strcmp(argv[1], "--verify-sequence");
        BOOL nativeReplay = argc == 4 && !strcmp(argv[1], "--verify-native-replay");
        BOOL nativeTimeline = argc == 4 && !strcmp(argv[1], "--verify-native-timeline");
        BOOL photos = argc >= 2 && argc <= 4 && !strcmp(argv[1], "--check-snapshots");
        BOOL preview = argc >= 2 && argc <= 4 && !strcmp(argv[1], "--verify-event-preview");
        BOOL diagnostic = history || listSD || verifySD || sdEvents || sequence || photos || preview || nativeReplay || nativeTimeline;
        if (check || importing || diagnostic) setenv("VISOR_CHECK_PACKAGE", "1", 1);
        void *library = dlopen(PY_LIBRARY, RTLD_NOW | RTLD_GLOBAL);
        if (!library) return warn_user("Falta el entorno Python utilizado para crear esta aplicación. Reconstruí el paquete con el Python y PySide6 instalados en esta Mac.");
        int (*py_main)(int, char **) = dlsym(library, "Py_BytesMain");
        if (!py_main) return warn_user("La biblioteca Python instalada es incompatible. Volvé a generar el paquete.");
        NSString *path = [[NSBundle mainBundle] resourcePath];
        if (!path) return warn_user("No se encontró la carpeta de recursos de la aplicación.");
        char *args[] = {(char *)PY_BINARY, "-I", "-B", "-c", (char *)BOOT_CODE, (char *)[path fileSystemRepresentation],
                        nativeTimeline ? "native-timeline" : nativeReplay ? "native-replay" : photos ? "snapshots" : preview ? "event-preview" : sequence ? "sequence" : sdEvents ? "sd-events" : listSD ? "check-sd" : verifySD ? "verify-sd" : openHistory ? "openHistory" : check ? "check" : (importing ? "import" : (history ? "history" : (fullscreen ? "fullscreen" : "run"))),
                        (openHistory || diagnostic) && argc >= 3 ? argv[2] : "1", diagnostic && argc == 4 ? argv[3] : "", NULL};
        int status = py_main(9, args);
        if (status && !check && !importing && !diagnostic) return warn_user("Verificá que el Python usado para generar la aplicación siga teniendo las dependencias indicadas en requirements.txt. Podés reconstruir el paquete con build_mac.py.");
        return status;
    }
}
"""
BOOT = """
import os,sys,runpy
from pathlib import Path
resource = Path(sys.argv[1])
mode = sys.argv[2]
index, when = sys.argv[3:5]
if {use_local_qt!r}:
    runtime = Path.home() / {local_qt!r}
    if not runtime.is_dir(): raise SystemExit("Falta el entorno multimedia local del visor.")
    sys.path.insert(0,str(runtime))
import PySide6
if PySide6.__version__ != {qt_version!r}: raise SystemExit("La versión instalada de Qt difiere de la del visor.")
sys.path.insert(0,str(resource))
sys.argv=[str(resource/'app.py')] + (['--fullscreen'] if mode=='fullscreen' else ['--history', index] if mode=='openHistory' else [])
if mode=='check':
    import importlib
    for mod in {modules!r}:
        loaded=importlib.import_module(mod)
        assert Path(loaded.__file__).absolute().parent == resource, mod
    print('Paquete verificado: todos los módulos cargaron desde el .app.')
elif mode in ('native-replay','native-timeline'):
    import json
    from native_replay_check import check, check_timeline
    print(json.dumps((check if mode=='native-replay' else check_timeline)(index, when), ensure_ascii=False))
elif mode=='sequence':
    import json
    from sequence_check import check_sequence
    try: print(json.dumps(check_sequence(index, when),ensure_ascii=False))
    except Exception: print("No se pudo verificar la secuencia.")
elif mode in ('snapshots', 'event-preview'):
    import json
    if mode == 'snapshots':
        from sd_check import check_snapshots as verify
    else:
        from photo_check import check_event_preview as verify
    try: print(json.dumps(verify(index, when), ensure_ascii=False))
    except Exception: print("No se pudo completar la comprobación de capturas.")
elif mode=='sd-events':
    import json
    from sd_check import check_events
    try: print(json.dumps(check_events(index, when), ensure_ascii=False))
    except Exception: print("No se pudo completar la consulta de tipos de evento.")
elif mode in ('check-sd','verify-sd'):
    import json
    from sd_check import check_sd
    try: print(json.dumps(check_sd(index, when, verify=(mode=='verify-sd')), ensure_ascii=False))
    except Exception: print("No se pudo completar la comprobación de la microSD.")
elif mode=='history':
    import json
    from history_check import check_history
    try: print(json.dumps(check_history(index, when), ensure_ascii=False))
    except Exception: print("No se pudo completar la comprobación local.")
elif mode=='import':
    from camera_access import AccessImportError, import_from_stdin
    try:
        print(import_from_stdin())
    except AccessImportError as e:
        print(str(e), file=sys.stderr)
        raise SystemExit(1)
else:
    runpy.run_path(sys.argv[0],run_name='__main__')
"""


def icon_bytes():
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
    from PySide6.QtGui import (
        QColor,
        QImage,
        QLinearGradient,
        QPainter,
        QPainterPath,
        QPen,
        QRadialGradient,
    )

    icon = QImage(1024, 1024, QImage.Format.Format_ARGB32_Premultiplied)
    icon.fill(Qt.GlobalColor.transparent)
    q = QPainter(icon)
    q.setRenderHint(QPainter.RenderHint.Antialiasing)
    q.setPen(Qt.PenStyle.NoPen)
    q.setBrush(QColor(4, 16, 22, 35))
    q.drawRoundedRect(QRectF(85, 103, 854, 846), 196, 196)
    bg = QLinearGradient(100, 100, 840, 930)
    bg.setColorAt(0, QColor("#244557"))
    bg.setColorAt(0.52, QColor("#11252f"))
    bg.setColorAt(1, QColor("#0a171c"))
    q.setBrush(bg)
    q.setPen(QPen(QColor("#405967"), 4))
    q.drawRoundedRect(QRectF(85, 77, 854, 854), 196, 196)
    # Wide finder corners around a central optical lens.
    q.setBrush(Qt.BrushStyle.NoBrush)
    q.setPen(
        QPen(
            QColor("#8bcec0"),
            18,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    for dx, dy, sx, sy in (
        (255, 270, 1, 1),
        (769, 270, -1, 1),
        (255, 738, 1, -1),
        (769, 738, -1, -1),
    ):
        p = QPainterPath(QPointF(dx, dy + 72 * sy))
        p.lineTo(dx, dy + 20 * sy)
        p.quadTo(dx, dy, dx + 20 * sx, dy)
        p.lineTo(dx + 72 * sx, dy)
        q.drawPath(p)
    optic = QLinearGradient(370, 320, 660, 680)
    optic.setColorAt(0, QColor("#e4fff2"))
    optic.setColorAt(0.5, QColor("#80e5ce"))
    optic.setColorAt(1, QColor("#3dafae"))
    q.setBrush(optic)
    q.setPen(Qt.PenStyle.NoPen)
    q.drawEllipse(QPointF(512, 504), 188, 188)
    glass = QRadialGradient(QPointF(480, 466), 190)
    glass.setColorAt(0, QColor("#335568"))
    glass.setColorAt(0.55, QColor("#153344"))
    glass.setColorAt(1, QColor("#0b1d2c"))
    q.setBrush(glass)
    q.drawEllipse(QPointF(512, 504), 152, 152)
    q.setBrush(QColor("#70e6cd"))
    q.drawEllipse(QPointF(512, 504), 69, 69)
    q.setBrush(QColor("#e9fff7"))
    q.drawEllipse(QPointF(544, 472), 22, 22)
    q.end()
    entries = []
    for size, tag in (
        (16, b"icp4"),
        (32, b"icp5"),
        (64, b"icp6"),
        (128, b"ic07"),
        (256, b"ic08"),
        (512, b"ic09"),
        (1024, b"ic10"),
    ):
        buf = QByteArray()
        device = QBuffer(buf)
        device.open(QIODevice.OpenModeFlag.WriteOnly)
        scaled = icon.scaled(
            size,
            size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        if not scaled.save(device, "PNG"):
            raise RuntimeError("No se pudo generar el icono.")
        png = bytes(buf)
        entries.append(tag + struct.pack(">I", 8 + len(png)) + png)
    data = b"".join(entries)
    return b"icns" + struct.pack(">I", len(data) + 8) + data


BUNDLE_ID = "org.visorlocal.desktop"


def _certificate_fingerprint(bundle: Path) -> str | None:
    """Verify the installed bundle and read only its public signing certificate."""
    info = bundle / "Contents" / "Info.plist"
    if (
        bundle.is_symlink()
        or not info.is_file()
        or plistlib.loads(info.read_bytes()).get("CFBundleIdentifier") != BUNDLE_ID
    ):
        raise SystemExit("La aplicación de referencia no es el visor esperado.")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(bundle)], check=True)
    with tempfile.TemporaryDirectory(prefix="visor-cert-") as tmp:
        prefix = Path(tmp) / "cert"
        details = subprocess.run(
            [
                "/usr/bin/codesign",
                "--display",
                "--verbose=3",
                "--extract-certificates=" + str(prefix),
                str(bundle),
            ],
            capture_output=True,
            text=True,
            check=True,
        ).stderr.splitlines()
        leaf = Path(str(prefix) + "0")
        if not leaf.exists():
            if "Signature=adhoc" in details:
                return None
            raise SystemExit("No se pudo identificar la firma de la aplicación de referencia.")
        return hashlib.sha1(leaf.read_bytes()).hexdigest().upper()


def select_signer() -> str:
    """Never silently downgrade or rotate the installed app's certificate."""
    installed = Path.home() / "Applications" / (NAME + ".app")
    previous = _certificate_fingerprint(installed) if installed.exists() else None
    configured = os.environ.get("VISOR_SIGN_IDENTITY")
    if configured is not None:
        configured = configured.strip().upper()
        if not re.fullmatch(r"[0-9A-F]{40}", configured):
            raise SystemExit(
                "VISOR_SIGN_IDENTITY debe ser la huella SHA-1 del certificado de firma."
            )
        if previous and previous != configured:
            raise SystemExit(
                "El certificado seleccionado difiere del que firma el visor instalado."
            )
    selected = configured or previous
    if not selected:
        return "-"
    identities = subprocess.run(
        ["/usr/bin/security", "find-identity", "-v", "-p", "codesigning"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if not re.search(r"^\s*\d+\)\s+" + selected + r'\s+"', identities, re.I | re.M):
        raise SystemExit(
            "El certificado de firma seleccionado no está disponible con clave privada y validez "
            "para firmar código. Se conservó la instalación."
        )
    return selected


def build():
    if sys.platform != "darwin":
        raise SystemExit("Este empaquetador requiere macOS.")
    if Path(sys.prefix).resolve() != Path(sys.base_prefix).resolve():
        raise SystemExit(
            "Usá el Python de sistema/framework que tenga PySide6 instalado, fuera de un venv."
        )
    local_qt = Path.home() / QT_LOCAL
    use_local_qt = local_qt.is_dir()
    if use_local_qt:
        sys.path.insert(0, str(local_qt))
    import PySide6

    if PySide6.__version__ != QT_VERSION:
        raise SystemExit("Instalá la versión de Qt de requirements.txt en el entorno del visor.")
    base = Path(sys.base_prefix)
    framework = base / (sysconfig.get_config_var("PYTHONFRAMEWORK") or "Python")
    if not framework.is_file():
        raise SystemExit(
            "Necesitás una distribución framework de Python para este empaquetador de macOS."
        )
    for module in MODULES:
        if not (ROOT / f"{module}.py").is_file():
            raise SystemExit(f"Falta el módulo {module}.py")
    signer = select_signer()
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    final = dist / f"{NAME}.app"
    with tempfile.TemporaryDirectory(prefix="visor-build-") as tmp:
        stage = Path(tmp)
        app = stage / final.name
        contents = app / "Contents"
        resources = contents / "Resources"
        binaries = contents / "MacOS"
        resources.mkdir(parents=True)
        binaries.mkdir()
        bootstrap = BOOT.format(
            modules=MODULES,
            use_local_qt=use_local_qt,
            local_qt=str(QT_LOCAL),
            qt_version=QT_VERSION,
        )
        source = stage / "launcher.m"
        macros = "".join(
            "#define " + name + " " + json.dumps(value, ensure_ascii=False) + "\n"
            for name, value in (
                ("PY_BINARY", sys.executable),
                ("PY_LIBRARY", str(framework)),
                ("BOOT_CODE", bootstrap),
            )
        )
        source.write_text(macros + LAUNCHER)
        # No workspace paths are logged, encoded as Python module paths or used to load the UI.
        subprocess.run(
            [
                "/usr/bin/clang",
                "-O2",
                "-fobjc-arc",
                "-framework",
                "Cocoa",
                "-o",
                str(binaries / "Visor"),
                str(source),
            ],
            check=True,
        )
        for module in MODULES:
            shutil.copyfile(ROOT / f"{module}.py", resources / f"{module}.py")
        shutil.copyfile(ROOT / "netsdk-runtime-sha256.json", resources / "netsdk-runtime-sha256.json")
        (resources / "Visor.icns").write_bytes(icon_bytes())
        meta = dict(
            CFBundlePackageType="APPL",
            CFBundleIdentifier=BUNDLE_ID,
            CFBundleExecutable="Visor",
            CFBundleIconFile="Visor.icns",
            CFBundleName=NAME,
            CFBundleDisplayName=NAME,
            CFBundleVersion="23",
            CFBundleShortVersionString="0.11.0",
            CFBundleInfoDictionaryVersion="6.0",
            CFBundleDevelopmentRegion="es",
            NSHighResolutionCapable=True,
            NSLocalNetworkUsageDescription="El visor busca y reproduce tus cámaras en la red local.",
            LSApplicationCategoryType="public.app-category.utilities",
        )
        with (contents / "Info.plist").open("wb") as f:
            plistlib.dump(meta, f)
        subprocess.run(
            [
                "/usr/bin/codesign",
                "--force",
                "--sign",
                signer,
                "--timestamp=none",
                str(app),
            ],
            check=True,
        )
        if _certificate_fingerprint(app) != (None if signer == "-" else signer):
            raise SystemExit("La firma del paquete no coincide con el certificado seleccionado.")
        subprocess.run(
            [str(binaries / "Visor"), "--check-package"],
            cwd="/",
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
            check=True,
        )
        archive = stage / (NAME + ".zip")
        subprocess.run(
            [
                "/usr/bin/ditto",
                "-c",
                "-k",
                "--norsrc",
                "--noextattr",
                "--keepParent",
                str(app),
                str(archive),
            ],
            check=True,
        )
        # Replace only an earlier build with our bundle identifier. Preserve it until the new build passes.
        previous = stage / "previous.app"
        if final.exists():
            info = final / "Contents" / "Info.plist"
            if (
                final.is_symlink()
                or not info.is_file()
                or plistlib.loads(info.read_bytes()).get("CFBundleIdentifier")
                != meta["CFBundleIdentifier"]
            ):
                raise SystemExit(f"El destino contiene otro paquete. Revisá {final}")
            shutil.move(str(final), str(previous))
        try:
            shutil.move(str(app), str(final))
        except BaseException:
            if previous.exists() and not final.exists():
                shutil.move(str(previous), str(final))
            raise
        shutil.move(str(archive), str(dist / archive.name))
    print(
        f"Aplicación lista en {final}\nUsa Python {sys.version.split()[0]} y PySide6 {PySide6.__version__} instalados en esta Mac."
    )


if __name__ == "__main__":
    build()
