# CutOutShow 图片工作台

在本机抠图和高清放大。两项功能都有各自的工作区，可导出透明 PNG，也可将已完成的批量结果打包下载。

## 启动

在项目目录双击 `start.cmd`，或运行以下命令。在浏览器打开启动窗口显示的地址，默认是 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。首次使用时选择「注册新账号」，注册成功后即可进入工作台。已有账号可直接登录。在启动窗口按 Ctrl+C 可停止服务。

```powershell
python preview.py
```

在新机器上，先安装 Python 3.11 或更新版本，然后在项目目录运行以下命令。启动脚本会优先使用项目里的虚拟环境。

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\start.cmd
```

## 队列与资源控制

同一服务中的单张抠图、批量抠图、SAM 点选和框选、边缘精修及高清放大共用一条先进先出队列。多个标签页同时提交时，每次执行一个请求，轮到它时才读取上传的图片。等待放大的图片可以在页面上查看排队位置。

| 启动参数 | 默认值 | 作用 |
| --- | --- | --- |
| `--max-waiting` | 8 | 最多有多少个请求可以等待，另有 1 个执行位。队列已满时提示稍后重试。 |
| `--wait-timeout` | 300 秒 | 等待超过该时长时退回请求。已开始的推理继续执行。 |
| `--cpu-threads` | 最多 4 | 设置 ONNX、ViTMatte 和数值计算库的 CPU 线程数。调低可为其他程序留出算力。 |
| `--min-free-mb` | 512 MiB | 启动每项任务前检查可用内存。Linux 下还会计入容器和可见父级 cgroup 的剩余额度。低于门槛时等待，恢复后继续。设为 0 可关闭检查。 |
| `--max-source-pixels` | 24,000,000 | 限制原图的像素数。大图会在解码前被拒绝。 |
| `--max-output-pixels` | 36,000,000 | 限制放大输出的像素数。调低可减少大图占用的内存。 |

例如，在需要同时运行其他软件的机器上，可用两个推理线程、2 GiB 的可用内存门槛启动，并将原图和放大结果分别限制在 800 万和 1600 万像素。

```powershell
.\start.cmd --cpu-threads 2 --min-free-mb 2048 --max-source-pixels 8000000 --max-output-pixels 16000000
```

如需固定配置，可在已有的 `models/preview.local.json` 中添加同名整数字段，字段名用下划线，例如 `"cpu_threads": 2`、`"min_free_mb": 2048`。重启后生效，命令行参数优先。线程数控制推理并行度，实际 CPU 占用率随任务变化。内存门槛只在开工前检查，单项推理的峰值仍取决于模型和图像尺寸。

## Linux 部署与 CI 打包

GitHub Actions 在合并请求、推送到 `master` 或 `main`、以及手动触发时构建 Linux amd64 镜像。流程运行前后端测试，并在限制为 1 核、512 MiB 的容器中提交一张图。通过后可下载 `cutout-show-linux-amd64` 构建产物，解压后导入镜像。[工作流配置](.github/workflows/container.yml)

```sh
docker load -i cutout-show-linux-amd64.tar.gz
```

也可以从仓库根目录运行 `docker build -t cutout-show:ci .`。部署时设置整组进程的 CPU 和内存上限。下例给一个工作台实例分配 2 核、4 GiB 内存，启动每项任务前要求至少有 512 MiB 余量。[Docker 资源限制说明](https://docs.docker.com/engine/containers/resource_constraints/)

```sh
docker run --rm -p 127.0.0.1:8765:8765 \
  --cpus=2 --memory=4g --memory-swap=4g \
  --mount "type=bind,src=$(pwd)/models,dst=/app/models,readonly" \
  --mount type=volume,src=cutout-history,dst=/app/data \
  cutout-show:ci --cpu-threads 2 --min-free-mb 512
```

先在服务器上准备 `models/`。基础镜像包含 ONNX Runtime，权重从挂载目录加载。ViTMatte-S 还需要在镜像内安装 PyTorch、Transformers 和 Safetensors，或提供装有这些库的容器内 Python。远程使用时，可通过 SSH 转发端口，例如 `ssh -L 8765:127.0.0.1:8765 user@server`，再在本机浏览器打开工作台。修改端口时，将容器的 `--port` 和映射的两端设为相同值。

Linux 启动时，程序根据分配的 CPU 核心和 cgroup v1/v2 配额收紧线程数。运行中，内核对整个容器及其子进程执行硬限制。单个任务如果耗尽内存，内核可能终止进程，可按实际模型峰值调整内存配额和像素上限。每个实例维护自己的队列，部署多个副本时要按副本数核算总并发。

## 使用

- **用户账户**　登录后可以抠图、放大图片和查看个人历史。用户名支持 2–32 个字符，可用中文、字母、数字、下划线和短横线。密码需要 8–128 个字符。登录状态最长保留 30 天。点击工作台顶部的用户名可以退出账号，退出前请先下载尚未保存的结果。
- **单张抠图**　拖入、粘贴或选择原图。纯色背景可以用魔棒点选底色，需要精确轮廓时可用钢笔路径。发丝、薄纱和发光区域可以分别修补。
- **模型抠图**　BiRefNet 提取主体，MODNet 处理人像，EfficientSAM 支持点选和框选对象。已有透明结果还可以用 ViTMatte-S 精修边缘。用绿底红边或黑白 Alpha 检查细节后下载。
- **高清放大**　打开顶部的「高清放大」标签，直接选择、拖入或粘贴一张或多张图片，选好倍率后点「开始放大」。图片会依次处理，切换到抠图标签后队列仍会继续。每张成功放大的 PNG 都会自动存入历史，点「查看放大历史」可找回并下载。当前队列还支持打包下载 ZIP。
- **速度与画质**　批量处理优先用「轻量快速」（realesr-general-x4v3）。需要更强的去模糊和降噪时可选「精细」（RealESRGAN_x4plus）。页面按本机已安装的模型提供选项。运行时显示当前图片的已用秒数；首个图块完成后，按实际处理速度估算剩余推理时间。生成 PNG 时显示收尾状态，完成后在队列中保留该图的实际总用时。
- **放大倍率**　轻量快速和精细模型都支持 2×、4×（默认）和 8×。输入 512 × 512 的图片，三个倍率分别输出 1024 × 1024、2048 × 2048 和 4096 × 4096 的 PNG。两个模型均以原生 4× 推理，2× 和 8× 通过 Lanczos 重采样得到。所有倍率都保留透明度，默认每张输出上限为 3600 万像素。
- **批量抠图**　添加多张图片，选择处理方式后开始。可以重试失败项、逐张下载，或将已完成的图片导出为 ZIP。
- **历史记录**　抠图和高清放大的结果 PNG、文件名及完成时间都保存在运行工作台的机器上。放大记录还包含模型、倍率、输入和输出尺寸及耗时。打开「历史记录」可以筛选、预览、重新下载或删除自己的结果。换一个浏览器登录同一台工作台的同一账号，也能继续查看。

账户和图片历史一起保存在项目目录下的 `data/history.sqlite3`，首次启动会自动创建。启动时可用 `--history-db` 指定其他文件。备份时先停止工作台，再复制整个 `data` 目录。使用自定义路径时，复制数据库及其同名附属文件。上面的 Docker 命令用名为 `cutout-history` 的卷保存数据，重建容器时可继续挂载同一个卷。

升级前保存在数据库中的共享结果仍保留在原数据库中。由于这些记录没有账号归属，只能离线查阅。旧版保存在浏览器中的记录也会保留在原浏览器中。

## 本地模型

将权重放在项目根目录的 `models/`。模型文件和本机配置由各台机器单独保存。手动抠图和纯色底光效处理安装基础依赖后即可使用。

| 功能 | 文件或目录 |
| --- | --- |
| BiRefNet 主体提取 | `BiRefNet-general-lite.onnx` 或 `BiRefNet_HR-matting.onnx` |
| EfficientSAM 点选、框选 | `efficientsam_ti_encoder.onnx` 和 `efficientsam_ti_decoder.onnx` |
| MODNet 快速人像 | `modnet_photographic_portrait_matting.onnx` |
| Real-ESRGAN 快速放大 | `realesr-general-x4v3.onnx` |
| Real-ESRGAN 精细放大 | `RealESRGAN_x4plus.onnx` |
| ViTMatte-S 精修 | `vitmatte-small-composition-1k/` 中的 `config.json`、`preprocessor_config.json` 和 `model.safetensors` |

模型下载入口见 [BiRefNet 权重](https://github.com/danielgatis/rembg/releases/tag/v0.0.0)、[EfficientSAM 权重](https://huggingface.co/spaces/yunyangx/EfficientSAM/tree/main)、[MODNet 权重](https://github.com/ZHKKKe/MODNet/tree/master/onnx) 和 [ViTMatte-S 权重](https://huggingface.co/hustvl/vitmatte-small-composition-1k/tree/main)。

在项目根目录运行以下命令可安装两个放大模型。只需要轻量模型（约 4.6 MiB）时用 `--model fast`，只需要精细模型（约 64 MiB）时用 `--model quality`。脚本校验 SHA-256 后写入 `models/`，重启新版服务即可离线使用。单文件部署也可通过 `--upscale-fast-model` 和 `--upscale-model` 分别指定两个模型的路径。[官方模型说明](https://github.com/xinntao/Real-ESRGAN/blob/master/docs/model_zoo.md) · [快速模型 ONNX](https://huggingface.co/CoderViking/realesr-general-x4v3-onnx/tree/c6a971706797c7502945a2b4c4274fce4900d4ab) · [精细模型 ONNX](https://huggingface.co/othytenk/realesrgan-x4plus/tree/b20f3321199c8f4fd0a681642adcd3af86609c05)

```sh
python scripts/download_upscale_model.py --model all
```

`models/preview.local.json` 可保存 `model`（通用主体和图标辅助模型）、`portrait_model`（主体模型）和 `vitmatte_python`（装有 PyTorch、Transformers、NumPy、Pillow 和 Safetensors 的解释器）。相对路径从 `models/` 解析。用 `python preview.py --help` 查看模型路径和端口等启动选项。

## 验证

在项目根目录运行 Python 测试。

```powershell
python -m unittest discover
```

前端测试使用 Node.js，在项目根目录运行 `npm ci` 和 `npm test`。
