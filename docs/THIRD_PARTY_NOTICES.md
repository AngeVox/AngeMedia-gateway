# Third-party notices / 第三方声明

AngeMedia's own code is distributed under Apache-2.0. Third-party Python packages remain under their own licenses. The notices below supplement the license files provided in the installed packages and the original wheels included in the fnOS package. See `requirements.lock` for the pinned Python package versions. This is not a complete inventory of licenses for the operating system, base image or external services.

AngeMedia 自身代码采用 Apache-2.0 许可证，第三方 Python 软件包仍适用各自的许可证。这里的声明补充已安装软件包以及飞牛应用内原始 wheel 文件附带的许可材料。Python 依赖版本见 `requirements.lock`。本页不包含操作系统、基础镜像或外部服务的全部许可信息。

## sqlite-vec 0.1.9

- Copyright (c) 2024 Alex Garcia.
- Upstream license / 上游许可证：MIT OR Apache-2.0.
- Original texts / 上游许可原文：[MIT](third-party/sqlite-vec-0.1.9/LICENSE-MIT) · [Apache-2.0](third-party/sqlite-vec-0.1.9/LICENSE-APACHE).
- Source / 源码：[v0.1.9 release](https://github.com/asg017/sqlite-vec/releases/tag/v0.1.9) · [source commit `e9f598abfa0c06b328d8fe5da9c3760cce74be10`](https://github.com/asg017/sqlite-vec/tree/e9f598abfa0c06b328d8fe5da9c3760cce74be10) · [Python distribution](https://pypi.org/project/sqlite-vec/0.1.9/).

The Linux wheels contain the upstream Python binding and the `vec0.so` SQLite loadable extension. The upstream loadable build uses the SQLite 3.45.3 interface headers; see the [SQLite public-domain statement](https://www.sqlite.org/copyright.html) and [amalgamation source](https://www.sqlite.org/2024/sqlite-amalgamation-3450300.zip). The two sqlite-vec license texts above are included separately because the v0.1.9 Linux wheels do not include them.

Linux wheel 内含上游 Python 绑定和 SQLite 可加载扩展 `vec0.so`。上游扩展构建使用 SQLite 3.45.3 接口头文件，SQLite 的公有领域声明与对应源码见上方链接。由于 v0.1.9 的 Linux wheel 未附带 sqlite-vec 许可原文，AngeMedia 在此另行提供两份许可文本。

## Source code for MPL-licensed components / MPL 许可组件源码

The following pinned upstream distributions include license materials in their wheels. The links below provide the corresponding upstream source archives and their SHA-256 checksums. AngeMedia uses these dependencies without modifying their source code.

下列固定版本的上游软件包已在 wheel 中附带许可材料。这里提供对应版本的上游源码包与 SHA-256 校验值。AngeMedia 使用这些依赖，未修改其源码。

| Component / 组件 | Upstream license / 上游许可 | Source archive / 源码包 | SHA-256 |
| --- | --- | --- | --- |
| [certifi 2026.6.17](https://pypi.org/project/certifi/2026.6.17/) | MPL-2.0 | [certifi-2026.6.17.tar.gz](https://files.pythonhosted.org/packages/c9/c7/424b75da314c1045981bd9777432fad05a9e0c69daa4ed7e308bbaffe405/certifi-2026.6.17.tar.gz) | `024c88eeec92ca068db80f02b8b07c9cef7b9fe261d1d535abfd5abd6f6af432` |
| [orjson 3.13.0](https://pypi.org/project/orjson/3.13.0/) | MPL-2.0 AND (Apache-2.0 OR MIT) | [orjson-3.13.0.tar.gz](https://files.pythonhosted.org/packages/f2/72/380b97dc45bd162d23afe5194721ef678d9eac7cfaa549fe2873f7f0a518/orjson-3.13.0.tar.gz) | `d1de5eb04485110c5da4c657e49168995d55e076b1ce60f1a042e254f4186c4f` |

The original [Mozilla Public License 2.0](https://www.mozilla.org/MPL/2.0/) is available from Mozilla.

Mozilla 提供 [MPL-2.0 许可原文](https://www.mozilla.org/MPL/2.0/)。
