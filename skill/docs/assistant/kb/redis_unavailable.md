# Redis 不可用 / Redis unavailable

## Redis 连不上会影响任务吗？本地队列需要 Redis 吗？

先在诊断页查看当前使用的队列类型。如果使用本地队列，不需要 Redis 参与投递；如果使用 Redis/Celery，则应检查 Redis 服务是否可达、端口是否冲突、配置是否指向预期服务。AngeMedia 的任务信息持久保存在数据库中，Redis 故障恢复后应继续现有任务，不要删除数据库或手动重复提交。

## Does Redis unavailable affect my queue?

Check the active queue backend in Diagnostics. A local queue does not require Redis for delivery. In Redis/Celery mode, verify the configured Redis connection, port conflicts and instance. Job state is persisted in the database; recover the existing job flow after the broker returns rather than deleting records or resubmitting.
