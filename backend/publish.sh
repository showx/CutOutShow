#!/bin/bash
# 后端发布：构建、上传并切换版本

set -euo pipefail

_script_dir="$(cd "$(dirname "$0")" && pwd)"
_root="${_script_dir}"
while [[ "${_root}" != "/" ]]; do
    if [[ -f "${_root}/project_lib.sh" ]]; then
        # shellcheck source=/dev/null
        source "${_root}/project_lib.sh"
        break
    fi
    _root="$(dirname "${_root}")"
done

MODE=deploy
case "${1:-}" in
    --build-only) MODE=build; shift ;;
    --upload-only) MODE=upload; shift ;;
esac
if (( $# > 1 )) || [[ "${1:-}" == -* ]]; then
    echo "用法: ./publish.sh [--build-only|--upload-only] [版本号]" >&2
    exit 1
fi

bootstrap_deploy "${_script_dir}"
if [[ "${MODE}" != build ]]; then
    require_server_host
fi

VERSION=${1:-$(date +%Y%m%d_%H%M)}
BINARY_NAME="${APP_NAME}${VERSION}"

echo "=========================================="
echo "🚀 ${PROJECT_NAME} / ${BINARY_NAME}"
echo "=========================================="

build_backend_binary "${BINARY_NAME}" || {
    echo "❌ 后端构建失败，请检查以上输出及 project.conf"
    exit 1
}
echo "✅ 编译成功"
if [[ "${MODE}" == build ]]; then
    exit 0
fi

upload_backend_binary "${BINARY_NAME}" || {
    echo "❌ 上传失败"
    exit 1
}
echo "✅ 上传成功"

if [[ "${MODE}" == upload ]]; then
    echo "登录服务器: cd ${REMOTE_PATH} && ./deploy.sh ${VERSION}"
    exit 0
fi

deploy_backend_remote "${VERSION}" || {
    echo "❌ 远程部署失败"
    exit 1
}

echo "🎉 ${SUPERVISOR_PROGRAM} 版本 ${VERSION} 已上线"
echo "    如需回滚: ./rollback.sh"
