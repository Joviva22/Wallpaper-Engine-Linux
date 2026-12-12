"""Reparacion de wallpapers que hacen crashear linux-wallpaperengine por
incompatibilidades conocidas del formato .pkg (ver known_bad.json).

El formato .pkg de Wallpaper Engine es:
  [4 bytes LE: longitud de cabecera]["PKGV"+version, esa longitud]
  [4 bytes LE: numero de entradas]
  Por entrada: [4 bytes LE longitud nombre][nombre utf-8][4 bytes LE offset][4 bytes LE longitud]
  (justo despues de la tabla de entradas empieza el bloque de datos; cada entrada
  vive en data_blob_start + offset, length bytes)

Bug confirmado (investigado con gdb sobre el binario real, ver sesion de depuracion
del wallpaper "Hinata Hyuga (2)", id 3801244014): WallpaperEngine::Data::Parsers::
ObjectParser::parseText() lee la propiedad "padding" de los objetos de texto como un
NUMERO simple, pero algunos wallpapers (creados con una version mas reciente/distinta
del editor de Windows) la guardan como vector-string de dos componentes
("32.00000 32.00000", horizontal y vertical) igual que "size" o "scale". Al llamar a
.get<double>() sobre ese string, nlohmann::json lanza type_error.302 y el proceso
muere. Wallpaper Engine en Windows sí soporta ambas formas; el port de Linux solo la
forma escalar. Confirmado con gdb + parcheando una copia aislada del wallpaper."""
import hashlib
import json
import os
import re
import shutil
import struct
import tempfile
from datetime import datetime

from . import config
from .config import WORKSHOP_DIR

VENDOR_DIR = os.path.join(os.path.dirname(__file__), "vendor_effects")

# Efectos "interactive" nativos del motor (xray, cursorripple...) cuyos shaders y
# materiales NO vienen instalados en los assets globales de linux-wallpaperengine
# (comprobado: a los 3 efectos del grupo "interactive" les faltan sus dependencias
# en ASSETS_DIR). La mayoria de wallpapers que los usan los empaquetan ellos mismos
# dentro de su propio scene.pkg (asi funcionan sin depender de assets globales), pero
# si alguno NO lo hace, el efecto simplemente no carga. Estas plantillas son los
# archivos REALES de Wallpaper Engine, extraidos de wallpapers del Workshop que si
# los traian consigo, y verificados en este sistema (compilan sin errores de GLSL,
# confirmado revisando el log de un proceso real en produccion para "xray" y con una
# prueba aislada para "cursorripple") — no son una reimplementacion propia.
VENDOR_EFFECTS = {
    "xray": {
        "ref": "effects/xray/effect.json",
        "marker": "shaders/effects/xray.frag",  # si esto YA existe, el wallpaper trae lo suyo
        "files": {
            "effects/xray/effect.json": "effect.json",
            "materials/effects/xray.json": "material.json",
            "shaders/effects/xray.frag": "shader.frag",
            "shaders/effects/xray.vert": "shader.vert",
        },
    },
    "cursorripple": {
        "ref": "effects/cursorripple/effect.json",
        "marker": "shaders/effects/cursorripple_combine.frag",
        "files": {
            "effects/cursorripple/effect.json": "effect.json",
            "materials/effects/cursorripple_apply_force.json": "material_apply_force.json",
            "materials/effects/cursorripple_simulate_force.json": "material_simulate_force.json",
            "materials/effects/cursorripple_combine.json": "material_combine.json",
            "shaders/effects/cursorripple_apply_force.frag": "apply_force.frag",
            "shaders/effects/cursorripple_apply_force.vert": "apply_force.vert",
            "shaders/effects/cursorripple_simulate_force.frag": "simulate_force.frag",
            "shaders/effects/cursorripple_simulate_force.vert": "simulate_force.vert",
            "shaders/effects/cursorripple_combine.frag": "combine.frag",
            "shaders/effects/cursorripple_combine.vert": "combine.vert",
        },
    },
}


def _unpack(path):
    with open(path, "rb") as f:
        data = f.read()
    pos = 0
    hdr_len = struct.unpack_from("<I", data, pos)[0]; pos += 4
    header = data[pos:pos + hdr_len]; pos += hdr_len
    entry_count = struct.unpack_from("<I", data, pos)[0]; pos += 4
    entries = []
    for _ in range(entry_count):
        name_len = struct.unpack_from("<I", data, pos)[0]; pos += 4
        name = data[pos:pos + name_len].decode("utf-8", errors="replace"); pos += name_len
        offset, length = struct.unpack_from("<II", data, pos); pos += 8
        entries.append((name, offset, length))
    blob_start = pos
    raw_by_name = {}
    for name, offset, length in entries:
        raw_by_name[name] = data[blob_start + offset: blob_start + offset + length]
    return header, entries, raw_by_name


def _repack(path, header, entries, raw_by_name):
    out = bytearray()
    out += struct.pack("<I", len(header))
    out += header
    out += struct.pack("<I", len(entries))

    new_offset = 0
    new_entries = []
    for name, _, _ in entries:
        raw = raw_by_name[name]
        new_entries.append((name, new_offset, len(raw)))
        new_offset += len(raw)

    for name, offset, length in new_entries:
        name_bytes = name.encode("utf-8")
        out += struct.pack("<I", len(name_bytes))
        out += name_bytes
        out += struct.pack("<II", offset, length)
    for name, _, _ in new_entries:
        out += raw_by_name[name]

    # A un temporal + rename atomico: un fallo a mitad de escritura no deja el
    # scene.pkg (que Steam puede no volver a descargar) a medias.
    # El temporal es exclusivo (mkstemp) para que dos escrituras nunca compartan nombre.
    _atomic_write_bytes(path, bytes(out))


def _atomic_write_bytes(path, data):
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".repair-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        shutil.copymode(path, tmp) if os.path.exists(path) else os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def _backup_once(path):
    """Copia `path` a `path.bak_original` SOLO si no existe ya. La copia se hace a un
    temporal y se renombra, para que un backup a medias nunca cuente como backup."""
    backup = path + ".bak_original"
    if os.path.isfile(backup):
        return
    with open(path, "rb") as f:
        _atomic_write_bytes(backup, f.read())


def _fix_vector_padding(scene):
    """El unico patron confirmado hasta ahora: 'padding' en objetos de texto
    guardado como vector-string en vez de numero. Se queda con la componente
    horizontal, que es la que linux-wallpaperengine espera."""
    fixed = 0
    for obj in scene.get("objects", []):
        if "text" in obj and isinstance(obj.get("padding"), str):
            parts = obj["padding"].split()
            if parts:
                try:
                    obj["padding"] = float(parts[0])
                    fixed += 1
                except ValueError:
                    pass
    return fixed


def _fix_scene_projection(scene):
    """Use the engine's screen-sized projection when scene dimensions are absent.

    WallpaperParser requires general.orthogonalprojection.width and .height unless
    `auto` is true. The renderer already falls back to the active screen size for
    this mode, so it is a safe default for incomplete projection metadata.
    """
    if not isinstance(scene, dict) or not isinstance(scene.get("general"), dict):
        return False
    general = scene["general"]
    projection = general.get("orthogonalprojection")
    if isinstance(projection, dict):
        if projection.get("auto") is True:
            return False
        width, height = projection.get("width"), projection.get("height")
        if type(width) is int and width > 0 and type(height) is int and height > 0:
            return False
        projection["auto"] = True
    else:
        general["orthogonalprojection"] = {"auto": True}
    return True


def _effect_file_refs(scene):
    """Devuelve el conjunto de rutas 'file' de todos los efectos usados en la
    escena (objects[].effects[].file), recorriendo tambien objetos anidados."""
    refs = set()
    for obj in scene.get("objects", []):
        for eff in obj.get("effects", []) or []:
            f = eff.get("file")
            if f:
                refs.add(f)
    return refs


def _inject_missing_vendor_effects(scene, entries, raw_by_name):
    """Si la escena usa un efecto nativo 'interactive' (xray, cursorripple) que
    en esta instalacion de linux-wallpaperengine no tiene sus dependencias
    globales (ver VENDOR_EFFECTS), pero el propio wallpaper TAMPOCO las trae
    empaquetadas, copia dentro del .pkg los archivos reales verificados en
    wpelib/vendor_effects/ para que el efecto funcione. Modifica `entries` y
    `raw_by_name` in-place. Devuelve la lista de nombres de efectos inyectados."""
    refs = _effect_file_refs(scene)
    existing_names = {n for n, _, _ in entries}
    injected = []
    for name, info in VENDOR_EFFECTS.items():
        if info["ref"] not in refs:
            continue
        if info["marker"] in raw_by_name:
            continue  # el wallpaper ya trae sus propios archivos, no tocar nada
        for pkg_name, template_file in info["files"].items():
            template_path = os.path.join(VENDOR_DIR, name, template_file)
            with open(template_path, "rb") as f:
                raw_by_name[pkg_name] = f.read()
            if pkg_name not in existing_names:
                entries.append((pkg_name, 0, 0))
                existing_names.add(pkg_name)
        injected.append(name)
    return injected


# Marcador del shader "xray" oficial ROTO: usa g_EffectTextureProjectionMatrixInverse
# para reproyectar la posicion del cursor, un uniform que no aparece en absoluto en el
# binario de linux-wallpaperengine (comprobado con `strings` sobre liblinux-wallpaperengine-lib.so),
# asi que se queda sin rellenar y el efecto no revela nada visible al mover el raton
# (confirmado en un wallpaper real: compila sin errores, pero no hay reaccion visual).
# El arreglo sustituye esa reproyeccion por comparacion directa en espacio UV (el mismo
# metodo, verificado con capturas reales, que usa el efecto "reveal_on_hover" propio de
# esta app) y se guarda ya corregido en wpelib/vendor_effects/xray/.
_BROKEN_XRAY_MARKER = b"g_EffectTextureProjectionMatrixInverse"


def _fix_broken_xray_shader(raw_by_name):
    """Si el wallpaper trae su propia copia (rota) del shader xray, la sustituye por
    la version corregida de la plantilla vendor. Devuelve True si se aplico."""
    frag_name = "shaders/effects/xray.frag"
    vert_name = "shaders/effects/xray.vert"
    if vert_name not in raw_by_name:
        return False
    if _BROKEN_XRAY_MARKER not in raw_by_name[vert_name]:
        return False  # no es la version rota (o ya esta arreglado)

    for pkg_name, template_file in VENDOR_EFFECTS["xray"]["files"].items():
        template_path = os.path.join(VENDOR_DIR, "xray", template_file)
        with open(template_path, "rb") as f:
            raw_by_name[pkg_name] = f.read()
    return True


_AUDIO_BARS_SHADER = "shaders/workshop/3577773857/effects/Simple_Audio_Bars.vert"
_AUDIO_BARS_BROKEN_SHA256 = "0608e9e36f29234827179234ab8186e389dbff043df8ed80386a1fb14bb274fe"


def _fix_audio_bars_shader(raw_by_name):
    """Elimina solo el #endif huérfano del recurso diagnosticado y verificado."""
    fixed = False
    hashes = {_AUDIO_BARS_BROKEN_SHA256,
              "c70a5978bff0a016a9dc4f77ede6327d06a776a74268b0d3eff2cd57f899ea3a"}
    for name, raw in list(raw_by_name.items()):
        if not re.fullmatch(r"shaders/workshop/\d+/effects/Simple_Audio_Bars\.vert", name):
            continue
        if hashlib.sha256(raw).hexdigest() not in hashes:
            continue
        lines = raw.splitlines(keepends=True)
        if len(lines) <= 69 or lines[69].strip() != b"#endif":
            continue
        raw_by_name[name] = b"".join(lines[:69] + lines[70:])
        fixed = True
    return fixed



_IRIS_BROKEN_SHA256 = "974eeb7fa6d8e923816d77c9cb9f5c91fcc50a403d23605c91b85ba7fe8c104e"


def _fix_iris_movement_shader(raw_by_name):
    """Corrige directiva y dimensiones UV de la versión conocida de iris."""
    fixed = False
    for name, raw in list(raw_by_name.items()):
        if not re.fullmatch(r"shaders/workshop/\d+/effects/iris_movement__\.vert", name):
            continue
        if hashlib.sha256(raw).hexdigest() != _IRIS_BROKEN_SHA256:
            continue
        lines = raw.splitlines(keepends=True)
        if len(lines) <= 92 or lines[92].strip() != b"#endif":
            continue
        new = b"".join(lines[:92] + lines[93:])
        new = new.replace(b"vec2 da = transformedCursorPosition *", b"vec2 da = transformedCursorPosition.xy *")
        raw_by_name[name] = new
        fixed = True
    return fixed


_KNOWN_FRAGMENT_HASHES = {
    "shaders/workshop/3577773857/effects/Simple_Audio_Bars.frag": "244821bc402ae08c2cef4a6b5e9e491343bbe0ec02b54e8cc6b69e974f8e374f",
    "shaders/workshop/3681571511/effects/fxaa.frag": "4aaa800c637f76ffd512963294d723086cd4e6e04dfcc35d038b8de794192608",
    "shaders/workshop/2844906964/effects/test_shader.frag": "683530058ca911911d5702699d9ad4f0a8cee7b4cb74f4ff953301f8bdbf0114",
    "shaders/workshop/3577773857/effects/sine_wave.frag": "f7c6acf28a9b8dacb938e9a94295dadb0e2b7faaa648ce49b7b53a9a496da486",
    "shaders/workshop/2799421411/effects/audio_responsive_oscilloscope.frag": "9acf31d49580b8b73d188bebe677a76921268c33230b2a9b5492ef437df976e7",
    "shaders/workshop/3605510527/effects/video.frag": "9f32456a66ad23056e3f9dc0b491594393f77e759f57a719ed3f2edf69d1a8c6",
    "shaders/workshop/2795521260/effects/color_grading.frag": "a937fdbb89d040ecb71591b3da76dd47c5df819b92311ce3a8804a40c470804f",
    "shaders/workshop/2423877731/effects/chromatic_aberration.frag": "64a9867c54306173175f9382ba967eeafa4d8006bb4a3155813dc6b4f5272cd2",
    "shaders/workshop/3624642656/effects/frame_builder.frag": "4498c8145e0ac09b5eb29b17e2be35200f3b9a185c65b70d99947b18e91e1f7a",
    "shaders/workshop/3573886911/effects/frame_builder_by_gariam.frag": "e1506d1012652dbcc656f36a88c23aebcd8d1cd9204d6c3286959f66764cee86",
    "shaders/workshop/3624642656/effects/rounded_mask.frag": "5b75d4b9ed69acfd4b32fae752908c4a62a0a3d108d43ebbd7fa21c1aedf0de2",
    "shaders/workshop/2795521260/effects/color_grading___tone_mapping.frag": "1e27f6b23af40d534ae3bc0637fe5ec864eaddd4bb383f7870b1409b942f1cc3",
    "shaders/effects/single_color.frag": "d90112a27b3661a32d9cc0078c6e389f157b186182504bd3d73b7e806409910d",
    "shaders/effects/compose.frag": "f79707a5772edaeb0eec502b0a52a4f6ea5d73d813a4dd40f82b0baefb316234",
    "shaders/workshop/3347128360/effects/gradient_generator.frag": "f56bd187bbd11e0a5b57e5371ed848a4d347884766ff5a33cbd0e5a59b795a6f",
    "shaders/workshop/3347128360/effects/gradient_generator.vert": "6d2d5cb5350a35f6b820983a0969bdb3337dd3e5d8ccb61dd73cb0cb524dc356",
}

_AUDIO_BARS_BOOL_INT_HASHES = {
    "3ef3b5682caa3779d2b90520e77e1c6fffd28aeaafbb206eadc736830df79020",
    "fc1e75a9b70cdc4420e6b246a189b4be94e8831b8f037ff2c9b7fabbe8f40495",
}


def _fix_known_fragment_shaders(raw_by_name):
    """Adapta únicamente las versiones diagnosticadas, sin alterar otros shaders."""
    fixed = []
    # Las mismas versiones aparecen bajo IDs distintos del efecto en Workshop.
    # Exigir nombre de recurso y hash permite reutilizarlas sin depender del fondo.
    accepted = {}
    for path, digest in _KNOWN_FRAGMENT_HASHES.items():
        accepted.setdefault(path.rsplit("/", 1)[-1], set()).add(digest)
    accepted.setdefault("Simple_Audio_Bars.frag", set()).update({
        "8993311eeb3ea2d5be6665b0947351859a2ba5e102a8db4a870d30d12d9fc9ef",
        "4fb5eed2c8bf8abbdd29403cc82bb743c5350a9d37ffec48ad2b8c7edd8b7278",
        *_AUDIO_BARS_BOOL_INT_HASHES,
    })
    accepted.setdefault("sine_wave.frag", set()).add(
        "a4e8822e605698745ce06f4d014d4dd1a589af8cc76317f44ed1f4bb07071d5f")
    for name, raw in list(raw_by_name.items()):
        if not re.fullmatch(r"shaders/(?:workshop/\d+/)?effects/[^/]+\.(?:frag|vert)", name):
            continue
        digest = hashlib.sha256(raw).hexdigest()
        if digest not in accepted.get(name.rsplit("/", 1)[-1], set()):
            continue
        if digest in _AUDIO_BARS_BOOL_INT_HASHES:
            new = raw.replace(
                b"bar *= shapeCoord.x > 0.0 && shapeCoord.x * sign(endAngle - startAngle) < 1.0;",
                b"bar *= ((shapeCoord.x > 0.0 && shapeCoord.x * sign(endAngle - startAngle) < 1.0) ? 1 : 0);",
            )
            new = new.replace(
                b"barLeft *= isLeftChannel; barRight *= isRightChannel;",
                b"barLeft *= (isLeftChannel ? 1 : 0); barRight *= (isRightChannel ? 1 : 0);",
            )
        elif name.endswith(("Simple_Audio_Bars.frag", "sine_wave.frag")):
            # También las funciones auxiliares transforman coordenadas: usan una
            # variable global mutable, inicializada al entrar en main.
            new = re.sub(rb"\bv_TexCoord\b", b"audioCoord", raw)
            new = new.replace(b"varying vec2 audioCoord;",
                              b"varying vec2 v_TexCoord;\r\nvec2 audioCoord;")
            new = new.replace(b"void main() {",
                              b"void main() {\r\n    audioCoord = v_TexCoord.xy;", 1)
            if name.endswith("sine_wave.frag"):
                # La máscara calculada por pow es escalar y ApplyBlending exige float.
                new = new.replace(b"vec2 waveCoord = audioCoord;", b"float waveCoord = 0.0;")
        elif name.endswith("fxaa.frag"):
            # z/w siguen almacenando el tamaño del texel; solo xy es la posición UV.
            new = re.sub(rb"\bv_TexCoord(\s*[-+])", rb"v_TexCoord.xy\1", raw)
        elif name.endswith("audio_responsive_oscilloscope.frag"):
            assignments = []
            def defer_uniform_constant(match):
                kind, variable, expression = match.groups()
                assignments.append(variable + b" = " + expression + b";")
                return kind + b" " + variable + b";"
            new = re.sub(rb"const (vec2|float) (userBalance|lowBalanceMultipier) = ([^;]+);",
                         defer_uniform_constant, raw)
            new = new.replace(b"void main() {", b"void main() {\r\n    " + b"\r\n    ".join(assignments), 1)
        elif name.endswith("video.frag"):
            new = raw.replace(
                b"g_AudioSpectrum64Left[barID / 4][barID % 4]",
                b"g_AudioSpectrum64Left[int(barID)]",
            )
        elif name.endswith("color_grading.frag"):
            new = raw.replace(
                b"const float cosAngle = cos(radians(u_hueShift));",
                b"float cosAngle = cos(radians(u_hueShift));",
            )
        elif name.endswith("chromatic_aberration.frag"):
            new = raw
            for unused_varying in (
                b"varying vec4 rValue;\r\n",
                b"varying vec4 gValue;\r\n",
                b"varying vec4 bValue;\r\n",
                b"varying vec4 timer;\r\n",
            ):
                new = new.replace(unused_varying, b"")
            new = new.replace(
                b"vec4 scene = texSample2D(g_Texture0, v_TexCoord);",
                b"vec2 caUV = v_TexCoord.xy;\r\n\tvec4 scene = texSample2D(g_Texture0, caUV);",
            )
            new = new.replace(
                b"vec4 timer = texSample2D(g_Texture0, v_TexCoord);",
                b"vec4 timer = texSample2D(g_Texture0, caUV);",
            )
            new = new.replace(
                b"float pointer = g_PointerPosition * u_pointerSpeed;",
                b"float pointer = g_PointerPosition.x * u_pointerSpeed;",
            )
            new = new.replace(
                b"v_TexCoord += fmod(g_Time, M_PI_F / 10) * u_shiftSpeed;",
                b"caUV += fmod(g_Time, M_PI_F / 10.0) * u_shiftSpeed;",
            )
            new = new.replace(
                b"v_TexCoord.xy - (u_rOffset * timer + pointer)",
                b"caUV - (u_rOffset * timer.xy + pointer)",
            )
            new = new.replace(
                b"v_TexCoord.xy - (u_gOffset * timer + pointer)",
                b"caUV - (u_gOffset * timer.xy + pointer)",
            )
            new = new.replace(
                b"v_TexCoord.xy - (u_bOffset * timer + pointer)",
                b"caUV - (u_bOffset * timer.xy + pointer)",
            )
            new = new.replace(
                b"vec3 finalColor = vec4(rValue.r, gValue.g, bValue.b, 0.1);",
                b"vec3 finalColor = vec3(rValue.r, gValue.g, bValue.b);",
            )
        elif name.endswith(("frame_builder.frag", "frame_builder_by_gariam.frag")):
            new = raw.replace(b"varying vec4 v_Size.xy;", b"varying vec4 v_Size;")
            new = new.replace(
                b"vec4 final = outside ? inSmooth : outSmooth;",
                b"vec4 final = (outside != 0.0) ? inSmooth : outSmooth;",
            )
        elif name.endswith("rounded_mask.frag"):
            new = raw.replace(
                b"int isNormal = step(innerSize.x, 0.001) * step(innerSize.y, 0.001);",
                b"float isNormal = step(innerSize.x, 0.001) * step(innerSize.y, 0.001);",
            )
            new = new.replace(b"(1 - isNormal)", b"(1.0 - isNormal)")
        elif name.endswith("color_grading___tone_mapping.frag"):
            new = raw
            new = new.replace(b"vec3 mul(mat3 m, vec3 color)", b"vec3 mulMat3(mat3 m, vec3 color)")
            for mat_name in (b"aces_input_matrix", b"aces_output_matrix", b"LIN_2_LMS_MAT", b"LMS_2_LIN_MAT"):
                new = new.replace(b"mul(" + mat_name + b",", b"mulMat3(" + mat_name + b",")
            new = new.replace(b"if (INVERTCOLORS)", b"if (INVERTCOLORS != 0)")
            new = new.replace(b"if (LINEARINVERT)", b"if (LINEARINVERT != 0)")
            new = new.replace(b"if (INVERTVALUE)", b"if (INVERTVALUE != 0)")
            new = new.replace(
                b"float mask = texSample2D(g_Texture1, v_TexCoord.xy);",
                b"float mask = texSample2D(g_Texture1, v_TexCoord.xy).r;",
            )
            new = new.replace(
                b"ApplyBlending(BLENDMODE, baseAlbedo.rgb, albedo, mask * albedo.a * u_alpha)",
                b"ApplyBlending(BLENDMODE, baseAlbedo.rgb, albedo.rgb, mask * albedo.a * u_alpha)",
            )
            new = new.replace(b"pow(color, u_displayGamma)", b"pow(color, CAST3(u_displayGamma))")
            new = new.replace(b"pow(color, 1.0 / u_displayGamma)", b"pow(color, CAST3(1.0 / u_displayGamma))")
            new = new.replace(b"pow(albedo.rgb, 2.2 / u_displayGamma)", b"pow(albedo.rgb, CAST3(2.2 / u_displayGamma))")
            new = new.replace(b"pow(color / luma, u_lumaSaturation)", b"pow(color / luma, CAST3(u_lumaSaturation))")
        elif name.endswith("single_color.frag"):
            new = raw.replace(b"void main() {", b"varying vec2 v_TexCoord;\n\nvoid main() {", 1)
        elif name.endswith("compose.frag"):
            new = raw.replace(b"g_PointerPosition * ratCorr", b"g_PointerPosition * ratCorr.xy")
        elif name.endswith(("gradient_generator.frag", "gradient_generator.vert")):
            new = raw.replace(b"varying vec3 v_Colors[NCOLORS];", b"varying vec3 v_Colors[NCOLORS / 4];")
            new = new.replace(b"varying vec3 v_ColorSettings[NCOLORS];", b"varying vec3 v_ColorSettings[NCOLORS / 4];")
        else:
            new = raw.replace(b"vec2 fragPos = v_TexCoord;", b"vec2 fragPos = v_TexCoord.xy;")
        if new != raw:
            raw_by_name[name] = new
            fixed.append(name.rsplit("/", 1)[-1])
    return fixed


def _combo_option_value(option):
    if isinstance(option, dict):
        return option.get("value")
    return option


def _as_text(value):
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _numeric_text(value):
    """Si `value` es un texto numerico devuelve el numero (int o float), si no None."""
    if not isinstance(value, str):
        return None
    try:
        number = float(value.strip())
    except ValueError:
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return int(number) if number == int(number) and "." not in value and "e" not in value.lower() else number


def _fix_project_properties(data):
    """Normaliza propiedades de project.json (combo y slider) que linux-wallpaperengine no
    acepta (aborta con json type_error.302 o "Combo property must have a value"):
      - sin campo `value`: se rellena con la opcion indicada por `index`
      - `value` que no es texto (true, 1...): se convierte a texto
    y en los `slider`, valores numericos guardados como texto ("50" -> 50).
    Devuelve el numero de propiedades corregidas."""
    props = (data.get("general") or {}).get("properties") if isinstance(data, dict) else None
    if not isinstance(props, dict):
        return 0
    fixed = 0
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("type") == "slider":
            # Los slider guardan a veces el numero como texto ("50"); el motor exige numero.
            for key in ("value", "min", "max", "step"):
                number = _numeric_text(prop.get(key))
                if number is not None:
                    prop[key] = number
                    fixed += 1
            continue
        if not isinstance(prop, dict) or prop.get("type") != "combo":
            continue
        # El motor lee tambien el `value` de cada opcion como texto.
        for option in prop.get("options") or []:
            if isinstance(option, dict) and "value" in option and not isinstance(option["value"], str):
                option["value"] = _as_text(option["value"])
                fixed += 1
        if "value" not in prop or prop["value"] is None:
            options = prop.get("options")
            index = prop.get("index", 0)
            if isinstance(options, list) and isinstance(index, int) and 0 <= index < len(options):
                value = _combo_option_value(options[index])
                if value is not None:
                    prop["value"] = _as_text(value)
                    fixed += 1
        elif not isinstance(prop["value"], str):
            prop["value"] = _as_text(prop["value"])
            fixed += 1
    return fixed


def _repair_project_json(folder):
    """Devuelve el numero de propiedades corregidas en project.json (0 si nada)."""
    path = os.path.join(folder, "project.json")
    if not os.path.isfile(path):
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return 0
    fixed = _fix_project_properties(data)
    if fixed:
        _backup_once(path)
        _atomic_write_bytes(path, json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8"))
    return fixed


REPAIRED_FILES = ("scene.pkg", "project.json")


def _log_file():
    return os.path.join(config.CONF_DIR, "repairs.json")


def _disabled_file():
    return os.path.join(config.CONF_DIR, "repair_disabled.json")


def repairs_disabled():
    """Ids cuya reparación se deshizo a propósito: no se vuelven a reparar solos."""
    data = config.load_json(_disabled_file(), [])
    return {w for w in data if isinstance(w, str)} if isinstance(data, list) else set()


def _set_disabled(wid, disabled):
    with config.FileLock(os.path.join(config.CONF_DIR, "repair_disabled.lock")):
        current = repairs_disabled()
        (current.add if disabled else current.discard)(wid)
        config.atomic_write_json(_disabled_file(), sorted(current))


def _log_repair(wid, message):
    with config.FileLock(os.path.join(config.CONF_DIR, "repairs.lock")):
        data = config.load_json(_log_file(), {})
        data = data if isinstance(data, dict) else {}
        data[wid] = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "summary": message[:400]}
        config.atomic_write_json(_log_file(), data)


def list_repairs():
    """Wallpapers con una reparación deshacible (tienen copia *.bak_original), más reciente primero.
    Cada entrada: {id, files, at, summary}. `at`/`summary` vienen del registro, o de la fecha de la copia
    si la reparación es anterior al registro."""
    log = config.load_json(_log_file(), {})
    log = log if isinstance(log, dict) else {}
    found = []
    for wid in scan_library_ids():
        files, newest = [], 0
        for name in REPAIRED_FILES:
            backup = os.path.join(WORKSHOP_DIR, wid, name + ".bak_original")
            if os.path.isfile(backup):
                files.append(name)
                newest = max(newest, os.path.getmtime(backup))
        if files:
            entry = log.get(wid) if isinstance(log.get(wid), dict) else {}
            at = entry.get("at") or datetime.fromtimestamp(newest).astimezone().isoformat(timespec="seconds")
            found.append({"id": wid, "files": files, "at": at, "summary": entry.get("summary", "")})
    return sorted(found, key=lambda e: e["at"], reverse=True)


def undo_repair(wid):
    """Devuelve el wallpaper a su estado original (restaura *.bak_original) y evita que se repare solo otra
    vez. Devuelve (True, mensaje) o (False, motivo). Es seguro con el wallpaper en uso: se sustituye cada
    archivo de forma atómica."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(wid))
    folder = os.path.join(WORKSHOP_DIR, str(wid))
    if not re.fullmatch(r"[0-9]+", str(wid)) or not os.path.isdir(folder):
        return False, "Wallpaper no encontrado."
    with config.FileLock(os.path.join(config.CONF_DIR, f"repair_{safe}.lock")):
        restored = []
        for name in REPAIRED_FILES:
            target = os.path.join(folder, name)
            backup = target + ".bak_original"
            if not os.path.isfile(backup):
                continue
            try:
                with open(backup, "rb") as f:
                    data = f.read()
                _atomic_write_bytes(target, data)
                os.remove(backup)
            except OSError as e:
                return False, f"No se pudo restaurar {name}: {e}"
            restored.append(name)
        if not restored:
            return False, "No hay ninguna copia original que restaurar."
    _set_disabled(wid, True)
    with config.FileLock(os.path.join(config.CONF_DIR, "repairs.lock")):
        log = config.load_json(_log_file(), {})
        if isinstance(log, dict) and log.pop(wid, None) is not None:
            config.atomic_write_json(_log_file(), log)
    return True, f"Restaurado el original de {', '.join(restored)}. No se volverá a reparar solo."


def attempt_repair(wid, fix_project=True, automatic=False):
    """Intenta reparar un wallpaper aplicando los patrones de incompatibilidad
    conocidos, en project.json (propiedades combo) y en scene.pkg. Guarda SIEMPRE una
    copia del original la primera vez (*.bak_original) antes de tocar nada. Es seguro
    llamarla a la vez desde varios procesos: se serializa por wallpaper con un lock.
    `fix_project=False` omite la normalizacion de project.json (solo se aplica a
    wallpapers que de verdad fallan, para no alterar los que ya funcionan).
    Devuelve (huboCambios: bool, mensaje: str)."""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(wid))
    # Un fondo cuya reparación se deshizo no se repara solo; sí a petición del usuario (y se reactiva).
    if automatic and wid in repairs_disabled():
        return False, "La reparación de este wallpaper se deshizo a propósito; repáralo a mano si quieres."
    with config.FileLock(os.path.join(config.CONF_DIR, f"repair_{safe}.lock")):
        changed, message = _attempt_repair_locked(wid, fix_project)
    if changed:
        _log_repair(wid, message)
        if not automatic and wid in repairs_disabled():
            _set_disabled(wid, False)
    return changed, message


def _attempt_repair_locked(wid, fix_project=True):
    folder = os.path.join(WORKSHOP_DIR, wid)
    parts = []

    try:
        props_fixed = _repair_project_json(folder) if fix_project else 0
    except OSError as e:
        return False, f"No se pudo reescribir project.json: {e}"
    if props_fixed:
        parts.append(f"{props_fixed} propiedad(es) de project.json normalizadas")

    pkg_path = os.path.join(folder, "scene.pkg")
    if not os.path.isfile(pkg_path):
        if parts:
            return True, f"Reparado: {'; '.join(parts)} (backup en project.json.bak_original)."
        return False, "Este wallpaper no usa scene.pkg (no hay nada que reparar)."

    try:
        header, entries, raw_by_name = _unpack(pkg_path)
        if "scene.json" not in raw_by_name:
            return bool(parts), (f"Reparado: {'; '.join(parts)}." if parts else "scene.pkg no contiene scene.json.")
        scene = json.loads(raw_by_name["scene.json"].decode("utf-8"))
    except Exception as e:
        if parts:
            return True, f"Reparado: {'; '.join(parts)}. (scene.pkg no se pudo leer: {e})"
        return False, f"No se pudo leer scene.pkg: {e}"

    fixed = _fix_vector_padding(scene)
    projection_fixed = _fix_scene_projection(scene)
    injected = _inject_missing_vendor_effects(scene, entries, raw_by_name)
    xray_fixed = _fix_broken_xray_shader(raw_by_name)
    audio_bars_fixed = _fix_audio_bars_shader(raw_by_name)
    fragments_fixed = _fix_known_fragment_shaders(raw_by_name)
    iris_fixed = _fix_iris_movement_shader(raw_by_name)

    if not fixed and not projection_fixed and not injected and not xray_fixed and not audio_bars_fixed and not fragments_fixed and not iris_fixed:
        if parts:
            return True, f"Reparado: {'; '.join(parts)} (backup en project.json.bak_original)."
        return False, "No se encontro ninguna incompatibilidad conocida en este wallpaper."

    try:
        _backup_once(pkg_path)
    except OSError as e:
        return bool(parts), f"No se pudo guardar la copia original de scene.pkg: {e}"

    if fixed or projection_fixed:
        raw_by_name["scene.json"] = json.dumps(scene, indent=4).encode("utf-8")
    try:
        _repack(pkg_path, header, entries, raw_by_name)
    except Exception as e:
        return bool(parts), f"Fallo al reescribir scene.pkg: {e}"

    if fixed:
        parts.append(f"{fixed} campo(s) 'padding' corregidos")
    if projection_fixed:
        parts.append("proyeccion ortogonal incompleta configurada en modo automatico")
    if injected:
        parts.append(f"efectos anadidos: {', '.join(injected)}")
    if iris_fixed:
        parts.append("shader de movimiento de ojos corregido")
    if fragments_fixed:
        parts.append(f"shaders de fragmento corregidos: {', '.join(fragments_fixed)}")
    if audio_bars_fixed:
        parts.append("shader de barras de audio corregido (#endif sobrante)")
    if xray_fixed:
        parts.append("shader xray sustituido por la version que reacciona al raton")
    return True, f"Reparado: {'; '.join(parts)} (backup en *.bak_original)."


def scan_library_ids():
    """Ids de todos los wallpapers descargados localmente (tengan o no scene.pkg)."""
    if not os.path.isdir(WORKSHOP_DIR):
        return []
    return sorted(
        entry for entry in os.listdir(WORKSHOP_DIR)
        if os.path.isdir(os.path.join(WORKSHOP_DIR, entry))
    )


def attempt_repair_all(progress_callback=None):
    """Recorre TODA la biblioteca local (no solo los marcados en known_bad.json,
    por si alguno tiene el mismo patron y todavia no se ha probado) e intenta
    reparar cada uno con attempt_repair(). progress_callback(indice, total, wid),
    si se pasa, se llama antes de procesar cada wallpaper (util para una barra de
    progreso). Devuelve (lista_de_ids_reparados, total_revisados)."""
    ids = scan_library_ids()
    known_bad = config.load_known_bad()
    repaired = []
    for i, wid in enumerate(ids):
        if progress_callback:
            progress_callback(i, len(ids), wid)
        ok, _msg = attempt_repair(wid, fix_project=wid in known_bad, automatic=True)
        if ok:
            repaired.append(wid)
    return repaired, len(ids)
