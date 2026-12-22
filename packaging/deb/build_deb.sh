#!/usr/bin/env bash
set -euo pipefail

VERSION="0.1.0"
ARCH="amd64"
PKG_NAME="pricehunter_${VERSION}_${ARCH}"
ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD_DIR="${ROOT_DIR}/build/deb/${PKG_NAME}"
DIST_DIR="${ROOT_DIR}/dist"

echo "==> Preparando estructura de paquete ${PKG_NAME}.deb..."
rm -rf "${BUILD_DIR}"
mkdir -p "${BUILD_DIR}/DEBIAN"
mkdir -p "${BUILD_DIR}/opt/pricehunter"
mkdir -p "${BUILD_DIR}/usr/bin"
mkdir -p "${BUILD_DIR}/etc/pricehunter"
mkdir -p "${BUILD_DIR}/lib/systemd/system"
mkdir -p "${BUILD_DIR}/var/lib/pricehunter"
mkdir -p "${DIST_DIR}"

# Crear virtualenv autocontenido usando el /usr/bin/python3 del sistema destino
echo "==> Instalando PriceHunter y dependencias en /opt/pricehunter/venv..."
rm -rf /opt/pricehunter/venv
/usr/bin/python3 -m venv /opt/pricehunter/venv
/opt/pricehunter/venv/bin/pip install --upgrade pip wheel
/opt/pricehunter/venv/bin/pip install --no-cache-dir "${ROOT_DIR}"

cp -a /opt/pricehunter/venv "${BUILD_DIR}/opt/pricehunter/venv"
ln -sf /opt/pricehunter/venv/bin/pricehunter "${BUILD_DIR}/usr/bin/pricehunter"

# Archivos de servicio y configuración
cp "${ROOT_DIR}/packaging/deb/pricehunter.service" "${BUILD_DIR}/lib/systemd/system/pricehunter.service"
cp "${ROOT_DIR}/packaging/deb/pricehunter.env" "${BUILD_DIR}/etc/pricehunter/pricehunter.env"

# Metadatos DEBIAN y scripts del mantenedor
cp "${ROOT_DIR}/packaging/deb/DEBIAN/control" "${BUILD_DIR}/DEBIAN/control"
cp "${ROOT_DIR}/packaging/deb/DEBIAN/conffiles" "${BUILD_DIR}/DEBIAN/conffiles"
cp "${ROOT_DIR}/packaging/deb/DEBIAN/postinst" "${BUILD_DIR}/DEBIAN/postinst"
cp "${ROOT_DIR}/packaging/deb/DEBIAN/prerm" "${BUILD_DIR}/DEBIAN/prerm"
cp "${ROOT_DIR}/packaging/deb/DEBIAN/postrm" "${BUILD_DIR}/DEBIAN/postrm"

# Normalizar finales de línea LF y permisos requeridos por dpkg-deb
sed -i 's/\r$//' "${BUILD_DIR}/DEBIAN/"* "${BUILD_DIR}/lib/systemd/system/pricehunter.service" "${BUILD_DIR}/etc/pricehunter/pricehunter.env"
chmod 0755 "${BUILD_DIR}/DEBIAN/postinst" "${BUILD_DIR}/DEBIAN/prerm" "${BUILD_DIR}/DEBIAN/postrm"
chmod 0644 "${BUILD_DIR}/DEBIAN/control" "${BUILD_DIR}/DEBIAN/conffiles"
chmod 0644 "${BUILD_DIR}/lib/systemd/system/pricehunter.service"
chmod 0640 "${BUILD_DIR}/etc/pricehunter/pricehunter.env"

echo "==> Empaquetando ${DIST_DIR}/${PKG_NAME}.deb..."
dpkg-deb --build --root-owner-group "${BUILD_DIR}" "${DIST_DIR}/${PKG_NAME}.deb"
dpkg-deb --info "${DIST_DIR}/${PKG_NAME}.deb"
echo "✅ Paquete generado: ${DIST_DIR}/${PKG_NAME}.deb"
