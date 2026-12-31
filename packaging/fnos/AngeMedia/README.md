# 飞牛安装与离线构建

安装套件需要飞牛系统 1.2.1200 或更高版本。套件包含 x86_64 和 ARM64 的 Python 3.12 依赖；新装默认使用本地队列，无需单独安装 Redis。登录工作台后，在“渠道”填写你自己的模型服务密钥。

**升级和修改配置是两个操作。** 升级保留原账号和设置。通过飞牛应用中心保存配置会重置管理员凭据并退出原会话，即使只改端口也是如此。升级前请备份数据库、配置和素材。详细步骤见[部署说明](../../../README_CN.md#fnos--fygo-部署)。

## 从源码生成 FPK

构建机需要 Python 3.11 或更高版本、项目根目录的 `requirements.lock` 以及 `fnpack`。在仓库根目录运行：

```sh
python packaging/fnos/AngeMedia/build.py --python /path/to/build-venv/bin/python --output-dir /path/to/artifacts
```

工具分别下载两种架构的 CPython 3.12 二进制 wheel，以 `wheelhouse.SHA256SUMS` 核对文件、版本、兼容标签和传递依赖。也可用 `--wheelhouse /path/to/wheels` 指定本地目录。更新依赖时，两种架构的清单和根锁文件一起更新。命令只生成本地安装包，不会安装或发布。
