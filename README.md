# CutOutShow 图片工作台

CutOutShow 是可在本机运行的浏览器工作台，用于制作透明 PNG、放大图片和给 Word 文档盖章。你可以用魔棒去掉商品图的纯色背景，用模型从照片中提取人物，也可以单独处理图标的光晕、火焰和粒子。文档、图像和历史记录均在运行服务的机器上处理。

[快速开始](#快速开始) · [按素材选择工具](#按素材选择工具) · [配置模型](#配置模型) · [运行参数](#运行参数) · [Docker 部署](#docker-部署) · [数据与备份](#数据与备份) · [开发与测试](#开发与测试)

## 快速开始

准备 Python 3.11，在仓库根目录执行以下命令。基础安装即可使用手动抠图和纯色底光效处理。需要主体识别或高清放大时，再安装对应的模型。

**Windows · PowerShell**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe init_admin.py admin
.\start.cmd
```

后续可直接双击 `start.cmd` 启动。脚本会优先使用项目内的虚拟环境。

**Linux · Shell**

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python init_admin.py admin
.venv/bin/python preview.py
```

### 创建后台账号并分配栏目

首次部署或从开放注册的版本升级时，在运行服务的机器上执行一次上面的 `init_admin.py admin`，按提示设置首个管理员的密码。`admin` 可以换成未被使用的用户名。已有账号保留原有密码和历史记录，升级后均为普通用户。服务使用自定义数据库时，初始化命令也要指定相同的 `--history-db` 路径或 `CUTOUT_HISTORY_DB` 环境变量。

管理员登录后，点击工作台顶部的「后台管理」即可打开独立页面（`/admin`）。点击「创建账号」，填写用户名和密码，并勾选允许使用的栏目。可分别分配单张抠图、批量抠图、高清放大、自动盖章和历史记录。新账号默认未勾选栏目，可以先建号再授权。

在已有后台账号列表中可以调整授权，保存后该账号的后续请求即按新权限处理。已有后台账号升级时保留原来的全部栏目权限，管理员可逐个调整。旧版自行注册的账号继续使用原有工作台，后台账号列表只显示管理员和后台创建的账号。

### 导出第一张透明 PNG

1. 在浏览器打开启动窗口显示的地址，默认为 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。使用管理员分配的账号登录工作台。
2. 在「单张抠图」中拖入一张纯色背景的图片。选择「手动 / 硬边」，将修补工具切换到「魔棒去底」，在左侧原图上点击背景，再点「开始抠图」。
3. 在右侧预览中切换白底或黑底，检查轮廓是否残留底色。点「导出 PNG」默认得到透明背景图片。需要纯色背景时，在「导出背景」中选择「自选色」，点色块选好颜色后再导出。批量下载和历史记录里的抠图也可以这样选色。

需要停止服务时，在启动窗口按 `Ctrl+C`。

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
| Word 文档盖章 | 自动盖章 | 上传 .docx 后自动匹配落款，或在各页手动放置多枚印章。默认导出 JPG，也可选 PDF、PNG 或 Word。 |

检查抠图时，「绿底红边」便于发现轮廓外残留的像素，「Alpha」以黑、白、灰分别显示透明、不透明和半透明区域。切换预览底色可以检查素材在实际使用背景上的效果。

高清放大默认 **4×**，也是两个 Real-ESRGAN 模型的原生倍率。**2×** 和 **8×** 均从 4× 推理结果通过 Lanczos 重采样得到。输出像素数按 `原宽 × 原高 × 倍率²` 计算。例如，1500 × 1500 的原图放大 4× 后为 6000 × 6000，刚好达到默认的 3600 万像素上限。

## Word 自动盖章

登录后打开「自动盖章」，选择或拖入一份 32 MiB 以内的 `.docx`，填写或粘贴印章上要显示的公司全称。系统根据名称字数，参照 PSD 示例的弧形排版生成直径 40 毫米的印章。旧版 `.doc` 可先在 Word 或 WPS 中另存为 `.docx`。

在「印章样式」中选择章面并核对预览。通用圆章按公司名字数自动排版。选择「霍尔果斯双语圆章」并输入中文公司全称后，工作台会在本机生成维文草稿。常见地名、行业词和公司类型按词条转换，其他中文字号按读音转写。盖章前请熟悉维文的人对照公司登记全称核对，可直接修改或清空维文，也可点击「重新生成维文」替换当前填写的内容。霍尔果斯双语圆章和斑驳圆章均可填写印章编号，编号保留前导零。选填内容留空时章面也留空。同一份文档可混用多种样式。

「公司名中文字体」和「文字印泥效果」可分别选择。模板中文字使用 `SongTi_GB2312`，不同字数的排版有各自的字宽与字距。本机缺少原字体时，下拉框会标出实际采用的替代字体。黑体、楷体、仿宋等选项按本机已安装的字库显示。中文字体的选择只影响公司名，每枚章可分别设置。

文字印泥效果默认跟随章面，也可在同一章圈上比较通用章的叠印、双语章的颗粒和斑驳章的贴印。通用章与斑驳章的文字智能对象带有不同半径的高斯模糊，斑驳章还会以 40% 正片叠底重印。点击「查看章面细节」可放大核对笔画。导出使用每枚章预览时的字体和墨效。

- **自动匹配落款**适合正文或表格中写明公司全称的文档。工作台优先匹配带「盖章」「公章」或「签章」提示的位置，同等条件下取最后一处。找不到公司全称时会打开手动定位，并保留已填写的信息。
- **手动选位置**适合空白签章栏或需要多处盖章的文档。点击页面空白处添加一枚，切换页码后可继续添加。点击已有印章或从「已放置」列表中选中它，即可拖动、调整角度或删除。每枚印章独立保存，一份文档最多可放 100 枚。

每次导入文档会给出向左或向右 1°–5° 的初始角度。选中印章后可以在 −15° 到 +15° 之间微调，也可点「回正」设为 0°。

在「导出格式」中选择成品类型，再点「生成盖章文件」。默认导出 **JPG**。JPG 和 PNG 单页直接下载图片，多页按页码打包为 ZIP，包含未盖章的页面。PDF 将全部页面合在一个文件中，Word 则生成保留浮动印章的可编辑 .docx 副本。

「导出质量」可选清晰、标准或小文件。上传平台有大小要求时，在上限输入框填入 KB 数，例如 `200`（1 KB = 1024 字节）。多页 JPG 或 PNG 可限制每张图片，也可限制整个 ZIP。PDF 和 Word 的上限适用于整份文件。留空时只按所选质量导出。如果压缩后仍然超限，页面会提示所需大小，可直接修改上限重新生成，已放置的印章会保留。

手动定位最多预览 60 页。Windows 可使用已安装的 WPS 文字或 Microsoft Word，Linux 和 Docker 使用 LibreOffice Writer，也可用 `LIBREOFFICE_EXECUTABLE` 指定其路径。页面按服务端的排版软件和字体生成，在其他编辑器中打开成品时，字体替换可能改变分页。若 Word 含外部链接图片、图表或嵌入对象，页面提示无法准确预览时，可把相应对象转为内嵌图片后重新上传。

### 配置印章 PSD

将第一份印章模板放入服务的 `data/seals.psd`，或通过环境变量 `STAMP_PSD_PATH` 指向模板。其中两个可编辑的智能对象分别提供通用圆章与霍尔果斯双语圆章。通用模板含「10个字」至「16个字」七种排版，其他长度自动适配字距和字宽。

要启用斑驳圆章，将「另一个印章.psd」放入 `data/seals-alternate.psd`，或将 `STAMP_ALTERNATE_PSD_PATH` 指向这份 PSD。GIMP 3 负责导入章底，缓存位于 `data/seal-cache/`。[GIMP 下载](https://www.gimp.org/downloads/)

Windows 可安装 GIMP 3，将 `GIMP_EXECUTABLE` 指向其 `bin` 目录下的 GIMP 可执行文件。安装 Python 依赖后，运行 `.\.venv\Scripts\python.exe seal_renderer.py --prepare` 可提前准备排版所需的模板。服务按 PSD 文字层记录的字体名称查找本机字库。新安装字体后，重启服务即可重新识别。需要指定默认中文字体文件时设置 `STAMP_FONT_PATH`。霍尔果斯模板的维文和编号分别使用 `UKIJNasq`、`ArialMT`，斑驳模板编号使用 `MyriadPro-Bold`。缺少对应字库时使用连写维文字体或相应字重的数字字体。

Docker 镜像自带 GIMP 3 和 Noto CJK 字体。按下文挂载数据卷时，可将模板复制到正在运行的容器内，例如 `docker cp ./data/seals.psd 容器名:/app/data/seals.psd`。也可在仓库根目录执行下列命令，预先生成可供 Windows 和 Linux 共用的图层缓存。

```sh
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
  --mount "type=bind,src=$(pwd)/data,dst=/app/data" \
  --entrypoint python cutout-show:ci seal_renderer.py --prepare
```

## 开放 API

管理员登录后，在「后台管理」中打开「开放 API」，启用开放 API，为调用方生成一把命名密钥，并勾选它需要的功能。完整密钥仅在创建成功时显示一次。开关和授权保存在工作台的 SQLite 数据库中，重启后继续生效。关闭开关会暂停所有密钥的新请求，撤销则会使对应密钥永久失效。轮换时可先创建新密钥，待调用方切换后再撤销旧密钥。

其他系统通过服务端请求调用，在请求头中携带 `Authorization: Bearer <密钥>`。接口清单位于 [本机 OpenAPI 文档](http://127.0.0.1:8765/api/v1/openapi.json)，也可将实际服务地址下的 `/api/v1/openapi.json` 导入接口调试工具。

| 授权功能 | 接口 | 输入与结果 |
| --- | --- | --- |
| 抠图 | `POST /api/v1/cutout?mode=auto` | 上传 PNG、JPEG 或 WebP 的原始字节，返回 PNG。 |
| 高清放大 | `POST /api/v1/upscale/{scale}` | 上传图片原始字节，倍率可选 2、4、8，返回 PNG。 |
| 盖章 | `GET /api/v1/stamp/styles`、`POST /api/v1/stamp/preview` | 查询可用章面、字体、墨效，按所选参数生成章面预览。 |
| 盖章 | `POST /api/v1/stamp/pages`、`POST /api/v1/stamp/document` | 预览 Word 分页，按落款或指定位置盖章，导出 Word、PDF 或图片。 |
| 盖章 | `POST /api/v1/uyghur-draft` | 提交 JSON 对象 `{"company":"霍尔果斯示例有限公司"}`，返回可编辑的 `uyghur` 草稿。 |

例如，在 PowerShell 中将后台生成的密钥放入环境变量 `CUTOUT_API_KEY` 后，运行以下命令处理当前目录的图片。

```powershell
curl.exe --fail-with-body "http://127.0.0.1:8765/api/v1/cutout?mode=auto" -H "Authorization: Bearer $env:CUTOUT_API_KEY" -H "Content-Type: application/octet-stream" --data-binary "@input.png" -o result.png
```

默认监听本机地址。跨机器部署时，可通过 HTTPS 反向代理转发 `/api/v1/`，并保留 Authorization 请求头。外部任务与工作台共用已安装的模型、文件大小限制和处理队列。调用方收到 401 时应检查开关和密钥，403 表示缺少该功能的授权，429 表示队列已满。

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
docker run --rm --name cutout-show -p 127.0.0.1:8765:8765 \
  --cpus=2 --memory=4g --memory-swap=4g \
  --mount "type=bind,src=$(pwd)/models,dst=/app/models,readonly" \
  --mount type=volume,src=cutout-history,dst=/app/data \
  cutout-show:ci --cpu-threads 2 --min-free-mb 512
```

首次部署或从开放注册的版本升级时，在另一终端执行 `docker exec -it cutout-show python init_admin.py admin` 并设置管理员密码。沿用已初始化的数据卷时，可直接用原管理员账号登录。

镜像包含 ONNX Runtime。使用 ViTMatte-S 时，还需在容器内准备其 Python 依赖。远程使用可在客户端运行 `ssh -L 8765:127.0.0.1:8765 user@server`（将 `user@server` 换成实际登录地址），再打开本机的工作台地址。服务会校验请求的主机名和端口。若更换端口，请同步修改 `--port`、Docker 映射和 SSH 转发，并通过 `127.0.0.1` 或 `localhost` 访问。

也可从 GitHub Actions 下载 `cutout-show-linux-amd64` 构建产物，解压后运行 `docker load -i cutout-show-linux-amd64.tar.gz`，然后执行上面的 `docker run` 命令。[容器构建与验证工作流](.github/workflows/container.yml)

## 数据与备份

账户和处理结果默认保存在 `data/history.sqlite3`，首次启动时自动创建。「历史记录」每页显示 20 条，可按抠图、高清放大或自动盖章筛选。历史结果持续保留，直到所属账号手动删除。盖章文档成功导出后会自动归档，可按当时的格式再次下载。通过开放 API 导出的盖章结果归入密钥所属账号。放大记录会保存模型、倍率、输入与输出尺寸以及耗时。

获授「历史记录」栏目的普通账号只能查看、下载和删除自己的结果。初始化时创建的超级管理员可以查看各账号的记录及所属用户名，也可以下载结果。换浏览器后，登录同一服务即可按账号权限查看。

- **创建账号时**，用户名可用中文、字母、数字、下划线和短横线，长度为 2–32 个字符。密码长度为 8–128 个字符，登录会话最长保留 30 天。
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

GitHub Actions 在拉取请求、推送到 `main` 或 `master` 以及手动触发时运行测试，构建 Linux amd64 镜像，并在 1 核、512 MiB 的容器中验证管理员建号、用户登录和手动抠图。[工作流配置](.github/workflows/container.yml)
