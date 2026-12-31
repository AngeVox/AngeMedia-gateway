# 执行服务离线 / Worker offline

## 队列正常但是执行服务离线、任务越积越多怎么办？

如果诊断页显示队列后端可用，但没有新的任务处理尝试，检查服务状态、投递错误和活跃任务数量。Redis/Celery 部署需要独立执行进程，而本地队列使用不同的执行方式，应以当前部署和诊断页面为准。恢复服务后继续处理原任务，不复制旧请求或重复发送生成。

## What if the worker is offline while queue health looks normal?

Check service status, delivery errors and active job counts when there are no new worker attempts. Redis/Celery uses a separate worker; a local queue uses a different execution model. Follow the active deployment shown in Diagnostics. Resume existing jobs after recovery, rather than replaying raw requests or starting duplicates.
