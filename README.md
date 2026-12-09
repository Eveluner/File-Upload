# 文件上传工具集

本仓库提供三个使用 Python 标准库的上传脚本，可将本地文件上传到 S3 兼容对象存储、WebDAV 或 FTP/FTPS 服务。

| 脚本 | 目标服务 | 主要能力 |
| --- | --- | --- |
| `s3_upload.py` | AWS S3 或 S3 兼容对象存储 | 上传文件或目录、目标前缀、进度显示、大文件分段上传 |
| `webdav-upload.py` | WebDAV | 上传一个或多个文件或目录、目标前缀、失败重试 |
| `ftp-upload.py` | FTP 或显式 FTPS | 上传一个或多个文件或目录、目标前缀、失败重试 |

## 目录

- [项目概览](#项目概览)
- [S3 兼容对象存储](#s3-兼容对象存储)
  - [配置](#s3-配置)
  - [基本用法](#s3-基本用法)
  - [`--prefix` 参数](#s3-prefix-参数)
- [WebDAV](#webdav)
  - [配置](#webdav-配置)
  - [基本用法](#webdav-基本用法)
- [FTP 和 FTPS](#ftp-和-ftps)
  - [配置](#ftp-和-ftps-配置)
  - [基本用法](#ftp-和-ftps-基本用法)
- [安全建议](#安全建议)

## 项目概览

所有脚本均使用 Python 标准库，无需安装第三方 Python 包。S3 脚本要求 Linux 系统上的 Python 3.8 或更高版本。

上传目录时，脚本递归处理其中的文件，并保留文件相对于源目录的路径。`--prefix` 用于指定远程目标目录；各脚本的参数和连接配置请参阅对应章节。

## S3 兼容对象存储

`s3_upload.py` 可将单个本地文件或整个目录上传到 AWS S3 或其他兼容 S3 API 的对象存储服务。

### S3 配置

编辑 `s3_upload.py` 顶部的配置项：

1. 使用 AWS S3 时，`S3_ENDPOINT_URL` 保持为 `None`。
2. 使用其他服务商时，将 `S3_ENDPOINT_URL` 设置为服务商提供的 S3 API endpoint（包含 `https://`），并将 `S3_REGION` 设置为该服务商要求的签名区域。
3. 设置存储桶名称、访问密钥、私密密钥和默认目标前缀。
4. `S3_ADDRESSING_STYLE` 默认为 `path`，适用于不支持桶名子域名的服务商；如果服务商要求虚拟主机寻址，可改为 `virtual`。

### S3 基本用法

上传单个文件：

```sh
python3 s3_upload.py /path/to/file
```

递归上传目录，并为本次上传指定目标前缀：

```sh
python3 s3_upload.py /path/to/directory --prefix backups/server-a
```

目录中的文件会保留相对于源目录的路径，并上传到目标前缀下。`--prefix` 只覆盖本次运行使用的默认目标前缀。

上传时会在终端显示当前文件的进度条、百分比和已传输/总大小。目录上传会逐个显示每个文件的进度；大文件分段上传时，进度会随分段数据传输实时更新。文件内容会以固定大小的缓冲区流式计算签名并发送，不会因文件或分段大小而占用同等规模的内存；网络重试时会从当前文件段起点重新发送。

### S3 prefix 参数

`--prefix` 指定本次上传在目标存储桶中的目标目录，只影响当前命令，不会修改 `s3_upload.py` 顶部的 `DESTINATION_PREFIX` 默认值。

基本形式：

```sh
python3 s3_upload.py 源文件或目录 --prefix 目标前缀
```

参数通常放在源路径之后，也可以放在源路径之前：

```sh
python3 s3_upload.py --prefix backups/server-a /path/to/file
```

实际对象键由目标前缀和相对文件名组合而成：

- 上传单个文件时，使用该文件的基本名称（不包括本地目录部分）。
- 上传目录时，保留文件相对于源目录的路径，并递归上传其中的所有文件。
- 对象键使用正斜杠 `/` 分隔，不使用 Windows 风格的反斜杠。
- 前缀开头和结尾的 `/` 会被移除；例如，`/backups/server-a/` 与 `backups/server-a` 的目标位置相同。
- 空格等普通字符会保留在对象键中；需要时可为参数加引号。

例如，假设目录结构如下：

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

文件会上传到：

```text
s3://<S3_BUCKET>/releases/v1/index.html
s3://<S3_BUCKET>/releases/v1/assets/app.js
```

上传单个文件时，也可以使用前缀指定远程目录：

```sh
python3 s3_upload.py ./report.pdf --prefix reports/2026
```

目标对象键为：

```text
s3://<S3_BUCKET>/reports/2026/report.pdf
```

不提供 `--prefix` 时，脚本使用 `DESTINATION_PREFIX`，默认值为 `"uploads"`：

```sh
python3 s3_upload.py ./report.pdf
```

默认目标对象键为 `s3://<S3_BUCKET>/uploads/report.pdf`。如需上传到存储桶根目录，请传入空前缀：

```sh
python3 s3_upload.py ./report.pdf --prefix=""
```

此时文件名或目录中的相对路径直接作为对象键，例如 `s3://<S3_BUCKET>/report.pdf`。

注意事项：

- 前缀代表对象键路径，不是本地文件系统路径；源文件或目录之外的本地父目录不会包含在对象键中。
- 长期使用固定前缀时，可修改 `DESTINATION_PREFIX`；只覆盖单次上传时，使用 `--prefix`。
- 上传到已存在的相同对象键会覆盖原对象，请确认目标前缀和文件名。
- 空格会成为对象键的一部分，例如：`--prefix "team a/builds"`。

## WebDAV

`webdav-upload.py` 使用 Python 标准库上传文件或目录，不会将整个文件内容一次性加载到内存。

### WebDAV 配置

通过环境变量配置服务器地址和凭据，不要将真实密码提交到仓库：

```sh
export WEBDAV_URL="https://dav.example.com"
export WEBDAV_USER="username"
export WEBDAV_PASS="password"
```

### WebDAV 基本用法

上传一个或多个文件：

```sh
python3 webdav-upload.py /path/to/file1.zip /path/to/file2.zip
```

上传目录并指定远程目标前缀：

```sh
python3 webdav-upload.py /path/to/directory --prefix backups/2026
```

脚本会保留目录相对路径，对可重试的网络错误和 HTTP 429/5xx 响应最多重试 3 次。全部上传成功时退出码为 `0`，存在失败时退出码为 `1`。

## FTP 和 FTPS

`ftp-upload.py` 使用 Python 标准库上传文件或目录，并保留目录相对路径。

### FTP 和 FTPS 配置

通过环境变量配置服务器和凭据：

```sh
export FTP_HOST="ftp.example.com"
export FTP_PORT="21"
export FTP_USER="username"
export FTP_PASS="password"
```

### FTP 和 FTPS 基本用法

上传单个文件：

```sh
python3 ftp-upload.py /path/to/file.zip
```

上传目录并指定远程目标前缀：

```sh
python3 ftp-upload.py /path/to/directory --prefix backups/2026
```

可通过 `--host` 和 `--port` 覆盖服务器地址。支持显式 FTPS 的服务器可使用 `--tls`，或设置 `FTP_TLS=1`，以加密控制和数据连接并验证服务器证书。脚本对暂时性网络错误最多重试 3 次；全部上传成功时退出码为 `0`，否则为 `1`。

## 安全建议

- 不要将真实访问密钥、用户名或密码提交到代码仓库；通过环境变量或受保护的本地配置提供凭据。
- 为凭据设置满足上传需求的最小权限，并限制其访问权限。
- 普通 FTP 不会加密连接或密码。服务器支持时，优先使用 FTPS；也可根据服务端能力选择 HTTPS WebDAV。
