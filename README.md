# S3 兼容对象存储文件上传

`s3_upload.py` 可将单个本地文件或整个目录（递归）上传到 AWS S3 或其他
兼容 S3 API 的对象存储服务。

## 配置

1. 确认 Linux 系统已安装 Python 3.8 或更高版本。脚本仅使用 Python 标准库，
   无需安装第三方 Python 包。
2. 编辑 `s3_upload.py` 顶部的配置项：
   - 使用 AWS S3 时，`S3_ENDPOINT_URL` 保持为 `None`。
   - 使用其他服务商时，将 `S3_ENDPOINT_URL` 设置为服务商提供的 S3 API
     endpoint（包含 `https://`），并将 `S3_REGION` 设置为该服务商要求的
     签名区域。
   - 设置存储桶名称、访问密钥、私密密钥和默认目标前缀。
   - `S3_ADDRESSING_STYLE` 默认是 `path`，适用于不支持桶名子域名的服务商。
     如果服务商要求虚拟主机寻址，可改为 `virtual`。

## 使用

上传单个文件：

```sh
python3 s3_upload.py /path/to/file
```

递归上传目录，并为本次上传指定目标前缀：

```sh
python3 s3_upload.py /path/to/directory --prefix backups/server-a
```

目录中的文件会保留相对于源目录的路径，并上传到目标前缀下。`--prefix`
参数只覆盖本次运行使用的默认目标前缀。

上传时会在终端显示当前文件的进度条、百分比和已传输/总大小。目录上传会
逐个显示每个文件的进度；大文件分段上传时，进度会随分段数据传输实时更新。
文件内容会以固定大小的缓冲区流式计算签名并发送，不会因文件或分段大小而
占用同等规模的内存；网络重试时会从当前文件段起点重新发送。

### `--prefix` 参数详解

`--prefix` 指定本次上传在目标存储桶中的“目标目录”，并只影响当前命令，不会
修改 `s3_upload.py` 顶部的 `DESTINATION_PREFIX` 默认值。

基本形式：

```sh
python3 s3_upload.py 源文件或目录 --prefix 目标前缀
```

参数通常放在源路径之后；也可以放在源路径之前：

```sh
python3 s3_upload.py --prefix backups/server-a /path/to/file
```

实际的对象键由“目标前缀”和“相对文件名”组合而成：

- 上传一个文件时，使用该文件的基本名称（不包括本地目录部分）。
- 上传一个目录时，保留文件相对于源目录的相对路径，并递归上传其中的所有文件。
- 连续或末尾的普通字符会原样保存在对象键中；脚本会生成正斜杠 `/`
  分隔的 S3 路径，不会使用 Windows 风格的反斜杠。
- 前缀开头和结尾的 `/` 会被移除。例如，`/backups/server-a/` 与
  `backups/server-a` 的目标位置相同。

例如，假设有以下目录：

```text
/tmp/site/
├── index.html
└── assets/
    └── app.js
```

执行：

```sh
python3 s3_upload.py /tmp/site --prefix releases/v1
```

会将文件上传到：

```text
s3://<S3_BUCKET>/releases/v1/index.html
s3://<S3_BUCKET>/releases/v1/assets/app.js
```

上传单个文件时，可以使用前缀创建一个目标目录：

```sh
python3 s3_upload.py ./report.pdf --prefix reports/2026
```

上述命令会上传到：

```text
s3://<S3_BUCKET>/reports/2026/report.pdf
```

不提供 `--prefix` 时，脚本使用 `s3_upload.py` 中的 `DESTINATION_PREFIX`
（默认是 `"uploads"`）。例如：

```sh
python3 s3_upload.py ./report.pdf
```

默认会上传到：

```text
s3://<S3_BUCKET>/uploads/report.pdf
```

如需上传到存储桶根目录，不要省略参数而直接使用默认前缀，而应传入空前缀：

```sh
python3 s3_upload.py ./report.pdf --prefix=""
```

此时目录中的文件名或相对路径直接作为对象键，例如：

```text
s3://<S3_BUCKET>/report.pdf
```

需要注意：

- 前缀代表的是对象键路径，不是本地文件系统路径；不要用于指定本地源目录。
- 源文件或目录之外的本地父目录不会包含在对象键中。
- 如果要长期固定某个目标前缀，可修改 `DESTINATION_PREFIX`；如果只想覆盖
  一次上传，则使用 `--prefix`。
- 已存在于相同对象键中的文件会被覆盖，请先确认目标前缀和文件名。
- 空格会成为对象键的一部分；需要时可以为参数加引号，例如
  `--prefix "team a/builds"`。

## 凭据安全

不要将真实访问密钥提交到代码仓库。请限制脚本及配置凭据的访问权限，并为
密钥设置满足上传需求的最小权限策略。
