# 飞牛 fnOS 安装和升级 / fnOS installation and upgrades

## 飞牛安装失败、端口占用或 Redis 依赖冲突怎么办？

本版原生 FPK 需要飞牛系统 1.2.1200 或更高版本；旧系统请保留已安装的版本。安装时填写的 Web Studio 端口也是应用中心检查的端口。若提示端口被占用，改选空闲端口，不要停掉无关服务。

先查看应用中心的安装提示、依赖应用、目标存储空间、Python 运行环境与启动日志。当前新的受管安装可使用本地队列，无需强制安装飞牛 Redis；旧安装升级保留原队列方式。依赖以当前应用包和应用中心的清单为准。需要使用 Redis/Celery 时，在 Studio 的系统设置中检查已配置的 Redis 是否连通；切换队列需确保没有活跃任务。不要删除旧数据目录或绕过应用中心的依赖确认。

## What if fnOS installation fails or Redis conflicts with another service?

This native package requires fnOS 1.2.1200 or later. On older systems, keep the installed package. App Center checks the Web Studio port chosen in the wizard; select a free port if it is in use.

Check App Center's error, package dependencies, selected volume, Python runtime and startup log. New managed setups can use the local queue without mandatory fnOS Redis; upgrades preserve the existing backend. Check the current package and App Center dependency list. If using Redis/Celery, test the configured Redis from Studio and switch backends only with a healthy target and no active jobs. Do not delete existing app data to fix installation.
