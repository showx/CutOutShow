# CutOutShow 抠图工作台

在本机处理图片，支持单张精修、批量抠图和历史记录。单张可导出原尺寸透明 PNG，批量结果可打包下载 ZIP。

## 启动

在项目目录双击 `start.cmd`，或运行以下命令。看到地址后，在浏览器打开 [抠图工作台](http://127.0.0.1:8765/)。在启动窗口按 Ctrl+C 可停止服务。

```powershell
python preview.py
```

在新机器上，先安装 Python 3.11 或更新版本，然后在项目目录运行以下命令。启动脚本会优先使用项目里的虚拟环境。

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\start.cmd
```

## 使用

- **单张抠图**　拖入、粘贴或选择原图。纯色背景可以用魔棒点选底色，需要精确轮廓时可用钢笔路径。发丝、薄纱和发光区域可以分别修补。
- **模型抠图**　BiRefNet 提取主体，MODNet 处理人像，EfficientSAM 支持点选和框选对象。已有透明结果还可以用 ViTMatte-S 精修边缘。用绿底红边或黑白 Alpha 检查细节后下载。
- **批量抠图**　添加多张图片，选择处理方式后开始。可以重试失败项、逐张下载，或将已完成的图片导出为 ZIP。
- **历史记录**　当前浏览器按访问地址保存抠图结果。要找回原来的记录，请使用原浏览器、相同的主机名和端口。重要结果可另外下载留存。

## 本地模型

将权重放在项目根目录的 `models/`。模型文件和本机配置由各台机器单独保存。手动抠图和纯色底光效处理安装基础依赖后即可使用。

| 功能 | 文件或目录 |
| --- | --- |
| BiRefNet 主体提取 | `BiRefNet-general-lite.onnx` 或 `BiRefNet_HR-matting.onnx` |
| EfficientSAM 点选、框选 | `efficientsam_ti_encoder.onnx` 和 `efficientsam_ti_decoder.onnx` |
| MODNet 快速人像 | `modnet_photographic_portrait_matting.onnx` |
| ViTMatte-S 精修 | `vitmatte-small-composition-1k/` 中的 `config.json`、`preprocessor_config.json` 和 `model.safetensors` |

模型下载入口见 [BiRefNet 权重](https://github.com/danielgatis/rembg/releases/tag/v0.0.0)、[EfficientSAM 权重](https://huggingface.co/spaces/yunyangx/EfficientSAM/tree/main)、[MODNet 权重](https://github.com/ZHKKKe/MODNet/tree/master/onnx) 和 [ViTMatte-S 权重](https://huggingface.co/hustvl/vitmatte-small-composition-1k/tree/main)。

`models/preview.local.json` 可保存 `model`（通用主体和图标辅助模型）、`portrait_model`（主体模型）和 `vitmatte_python`（装有 PyTorch、Transformers、NumPy、Pillow 和 Safetensors 的解释器）。相对路径从 `models/` 解析。用 `python preview.py --help` 查看模型路径和端口等启动选项。

## 验证

在项目根目录运行 Python 测试。

```powershell
python -m unittest discover
```

前端测试使用 Node.js，在项目根目录运行 `npm ci` 和 `npm test`。
