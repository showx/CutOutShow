#!/bin/bash
# 在服务器的 CutOutShow 源码目录中按本项目配置安装服务。
set -euo pipefail

if (( EUID != 0 )); then
    echo "错误：此脚本必须以 root 权限运行！" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/setup_lib.sh"
source "${SCRIPT_DIR}/project_lib.sh"
load_setup_project_config "${SCRIPT_DIR}"
: "${API_DOMAIN:?请在本地 project.conf 中填写 API_DOMAIN，或在使用环境变量安装时传入 API_DOMAIN}"

echo ">>> 项目: ${PROJECT_NAME} | 服务: ${SUPERVISOR_PROGRAM} | 目录: ${WEB_ROOT}"
packages=(nginx supervisor libreoffice-writer fonts-noto-cjk fonts-noto-core)
missing=()
for pkg in "${packages[@]}"; do
    if ! is_package_installed "${pkg}"; then
        missing+=("${pkg}")
    fi
done
if (( ${#missing[@]} )); then
    run_apt_update
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${missing[@]}"
fi
ensure_systemd_service nginx
ensure_systemd_service supervisor

if ! id "${PROJECT_NAME}" >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --home-dir "${WEB_ROOT}/service-home" \
        --shell /usr/sbin/nologin "${PROJECT_NAME}"
fi
service_group="$(id -gn "${PROJECT_NAME}")"
ensure_directory "${SERVER_BACKEND}"
install -d -m 0750 -o "${PROJECT_NAME}" -g "${service_group}" \
    "${WEB_ROOT}/service-home" "${SERVER_BACKEND}/data"

for script in deploy.sh rollback.sh; do
    src="${SCRIPT_DIR}/backend/${script}"
    dest="${SERVER_BACKEND}/${script}"
    if ! cmp -s "${src}" "${dest}"; then
        install -m 0755 "${src}" "${dest}"
    else
        chmod 0755 "${dest}"
    fi
done
render_server_project_conf > "${SERVER_BACKEND}/project.conf"
ensure_nginx_site "${NGINX_CONF}" <<<"$(render_nginx_conf)"
ensure_supervisor_program "${SUPERVISOR_CONF}" "${SUPERVISOR_PROGRAM}" <<<"$(render_supervisor_conf)"
echo ">>> ${PROJECT_NAME} 配置完成。后端目录: ${SERVER_BACKEND}"
