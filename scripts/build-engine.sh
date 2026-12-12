#!/usr/bin/env bash
# Compila linux-wallpaperengine con los parches de patches/ y lo instala SIN root en
# ~/.local/opt/linux-wallpaperengine. wallpaperengine-apply usa ese motor si existe
# (ver config.engine_executable) y si no, el del sistema.
#
# Parches incluidos:
#   0001  wallpapers web se veian en negro (Almamu/linux-wallpaperengine#629)
#   0002  --speed para escenas y video
#   0003  luces de escena (point/lpoint/ltube como puntuales, lspot, ldirectional)
#   0004  SceneScript de textos: thisScene/engine reales, engine.userProperties, Vec2/3/4 globales
#   0005  wallpapers web: entrega de propiedades de usuario (applyUserProperties)
#   0006  wallpapers web: decodificar URLs con %XX (rutas con espacios o UTF-8)
#   0007  wallpapers web: API de audio (wallpaperRegisterAudioListener)
#   0008  wallpapers web: listeners de medios (titulo, artista, estado y posicion del reproductor MPRIS)
#   0009  wallpapers web: hoja de estilos de usuario (fondo propio, scripts/web-background.py)
#   0010  Nikke Stage conserva su almacenamiento (ajustes y personajes descargados) entre ejecuciones
#   0011  rueda del raton para wallpapers web (Wayland); el teclado no llega a un fondo de escritorio
#   0012  textos de escena hijos de otra capa: posicion y escala relativas al padre
#   0013  texturas TEXB0004 condicionales (p. ej. Sadako, GTA V) y flags modernos de textura
#   0014  preprocesador de shaders: #include condicionales, varying vec4->vec2, #if HLSL y std::stof
#   0015  parsers tolerantes: particle/text null, padding vectorial, proyeccion auto, combo/slider y comas finales JSON
#   0016  cierre limpio de CEF al detener wallpapers web (evita pure virtual method called)
#   0017  SceneScript: soporte para import * as WEMath/WEVector/WEColor y limpieza de callback
#   0018  alpha en CImage::getColor4, usertextures vacias, guarda de textura nula y limpieza de glGetError en capturas
#   0019  colores RGB enteros 0..1 en ColorBuilder, vectores con comas en VectorBuilder y limite de --screenshot-delay
#   0020  ShaderUnit: conservar nombres de varying, quitar const local HLSL y tolerar metadatos JSON con comentarios/comillas
#   0021  animaciones por keyframes (Bezier cubica, loop/single/mirror) y uniforms en vivo por puntero
#   0022  cierre limpio de QuickJS (evita SIGSEGV/SIGABRT en SIGTERM) y ampliacion de API SceneScript
#   0023  soporte basico de capas VolumeLight (shape: quad) con efecto lightshafts y mezcla aditiva
#   0024  SceneScript: audio reactivo real (registerAudioBuffers), cursorWorldPosition real y eventos MPRIS en textos/modulos
#   0025  rotacion en CText (angles/padre) y carga de mallas puppet MDLV0016
#   0026  animacion esqueletica Puppet Warp (MDLV0013-0023, MDLS/MDLA, skinning CPU y capas aditivas)
#   0027  colores dominantes reales de caratula MPRIS, Vec.toJSON() y orden de escena en scripts
#   0028  texturas/tamano de solidlayer, visibilidad heredada, startpaused/relative y estado MPRIS inicial
#   0029  CText: tamano exacto a 300 DPI, eje Y corregido, UTF-8 con fuentes fallback, multilinea, alineacion y parser de texto
#   0030  soporte de escenas y modelos 3D (.mdl MDLV0014-0026, MDLS/MDLA0007), camara en perspectiva, particulas 3D y FBOs compuestos
#
# Requisitos (Arch): git cmake sdl2 glm wayland-protocols xorg-xrandr lz4 ffmpeg mpv glfw
# glew freeglut libpulse libcups at-spi2-core nss libxcomposite libxdamage nspr.
# La primera compilacion descarga CEF (cientos de MB) y tarda un buen rato.
set -euo pipefail

REPO_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)
SRC_DIR="${LWE_SRC_DIR:-$HOME/build/linux-wallpaperengine}"
PREFIX="$HOME/.local/opt/linux-wallpaperengine"
UPSTREAM="https://github.com/Almamu/linux-wallpaperengine.git"
# Commit sobre el que se probaron los parches (r627, el del paquete AUR instalado).
BASE_COMMIT="${LWE_BASE_COMMIT:-b016d7d1}"

mkdir -p "$(dirname "$SRC_DIR")"
if [[ ! -d "$SRC_DIR/.git" ]]; then
    git clone "$UPSTREAM" "$SRC_DIR"
fi
cd "$SRC_DIR"
git fetch -q origin
git checkout -q -f "$BASE_COMMIT"
git submodule update --init --recursive
git -c protocol.file.allow=always submodule update -q
git checkout -q -- .

for patch in "$REPO_DIR"/patches/*.patch; do
    echo "Aplicando $(basename "$patch")"
    git apply "$patch"
done

cmake -B build -S . -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$PREFIX" -Wno-dev \
    -DCMAKE_CXX_FLAGS="-ffat-lto-objects -Wno-builtin-macro-redefined" \
    -DCMAKE_C_FLAGS="-Wno-builtin-macro-redefined"
cmake --build build -j"$(nproc)"
cmake --install build

# Lanzador equivalente al del paquete AUR: fija LD_LIBRARY_PATH y el directorio de trabajo
# (el motor busca sus recursos de CEF relativos a el).
install -d "$PREFIX/bin"
cat > "$PREFIX/bin/linux-wallpaperengine" <<EOF
#!/bin/bash
export LD_LIBRARY_PATH="$PREFIX/lib:\${LD_LIBRARY_PATH:-}"
cd "$PREFIX"; exec ./linux-wallpaperengine "\$@"
EOF
chmod +x "$PREFIX/bin/linux-wallpaperengine" "$PREFIX/linux-wallpaperengine"
echo "Motor parcheado instalado en $PREFIX"
