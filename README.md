# CutOutShow 图片工作台

CutOutShow 是可在本机运行的浏览器图片工作台，用于制作透明 PNG 和放大图片。你可以用魔棒去掉商品图的纯色背景，用模型从照片中提取人物，也可以单独处理图标的光晕、火焰和粒子。图像处理与历史记录都在运行服务的机器上完成。

[快速开始](#快速开始) · [按素材选择工具](#按素材选择工具) · [配置模型](#配置模型) · [运行参数](#运行参数) · [Docker 部署](#docker-部署) · [数据与备份](#数据与备份) · [开发与测试](#开发与测试)

## 快速开始

准备 Python 3.11，在仓库根目录执行以下命令。基础安装即可使用手动抠图和纯色底光效处理。需要主体识别或高清放大时，再安装对应的模型。

**Windows · PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\start.cmd
```

后续可直接双击 `start.cmd` 启动。脚本会优先使用项目内的虚拟环境。

**Linux · Shell**

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python preview.py
```

### 导出第一张透明 PNG

1. 在浏览器打开启动窗口显示的地址，默认为 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。首次使用点「注册新账号」，注册后即可进入工作台。
2. 在「单张抠图」中拖入一张纯色背景的图片。选择「手动 / 硬边」，将修补工具切换到「魔棒去底」，在左侧原图上点击背景，再点「开始抠图」。
3. 在右侧预览中切换白底或黑底，检查轮廓是否残留底色。满意后点「导出 PNG」。需要停止服务时，在启动窗口按 `Ctrl+C`。

手边没有素材时，可选择「图标 / 光效」，点击「使用光效示例」载入内置图片，再点「开始抠图」查看效果。

支持导入 PNG、JPEG 和 WebP。每张原图最大 32 MiB，单边最长 8192 像素，默认总像素上限为 2400 万。

## 按素材选择工具

| 素材或任务 | 工作区与工具 | 操作要点 |
| --- | --- | --- |
| 纯色背景、硬边轮廓 | 单张抠图 → 手动 / 硬边 | 用魔棒擦除连通的相近底色。需要沿曲线裁切时，用「路径保留」或「路径去除」配合曲线钢笔。 |
| 人物、商品或复杂背景 | 单张抠图 → 主体抠图、通用主体、MODNet | BiRefNet 可提取人物或物体，MODNet 适合快速处理人像。需要在多个对象中指定目标时，用 EfficientSAM 点选或框选，再选择保留、移除或仅提取该对象。 |
| 发丝、薄纱与软边 | 单张抠图 → ViTMatte-S 精修边缘 | 先得到抠图结果，再沿已有轮廓精修。薄纱等半透明区域可在原图上圈出。对比精修前后，再应用结果。 |
| 光晕、火焰与粒子 | 单张抠图 → 图标 / 光效、纯光效 | 带实体的发光图标选「图标 / 光效」。黑底或近纯色底、仅含光线或粒子的素材选「纯光效」。 |
| 同类素材批处理 | 批量抠图 | 添加多张图片，选择同一种处理方式后开始。可在当前图片完成后暂停、重试失败项、逐张下载或将已完成结果打包为 ZIP。 |
| 提高图片分辨率 | 高清放大 | 添加图片，选择「轻量快速」或「精细」及放大倍率。队列逐张处理并保留透明度，可查看进度、逐张下载 PNG 或打包为 ZIP。 |

检查抠图时，「绿底红边」便于发现轮廓外残留的像素，「Alpha」以黑、白、灰分别显示透明、不透明和半透明区域。切换预览底色可以检查素材在实际使用背景上的效果。

高清放大默认 **4×**，也是两个 Real-ESRGAN 模型的原生倍率。**2×** 和 **8×** 均从 4× 推理结果通过 Lanczos 重采样得到。输出像素数按 `原宽 × 原高 × 倍率²` 计算。例如，1500 × 1500 的原图放大 4× 后为 6000 × 6000，刚好达到默认的 3600 万像素上限。

## 配置模型

按需将权重放入仓库根目录的 `models/`，然后重启服务并刷新页面。模型权重和本机配置均独立于代码仓库。默认文件名如下，Linux 上请注意大小写。

| 功能 | `models/` 下的文件或目录 |
| --- | --- |
| BiRefNet 主体抠图 | `BiRefNet-general-lite.onnx` 或 `BiRefNet_HR-matting.onnx` |
| MODNet 快速人像 | `modnet_photographic_portrait_matting.onnx` |
| EfficientSAM-Ti 点选与框选 | `efficientsam_ti_encoder.onnx` 和 `efficientsam_ti_decoder.onnx`，两者需配套 |
| ViTMatte-S 精修边缘 | `vitmatte-small-composition-1k/`，内含 `config.json`、`preprocessor_config.json`、`model.safetensors` |
| Real-ESRGAN 轻量快速 | `realesr-general-x4v3.onnx` |
| Real-ESRGAN 精细 | `RealESRGAN_x4plus.onnx` |

### 主体抠图与通用主体

下载轻量权重后，将其保存为 `models/BiRefNet-general-lite.onnx`，即可启用「主体抠图」。选用高分辨率权重时，保存为 `models/BiRefNet_HR-matting.onnx`。[下载轻量版 ONNX](https://github.com/ZhengPeng7/BiRefNet/releases/download/v1/BiRefNet-general-bb_swin_v1_tiny-epoch_232.onnx) · [下载高分辨率 ONNX](https://github.com/ZhengPeng7/BiRefNet/releases/download/v1/BiRefNet_HR-matting-epoch_135.onnx)

如需同时启用「通用主体」及图标辅助模型，可在 `models/preview.local.json` 中指定 `model`。以下示例让两种模式共用轻量权重。也可以用 `portrait_model` 为「主体抠图」单独指定权重。

```json
{
  "model": "BiRefNet-general-lite.onnx"
}
```

### 人像、交互选区与边缘精修

MODNet 和 EfficientSAM 使用 ONNX Runtime，安装基础依赖后再放入对应权重即可。[MODNet ONNX 下载说明](https://github.com/ZHKKKe/MODNet/blob/master/onnx/README.md) · [EfficientSAM 编码器与解码器](https://huggingface.co/spaces/yunyangx/EfficientSAM/tree/main)

ViTMatte-S 需要包含 PyTorch、Transformers、Safetensors、NumPy 和 Pillow 的 Python 环境。默认使用运行工作台的解释器，也可在同一配置文件中用 `vitmatte_python` 指定另一个解释器。配置文件内的相对路径从 `models/` 解析。[ViTMatte-S 配置与权重](https://huggingface.co/hustvl/vitmatte-small-composition-1k/tree/main)

### 安装放大模型

在仓库根目录用 Python 3.11 运行下列命令（Linux 可用 `python3.11`）。脚本会下载两个放大模型，校验 SHA-256 后写入 `models/`。只需要其中一个时，将 `all` 改为 `fast` 或 `quality`。

```sh
python scripts/download_upscale_model.py --model all
```

如已将权重存放在其他目录，可用 `--upscale-fast-model` 和 `--upscale-model` 分别指定轻量版和精细版的 ONNX 文件路径。

## 运行参数

每个服务实例共用一条先进先出队列。单张抠图、批量任务中的每张图片、交互选区、精修与放大都按请求排队，每次执行一个请求。多个浏览器或标签页共用同一实例的处理能力。

| 参数 | 默认值 | 含义 |
| --- | --- | --- |
| `--cpu-threads` | 可用核心数，最多 4 | 推理线程数。在 Linux 容器内同时受 CPU 配额约束。 |
| `--max-waiting` | 8 | 可排队的请求数，另有 1 个执行位。 |
| `--wait-timeout` | 300 秒 | 请求在队列中的最长等待时间。 |
| `--min-free-mb` | 512 MiB | 开工前所需的可用内存，设为 0 可关闭检查。Linux 下会计入容器的内存余量。 |
| `--max-source-pixels` | 24,000,000 | 原图总像素上限，可调低。 |
| `--max-output-pixels` | 36,000,000 | 放大结果总像素上限，可调低。 |

以上六项均可写入 `models/preview.local.json`。字段名使用下划线，例如 `"cpu_threads": 2`，取整数值，重启后生效。命令行参数优先。若要限制整个服务的内存峰值，可使用容器内存配额。

例如，在 Windows 上使用 2 个推理线程，将可用内存门槛设为 1 GiB，并将监听端口改为 8766。完整参数见 `python preview.py --help`。

```powershell
.\start.cmd --cpu-threads 2 --min-free-mb 1024 --port 8766
```

## Docker 部署

在 Linux 主机的仓库根目录构建镜像并启动服务。下例将模型目录以只读方式挂载，将账户和历史存入独立的数据卷，并将服务绑定到主机的回环地址。

```sh
mkdir -p models
docker build -t cutout-show:ci .
docker run --rm -p 127.0.0.1:8765:8765 \
  --cpus=2 --memory=4g --memory-swap=4g \
  --mount "type=bind,src=$(pwd)/models,dst=/app/models,readonly" \
  --mount type=volume,src=cutout-history,dst=/app/data \
  cutout-show:ci --cpu-threads 2 --min-free-mb 512
```

镜像包含 ONNX Runtime。使用 ViTMatte-S 时，还需在容器内准备其 Python 依赖。远程使用可在客户端运行 `ssh -L 8765:127.0.0.1:8765 user@server`（将 `user@server` 换成实际登录地址），再打开本机的工作台地址。服务会校验请求的主机名和端口。若更换端口，请同步修改 `--port`、Docker 映射和 SSH 转发，并通过 `127.0.0.1` 或 `localhost` 访问。

也可从 GitHub Actions 下载 `cutout-show-linux-amd64` 构建产物，解压后运行 `docker load -i cutout-show-linux-amd64.tar.gz`，然后执行上面的 `docker run` 命令。[容器构建与验证工作流](.github/workflows/container.yml)

## 数据与备份

账户和处理结果默认保存在 `data/history.sqlite3`，首次启动时自动创建。在「历史记录」中可以按抠图或放大筛选、预览、下载和删除自己的结果。放大记录还会保存模型、倍率、输入与输出尺寸以及耗时。换浏览器后，登录同一服务的同一账号即可查看。

- **注册账号时**，用户名可用中文、字母、数字、下划线和短横线，长度为 2–32 个字符。密码长度为 8–128 个字符，登录会话最长保留 30 天。
- **备份前**先停止服务，再复制整个 `data/` 目录。使用 `--history-db` 自定义路径时，请一并复制数据库及同名附属文件。容器重建后挂载原来的 `cutout-history` 卷即可继续使用。
- **从旧版升级后**，没有账号归属的共享结果可在原数据库中离线查阅。早期保存在浏览器中的记录仍保存在原浏览器。

## 开发与测试

服务入口是 [preview.py](preview.py)，页面结构在 [preview.html](preview.html)，浏览器端的交互与队列代码在 [static/](static/)。前端由 Python 服务直接提供，Node.js 用于运行前端测试。

在已安装项目依赖的 Python 环境中运行后端测试。在 Windows 上可直接使用 `.\.venv\Scripts\python.exe` 替代下面的 `python`。

```sh
python -m unittest discover
```

前端测试使用 Node.js 22（与 CI 一致）。

```sh
npm ci
npm test
```

GitHub Actions 在拉取请求、推送到 `main` 或 `master` 以及手动触发时运行测试，构建 Linux amd64 镜像，并在 1 核、512 MiB 的容器中验证注册和手动抠图请求。[工作流配置](.github/workflows/container.yml)
